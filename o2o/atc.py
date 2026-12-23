"""ATC 转换配置：参数校验、atc 命令生成、AIPP 配置、一键脚本与说明文档。"""
from __future__ import annotations

import json
import os
import re
import shlex

# 常见昇腾处理器型号（ATC --soc_version）。取值为 `npu-smi info` 的 Name 前加 Ascend。
# 第一位是河北省高职「智能电子秤」比赛套件 启智01（Ascend310B1），也是界面默认值。
SOC_VERSIONS = [
    {"value": "Ascend310B1", "label": "Ascend 310B1", "hint": "启智01 开发者套件（智能电子秤比赛用）· 310B 系列，以 npu-smi info 为准"},
    {"value": "Ascend310B4", "label": "Ascend 310B4", "hint": "Atlas 200I A2 / 200I DK A2、Orange Pi AIpro 等 310B 系列"},
    {"value": "Ascend310P3", "label": "Ascend 310P3", "hint": "Atlas 300I Pro / 300I Duo / 300V Pro、Atlas 500 等 310P 系列"},
    {"value": "Ascend310P1", "label": "Ascend 310P1", "hint": "310P 系列低配型号"},
    {"value": "Ascend310", "label": "Ascend 310", "hint": "Atlas 200 DK（310）/ 早期 Atlas 300"},
    {"value": "Ascend910B4", "label": "Ascend 910B4", "hint": "Atlas 800I A2 / 800T A2 等 A2 系列"},
    {"value": "Ascend910B3", "label": "Ascend 910B3", "hint": "Atlas 800T A2 等 A2 系列"},
    {"value": "Ascend910B2", "label": "Ascend 910B2", "hint": "Atlas 800T A2 等 A2 系列"},
    {"value": "Ascend910B1", "label": "Ascend 910B1", "hint": "Atlas 800T A2 等 A2 系列"},
    {"value": "Ascend910", "label": "Ascend 910", "hint": "初代昇腾 910"},
]

# --------------------------------------------------------------------------
# 比赛预设：河北省高职 · 智能电子秤（启智01 开发者套件 / 昇腾 310B）
# 参数取自比赛资料《YOLO模型训练手册.pdf》p28-29 与《智能电子秤模型转换教程》：
#   atc --model=best.onnx --framework=5 --output=best --input_format=NCHW \
#       --input_shape="images:1,3,640,640" --log=error --soc_version=Ascend310B1
# --------------------------------------------------------------------------
PRESET_COMPETITION = "hebei2026"
PRESETS = [
    {
        "id": PRESET_COMPETITION,
        "label": "河北省高职 · 智能电子秤（启智01 / Ascend310B1）",
        "short": "启智01 · 智能电子秤",
        "soc_version": "Ascend310B1",
        "input_format": "NCHW",
        "output_name": "best",
        "log_level": "error",
        "precision_mode": "",
        "output_type": "",
        "aipp": False,
        "input_shape": [1, 3, 640, 640],
        "device": {
            "name": "启智01 开发者套件（北京杰创永恒）",
            "chip": "昇腾 310B（Ascend310B1）",
            "os": "Ubuntu 22.04 LTS (aarch64)",
            "user": "HwHiAiUser",
            "root_pass": "Mind@123",
            "ip": "192.168.137.100",
            "hostname": "BJJC-QiZhi01",
            "workdir": "/home/HwHiAiUser/Desktop",
        },
        "notes": [
            "称重程序只认与 .om 同目录、同前缀的类别文件：best.om + best.labels.json",
            "程序每次启动会恢复出厂手部模型，需要在「系统设置 → 模型设置」重新选择 best.om",
            "「系统设置 → 商品管理 → 识别类别」填模型输出的类别名（best.labels.json 里的名字）",
        ],
    },
]
PRESET_MAP = {p["id"]: p for p in PRESETS}

PRECISION_MODES = [
    {"value": "", "label": "默认（不传，由 CANN 决定）"},
    {"value": "force_fp16", "label": "force_fp16（强制 FP16，性能优先）"},
    {"value": "allow_fp32_to_fp16", "label": "allow_fp32_to_fp16（允许 FP32 降 FP16）"},
    {"value": "allow_mix_precision", "label": "allow_mix_precision（混合精度白名单）"},
    {"value": "must_keep_origin_dtype", "label": "must_keep_origin_dtype（保持原始精度，精度优先）"},
]

