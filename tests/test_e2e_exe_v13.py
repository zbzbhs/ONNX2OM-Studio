"""v1.4.0 打包 exe 全流程验证（假 WSL 执行 ATC，不碰真实 WSL/真实数据目录）：
启动(1.4.0) → 上传真实 best.onnx(opset18) → 转 opset13 → 本机转换(假 WSL atc) →
下载称重包 zip（同前缀 best.om + best.labels.json）→ 离线设备一键部署返回 U 盘提示。
用法：python tests/test_e2e_exe_v13.py
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
EXE = ROOT / "dist" / "ONNX2OM-Studio.exe"
REAL_DL = ROOT / "onnx2om-data" / "downloads"
MODEL = Path(r"D:\UserData\Desktop\yolov8-test\output\train-5\weights\best.onnx")
PORT = 8789
BASE = "http://127.0.0.1:%d" % PORT


def call(path, data=None, raw=False, timeout=30):
    req = urllib.request.Request(BASE + path)
    if data is not None:
        if raw:
            req.data = data
            req.add_header("Content-Type", "application/octet-stream")
        else:
            req.data = json.dumps(data).encode("utf-8")
            req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            if "/download" in path:
                return r.status, body, r.headers.get("Content-Disposition", "")
            return r.status, json.loads(body.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def wait_env(timeout=40):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            st, body = call("/api/env", timeout=2)
            if st == 200:
                return body["env"]
        except Exception:
            time.sleep(0.4)
    raise AssertionError("exe 未启动")


def main():
    if not EXE.is_file():
        print("SKIP: 未找到 %s" % EXE)
        return 0
    if not MODEL.is_file() or not REAL_DL.is_dir():
        print("SKIP: 缺模型或预下载目录")
        return 0
    data = Path(tempfile.mkdtemp(prefix="onnx2om_e2e_"))
    state = data / "fake_wsl_state.json"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = None
    try:
        (data / "wsl" / "ONNX2OM-Ubuntu").mkdir(parents=True)
        junc = data / "downloads"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(junc), str(REAL_DL)], check=True,
                       stdout=subprocess.DEVNULL)
        state.write_text(json.dumps({"wsl_ok": True, "distros": ["ONNX2OM-Ubuntu"], "atc_ok": False}), encoding="utf-8")
        (data / "localenv.json").write_text(json.dumps({"reboot_required": False}), encoding="utf-8")
        env = os.environ.copy()
        env.update({
            "ONNX2OM_DATA": str(data),
            "ONNX2OM_WSL": '"%s" "%s"' % (sys.executable, HERE / "bin" / "fake_wsl.py"),
            "FAKE_WSL_STATE": str(state),
            "ONNX2OM_FAKE_VIRT": "1",
            "ONNX2OM_PORT": str(PORT),
        })
        proc = subprocess.Popen([str(EXE), "--no-browser"], env=env, cwd=str(EXE.parent),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags)
        info = wait_env()
        print("1) exe 启动:", info["app"], "v" + info["version"])
        assert info["version"] == "1.4.0", info

        # 本机环境（假 WSL 安装，置 atc_ok）
        call("/api/localenv/setup", {"soc_version": "Ascend310B1"})
        t0 = time.time()
        snap = {}
        while time.time() - t0 < 60:
            snap = call("/api/localenv/setup/logs?since=0")[1]["setup"]
            if snap.get("status") in ("success", "failed", "reboot_required"):
                break
            time.sleep(0.6)
        assert snap.get("status") == "success", snap
        st = json.loads((data / "localenv.json").read_text(encoding="utf-8"))
        assert st.get("installed") and st.get("kernels") == ["310b"], st
        print("2) 一键本机环境（假 WSL）:", snap.get("status"), "atc =", st.get("atc"))

        # 上传真实模型
        st, up = call("/api/upload?name=" + urllib.parse.quote(MODEL.name), data=MODEL.read_bytes(), raw=True, timeout=60)
        assert st == 200 and up["ok"], up
        raw_job = up["job_id"]
        assert up["model"]["opset"] == 18, up["model"]["opset"]
        print("3) 上传真实模型:", up["model"]["original_name"], up["model"]["size_human"], "opset", up["model"]["opset"])

        # opset 18 → 13
        st, oc = call("/api/opset/convert", {"job_id": raw_job, "target": 13}, timeout=120)
        assert st == 200 and oc["ok"], oc
        jid = oc["job_id"]
        assert oc["model"]["opset"] == 13
        print("4) opset 降级:", oc["model"]["file"], "opset", oc["model"]["opset"])

        # 转换（本机 WSL → 假 WSL atc；类别取自界面等价 payload）
        params = {
            "preset": "hebei2026", "labels": "lan,LV,TEI", "soc_version": "Ascend310B1",
            "output_name": "best", "precision_mode": "", "input_format": "NCHW",
            "output_type": "", "inputs": [{"name": "images", "shape": "1,3,640,640", "fp16": False}],
            "log_level": "error", "dynamic_batch": "", "dynamic_dims": "", "extra_args": "",
            "mode": "local", "atc_path": "",
        }
        st, cv = call("/api/convert", {"job_id": jid, "params": params})
        assert st == 200 and cv["ok"], cv
        t1 = time.time()
        job = {}
        while time.time() - t1 < 90:
            job = call("/api/job/%s?since=0" % jid, timeout=15)[1]["job"]
            if job["status"] in ("success", "failed"):
                break
            time.sleep(1.0)
        print("5) 转换:", job.get("status"), "耗时 %.1fs" % (time.time() - t1), job.get("error") or "")
        if job.get("status") != "success":
            print("\n".join((job.get("logs") or [])[-20:]))
            raise AssertionError("转换失败")
        res = job["result"]
        om, linfo = res["om"], res["labels"]
        assert om["name"] == "best.om" and linfo["name"] == "best.labels.json", res
        lraw = Path(linfo["path"]).read_bytes()
        assert b"\r\n" not in lraw and json.loads(lraw.decode("utf-8")) == ["lan", "LV", "TEI"], lraw
        print("   OM:", om["name"], om["size_human"], "| labels:", linfo["name"], linfo["classes"], "| mode:", res["mode"])

        st, pack, disp = call("/api/job/%s/download?kind=pack" % jid, timeout=30)
        assert st == 200 and pack[:2] == b"PK", (st, disp)
        with zipfile.ZipFile(io.BytesIO(pack)) as zf:
            names = sorted(zf.namelist())
            assert names == ["best.labels.json", "best.om"], names
            assert json.loads(zf.read("best.labels.json").decode("utf-8")) == ["lan", "LV", "TEI"]
            assert len(zf.read("best.om")) == om["size"]
        print("6) 称重包:", disp.split("filename=")[-1][:32], "| 内含", names, "|", len(pack), "bytes")

        st, dp = call("/api/device/deploy", {"job_id": jid, "device": {
            "host": "127.0.0.1", "user": "HwHiAiUser", "password": "x", "port": 1}})
        dep = dp["deploy"]
        assert st == 200 and dep["ok"] is False and "U 盘" in dep["error"], dep
        print("7) 离线设备部署提示:", dep["error"][:90])

        html = call("/")[1] if False else urllib.request.urlopen(BASE + "/", timeout=10).read().decode("utf-8")
        for marker in ('id="fp16Btn"', 'id="deployBox"', 'id="errPanel"', 'id="errDiagBtn"', "v1.4.0", "一键转换并下载称重包"):
            assert marker in html, marker
        print("E2E EXE v1.4.0 OK")
        return 0
    finally:
        if proc is not None:
            try:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=10)
            except Exception:
                pass
        time.sleep(0.4)
        subprocess.run(["cmd", "/c", "rmdir", str(data / "downloads")], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        shutil.rmtree(data, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
