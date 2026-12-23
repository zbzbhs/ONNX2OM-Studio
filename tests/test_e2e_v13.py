"""v1.4.0 真机端到端验证（本机 WSL CANN 实转 ~100s）：
旧版 v1.2.8 实例仍在 8765 时，新版本自动另起端口 → 上传 opset18 best.onnx →
转 opset13 → 一键转换（local WSL ATC）→ 下载称重包 zip（同前缀 .om + .labels.json）→
一键部署遇到离线设备返回 U 盘提示。

用法：python tests/test_e2e_v13.py [端口，默认 8796]
"""
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = ROOT / "onnx2om-data"
MODEL = Path(r"D:\UserData\Desktop\yolov8-test\output\train-5\weights\best.onnx")
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8796
BASE = "http://127.0.0.1:%d" % PORT


def req(path, data=None, raw=False, timeout=30):
    r = urllib.request.Request(BASE + path)
    if data is not None:
        if raw:
            r.data = data
            r.add_header("Content-Type", "application/octet-stream")
        else:
            r.data = json.dumps(data).encode("utf-8")
            r.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            body = resp.read()
            if path.startswith("/api/job/") and "/download" in path:
                return resp.status, body, resp.headers.get("Content-Disposition", "")
            return resp.status, json.loads(body.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def main():
    if not MODEL.is_file():
        print("SKIP: 找不到训练模型 %s" % MODEL)
        return 0
    old_inst = None
    inst_file = DATA / "instance.json"
    if inst_file.is_file():
        try:
            old_inst = json.loads(inst_file.read_text(encoding="utf-8"))
        except Exception:
            old_inst = None
    env = os.environ.copy()
    env["ONNX2OM_PORT"] = str(PORT)
    env.pop("ONNX2OM_DATA", None)
    proc = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "--no-browser", "--port", str(PORT)],
                            cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    created = []
    ok = False
    try:
        t0 = time.time()
        while time.time() - t0 < 30:
            try:
                st, envr = req("/api/env", timeout=2)
                if st == 200:
                    break
            except Exception:
                time.sleep(0.3)
        else:
            raise AssertionError("v1.4.0 服务未启动")
        ver = envr["env"]["version"]
        print("1) 启动版本:", ver, "| 旧实例:", old_inst and old_inst.get("version"), "port", old_inst and old_inst.get("port"))
        assert ver == "1.4.0", ver
        if old_inst and old_inst.get("port") != PORT:
            inst = json.loads(inst_file.read_text(encoding="utf-8"))
            assert inst["port"] == PORT and inst["version"] == "1.4.0", inst
            print("   旧版实例未被复用，已另起端口", PORT)

        body = MODEL.read_bytes()
        st, up = req("/api/upload?name=" + urllib.parse.quote(MODEL.name), data=body, raw=True, timeout=60)
        assert st == 200 and up["ok"], up
        raw_job = up["job_id"]
        created.append(raw_job)
        print("2) 上传:", raw_job, "opset", up["model"]["opset"], up["model"]["size_human"])
        assert up["model"]["opset"] == 18, up["model"]["opset"]

        st, oc = req("/api/opset/convert", {"job_id": raw_job, "target": 13}, timeout=120)
        assert st == 200 and oc["ok"], oc
        jid = oc["job_id"]
        created.append(jid)
        print("3) 自动降级:", jid, "opset", oc["model"]["opset"], "file", oc["model"]["file"])
        assert oc["model"]["opset"] == 13

        params = {
            "preset": "hebei2026", "labels": "lan,LV,TEI", "soc_version": "Ascend310B1",
            "output_name": "best", "precision_mode": "", "input_format": "NCHW",
            "output_type": "", "inputs": [{"name": "images", "shape": "1,3,640,640", "fp16": False}],
            "log_level": "error", "dynamic_batch": "", "dynamic_dims": "", "extra_args": "",
            "mode": "local", "atc_path": "",
        }
        st, cv = req("/api/convert", {"job_id": jid, "params": params}, timeout=30)
        assert st == 200 and cv["ok"], cv
        t1 = time.time()
        job = None
        while time.time() - t1 < 360:
            st, r = req("/api/job/%s?since=0" % jid, timeout=15)
            job = r["job"]
            if job["status"] in ("success", "failed"):
                break
            time.sleep(2.0)
        print("4) 转换状态:", job["status"], "耗时 %.1fs" % (time.time() - t1), job.get("error"))
        assert job["status"] == "success", "\n".join((job.get("logs") or [])[-25:])
        res = job["result"]
        om = res["om"]
        linfo = res["labels"]
        print("   OM:", om["name"], om["size_human"], "| 类别:", linfo["name"], linfo["classes"])
        assert om["name"] == "best.om" and linfo["name"] == "best.labels.json"
        lraw = Path(linfo["path"]).read_bytes()
        assert b"\r\n" not in lraw and json.loads(lraw.decode("utf-8")) == ["lan", "LV", "TEI"], lraw

        st, pack, disp = req("/api/job/%s/download?kind=pack" % jid, timeout=30)
        assert st == 200 and pack[:2] == b"PK", (st, disp)
        with zipfile.ZipFile(io.BytesIO(pack)) as zf:
            names = sorted(zf.namelist())
            assert names == ["best.labels.json", "best.om"], names
            assert zf.read("best.om")[:2] not in (b"", None) and len(zf.read("best.om")) == om["size"]
            assert json.loads(zf.read("best.labels.json").decode("utf-8")) == ["lan", "LV", "TEI"]
        print("5) 称重包下载:", disp.split("filename=")[-1][:40], "| 内含", names, "|", len(pack), "bytes")

        st, dp = req("/api/device/deploy", {"job_id": jid, "device": {
            "host": "127.0.0.1", "user": "HwHiAiUser", "password": "x", "port": 1}}, timeout=30)
        assert st == 200 and dp["deploy"]["ok"] is False, dp
        err = dp["deploy"]["error"]
        assert "U 盘" in err and "best_om_labels.zip" in err, err
        print("6) 离线设备部署提示:", err[:96])
        ok = True
        print("E2E v1.4.0 OK")
    finally:
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10)
        except Exception:
            pass
        time.sleep(0.3)
        if old_inst and old_inst.get("port"):
            try:
                inst_file.write_text(json.dumps(old_inst), encoding="utf-8")
            except OSError:
                pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