INPUT_FORMATS = ["NCHW", "NHWC", "ND"]

OUTPUT_TYPES = ["", "FP32", "FP16", "UINT8", "INT8"]

LOG_LEVELS = ["error", "warning", "info", "debug"]

AIPP_FORMATS = {
    "YUV420SP_U8": "摄像头 NV12（YUV420SP）→ 内部转 RGB，0~1",
    "RGB_U8": "RGB 排列的 uint8 图像 → 0~1",
    "BGR_U8": "BGR 排列的 uint8 图像 → 0~1",
}

NORM_SCALE = "0.00392156862745098"  # 1/255

_DIM_TOKEN = re.compile(r"^-?\d+(?:~-?\d+)?$")
_SOC_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{2,40}$")
_OUTPUT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_INPUT_NAME_RE = re.compile(r"^[A-Za-z0-9_./-]{1,128}$")
_DYN_BATCH_RE = re.compile(r"^\d+(?:,\d+)*$")
_DYN_DIMS_RE = re.compile(r"^\d+(?:,\d+)*(?:;\d+(?:,\d+)*)*$")

# extra_args 里不允许覆盖的核心参数
_CORE_FLAGS = {"--model", "--framework", "--output", "--soc_version"}


def _clean_output_name(name: str) -> str:
    name = (name or "").strip()
    if name.lower().endswith(".om"):
        name = name[:-3]
    return name.strip()


def _shape_tokens(shape_text: str, input_name: str) -> list[str]:
    raw = (shape_text or "").replace("，", ",").replace(" ", "").strip()
    if not raw:
        raise ValueError("输入 %s 的 shape 不能为空" % input_name)
    tokens = raw.split(",")
    for t in tokens:
        if not _DIM_TOKEN.match(t):
            raise ValueError("输入 %s 的 shape 含非法维度 “%s”（只支持整数、-1、或 1~8 这样的范围）" % (input_name, t))
    return tokens


def _norm_aipp(aipp: dict | None, model: dict, input_format: str):
    """校验并补全 AIPP 配置；不需要 AIPP 时返回 None。"""
    if not aipp or not aipp.get("enabled"):
        return None
    fmt = (aipp.get("format") or "YUV420SP_U8").strip()
    if fmt not in AIPP_FORMATS:
        raise ValueError("不支持的 AIPP 输入格式：%s" % fmt)
    try:
        src_w = int(aipp.get("src_width"))
        src_h = int(aipp.get("src_height"))
    except (TypeError, ValueError):
        raise ValueError("AIPP 源图宽高必须是整数")
    if not (16 <= src_w <= 8192 and 16 <= src_h <= 8192):
        raise ValueError("AIPP 源图宽高需在 16~8192 之间")

    # 从模型第一路输入推断 NCHW / NHWC 图像尺寸，作为 crop 后的尺寸
    crop_w, crop_h = src_w, src_h
    ins = model.get("inputs") or []
    if ins:
        shp = ins[0].get("shape")
        if isinstance(shp, list) and len(shp) == 4 and all(isinstance(d, int) and d > 0 for d in shp):
            if (input_format or "NCHW").upper() == "NHWC":
                _, crop_h, crop_w, c = shp
            else:
                _, c, crop_h, crop_w = shp
            if c != 3:
                raise ValueError("AIPP 仅支持 3 通道图像输入（当前模型第一路输入通道数为 %s）" % c)
        else:
            raise ValueError("AIPP 需要静态的 4 维图像输入（如 [1,3,640,640]）；当前模型输入 shape 为 %s" % (shp,))
    else:
        raise ValueError("AIPP 需要模型输入信息")

    return {
        "format": fmt,
        "src_width": src_w,
        "src_height": src_h,
        "crop_width": crop_w,
        "crop_height": crop_h,
        "crop": (src_w != crop_w) or (src_h != crop_h),
    }


