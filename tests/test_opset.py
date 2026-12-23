"""opset 兼容降级测试：纯标准库改写 ONNX（18 -> 13），不依赖 onnx 包。"""
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from o2o import onnx_reader, opset_conv, runner  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "tiny_opset18.onnx"
data = FIX.read_bytes()

# 1. 解析源模型
src = onnx_reader.parse_onnx_bytes(data)
assert src["opset"] == 18 and src["node_count"] == 2, src
assert b"allowzero" in data

# 2. 降级到 13：opset=13、IR=7、节点数不变、allowzero 已剥离、输入输出保留
new, info = opset_conv.convert_bytes(data)
assert info["from_opset"] == 18 and info["to_opset"] == 13 and info["node_count"] == 2, info
assert b"allowzero" not in new
dst = onnx_reader.parse_onnx_bytes(new)
assert dst["opset"] == 13 and dst["ir_version"] == 7 and dst["node_count"] == 2, dst
assert [i["name"] for i in dst["inputs"]] == ["images"], dst["inputs"]
assert [o["name"] for o in dst["outputs"]] == ["out"], dst["outputs"]
assert dst["inputs"][0]["shape"] == [1, 3, 4, 4], dst["inputs"]

# 3. 已低于目标 / 非法目标 / opset >18 均明确拒绝
for bad, kw in ((new, {}), (data, {"target": 12})):
    try:
        opset_conv.convert_bytes(bad, **kw)
        raise AssertionError("应当拒绝")
    except ValueError:
        pass

# 4. runner 集成：生成新任务副本，原模型不变，新模型 opset=13
tmp = Path(tempfile.mkdtemp(prefix="onnx2om_opset_"))
try:
    runner.init(tmp)
    jid, target, stored = runner.begin_upload("测试 模型.onnx")
    target.write_bytes(data)
    job = runner.finish_upload(jid, stored, target, "测试 模型.onnx")
    assert job["model"]["opset"] == 18
    res = runner.convert_model_opset(jid)
    assert res["from_job_id"] == jid and res["job_id"] != jid
    assert res["model"]["opset"] == 13 and res["model"]["file"].endswith("opset13.onnx"), res["model"]
    assert res["model"]["original_name"] == "测试 模型_opset13.onnx", res["model"]["original_name"]
    assert res["model"]["inputs"][0]["shape"] == [1, 3, 4, 4]
    # 原任务文件未被覆盖
    assert (tmp / "jobs" / jid / "model.onnx").read_bytes() == data
    assert (tmp / "jobs" / res["job_id"] / res["model"]["file"]).read_bytes() == new
    # 新任务可重新走一遍预览（warn 不再提示 opset 偏高）
    pv = runner.preview(res["job_id"], {"soc_version": "Ascend310B1", "output_name": "best", "input_format": "NCHW", "inputs": [{"name": "images", "shape": "1,3,4,4"}]})
    assert not any("opset" in w and "偏高" in w for w in pv["warnings"]), pv["warnings"]
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("OPSET CONVERT TESTS PASSED")
