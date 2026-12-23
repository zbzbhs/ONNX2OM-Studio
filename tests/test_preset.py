"""比赛场景（v1.2）单元测试：类别名提取 / 比赛预设 / labels.json / 上板指引 / 报错自诊断 / 失败任务集成。

离线运行，不依赖 CANN 与 NPU：
  - ONNX 模型用 tests/make_test_onnx.py 现场拼（含 metadata names）
  - atc 用 tests/bin/atc.cmd（成功）与临时 .cmd（模拟真实报错）替代
"""
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

from make_test_onnx import build_model  # noqa: E402
from o2o import atc, diag, onnx_reader, runner  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="onnx2om_preset_"))
if sys.platform == "win32":
    os.environ["ONNX2OM_FAKE_VIRT"] = "1"

# ================================================================ 1. ONNX 元数据类别名
m_py = onnx_reader.parse_onnx_bytes(build_model(metadata={"names": "{0: 'apple', 1: 'pear', 2: 'banana'}", "author": "x"}), "best.onnx")
assert m_py["labels"] == ["apple", "pear", "banana"], m_py["labels"]
assert m_py["label_source"] == "names"
m_json = onnx_reader.parse_onnx_bytes(build_model(metadata={"names": '["cat", "dog", "bird"]'}), "b.onnx")
assert m_json["labels"] == ["cat", "dog", "bird"], m_json["labels"]
m_plain = onnx_reader.parse_onnx_bytes(build_model(metadata={"names": "A,B，C\nD"}), "c.onnx")
assert m_plain["labels"] == ["A", "B", "C", "D"], m_plain["labels"]
m_none = onnx_reader.parse_onnx_bytes(build_model(), "d.onnx")
assert m_none["labels"] == [] and m_none["label_source"] == ""
assert atc.clean_labels("apple，pear, banana\napple , ") == ["apple", "pear", "banana"]
assert json.loads(atc.build_labels(["apple", "梨"])) == ["apple", "梨"]
print("[1] labels extraction ok:", m_py["labels"], m_json["labels"])

# ================================================================ 2. 比赛预设
cfg = atc.build_config({"preset": "hebei2026", "mode": "export"}, m_py)
assert cfg["preset"] == "hebei2026"
assert (cfg["soc_version"], cfg["input_format"], cfg["output_name"], cfg["log_level"]) == ("Ascend310B1", "NCHW", "best", "error"), cfg
assert cfg["input_shape"] == "images:1,3,640,640" and cfg["aipp"] is None
cmd = atc.display_command(cfg, "best.onnx")
for frag in ('--model=best.onnx', '--framework=5', '--output=best', '--soc_version=Ascend310B1',
             '--input_format=NCHW', '--input_shape="images:1,3,640,640"', '--log=error'):
    assert frag in cmd, (frag, cmd)
assert "--precision_mode" not in cmd and "--insert_op_conf" not in cmd

# 动态模型：动态维按预设 [1,3,640,640] 补齐，静态维保留
dyn_model = {"file": "best.onnx", "inputs": [{"name": "images", "shape": ["batch", 3, "h", "w"], "dtype": "float32"}]}
cfg_dyn = atc.build_config({"preset": "hebei2026", "mode": "export"}, dyn_model)
assert cfg_dyn["input_shape"] == "images:1,3,640,640", cfg_dyn["input_shape"]

# 分类模型（固定 224）：不篡改静态维度
cls_model = {"file": "cls.onnx", "inputs": [{"name": "images", "shape": [1, 3, 224, 224], "dtype": "float32"}]}
cfg_cls = atc.build_config({"preset": "hebei2026", "mode": "export"}, cls_model)
assert cfg_cls["input_shape"] == "images:1,3,224,224", cfg_cls["input_shape"]

# 预设缺省：soc 留空自动补 Ascend310B1；显式覆盖则保留
cfg_empty_soc = atc.build_config({"preset": "hebei2026", "soc_version": "", "mode": "export",
                                  "inputs": [{"name": "images", "shape": "1,3,640,640"}]}, m_py)