def preset_shape_map(model: dict, preset: dict | None) -> dict[str, str]:
    """按模型真实输入给出预设 shape：静态维度原样保留，动态/未知维度用预设目标值补齐。

    这样无论 YOLOv8 检测 (1,3,640,640)、分类 (1,3,224,224) 还是动态 batch 导出的模型，
    都能直接得到一条可用的 --input_shape。
    """
    out: dict[str, str] = {}
    if not preset:
        return out
    tgt = preset.get("input_shape") or []
    for idx, inp in enumerate(model.get("inputs") or []):
        shp = inp.get("shape")
        if isinstance(shp, list) and shp:
            toks = []
            for i, d in enumerate(shp):
                if isinstance(d, int) and d > 0:
                    toks.append(str(d))
                elif len(shp) == len(tgt) and isinstance(tgt[i], int):
                    toks.append(str(tgt[i]))
                else:
                    toks.append("1")
            out[inp["name"]] = ",".join(toks)
        elif idx == 0 and tgt:
            out[inp["name"]] = ",".join(str(x) for x in tgt)
        else:
            out[inp["name"]] = "1"
    return out


# --------------------------------------------------------------------------
# 类别文件（best.labels.json）与上板部署指引
# --------------------------------------------------------------------------
def clean_labels(value) -> list[str]:
    """把类别名（字符串/列表）整理为去重后的 list[str]。字符串支持逗号 / 换行 / 中文逗号分隔。"""
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.replace("，", ",").replace("、", ",").replace(";", ",")
        parts = [p.strip() for p in re.split(r"[,\r\n]+", raw)]
    elif isinstance(value, (list, tuple)):
        parts = [str(x).strip() for x in value]
    else:
        return []
    out: list[str] = []
    for p in parts:
        p = p.strip().strip('"').strip("'")
        if not p:
            continue
        p = re.sub(r"[\r\n\x00]+", " ", p)[:64]
        if p not in out:
            out.append(p)
        if len(out) >= 1000:
            break
    return out


def build_labels(classes: list[str]) -> str:
    """生成称重程序约定的 <name>.labels.json 内容：JSON 数组，如 ["apple", "pear"]。"""
    return json.dumps(list(classes), ensure_ascii=False, indent=2) + "\n"


def build_board_guide(cfg: dict, model_name: str, has_labels: bool, labels: list[str], preview_command: str) -> str:
    """生成「启智01 设备上板步骤」文本（复制 / 写入 deploy_guide.txt / 导出包 README）。"""
    preset = PRESET_MAP.get((cfg or {}).get("preset") or "")
    out = cfg["output_name"]
    dev = (preset or {}).get("device") or PRESETS[0]["device"]
    labels_name = out + ".labels.json"
    om_name = out + ".om"
    if has_labels:
        cls_line = "%s（%d 类：%s）" % (labels_name, len(labels), ", ".join(labels[:12]) + (" …" if len(labels) > 12 else ""))
    else:
        cls_line = "未生成（模型元数据里没有类别名；请在界面「类别名」框手动填写，逗号分隔，如 apple,pear,banana）"
    return f"""【启智01 设备上板步骤 · 智能电子秤】
设备: {dev['name']} · {dev['chip']} · {dev['os']}
登录: 用户 {dev['user']}（root 密码 {dev['root_pass']}）  默认 IP {dev['ip']}  主机名 {dev['hostname']}

[1] 把产物拷到设备桌面目录 {dev['workdir']}
    - 同一局域网时:
        scp {om_name} {labels_name} {dev['user']}@{dev['ip']}:{dev['workdir']}/
    - 或直接用 U 盘把 {om_name} 与 {labels_name} 拷到 {dev['workdir']}

[2] 若在设备上用 root 手动转换（与工具生成命令完全一致）
        source /usr/local/Ascend/ascend-toolkit/set_env.sh
        cd {dev['workdir']}
        {preview_command}
        chown {dev['user']}:{dev['user']} {om_name}
    成功后目录里应有: {om_name} 与 {labels_name}（两者同目录、同前缀）

[3] 称重程序加载模型并绑定类别
    1) 打开称重界面 → 系统设置 → 模型设置 → 选择模型 → 选中 {om_name}，界面显示「已加载」
    2) 确认 {labels_name} 与 {om_name} 在同一目录且前缀相同（例：best.om + best.labels.json）
       * 不要把 .om 单独改名成 best (1).om：同前缀的 best (1).labels.json 不存在时，
         称重程序会报「OM 的 output 张量不兼容: (1, N, 8400), ACL dtype=0」并沿用原模型。
       * 浏览器重复下载导致改名时，把 .om 和 .labels.json 一起改名，或解压「OM+类别包」整对拷贝。
    3) 系统设置 → 商品管理 → 把「识别类别」填成模型输出的类别名（与 {labels_name} 中的名字一致）
    4) 注意: 程序每次启动会恢复出厂手部模型，重启后需重新选择 {om_name}
    5) 若前缀已对齐仍报「output 张量不兼容 … ACL dtype=0」: 程序需要 FP16 输出，
       回到工具把「输出类型 --output_type」改为 FP16 重新转换，再整对拷贝 .om 与 .labels.json

类别文件: {cls_line}
类别文件格式: JSON 数组，如 ["apple", "pear"]；称重程序按「同目录同前缀」规则自动读取它。
"""


