"""v1.4.0 报错自诊 + 一键修复动作测试：
- 新增转换规则 / 称重机设备规则命中正确规则 id，且带可执行动作
- 前端 DIAG_ACTION_IDS 覆盖后端所有规则里的 action id（两端一致，按钮不会“点了没反应”）
- 任意报错文本路由：转换 → 设备 → 本机环境 → 通用兜底
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from o2o import diag  # noqa: E402

# 1) 新增转换侧规则
CONVERT_CASES = [
    ("[ERROR] Check input data type failed: input images expects FP16, got FP32", "input_dtype_mismatch",
     ["no_fp16", "fp32_output", "retry"]),
    ("[ERROR] dynamic_dims is not supported by this model", "dynamic_shape_error", ["clear_dyn", "fix_shape", "retry"]),
    ("[ERROR] precision_mode invalid: must_keep_origin_dtype conflict", "precision_overflow",
     ["fp32_output", "no_fp16"]),
    ("[ERROR] Output node 'foo' is not found in model", "output_node_error", ["retry", "retry_debug"]),
    ("[ERROR] Cannot open model file best.onnx: No such file or directory", "model_missing_or_empty", ["export", "retry"]),
    ("[ERROR] model file is too large, exceeds the maximum limit", "model_too_large", ["fix_shape", "export"]),
    ("[ERROR] E19014: Input shape 1,3,640,640 is invalid for input images", "shape_mismatch", ["fix_shape", "retry"]),
    ("[ERROR] E10001 Invalid_Argument: soc_version not support", "soc_or_kernels", ["fix_soc", "setup_env"]),
    ("[ERROR] No supported op for Conv in current soc version", "opset_or_unsupported_op", ["fix_opset", "retry"]),
    ("[ERROR] Out of memory when compiling kernels", "oom", ["retry"]),
    ("[ERROR] Cannot open libascendcl.so: No such file or directory", "env_python", ["setup_env", "retry"]),
    ("[ERROR] No space left on device", "no_space", ["retry"]),
]
for text, want, must_actions in CONVERT_CASES:
    d = diag.diagnose_convert(text)
    assert d["matched"] and d["id"] == want, (want, d["id"], d["title"])
    for a in must_actions:
        assert any(x["id"] == a for x in d["actions"]), (want, a, [x["id"] for x in d["actions"]])
    assert all(x.get("label") for x in d["actions"]), d["actions"]
    assert d["steps"] and d["cause"], d
print("convert rules ok:", len(CONVERT_CASES))

# 2) 称重机 / 设备端规则（经任意文本入口 diagnose_generic 走通）
DEVICE_CASES = [
    ("沿用原模型 · OM 的 output 张量不兼容: (1, 7, 8400), ACL dtype=0", "device_output_incompatible",
     ["fp16_output", "download_pack", "copy_deploy_guide"]),
    ("OM 的 output 张量不兼容: (1, 7, 8400), ACL dtype=1", "device_output_dtype_fp16",
     ["download_pack", "fp32_output"]),
    ("称重机模型加载失败：aclmdl init fail", "device_model_load_failed", ["download_pack"]),
    ("类别文件 best.labels.json 不存在", "device_label_mismatch", ["download_pack"]),
    ("SSH 连接 HwHiAiUser@192.168.137.100:22 失败：Unable to connect to port 22", "device_unreachable",
     ["download_pack", "copy_deploy_guide"]),
    ("ACL_ERROR aclrtSetDevice failed", "device_acl_env", ["copy_deploy_guide"]),
    ("摄像头打不开，采集不到画面", "device_peripheral", ["copy_diag"]),
]
for text, want, must_actions in DEVICE_CASES:
    d = diag.diagnose_generic(text)
    assert d["matched"] and d["context"] == "device" and d["id"] == want, (want, d["context"], d["id"], d["title"])
    for a in must_actions:
        assert any(x["id"] == a for x in d["actions"]), (want, a, [x["id"] for x in d["actions"]])
print("device rules ok:", len(DEVICE_CASES))

d = diag.diagnose_device("No space left on device")
assert d["matched"] and d["id"] == "device_storage_full", d
d = diag.diagnose_device("some weird thing")
assert not d["matched"] and d["actions"] and any(a["id"] == "download_pack" for a in d["actions"]), d

# 3) 兜底：未命中任何规则的文本也给按钮
d = diag.diagnose_generic("foo bar baz qux")
assert not d["matched"] and d["context"] == "other", d
for a in ("retry", "retry_debug", "fix_shape", "copy_diag", "download_pack", "export"):
    assert any(x["id"] == a for x in d["actions"]), (a, [x["id"] for x in d["actions"]])
text = diag.format_text(d)
assert "【" in text and "原因" in text, text
print("fallback ok")

# 4) 转换失败后 job.diag 走的 diagnose_convert 兜底也带新按钮
d = diag.diagnose_convert("[ERROR] unknown foo bar", error="atc 退出码 1")
assert not d["matched"] and any(a["id"] == "fix_shape" for a in d["actions"]), d["actions"]

# 5) 前端 DIAG_ACTION_IDS 与后端所有规则的动作 id 完全一致（防漏接按钮）
js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
m = re.search(r"const DIAG_ACTION_IDS = new Set\(\[(.*?)\]\)", js, re.S)
assert m, "app.js 缺少 DIAG_ACTION_IDS"
front = set(re.findall(r'"([a-z0-9_]+)"', m.group(1)))
back = set()
for rules in (diag._CONVERT_RULES, diag._SETUP_RULES, diag._DEVICE_RULES):
    for r in rules:
        for a in r.get("actions") or []:
            back.add(a["id"])
for d in (
    diag.diagnose_convert("unknown", error="atc 退出码 1"),
    diag.diagnose_generic("unknown totally"),
    diag.diagnose_setup("something odd"),
    diag.diagnose_device("something odd"),
):
    for a in d["actions"]:
        back.add(a["id"])
missing = back - front
assert not missing, "前端未实现的后端动作: %s" % sorted(missing)
assert front <= back, "前端多出未在后端使用的动作: %s" % sorted(front - back)
# 前端 runDiagAction 里确实有各动作的处理分支
for aid in ("fix_shape", "fix_soc", "clear_dyn", "no_fp16", "fp32_output", "fp16_output", "fix_opset",
            "setup_env", "rescan", "copy_diag", "download_log", "download_pack", "copy_deploy_guide"):
    assert ('"%s"' % aid) in js, aid
assert "diagnosePastedError" in js and "/api/diagnose" in js
print("frontend action ids match backend:", len(front))

print("DIAG ACTION TESTS PASSED")
