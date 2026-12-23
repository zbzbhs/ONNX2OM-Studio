"""极简 ONNX 解析器（纯标准库，不依赖 onnx / protobuf）。

直接解码 ONNX 的 Protobuf 二进制，只提取 ATC 转换需要和界面要展示的信息：
  - ir_version / opset_import / producer
  - graph.input（剔除与 initializer 同名的权重项）、graph.output 的名称 / shape / dtype
  - 节点数、算子类型统计、initializer 数量

这样打包成单文件 exe 时不需要带 onnx 那一套重依赖。
"""
from __future__ import annotations

import ast
import hashlib
import json
import os

ELEM_TYPES = {
    1: "float32", 2: "uint8", 3: "int8", 4: "uint16", 5: "int16", 6: "int32",
    7: "int64", 8: "string", 9: "bool", 10: "float16", 11: "float64",
    12: "uint32", 13: "uint64", 14: "complex64", 15: "complex128",
    16: "bfloat16", 17: "float8e4m3fn", 18: "float8e4m3fnuz",
    19: "float8e5m2", 20: "float8e5m2fnuz", 21: "uint4", 22: "int4",
}


class OnnxParseError(Exception):
    pass


# --------------------------------------------------------------------------
# Protobuf wire 解码
# --------------------------------------------------------------------------
def _read_varint(buf: bytes, i: int, end: int):
    result = 0
    shift = 0
    while True:
        if i >= end:
            raise OnnxParseError("varint 被截断")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, i
        shift += 7
        if shift > 77:
            raise OnnxParseError("varint 过长")


def _to_int64(v: int) -> int:
    """varint 编码的 int64 是补码形式，转回有符号。"""
    v &= (1 << 64) - 1
    return v - (1 << 64) if v >= (1 << 63) else v


def _skip_group(buf: bytes, i: int, end: int, field: int) -> int:
    while i < end:
        key, i = _read_varint(buf, i, end)
        f, wt = key >> 3, key & 7
        if wt == 0:
            _, i = _read_varint(buf, i, end)
        elif wt == 1:
            i += 8
        elif wt == 2:
            ln, i = _read_varint(buf, i, end)
            i += ln
        elif wt == 3:
            i = _skip_group(buf, i, end, f)
        elif wt == 4:
            if f != field:
                raise OnnxParseError("group 结束标记不匹配")
            return i
        elif wt == 5:
            i += 4
        else:
            raise OnnxParseError("非法 wire type")
        if i > end:
            raise OnnxParseError("group 越界")
    raise OnnxParseError("group 未闭合")


def _fields(buf: bytes, start: int, end: int):
    """遍历一段消息，产出 (field_no, wire_type, value)。

    wire_type 0 -> int；2 -> (a, b) 切片；1/5 -> bytes；group 直接跳过。
    """
    i = start
    while i < end:
        key, i = _read_varint(buf, i, end)
        field, wt = key >> 3, key & 7
        if field == 0:
            raise OnnxParseError("field 0 非法")
        if wt == 0:
            val, i = _read_varint(buf, i, end)
        elif wt == 1:
            if i + 8 > end:
                raise OnnxParseError("fixed64 越界")
            val = buf[i:i + 8]
            i += 8
        elif wt == 2:
            ln, i = _read_varint(buf, i, end)
            if i + ln > end:
                raise OnnxParseError("length-delimited 越界")
            val = (i, i + ln)
            i += ln
        elif wt == 3:
            i = _skip_group(buf, i, end, field)
            continue
        elif wt == 4:
            raise OnnxParseError("意外的 group 结束标记")
        elif wt == 5:
            if i + 4 > end:
                raise OnnxParseError("fixed32 越界")
            val = buf[i:i + 4]
            i += 4
        else:
            raise OnnxParseError("非法 wire type %d" % wt)
        yield field, wt, val


def _text(buf: bytes, sl) -> str:
    return buf[sl[0]:sl[1]].decode("utf-8", "replace")


# --------------------------------------------------------------------------
# ONNX 结构体
# --------------------------------------------------------------------------
def _parse_dim(buf: bytes, a: int, b: int):
    dim_value = None
    dim_param = None
    for f, wt, v in _fields(buf, a, b):
        if f == 1 and wt == 0:
            dim_value = _to_int64(v)
        elif f == 2 and wt == 2:
            dim_param = _text(buf, v)
    if dim_param is not None:
        return dim_param or "?"
    if dim_value is not None:
        return dim_value
    return "?"


def _parse_shape(buf: bytes, a: int, b: int):
    dims = []
    unknown_rank = False
    for f, wt, v in _fields(buf, a, b):
        if f == 1 and wt == 2:
            dims.append(_parse_dim(buf, v[0], v[1]))
        elif f == 2 and wt == 0:
            unknown_rank = bool(v)
    if unknown_rank and not dims:
        return None
    return dims