def build_config(payload: dict, model: dict) -> dict:
    """把界面提交的参数规范化并校验；不合法时抛 ValueError（消息可直接展示给用户）。"""
    payload = payload or {}
    preset_id = str(payload.get("preset") or "").strip()
    preset = PRESET_MAP.get(preset_id)
    if preset_id and preset is None:
        raise ValueError("未知的预设：%s" % preset_id)
    soc = (payload.get("soc_version") or "").strip()
    if not soc and preset:
        soc = preset["soc_version"]
    if not _SOC_RE.match(soc):
        raise ValueError("请选择或填写合法的 soc_version（比赛用启智01 填 Ascend310B1）")

    model_inputs = model.get("inputs") or []
    model_names = [x["name"] for x in model_inputs]
    shape_defaults = preset_shape_map(model, preset)

    raw_inputs = payload.get("inputs")
    if raw_inputs is None:
        raw_inputs = [{"name": x["name"], "shape": shape_defaults.get(x["name"], ""), "fp16": False} for x in model_inputs]
    if not isinstance(raw_inputs, list):
        raise ValueError("inputs 参数格式错误")

    inputs, seen = [], set()
    for item in raw_inputs:
        if not isinstance(item, dict):
            raise ValueError("inputs 参数格式错误")
        name = str(item.get("name") or "").strip()
        if not _INPUT_NAME_RE.match(name):
            raise ValueError("输入名 “%s” 含非法字符" % name)
        if name in seen:
            raise ValueError("输入名重复：%s" % name)
        seen.add(name)
        shape_val = str(item.get("shape") or "").strip()
        if not shape_val and name in shape_defaults:
            shape_val = shape_defaults[name]
        tokens = _shape_tokens(shape_val, name)
        inputs.append({"name": name, "shape": ",".join(tokens), "fp16": bool(item.get("fp16"))})
    if model_names:
        for it in inputs:
            if it["name"] not in model_names:
                raise ValueError("输入名 “%s” 不在模型中（模型输入：%s）" % (it["name"], ", ".join(model_names)))
        missing = [n for n in model_names if n not in seen]
        if missing:
            raise ValueError("缺少模型输入 %s 的 shape 配置" % ", ".join(missing))
    if not inputs:
        raise ValueError("模型没有可配置的输入节点")
    fp16_nodes = [it["name"] for it in inputs if it["fp16"]]
    # 动态 batch / 动态 shape 时，维度里通常含 -1 或范围，fp16 仍然允许

    input_format = (payload.get("input_format") or "").strip()
    if not input_format and preset:
        input_format = preset.get("input_format") or ""
    if input_format and input_format not in INPUT_FORMATS:
        raise ValueError("input_format 只能是 NCHW / NHWC / ND")

    precision_mode = (payload.get("precision_mode") or "").strip()
    if precision_mode and precision_mode not in [m["value"] for m in PRECISION_MODES if m["value"]]:
        raise ValueError("不支持的 precision_mode：%s" % precision_mode)

    output_type = (payload.get("output_type") or "").strip()
    if output_type and output_type not in OUTPUT_TYPES:
        raise ValueError("不支持的 output_type：%s" % output_type)

    log_level = (payload.get("log_level") or "error").strip().lower()
    if log_level not in LOG_LEVELS:
        log_level = "error"

    dynamic_batch = (payload.get("dynamic_batch") or "").strip()
    if dynamic_batch and not _DYN_BATCH_RE.match(dynamic_batch):
        raise ValueError('动态 batch 格式应为 "1,2,4,8" 这样的逗号分隔整数')
    dynamic_dims = (payload.get("dynamic_dims") or "").strip()
    if dynamic_dims and not _DYN_DIMS_RE.match(dynamic_dims):
        raise ValueError('dynamic_dims 格式应为 "1,224,224;8,448,448"')

    aipp = _norm_aipp(payload.get("aipp"), model, input_format)

    if aipp and fp16_nodes:
        raise ValueError("启用 AIPP 后不能再指定 FP16 输入节点（--insert_op_conf 与 --input_fp16_nodes 互斥）")
    if aipp and dynamic_dims:
        raise ValueError("启用 AIPP 后不能同时使用 dynamic_dims")
    if dynamic_batch and not any("-1" in it["shape"].split(",") for it in inputs):
        raise ValueError("使用动态 batch 时，对应输入的 batch 维需要写成 -1（例如 -1,3,640,640）")

    extra_args_raw = (payload.get("extra_args") or "").strip()
    extra_args = []
    if extra_args_raw:
        if "\n" in extra_args_raw or "\r" in extra_args_raw or "\x00" in extra_args_raw:
            raise ValueError("附加参数不能包含换行")
        try:
            extra_args = shlex.split(extra_args_raw, posix=True)
        except ValueError as exc:
            raise ValueError("附加参数解析失败：%s" % exc)
        for tok in extra_args:
            for core in _CORE_FLAGS:
                if tok == core or tok.startswith(core + "="):
                    raise ValueError("附加参数里不能覆盖 %s（请用上方表单修改）" % core)

    out_name = _clean_output_name(payload.get("output_name") or "")
    if not out_name and preset:
        out_name = preset["output_name"]
    if not out_name:
        out_name = os.path.splitext(os.path.basename(model.get("file") or "model"))[0]
        out_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", out_name).strip("._") or "model"
        out_name = out_name[:48]
    if not _OUTPUT_RE.match(out_name) or ".." in out_name:
        raise ValueError("输出文件名只允许字母、数字、下划线、中划线和点，且以字母或数字开头")

    mode = (payload.get("mode") or "local").strip()
    if mode not in ("local", "ssh", "export"):
        raise ValueError("未知的执行方式：%s" % mode)
    atc_path = (payload.get("atc_path") or "").strip()
    if any(c in atc_path for c in "\r\n\x00"):
        raise ValueError("atc 路径非法")

    return {
        "preset": preset["id"] if preset else "",
        "soc_version": soc,
        "inputs": inputs,
        "fp16_nodes": fp16_nodes,
        "input_shape": ";".join("%s:%s" % (it["name"], it["shape"]) for it in inputs),
        "input_format": input_format,
        "precision_mode": precision_mode,
        "output_name": out_name,
        "output_type": output_type,
        "log_level": log_level,
        "dynamic_batch": dynamic_batch,
        "dynamic_dims": dynamic_dims,
        "aipp": aipp,
        "extra_args": extra_args,
        "mode": mode,
        "atc_path": atc_path,
    }


