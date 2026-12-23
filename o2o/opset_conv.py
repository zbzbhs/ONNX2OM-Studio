"""ONNX opset 兼容降级（纯标准库，不依赖 onnx / protobuf）。

背景：Ultralytics 默认导出的 ONNX 是 opset 18（甚至更高），旧版 CANN 可能不支持其中部分算子。
但 YOLOv8/v11 检测模型在 opset 18 下实际用到的算子绝大多数在 opset 13 就已是同一语义，真正
超出 13 的只有个别“新属性”（典型是 Reshape 的 allowzero、Resize 的 antialias/axes、
Reduce* 的 noop_with_empty_axes、Shape 的 start/end）。本模块直接改写 ONNX Protobuf：
  * 把主域 opset_import.version 改为 13，ir_version 收敛到 7（opset 13 对应的常见 IR）
  * 剥离/校验上述 opset 14~18 才引入的属性；遇到无法安全降级的写法直接报错，
    提示回训练脚本用 opset=12 重新导出（不生成语义错误的模型）
  * 其余所有字段按原始字节原样保留

只支持 opset 14~18 -> 13（Ultralytics 导出风格）；19+ 直接拒绝。
"""
from __future__ import annotations

import struct

from .onnx_reader import OnnxParseError, _parse_model, parse_onnx_bytes

TARGET_OPSET = 13
TARGET_IR = 7

# opset 14~18 才引入的算子（opset-13 完全没有定义）。遇到直接拒绝，避免产出非法模型。
_TOO_NEW_OPS = {
    "trilu", "roialign", "layernormalization", "groupnormalization",
    "mish", "gridsample", "col2im", "bernoulli", "deformconv",
    "stft", "dft", "hannwindow", "hammingwindow", "blackmanwindow", "melweightmatrix",
    "centercroppad", "affinegrid", "gelu",
}

_INT64_MAX = (1 << 63) - 1


def _enc_varint(v: int) -> bytes:
    if v < 0:
        v &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _enc_varint_field(field: int, v: int) -> bytes:
    return _enc_varint((field << 3) | 0) + _enc_varint(v)


def _enc_bytes_field(field: int, b: bytes) -> bytes:
    return _enc_varint((field << 3) | 2) + _enc_varint(len(b)) + b


def _iter_fields(buf: bytes):
    """遍历 protobuf 消息，产出 (field, wire_type, value, raw_bytes)。"""
    i, n = 0, len(buf)
    while i < n:
        s = i
        key, i = _read_varint(buf, i, n)
        field, wt = key >> 3, key & 7
        if wt == 0:
            val, i = _read_varint(buf, i, n)
        elif wt == 1:
            val = buf[i:i + 8]
            i += 8
        elif wt == 2:
            ln, i = _read_varint(buf, i, n)
            if i + ln > n:
                raise OnnxParseError("length-delimited 越界")
            val = buf[i:i + ln]
            i += ln
        elif wt == 5:
            val = buf[i:i + 4]
            i += 4
        else:
            raise OnnxParseError("不支持的 wire type %d" % wt)
        if i > n:
            raise OnnxParseError("字段越界")
        yield field, wt, val, buf[s:i]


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


def _text(b: bytes) -> str:
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("latin-1")


def _parse_attr_name(attr_bytes: bytes) -> str:
    for f, wt, v, _raw in _iter_fields(attr_bytes):
        if f == 1 and wt == 2:
            return _text(v)
    return ""


def _attr_int_value(attr_bytes: bytes) -> int | None:
    for f, wt, v, _raw in _iter_fields(attr_bytes):
        if f == 3 and wt == 0:
            v &= (1 << 64) - 1
            return v - (1 << 64) if v >= (1 << 63) else v
    return None


def _attr_str_value(attr_bytes: bytes) -> bytes:
    for f, wt, v, _raw in _iter_fields(attr_bytes):
        if f == 4 and wt == 2:
            return v
    return b""


def _attr_is_empty_list(attr_bytes: bytes) -> bool:
    for f, wt, v, _raw in _iter_fields(attr_bytes):
        if f in (7, 8, 9, 10, 11) and wt == 2 and len(v) > 0:
            return False
    # 列表属性为空时一般只有 name + type，没有值字段
    for f, wt, v, _raw in _iter_fields(attr_bytes):
        if f in (7, 8, 9, 10, 11) and wt == 2 and len(v) == 0:
            return True
    return True


