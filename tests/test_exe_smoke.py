# -*- coding: utf-8 -*-
"""打包后的 exe 冒烟测试：用假 wsl.exe 走完整「一键配置本机环境」，验证 exe 里的
WSL 3.x 传参修复（bash -c 脚本内嵌参数，位置参数不丢）。

不触碰真实 WSL / 真实数据目录：
  - 数据目录 = tests/_exe_smoke_data（downloads 用目录联接指向真实 onnx2om-data/downloads，秒级复用缓存）
  - ONNX2OM_WSL 指向 tests/bin/fake_wsl.py；ONNX2OM_FAKE_VIRT=1
用法：python tests/test_exe_smoke.py
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
EXE = ROOT / "dist" / "ONNX2OM-Studio.exe"
REAL_DL = ROOT / "onnx2om-data" / "downloads"
DATA = HERE / "_exe_smoke_data"
STATE = DATA / "fake_wsl_state.json"
PORT = 8791
BASE = "http://127.0.0.1:%d" % PORT


def api(path, data=None):
    req = urllib.request.Request(BASE + path)
    if data is not None:
        req.data = json.dumps(data).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def wait_up(timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            return api("/api/env")
        except Exception:
            time.sleep(0.5)
    raise SystemExit("exe 未能启动监听 %s" % PORT)


def main():
    if not EXE.is_file():
        print("SKIP: 未找到 %s（先运行 build_exe.bat）" % EXE)
        return 0
    if not REAL_DL.is_dir():
        print("SKIP: 未找到 %s" % REAL_DL)
        return 0

    shutil.rmtree(DATA, ignore_errors=True)
    (DATA / "wsl" / "ONNX2OM-Ubuntu").mkdir(parents=True)
    dl = DATA / "downloads"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(dl), str(REAL_DL)], check=True,
                   stdout=subprocess.DEVNULL)
    STATE.write_text(json.dumps({"wsl_ok": True, "distros": ["ONNX2OM-Ubuntu"], "atc_ok": False}), encoding="utf-8")
    (DATA / "localenv.json").write_text(json.dumps({"reboot_required": False}), encoding="utf-8")

    env = os.environ.copy()
    env.update({
        "ONNX2OM_DATA": str(DATA),
        "ONNX2OM_WSL": '"%s" "%s"' % (sys.executable, HERE / "bin" / "fake_wsl.py"),
        "FAKE_WSL_STATE": str(STATE),
        "ONNX2OM_FAKE_VIRT": "1",
        "ONNX2OM_PORT": str(PORT),
    })
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen([str(EXE), "--no-browser"], env=env, cwd=str(EXE.parent),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags)
    ok = False
    try:
        info = wait_up()
        ver = info["env"]["version"]
        print("exe version =", ver)
        assert ver == "1.4.0", ver

        # v1.4.0：一键部署路由存在且无结果时给出明确错误（不抛 500）
        dep = api("/api/device/deploy", {"job_id": "no-such-job"})["deploy"]
        assert dep["ok"] is False and "OM/类别包" in dep["error"], dep
        html = urllib.request.urlopen(BASE + "/", timeout=10).read().decode("utf-8")
        for marker in ('id="fp16Btn"', 'id="deployBox"', 'id="deployBtn"', 'id="errPanel"', 'id="errDiagBtn"', 'id="errInput"', "v1.4.0"):
            assert marker in html, marker

        api("/api/localenv/setup", {"soc_version": "Ascend310B1"})
        logs, status, snap = [], "running", {}
        t0 = time.time()
        while time.time() - t0 < 120:
            snap = api("/api/localenv/setup/logs?since=0")["setup"]
            logs = snap.get("logs") or []
            status = snap.get("status")
            if status in ("success", "failed", "reboot_required"):
                break
            time.sleep(1.0)
        print("setup status =", status)
        for l in logs:
            print("   ", l)
        assert status == "success", snap.get("error")
        assert not any("No such file or directory" in l for l in logs), logs
        assert any("[install] fake install dl=/mnt/" in l and "Ascend-cann-toolkit_8.3.RC1" in l
                   and "Ascend-cann-kernels-310b_8.3.RC1" in l for l in logs), logs
        assert any("[install] DONE" in l for l in logs), logs
        st = json.loads((DATA / "localenv.json").read_text(encoding="utf-8"))
        assert st.get("installed") and st.get("kernels") == ["310b"], st
        fs = json.loads(STATE.read_text(encoding="utf-8"))
        assert fs.get("atc_ok") is True, fs
        print("PACKAGED EXE SMOKE OK: version=%s kernels=%s atc=%s" % (ver, st["kernels"], st["atc"]))
        ok = True
    finally:
        # PyInstaller onefile 是「父 bootloader + 子进程」两个进程：terminate 父进程后子进程仍会活着占端口，
        # 必须按进程树杀（taskkill /T）。
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10)
        except Exception:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        subprocess.run(["cmd", "/c", "rmdir", str(dl)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(DATA, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