def build_atc_argv(cfg: dict, model_name: str) -> list[str]:
    """生成不包含可执行文件名的 atc 参数列表（相对 job 目录的路径）。"""
    args = [
        "--model=%s" % model_name,
        "--framework=5",
        "--output=%s" % cfg["output_name"],
        "--soc_version=%s" % cfg["soc_version"],
        "--input_shape=%s" % cfg["input_shape"],
    ]
    if cfg["input_format"]:
        args.append("--input_format=%s" % cfg["input_format"])
    if cfg["precision_mode"]:
        args.append("--precision_mode=%s" % cfg["precision_mode"])
    if cfg["fp16_nodes"]:
        args.append("--input_fp16_nodes=%s" % ";".join(cfg["fp16_nodes"]))
    if cfg["output_type"]:
        args.append("--output_type=%s" % cfg["output_type"])
    if cfg["dynamic_batch"]:
        args.append("--dynamic_batch_size=%s" % cfg["dynamic_batch"])
    if cfg["dynamic_dims"]:
        args.append("--dynamic_dims=%s" % cfg["dynamic_dims"])
    if cfg["aipp"]:
        args.append("--insert_op_conf=aipp.cfg")
    if cfg["log_level"]:
        args.append("--log=%s" % cfg["log_level"])
    args.extend(cfg["extra_args"])
    return args