assert cfg_empty_soc["soc_version"] == "Ascend310B1"
cfg_override = atc.build_config({"preset": "hebei2026", "soc_version": "Ascend310B4", "mode": "export",
                                 "inputs": [{"name": "images", "shape": "1,3,640,640"}]}, m_py)
assert cfg_override["soc_version"] == "Ascend310B4"
warns = runner._collect_warnings(cfg_override, m_py)
assert any("Ascend310B4" in w and "预设" in w for w in warns), warns
try:
    atc.build_config({"preset": "no-such", "mode": "export"}, m_py)
    raise AssertionError("expected ValueError for unknown preset")
except ValueError as exc:
    assert "未知的预设" in str(exc)
print("[2] preset ok:", cmd)

# ================================================================ 3. 上板指引
guide = atc.build_board_guide(cfg, "best.onnx", True, m_py["labels"], cmd)
for frag in ("启智01", "Ascend310B1", "HwHiAiUser", "192.168.137.100", "best.labels.json", "best.om",
             "模型设置", "商品管理", "识别类别", "chown HwHiAiUser", "重新选择", "apple"):
    assert frag in guide, (frag, guide[:600])
print("[3] board guide ok (%d chars)" % len(guide))

# ================================================================ 4. 诊断规则
CASES = [
    ("[ERROR] E19015: [PID:1] size 0 is out of valid range(0, 2147483647)", "empty_or_name_mismatch"),
    ("[ERROR] E10001: Invalid_Argument: support list of {} ...", "soc_or_kernels"),
    ("[ERROR] No supported op for Bert ... opset 19", "opset_or_unsupported_op"),
    ("[ERROR] Parse model failed: protobuf error", "parse_failed"),
    ("[ERROR] input_shape dims not match for images", "shape_mismatch"),
    ("[ERROR] aipp cfg error: insert_op_conf invalid", "aipp_conflict"),
    ("atc: command not found", "atc_missing"),
    ("[ERROR] std::bad_alloc: Out of memory", "oom"),
    ("No space left on device", "no_space"),
    ("Permission denied: best.onnx", "permission"),
    ("ModuleNotFoundError: No module named 'numpy'", "env_python"),
    ("[ONNX2OM] atc 返回 0，但没有找到生成的 .om 文件", "no_om_generated"),
]
for text, want in CASES:
    d = diag.diagnose_convert(text)
    assert d["matched"] and d["id"] == want, (text, want, d["id"], d["title"])
    assert d["title"] and d["steps"] and d["actions"], d
    assert diag.format_text(d)
# 退出码 127 且日志为空/只有命令回显 → 不能再误判成 shape 错误（v1.2.4 修）
d127 = diag.diagnose_convert("", error="atc 退出码 127，详见上方日志或 D:////x////jobs////a////atc.log")
assert d127["id"] == "runner_127", (d127["id"], d127["title"])
d_cmd_echo = diag.diagnose_convert(
    '[ONNX2OM] 命令: atc --model=best.onnx --input_shape="images:1,3,640,640" --input_format=NCHW', error="atc 退出码 1")
