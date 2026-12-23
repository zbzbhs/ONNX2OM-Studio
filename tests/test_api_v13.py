"""v1.4.0 接口联调测试：新版本启动/静态页面/一键部署错误路径/旧版实例版本检测。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PY = sys.executable


def get(url, data=None, timeout=10):
    req = urllib.request.Request(url)
    if data is not None:
        req.data = json.dumps(data).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def wait_env(port, timeout=25):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            st, body = get("http://127.0.0.1:%d/api/env" % port, timeout=2)
            if st == 200:
                return json.loads(body)["env"]
        except Exception:
            time.sleep(0.3)
    raise AssertionError("服务未在端口 %d 启动" % port)


tmp = Path(tempfile.mkdtemp(prefix="onnx2om_api13_"))
procs = []
try:
    env = os.environ.copy()
    env["ONNX2OM_DATA"] = str(tmp)
    p = subprocess.Popen([PY, str(ROOT / "app.py"), "--no-browser", "--port", "8795"],
                         cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    procs.append(p)
    info = wait_env(8795)
    assert info["version"] == "1.4.0", info
    assert info["app"] == "ONNX2OM Studio", info

    st, html = get("http://127.0.0.1:8795/")
    assert st == 200
    for marker in ('id="fp16Btn"', 'id="deployBox"', 'id="deployBtn"', 'id="devHost"',
                   'id="convertTip"', 'id="errPanel"', 'id="errInput"', 'id="errDiagBtn"', "v1.4.0", "一键转换并下载称重包"):
        assert marker in html, marker
    st, js = get("http://127.0.0.1:8795/static/app.js")
    assert st == 200
    for marker in ("autoDownloadResult", "retryFp16", "deployToDevice", "maybeAutoStart", "doOpsetDowngrade", "diagnosePastedError", "renderDiagInto", "fix_shape"):
        assert marker in js, marker
    st, css = get("http://127.0.0.1:8795/static/style.css")
    assert ".deploy-box" in css and ".convert-tip" in css

    # 无任务的一键部署：返回 deploy.ok=false + 明确错误，不是 500
    st, body = get("http://127.0.0.1:8795/api/device/deploy", {"job_id": "nope"})
    assert st == 200, (st, body)
    d = json.loads(body)
    assert d["ok"] is True and d["deploy"]["ok"] is False and "OM/类别包" in d["deploy"]["error"], d

    # v1.4.0：报错文本诊断（auto / device / convert 三种）
    st, body = get("http://127.0.0.1:8795/api/diagnose", {
        "text": "沿用原模型 · OM 的 output 张量不兼容: (1, 7, 8400), ACL dtype=0", "context": "auto"})
    assert st == 200, (st, body)
    dg = json.loads(body)
    assert dg["diag"]["context"] == "device" and dg["diag"]["id"] == "device_output_incompatible", dg["diag"]["id"]
    assert any(a["id"] == "fp16_output" for a in dg["diag"]["actions"]), dg["diag"]["actions"]
    st, body = get("http://127.0.0.1:8795/api/diagnose", {"text": "ACL dtype=1 incompatible", "context": "device"})
    dg = json.loads(body)
    assert dg["diag"]["id"] == "device_output_dtype_fp16" and any(a["id"] == "fp32_output" for a in dg["diag"]["actions"]), dg
    st, body = get("http://127.0.0.1:8795/api/diagnose", {"text": "[ERROR] E19014: Input shape is invalid", "context": "convert"})
    dg = json.loads(body)
    assert dg["diag"]["id"] == "shape_mismatch" and any(a["id"] == "fix_shape" for a in dg["diag"]["actions"]), dg
    st, body = get("http://127.0.0.1:8795/api/diagnose", {"text": "foo bar unknown", "context": "auto"})
    dg = json.loads(body)
    assert dg["diag"]["matched"] is False and dg["diag"]["actions"], dg

    # 旧版实例（版本不同）不能被复用：伪造 instance.json 指向一个「旧版」服务
    old = subprocess.Popen([PY, "-c", (
        "import http.server,json\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        b=json.dumps({'ok':True,'env':{'app':'ONNX2OM Studio','version':'1.2.8'}}).encode()\n"
        "        self.send_response(200); self.send_header('Content-Type','application/json')\n"
        "        self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)\n"
        "    def log_message(self,*a): pass\n"
        "http.server.HTTPServer(('127.0.0.1',8794),H).serve_forever()\n")])
    procs.append(old)
    t0 = time.time()
    while time.time() - t0 < 10:
        try:
            if get("http://127.0.0.1:8794/api/env", timeout=1)[0] == 200:
                break
        except Exception:
            time.sleep(0.2)
    (tmp / "instance.json").write_text(json.dumps({"port": 8794, "pid": old.pid, "version": "1.2.8"}), encoding="utf-8")
    env2 = env.copy()
    env2["ONNX2OM_PORT"] = "8793"
    p2 = subprocess.Popen([PY, str(ROOT / "app.py"), "--no-browser", "--port", "8793"],
                          cwd=str(ROOT), env=env2, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    procs.append(p2)
    env_new = wait_env(8793)
    assert env_new["version"] == "1.4.0"
    inst = json.loads((tmp / "instance.json").read_text(encoding="utf-8"))
    assert inst["port"] == 8793 and inst["version"] == "1.4.0", inst
    # 同版本实例才会被复用：再起一个应直接退出（不再监听 8792）
    p3 = subprocess.Popen([PY, str(ROOT / "app.py"), "--no-browser", "--port", "8792"],
                          cwd=str(ROOT), env=env2, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    procs.append(p3)
    try:
        p3.wait(timeout=15)
    except subprocess.TimeoutExpired:
        raise AssertionError("同版本已有实例时第二个进程应复用并退出")
    try:
        get("http://127.0.0.1:8792/api/env", timeout=1)
        raise AssertionError("同版本复用后不应另起端口 8792")
    except urllib.error.URLError:
        pass
    print("API v1.4.0 TESTS PASSED")
finally:
    for pr in procs:
        try:
            subprocess.run(["taskkill", "/PID", str(pr.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10)
        except Exception:
            pass
    time.sleep(0.4)
    shutil.rmtree(tmp, ignore_errors=True)