def _parse_type(buf: bytes, a: int, b: int):
    """返回 (dtype, shape, kind)。kind: tensor / sequence / other"""
    for f, wt, v in _fields(buf, a, b):
        if f == 1 and wt == 2:  # tensor_type
            elem = None
            shape = None
            for tf, twt, tv in _fields(buf, v[0], v[1]):
                if tf == 1 and twt == 0:
                    elem = _to_int64(tv)
                elif tf == 2 and twt == 2:
                    shape = _parse_shape(buf, tv[0], tv[1])
            return ELEM_TYPES.get(elem, "type%d" % elem if elem is not None else "unknown"), shape, "tensor"
        if f == 4 and wt == 2:
            return "sequence", None, "sequence"
        if f == 5 and wt == 2:
            return "map", None, "other"
        if f == 9 and wt == 2:
            return "optional", None, "other"
    return "unknown", None, "other"


def _parse_value_info(buf: bytes, a: int, b: int):
    name = ""
    dtype, shape, kind = "unknown", None, "other"
    for f, wt, v in _fields(buf, a, b):
        if f == 1 and wt == 2:
            name = _text(buf, v)
        elif f == 2 and wt == 2:
            dtype, shape, kind = _parse_type(buf, v[0], v[1])
    dynamic = shape is None or any(isinstance(d, str) for d in shape)
    return {"name": name, "dtype": dtype, "shape": shape, "dynamic": dynamic, "kind": kind}


def _parse_opset(buf: bytes, a: int, b: int):
    domain, version = "", 0
    for f, wt, v in _fields(buf, a, b):
        if f == 1 and wt == 2:
            domain = _text(buf, v)
        elif f == 2 and wt == 0:
            version = _to_int64(v)
    return {"domain": domain, "version": version}


def _parse_graph(buf: bytes, a: int, b: int):
    name = ""
    inputs, outputs = [], []
    initializer_names = set()
    node_count = 0
    op_count: dict[str, int] = {}
    value_info_count = 0
    for f, wt, v in _fields(buf, a, b):
        if wt != 2:
            continue
        if f == 1:  # NodeProto
            node_count += 1
            op_type = ""
            for nf, nwt, nv in _fields(buf, v[0], v[1]):
                if nf == 4 and nwt == 2:
                    op_type = _text(buf, nv)
                elif nf == 3 and nwt == 2:
                    pass
            if op_type:
                op_count[op_type] = op_count.get(op_type, 0) + 1
        elif f == 2:
            name = _text(buf, v)
        elif f == 5:  # TensorProto initializer：只需要名字
            iname = ""
            for tf, twt, tv in _fields(buf, v[0], v[1]):
                if tf == 8 and twt == 2:
                    iname = _text(buf, tv)
            if iname:
                initializer_names.add(iname)
        elif f == 11:
            inputs.append(_parse_value_info(buf, v[0], v[1]))
        elif f == 12:
            outputs.append(_parse_value_info(buf, v[0], v[1]))
        elif f == 13:
            value_info_count += 1
    # 旧版 IR（<4）会把 initializer 也列进 graph.input，必须剔除
    real_inputs = [x for x in inputs if x["name"] not in initializer_names]
    return {
        "name": name,
        "inputs": real_inputs,
        "outputs": outputs,
        "initializer_count": len(initializer_names),
        "node_count": node_count,
        "op_types": sorted(
            ({"op": k, "count": c} for k, c in op_count.items()),
            key=lambda x: (-x["count"], x["op"]),
        ),
        "value_info_count": value_info_count,
        "all_input_count": len(inputs),
    }


def human_size(n: float) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    while n >= 1024 and i < len(units) - 1:
        n /= 1024.0
        i += 1
    return ("%d %s" % (n, units[i])) if i == 0 else ("%.2f %s" % (n, units[i]))


def parse_onnx_bytes(data: bytes, filename: str = "") -> dict:
    """解析 ONNX 模型字节流，返回摘要 dict；格式不合法时抛 OnnxParseError。"""
    try:
        return _parse_model(data, filename)
    except OnnxParseError as exc:
        msg = str(exc)
        if msg.startswith("不是有效的 ONNX 模型"):
            raise
        raise OnnxParseError("不是有效的 ONNX 模型：%s。请确认文件完整、确实是 ONNX 格式。" % msg) from None