assert d_cmd_echo["id"] == "runner_127", d_cmd_echo["id"]
assert d_cmd_echo["id"] != "shape_mismatch", d_cmd_echo["id"]
d_real_shape = diag.diagnose_convert("[ERROR] E19014: Input shape 1,3,640,640 is invalid for input")
assert d_real_shape["id"] == "shape_mismatch", (d_real_shape["id"], d_real_shape["title"])
d_hal = diag.diagnose_convert("[ONNX2OM] atc: /usr/local/Ascend/ascend-toolkit/latest/bin/atc\n/usr/local/Ascend/ascend-toolkit/8.3.RC1/x86_64-linux/bin/atc.bin: error while loading shared libraries: libascend_hal.so: cannot open shared object file: No such file or directory", error="atc 退出码 127")
assert d_hal["id"] == "hal_missing", (d_hal["id"], d_hal["title"])
d_oom = diag.diagnose_convert("[ERROR] TBE Subprocess killed\n[ONNX2OM] 转换失败，atc 退出码 137。", error="atc 退出码 137")
assert d_oom["id"] == "oom", d_oom["id"]
d_atc_missing = diag.diagnose_convert("[ONNX2OM] 未找到可执行的 atc。请确认已安装 CANN Toolkit 并 source set_env.sh", error="atc 退出码 127")
assert d_atc_missing["id"] == "atc_missing", d_atc_missing["id"]
d_generic = diag.diagnose_convert("[ERROR] unknown foo bar", error="atc 退出码 1")
assert not d_generic["matched"] and d_generic["actions"], d_generic
# soc 诊断会回显当前参数
d_soc = diag.diagnose_convert("[ERROR] E10001 Invalid_Argument", cfg=cfg)
assert any("Ascend310B1" in s for s in d_soc["steps"]), d_soc["steps"]

SETUP_CASES = [
    ("UAC 弹窗被取消 access is denied 拒绝访问", "uac_cancelled"),
    ("wsl --import failed 0x80370102 virtualization", "virt_disabled"),
    ("DownloadError: timed out 下载失败", "network"),
    ("WSL_E_IMPORT 导入失败", "wsl_import"),
]
for text, want in SETUP_CASES:
    d = diag.diagnose_setup(text)
    assert d["context"] == "setup" and d["id"] == want and d["actions"], (text, want, d["id"])
d0 = diag.diagnose_setup("something odd happened", error="boom")
assert not d0["matched"] and d0["steps"]
print("[4] diagnose rules ok (%d convert + %d setup cases)" % (len(CASES), len(SETUP_CASES)))

# ================================================================ 5. runner 集成
runner.init(TMP / "data")
AT_OK = str(HERE / "bin" / "atc.cmd")
AT_BAD = TMP / "atc_bad.cmd"
AT_BAD.write_text(
    "@echo off\r\n"
    "echo [INFO] start compile\r\n"
    "echo [ERROR] E19015: [PID:1234] [DFX_INFO] ... \"size 0 is out of valid range(0, 2147483647)\"\r\n"
    "exit /b 2\r\n", encoding="ascii")


def upload(model_bytes, name="best.onnx"):
    jid, target, stored = runner.begin_upload(name)
    target.write_bytes(model_bytes)
    return runner.finish_upload(jid, stored, target, name)