def display_command(cfg: dict, model_name: str) -> str:
    """生成与官方文档风格一致的命令文本，用于界面展示与写入 README。"""
    args = build_atc_argv(cfg, model_name)
    quoted_flags = ("--input_shape=", "--input_fp16_nodes=", "--dynamic_batch_size=", "--dynamic_dims=")
    parts = ["atc"]
    for a in args:
        if a.startswith(quoted_flags) and "=" in a:
            k, v = a.split("=", 1)
            parts.append('%s="%s"' % (k, v))
        elif a.startswith("--") or not re.search(r"[^\w@%+=:,./-]", a):
            parts.append(a)
        else:
            parts.append(shlex.quote(a))
    return " ".join(parts)


def build_aipp_cfg(aipp: dict) -> str:
    """生成静态 AIPP 配置文件内容（输出 NCHW，float32，0~1 归一化）。"""
    fmt = aipp["format"]
    w, h = aipp["src_width"], aipp["src_height"]
    cw, ch = aipp["crop_width"], aipp["crop_height"]
    lines = ["aipp_op {"]
    if fmt == "YUV420SP_U8":
        lines += [
            "    aipp_mode : static",
            "    input_format : YUV420SP_U8",
            "    src_image_size_w : %d" % w,
            "    src_image_size_h : %d" % h,
            "    csc_switch : true",
            "    matrix_r0c0 : 256",
            "    matrix_r0c1 : 0",
            "    matrix_r0c2 : 359",
            "    matrix_r1c0 : 256",
            "    matrix_r1c1 : -88",
            "    matrix_r1c2 : -183",
            "    matrix_r2c0 : 256",
            "    matrix_r2c1 : 454",
            "    matrix_r2c2 : 0",
            "    input_bias_0 : 0",
            "    input_bias_1 : 128",
            "    input_bias_2 : 128",
            "    rbuv_swap_switch : false",
            "    crop : %s" % ("true" if aipp["crop"] else "false"),
        ]
        if aipp["crop"]:
            lines += [
                "    load_start_pos_h : 0",
                "    load_start_pos_w : 0",
                "    crop_size_w : %d" % cw,
                "    crop_size_h : %d" % ch,
            ]
        lines += [
            "    min_chn_0 : 0",
            "    min_chn_1 : 0",
            "    min_chn_2 : 0",
            "    var_reci_chn_0 : %s" % NORM_SCALE,
            "    var_reci_chn_1 : %s" % NORM_SCALE,
            "    var_reci_chn_2 : %s" % NORM_SCALE,
        ]
    else:  # RGB_U8 / BGR_U8
        lines += [
            "    aipp_mode : static",
            "    input_format : %s" % fmt,
            "    src_image_size_w : %d" % w,
            "    src_image_size_h : %d" % h,
            "    crop : %s" % ("true" if aipp["crop"] else "false"),
        ]
        if aipp["crop"]:
            lines += [
                "    load_start_pos_h : 0",
                "    load_start_pos_w : 0",
                "    crop_size_w : %d" % cw,
                "    crop_size_h : %d" % ch,
            ]
        lines += [
            "    mean_chn_0 : 0",
            "    mean_chn_1 : 0",
            "    mean_chn_2 : 0",
            "    min_chn_0 : 0",
            "    min_chn_1 : 0",
            "    min_chn_2 : 0",
            "    var_reci_chn_0 : %s" % NORM_SCALE,
            "    var_reci_chn_1 : %s" % NORM_SCALE,
            "    var_reci_chn_2 : %s" % NORM_SCALE,
        ]
    lines.append("}")
    return "\n".join(lines) + "\n"


