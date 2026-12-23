"""称重机兼容包测试：.om + .labels.json 打包（同前缀一对，防止浏览器重名下载成 best (1).om）。"""
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from o2o import runner  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="onnx2om_pack_"))
try:
    runner.init(tmp)
    jid = "20261219-000000-abcdef"
    jd = runner.jobs_dir() / jid
    jd.mkdir(parents=True)
    om_bytes = b"FAKE-OM-BYTES-" + bytes(range(64))
    lb_bytes = b'["lan", "LV", "TEI"]'
    (jd / "best.om").write_bytes(om_bytes)
    (jd / "best.labels.json").write_bytes(lb_bytes)
    runner._write_json(jd / "meta.json", {
        "id": jid,
        "model": {"file": "best_opset13.onnx"},
        "result": {
            "om": {"name": "best.om", "path": str(jd / "best.om"), "size": len(om_bytes)},
            "labels": {"name": "best.labels.json", "path": str(jd / "best.labels.json")},
        },
        "status": "success",
    })

    # 1. 打包下载：zip 内含 best.om 与 best.labels.json，内容逐字节一致、同前缀
    p = runner.download_target(jid, "pack")
    assert p is not None and p.is_file() and p.name == "best_om_labels.zip", p
    with zipfile.ZipFile(p) as zf:
        names = sorted(zf.namelist())
        assert names == ["best.labels.json", "best.om"], names
        assert zf.read("best.om") == om_bytes
        assert zf.read("best.labels.json") == lb_bytes
    # 重复调用可覆盖，结果一致
    p2 = runner.download_target(jid, "pack")
    assert p2 == p and p2.is_file()

    # 2. 没有 labels 时只打 om；没有 result 或缺文件返回 None
    meta = runner._load_meta(jid)
    runner.JOBS.pop(jid, None)
    meta["result"].pop("labels")
    runner._write_json(jd / "meta.json", {k: v for k, v in meta.items() if k != "logs"})
    runner.JOBS.pop(jid, None)
    p3 = runner.download_target(jid, "pack")
    assert p3 is not None and p3.is_file()
    with zipfile.ZipFile(p3) as zf:
        assert zf.namelist() == ["best.om"], zf.namelist()
    assert runner.download_target("no-such-job", "pack") is None

    # 3. om 路径不在任务目录内（路径穿越）时拒绝
    outside = tmp / "evil.om"
    outside.write_bytes(b"x")
    meta = runner._load_meta(jid)
    meta["result"]["om"]["path"] = str(outside)
    runner._write_json(jd / "meta.json", {k: v for k, v in meta.items() if k != "logs"})
    runner.JOBS.pop(jid, None)
    assert runner.download_target(jid, "pack") is None
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("DEVICE PACK TESTS PASSED")