def wait(job, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if job["status"] in ("success", "failed"):
            return job
        time.sleep(0.05)
    raise TimeoutError(job["status"])


model_bytes = build_model(metadata={"names": "{0: 'apple', 1: 'pear', 2: 'banana'}"})
job = upload(model_bytes)
assert job["model"]["labels"] == ["apple", "pear", "banana"]

# 5.1 预览：预设 + 类别 + 上板指引
pv = runner.preview(job["id"], {"preset": "hebei2026", "mode": "local", "inputs": [{"name": "images", "shape": "1,3,640,640"}]})
assert pv["output_name"] == "best" and pv["labels"]["name"] == "best.labels.json" and pv["labels"]["count"] == 3, pv
assert pv["labels"]["classes"] == ["apple", "pear", "banana"]
assert "商品管理" in pv["board_guide"] and "苹果" not in pv["board_guide"]

# 5.2 本机成功：labels.json 与 .om 同目录同前缀，并可单独下载
if sys.platform == "win32":
    job = runner.start_convert(job["id"], {"preset": "hebei2026", "mode": "local", "atc_path": AT_OK,
                                           "inputs": [{"name": "images", "shape": "1,3,640,640"}]})
    job = wait(job)
    assert job["status"] == "success", (job["status"], job["error"], job["logs"][-6:])
    res = job["result"]
    assert res["labels"]["name"] == "best.labels.json" and res["labels"]["count"] == 3, res
    lp = Path(res["labels"]["path"])
    assert lp.parent == Path(res["om"]["path"]).parent and lp.name == "best.labels.json"
    assert json.loads(lp.read_text(encoding="utf-8")) == ["apple", "pear", "banana"]
    assert "模型设置" in res["deploy"] and (lp.parent / "deploy_guide.txt").is_file()
    assert runner.download_target(job["id"], "labels") == lp.resolve()
    assert runner.download_target(job["id"], "om") is not None
    print("[5.2] local success + labels ok:", res["labels"]["path"])

    # 5.3 手动改类别名：覆盖元数据；留空则不生成
    job = runner.start_convert(job["id"], {"preset": "hebei2026", "mode": "local", "atc_path": AT_OK,
                                           "labels": "cat，dog, cat", "inputs": [{"name": "images", "shape": "1,3,640,640"}]})
    job = wait(job)
    assert job["status"] == "success", job["error"]
    assert job["result"]["labels"]["classes"] == ["cat", "dog"], job["result"]["labels"]
    assert json.loads(Path(job["result"]["labels"]["path"]).read_text(encoding="utf-8")) == ["cat", "dog"]

    job = runner.start_convert(job["id"], {"preset": "hebei2026", "mode": "local", "atc_path": AT_OK,
                                           "labels": "", "inputs": [{"name": "images", "shape": "1,3,640,640"}]})
    job = wait(job)
    assert job["status"] == "success" and job["result"]["labels"] is None, job["result"]
    assert not (Path(job["result"]["om"]["path"]).parent / "best.labels.json").exists()
    assert runner.download_target(job["id"], "labels") is None

    # 5.4 导出离线包：zip 内含 best.labels.json，README 含上板步骤与类别文件说明
    job = runner.start_convert(job["id"], {"preset": "hebei2026", "mode": "export",
                                           "inputs": [{"name": "images", "shape": "1,3,640,640"}]})
    job = wait(job)
    assert job["status"] == "success", job["error"]
    zp = Path(job["result"]["zip"]["path"])
    with zipfile.ZipFile(zp) as zf:
        names = set(zf.namelist())
        assert {"best.onnx", "convert.sh", "README.txt", "best.labels.json"} <= names, names
        readme = zf.read("README.txt").decode("utf-8-sig")
        assert "best.labels.json" in readme and "模型设置" in readme and "商品管理" in readme
        labs = json.loads(zf.read("best.labels.json").decode("utf-8"))
        assert labs == ["apple", "pear", "banana"]
    assert job["result"]["labels"]["name"] == "best.labels.json"

    # 5.5 失败任务：自动诊断 + 重试动作；快照带 diag
    job2 = upload(model_bytes)
    job2 = runner.start_convert(job2["id"], {"preset": "hebei2026", "mode": "local", "atc_path": str(AT_BAD),
                                             "inputs": [{"name": "images", "shape": "1,3,640,640"}]})
    job2 = wait(job2)
    assert job2["status"] == "failed", job2
    d = job2["diag"]
    assert d and d["matched"] and d["id"] == "empty_or_name_mismatch", d
    assert d["excerpt"] and "E19015" in d["excerpt"][0], d["excerpt"]
    assert any(a["id"] == "retry" for a in d["actions"]), d["actions"]
    assert any("自动诊断" in l for l in job2["logs"]), job2["logs"][-6:]
    snap = runner.snapshot(job2["id"])
    assert snap["diag"]["id"] == "empty_or_name_mismatch"
    # meta.json 落盘后依然可读（服务重启不丢）
    runner.JOBS.pop(job2["id"], None)
    snap2 = runner.snapshot(job2["id"])
    assert snap2["diag"] and snap2["diag"]["id"] == "empty_or_name_mismatch", snap2["diag"]
    print("[5.4/5.5] export zip labels + failure diag ok:", d["title"])
else:
    print("[5.2-5.5] skipped local atc integration on non-Windows")

print("\nALL PRESET/DIAG TESTS PASSED  (tmp: %s)" % TMP)