def _rewrite_node(node_bytes: bytes) -> bytes:
    """检查并剥离单个节点上 opset>13 才有的属性；返回新节点字节。"""
    op = ""
    for f, wt, v, _raw in _iter_fields(node_bytes):
        if f == 4 and wt == 2:
            op = _text(v)
    if op.lower() in _TOO_NEW_OPS:
        raise ValueError("模型包含 opset 13 之后才引入的算子 %s，无法自动降级；请在训练脚本里用 opset=12 重新导出 ONNX。" % op)

    out = bytearray()
    for f, wt, v, raw in _iter_fields(node_bytes):
        if f != 5 or wt != 2:
            out += raw
            continue
        aname = _parse_attr_name(v)
        drop = False
        if op == "Reshape" and aname == "allowzero":
            iv = _attr_int_value(v)
            if iv not in (0, None):
                raise ValueError("Reshape 使用了 allowzero=1（opset 14+ 语义），无法降级；请用 opset=12 重新导出 ONNX。")
            drop = True
        elif op == "Resize" and aname in ("antialias", "axes", "keep_aspect_ratio_policy"):
            if aname == "antialias":
                if _attr_int_value(v) in (0, None):
                    drop = True
                else:
                    raise ValueError("Resize 启用了 antialias（opset 18+），无法降级；请用 opset=12 重新导出 ONNX。")
            elif aname == "axes":
                if _attr_is_empty_list(v):
                    drop = True
                else:
                    raise ValueError("Resize 指定了 axes（opset 18+），无法降级；请用 opset=12 重新导出 ONNX。")
            else:
                if _attr_str_value(v) in (b"stretch", b""):
                    drop = True
                else:
                    raise ValueError("Resize 使用了 keep_aspect_ratio_policy=%s（opset 18+），无法降级；请用 opset=12 重新导出 ONNX。" % _attr_str_value(v).decode("latin-1"))
        elif aname == "noop_with_empty_axes":
            if _attr_int_value(v) in (0, None):
                drop = True
            else:
                raise ValueError("%s 使用了 noop_with_empty_axes=1（opset 18+），无法降级；请用 opset=12 重新导出 ONNX。" % op)
        elif op == "Split" and aname == "num_outputs":
            raise ValueError("Split 使用了 num_outputs 属性（opset 18+），无法降级；请用 opset=12 重新导出 ONNX。")
        elif op == "Pad" and aname == "mode" and _attr_str_value(v) == b"wrap":
            raise ValueError("Pad 使用了 opset 15+ 的 wrap 模式，无法降级；请用 opset=12 重新导出 ONNX。")
        elif op == "Shape" and aname in ("start", "end"):
            iv = _attr_int_value(v)
            if (aname == "start" and iv in (0, None)) or (aname == "end" and iv in (_INT64_MAX, None)):
                drop = True
            else:
                raise ValueError("Shape 指定了 start/end（opset 15+），无法降级；请用 opset=12 重新导出 ONNX。")
        if drop:
            continue
        out += raw
    return bytes(out)


def _rewrite_graph(graph_bytes: bytes) -> bytes:
    out = bytearray()
    for f, wt, v, raw in _iter_fields(graph_bytes):
        if f == 1 and wt == 2:  # NodeProto
            out += _enc_bytes_field(1, _rewrite_node(v))
        else:
            out += raw
    return bytes(out)


def _rewrite_opset(opset_bytes: bytes, target: int) -> bytes:
    domain = ""
    fields = list(_iter_fields(opset_bytes))
    for f, wt, v, _raw in fields:
        if f == 1 and wt == 2:
            domain = _text(v)
    out = bytearray()
    for f, wt, v, raw in fields:
        if f == 2 and wt == 0:
            out += _enc_varint_field(2, target if domain in ("", "ai.onnx") else v)
        else:
            out += raw
    return bytes(out)


def convert_bytes(data: bytes, target: int = TARGET_OPSET) -> tuple[bytes, dict]:
    """把 opset 14~18 的 ONNX 降级到 target（只支持 13）。返回 (新字节, 摘要信息)。"""
    if target != TARGET_OPSET:
        raise ValueError("目前只支持降级到 opset %d" % TARGET_OPSET)
    src = parse_onnx_bytes(data)
    opset = src.get("opset")
    if not isinstance(opset, int):
        raise ValueError("无法读取模型 opset 版本，不能自动降级")
    if opset <= target:
        raise ValueError("当前模型 opset 已是 %d，无需降级" % opset)
    if opset > 18:
        raise ValueError("模型 opset=%d 过高，无法安全自动降级；请在训练脚本里用 opset=12 重新导出 ONNX。" % opset)

    out = bytearray()
    for f, wt, v, raw in _iter_fields(data):
        if f == 1 and wt == 0:  # ir_version
            cur = v
            if cur > TARGET_IR:
                out += _enc_varint_field(1, TARGET_IR)
            else:
                out += raw
        elif f == 7 and wt == 2:  # graph
            g = _rewrite_graph(v)
            out += _enc_bytes_field(7, g)
        elif f == 8 and wt == 2:  # opset_import
            out += _enc_bytes_field(8, _rewrite_opset(v, target))
        elif f == 25 and wt == 2:
            raise ValueError("模型包含自定义 Function，无法自动降级；请用 opset=12 重新导出 ONNX。")
        else:
            out += raw

    new_data = bytes(out)
    chk = _parse_model(new_data)
    if chk.get("opset") != target:
        raise OnnxParseError("降级后 opset 校验失败")
    if chk.get("node_count") != src.get("node_count"):
        raise OnnxParseError("降级后节点数量异常")
    return new_data, {"from_opset": opset, "to_opset": target, "ir_version": chk.get("ir_version"),
                      "node_count": chk.get("node_count"), "size": len(new_data)}
