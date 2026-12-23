"""称重机一键部署（SSH）测试：无包报错、设备离线给 U 盘提示、上传解压命令与成功判定。"""
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from o2o import runner  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="onnx2om_deploy_"))
try:
    runner.init(tmp)
    # 1. 没有转换结果 / 任务不存在：直接报错，不连 SSH
    r = runner.deploy_to_device("nope", {})
    assert r["ok"] is False and "OM/类别包" in r["error"], r

    jid = "20261219-010101-abcdef"
    jd = runner.jobs_dir() / jid
    jd.mkdir(parents=True)
    (jd / "best.om").write_bytes(b"OM")
    (jd / "best.labels.json").write_bytes(b'["lan","LV","TEI"]')
    meta = {
        "id": jid,
        "model": {"file": "best_opset13.onnx"},
        "result": {
            "om": {"name": "best.om", "path": str(jd / "best.om"), "size": 2},
            "labels": {"name": "best.labels.json", "path": str(jd / "best.labels.json"),
                       "classes": ["lan", "LV", "TEI"], "count": 3},
        },
        "status": "success",
    }
    runner._write_json(jd / "meta.json", meta)
    runner.JOBS.pop(jid, None)

    orig_connect = runner._ssh_connect
    orig_exec = runner._exec_capture

    # 2. 设备离线：返回 U 盘方案提示，含 IP 与包名
    def offline(ssh, timeout=15):
        raise runner.RunError("SSH 连接 HwHiAiUser@192.168.137.100:22 失败：timed out")
    runner._ssh_connect = offline
    r = runner.deploy_to_device(jid, {"host": "192.168.137.100"})
    assert r["ok"] is False and "U 盘" in r["error"] and "best_om_labels.zip" in r["error"], r

    # 3. 假设备：上传 zip 到桌面、执行解压命令、回读 ls/cat 判定成功
    seen = {}

    class FakeSftp:
        def put(self, local, remote):
            seen["put"] = (Path(local).name, remote)

        def close(self):
            seen["sftp_closed"] = True

    class FakeClient:
        def open_sftp(self):
            return FakeSftp()

        def close(self):
            seen["closed"] = True

    def fake_connect(ssh, timeout=15):
        seen["ssh"] = ssh
        return FakeClient()

    def fake_exec(client, cmd, timeout=20):
        seen["cmd"] = cmd
        return 0, ("--- 已部署文件 ---\n-rw-r--r-- 1 HwHiAiUser HwHiAiUser 2 best.om\n"
                   "--- 类别文件 ---\n[\"lan\", \"LV\", \"TEI\"]")

    runner._ssh_connect = fake_connect
    runner._exec_capture = fake_exec
    r = runner.deploy_to_device(jid, {"host": "192.168.137.100", "user": "HwHiAiUser", "password": "x"})
    assert r["ok"] is True, r
    assert seen["ssh"]["host"] == "192.168.137.100" and seen["ssh"]["user"] == "HwHiAiUser", seen
    assert seen["put"] == ("best_om_labels.zip", "/home/HwHiAiUser/Desktop/best_om_labels.zip"), seen["put"]
    cmd = seen["cmd"]
    for frag in ("cd /home/HwHiAiUser/Desktop", "unzip -o best_om_labels.zip",
                 "chown HwHiAiUser:HwHiAiUser best.om best.labels.json", "cat best.labels.json"):
        assert frag in cmd, (frag, cmd)
    assert r["om"] == "best.om" and r["labels"] == "best.labels.json", r
    assert r["classes"] == ["lan", "LV", "TEI"], r
    assert seen.get("closed") is True and seen.get("sftp_closed") is True, seen

    # 4. 设备端解压失败（rc!=0）：ok=False，但带上远端输出便于排查
    runner._exec_capture = lambda client, cmd, timeout=20: (1, "unzip: command not found")
    r = runner.deploy_to_device(jid, {})
    assert r["ok"] is False and "退出码 1" in r["error"] and "U 盘" in r["error"], r
    assert "command not found" in r["text"], r

    # 5. 上传抛异常：不崩溃，返回明确错误
    class BoomSftp:
        def put(self, local, remote):
            raise OSError("No space left on device")

        def close(self):
            pass

    class BoomClient:
        def open_sftp(self):
            return BoomSftp()

        def close(self):
            pass

    runner._ssh_connect = lambda ssh, timeout=15: BoomClient()
    r = runner.deploy_to_device(jid, {})
    assert r["ok"] is False and "上传/解压到称重机失败" in r["error"], r
    assert runner._ssh_connect is not orig_connect and runner._exec_capture is not orig_exec
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("DEPLOY TESTS PASSED")