def build_convert_sh(cfg: dict, model_name: str, cann_env: str = "", atc_path: str = "") -> str:
    """生成在 Linux 昇腾环境直接 `bash convert.sh` 的一键脚本。"""
    argv = build_atc_argv(cfg, model_name)
    out = cfg["output_name"]
    cmd = " ".join(shlex.quote(a) for a in argv)

    env_candidates = []
    if cann_env:
        env_candidates.append(cann_env)
    env_candidates += [
        "/usr/local/Ascend/ascend-toolkit/set_env.sh",
        "/usr/local/Ascend/ascend-toolkit/latest/set_env.sh",
        "/usr/local/Ascend/cann/set_env.sh",
        "/usr/local/Ascend/cann-*/set_env.sh",
        "$HOME/Ascend/ascend-toolkit/set_env.sh",
        "$HOME/Ascend/cann/set_env.sh",
    ]
    env_list = " \\\n    ".join('"%s"' % p.replace('"', '\\"') for p in env_candidates)

    if atc_path:
        atc_resolve = 'ATC_BIN="%s"' % atc_path.replace('"', '\\"')
    else:
        atc_resolve = 'ATC_BIN="$(command -v atc 2>/dev/null || true)"'

    return f"""#!/usr/bin/env bash
# ============================================================================
# ONNX2OM Studio 自动生成 —— 在装有 CANN 的 Linux 昇腾环境执行:  bash convert.sh
# 产物: 当前目录下的 {out}.om   (完整日志见 atc.log)
# ============================================================================
set -uo pipefail
HERE="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
cd "$HERE"
LOG="$HERE/atc.log"
: > "$LOG"

log() {{ echo "[ONNX2OM] $*" | tee -a "$LOG"; }}

# ---- 1. 加载 CANN 环境（已在 PATH 中时可跳过） ----
if ! command -v atc >/dev/null 2>&1; then
  for f in \\
{env_list}
  do
    if [ -f "$f" ]; then
      set +u
      # shellcheck disable=SC1090
      . "$f" >/dev/null 2>&1 || true
      set -u
      if command -v atc >/dev/null 2>&1; then
        log "已加载 CANN 环境: $f"
        break
      fi
    fi
  done
fi

# ---- 1.1 无 NPU 驱动的机器（WSL / 纯 CPU 服务器）：补齐 stub 库并限制并发编译 ----
for d in "${{ASCEND_TOOLKIT_HOME:-}}/runtime/lib64/stub" \
         /usr/local/Ascend/ascend-toolkit/latest/runtime/lib64/stub \
         /usr/local/Ascend/cann/latest/runtime/lib64/stub; do
  if [ -f "$d/libascend_hal.so" ]; then
    case ":${{LD_LIBRARY_PATH:-}}:" in
      *":$d:"*) ;;
      *) export LD_LIBRARY_PATH="${{LD_LIBRARY_PATH:-}}:$d" ;;
    esac
    break
  fi
done
export TE_PARALLEL_COMPILER="${{TE_PARALLEL_COMPILER:-1}}"
export MAX_COMPILE_CORE_NUMBER="${{MAX_COMPILE_CORE_NUMBER:-1}}"

{atc_resolve}
if [ -z "${{ATC_BIN:-}}" ] || [ ! -x "$ATC_BIN" ]; then
  log "未找到可执行的 atc。请确认已安装 CANN Toolkit 并 source set_env.sh，或在本工具里手动填写 atc 路径。"
  log "提示: command -v atc 应输出 atc 的绝对路径。"
  exit 127
fi

log "atc: $ATC_BIN"
log "soc_version: {cfg['soc_version']}"
log "开始转换: {model_name} -> {out}.om"

# ---- 2. 执行 ATC ----
"$ATC_BIN" {cmd} 2>&1 | tee -a "$LOG"
rc=${{PIPESTATUS[0]}}
if [ $rc -ne 0 ]; then
  log "转换失败，atc 退出码 $rc。完整日志: $LOG"
  exit $rc
fi

# ---- 3. 校验产物 ----
if [ -s "$HERE/{out}.om" ]; then
  log "转换成功 -> $HERE/{out}.om"
  ls -l "$HERE/{out}.om" | tee -a "$LOG"
  exit 0
fi
log "atc 返回 0，但没有找到 {out}.om（可能输出文件名被 CANN 改写，请检查 atc.log）"
exit 1
"""