def _parse_model(data: bytes, filename: str = "") -> dict:
    n = len(data)
    if n < 2:
        raise OnnxParseError("文件为空或过小，不是有效的 ONNX 模型")
    ir_version = 0
    opsets = []
    producer = ""
    producer_version = ""
    graph_slice = None
    model_domain = ""
    metadata: dict[str, str] = {}
    # ModelProto: 1 ir_version / 2 producer_name / 3 producer_version / 4 domain /
    #             5 model_version / 6 doc_string / 7 graph / 8 opset_import /
    #             14 metadata_props / 20 training_info / 25 functions
    for f, wt, v in _fields(data, 0, n):
        if f == 1 and wt == 0:
            ir_version = _to_int64(v)
        elif f == 8 and wt == 2:
            opsets.append(_parse_opset(data, v[0], v[1]))
        elif f == 2 and wt == 2:
            producer = _text(data, v)
        elif f == 3 and wt == 2:
            producer_version = _text(data, v)
        elif f == 4 and wt == 2:
            model_domain = _text(data, v)
        elif f == 7 and wt == 2:
            graph_slice = v
        elif f == 14 and wt == 2:
            key, val = "", ""
            for mf, mwt, mv in _fields(data, v[0], v[1]):
                if mf == 1 and mwt == 2:
                    key = _text(data, mv)
                elif mf == 2 and mwt == 2:
                    val = _text(data, mv)
            if key:
                metadata[key] = val

    if graph_slice is None:
        raise OnnxParseError("未找到 graph 字段，这可能不是 ONNX 模型文件（或文件已损坏）")

    graph = _parse_graph(data, graph_slice[0], graph_slice[1])
    if ir_version <= 0 and not opsets and not graph["inputs"] and not graph["outputs"]:
        raise OnnxParseError("模型缺少 IR / opset / 输入输出信息，无法识别为 ONNX")

    opset_main = next((o["version"] for o in opsets if o["domain"] in ("", "ai.onnx")), None)
    if opset_main is None and opsets:
        opset_main = opsets[0]["version"]

    warnings = []
    if graph["node_count"] == 0:
        warnings.append("模型不含计算节点（可能是空图或仅权重）")
    if not graph["outputs"]:
        warnings.append("未解析到输出节点信息")

    labels, label_source = extract_labels(metadata)

    return {
        "file": filename,
        "size": n,
        "size_human": human_size(n),
        "sha256": hashlib.sha256(data).hexdigest(),
        "ir_version": ir_version,
        "opsets": opsets,
        "opset": opset_main,
        "producer": ("%s %s" % (producer, producer_version)).strip(),
        "domain": model_domain,
        "graph_name": graph["name"],
        "node_count": graph["node_count"],
        "op_types": graph["op_types"],
        "inputs": graph["inputs"],
        "outputs": graph["outputs"],
        "initializer_count": graph["initializer_count"],
        "value_info_count": graph["value_info_count"],
        "labels": labels,
        "label_source": label_source,
        "warnings": warnings,
    }


# --------------------------------------------------------------------------
# 类别名提取（YOLOv8/v11 导出时把 names 写进 ONNX metadata_props）
# --------------------------------------------------------------------------
_LABEL_KEYS = ("names", "class_names", "classes", "labels", "label_names")
_MAX_LABELS = 2000


def _coerce_names(val):
    """把 names 的各种写法统一成 list[str]：JSON 列表 / JSON 对象 / Python 字面量 / 逗号分隔。"""
    if val is None:
        return None
    if isinstance(val, dict):
        def _k(k):
            try:
                return (0, int(k))
            except (TypeError, ValueError):
                return (1, str(k))
        return [str(val[k]) for k in sorted(val.keys(), key=_k)]
    if isinstance(val, (list, tuple)):
        return [str(x) for x in val]
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    for parser in (json.loads, ast.literal_eval):
        try:
            parsed = parser(s)
        except Exception:  # noqa: BLE001 —— 解析失败就换一种写法
            continue
        if isinstance(parsed, (dict, list, tuple)):
            return _coerce_names(parsed)
        break
    # 纯文本：按换行/逗号/分号拆
    if any(c in s for c in "\n,;，"):
        return [p.strip() for p in s.replace("，", ",").replace(";", ",").splitlines() for p in p.split(",") if p.strip()]
    return [s]


def extract_labels(metadata: dict) -> tuple[list[str], str]:
    """从 ONNX metadata 中提取类别名，返回 (labels, source_key)。"""
    if not isinstance(metadata, dict):
        return [], ""
    lowered = {str(k).lower(): k for k in metadata}
    for key in _LABEL_KEYS:
        if key not in lowered:
            continue
        names = _coerce_names(metadata[lowered[key]])
        if not names:
            continue
        out = []
        for n in names:
            t = str(n).strip()
            if t and t not in out:
                out.append(t[:64])
            if len(out) >= _MAX_LABELS:
                break
        if out:
            return out, lowered[key]
    return [], ""


def parse_onnx_file(path: str) -> dict:
    with open(path, "rb") as fh:
        data = fh.read()
    return parse_onnx_bytes(data, os.path.basename(path))