def build_readme(cfg: dict, model_name: str, model: dict, preview_command: str,
                 labels: list[str] | None = None, board_guide: str = "") -> str:
    """导出包内的 README。"""
    labels = list(labels or [])
    labels_name = cfg["output_name"] + ".labels.json"
    labels_text = ""
    if labels:
        labels_text = (
            "\n5. 本包附带类别文件 %s（%d 类：%s）。称重程序按「与 .om 同目录、同前缀」规则自动读取它，\n"
            "   拷到设备时请把 %s 和 %s.om 放在同一目录（如 /home/HwHiAiUser/Desktop）。\n"
            % (labels_name, len(labels), ", ".join(labels[:12]) + (" …" if len(labels) > 12 else ""), labels_name, cfg["output_name"])
        )
    guide_text = ("\n" + board_guide.strip() + "\n") if board_guide else ""
    aipp_text = ""
    if cfg["aipp"]:
        a = cfg["aipp"]
        aipp_text = (
            "\n5. 本包内附带 aipp.cfg（输入格式 %s，源图 %dx%d，crop 到 %dx%d，输出 0~1）。\n"
            "   convert.sh 已通过 --insert_op_conf=aipp.cfg 引用它。\n"
            % (a["format"], a["src_width"], a["src_height"], a["crop_width"], a["crop_height"])
        )
    fp16_names = {it["name"] for it in cfg["inputs"] if it.get("fp16")}
    shape_by_name = {it["name"]: it["shape"] for it in cfg["inputs"]}
    input_lines = "\n".join(
        "     - %-24s shape=%-18s dtype=%-8s%s"
        % (x["name"], shape_by_name.get(x["name"], ""), x["dtype"], "  (FP16 输入)" if x["name"] in fp16_names else "")
        for x in (model.get("inputs") or [])
    ) or "     （模型未解析到输入）"
    return f"""ONNX2OM Studio 离线转换包
=========================

模型: {model_name}  ({model.get('size_human', '?')}, opset {model.get('opset', '?')})
目标芯片: {cfg['soc_version']}
输出文件: {cfg['output_name']}.om

一、在昇腾环境执行（任选其一）
------------------------------
1. 把整个压缩包解压到装有 CANN 的 Linux 机器（x86_64 或 aarch64 均可，无需 NPU 也可离线编译）：
       unzip onnx2om_{cfg['output_name']}.zip -d onnx2om_{cfg['output_name']}
       cd onnx2om_{cfg['output_name']}
       bash convert.sh
2. 成功后会看到  [ONNX2OM] 转换成功 -> .../{cfg['output_name']}.om
   产物在当前目录，日志在 atc.log。

二、等价的手动命令
------------------
{preview_command}
{guide_text}
三、模型输入
------------
{input_lines}

四、本包内容
------------
  - {model_name}      原始 ONNX 模型
  - convert.sh        一键转换脚本（自动寻找 atc / 加载 CANN 环境 / 校验产物）
  - atc.log           运行后生成
{'  - aipp.cfg          AIPP 预处理配置' if cfg['aipp'] else ''}
{'  - %s  称重程序类别文件（与 .om 同目录同前缀）' % labels_name if labels else ''}
{aipp_text}{labels_text}
五、常见失败原因速查
--------------------
  - "ATC run success" 才是成功；失败先看 atc.log 里第一条 ERROR。
  - soc_version 填错：日志提示 soc version not match 等。在板端执行 npu-smi info，
    看 Name 一行，实际值为 Ascend + Name（如 Name=310B4 → Ascend310B4）。
  - 找不到 atc / 命令不存在：CANN 环境未加载，执行 source /usr/local/Ascend/ascend-toolkit/set_env.sh
    （CANN 8.x 新装可能是 /usr/local/Ascend/cann/set_env.sh），或安装 CANN Toolkit。
  - 算子不支持（No supported op / unsupported op）：CANN 版本过旧或用了自定义算子，
    尝试升级 CANN / 更换 opset 重新导出 ONNX（opset 11 兼容性最好）。
  - shape 不匹配（input shape invalid / dim not match）：核对 --input_shape 与模型输入一致；
    多输入用英文分号分隔 name:dim0,dim1,...；动态维用 -1。
  - CANN 版本与内核包不匹配、opset 过高、Python/NumPy 版本问题：优先用 CANN 自带环境执行。

六、想生成可以直接被 AscendCL 推理加载的模型？
--------------------------------------------
  转换只做离线编译，不需要插 NPU 卡；真正跑推理时把 .om 拷到昇腾板卡，
  用 AscendCL（aclmdlLoadFromFile 等）或 ais_bench / msame 加载即可。
"""
