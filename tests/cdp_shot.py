"""极简 CDP 驱动（纯标准库 WebSocket）：无头 Edge 打开页面、上传文件、点按钮、截图。

仅用于本地自测界面，不属于交付物运行依赖。
用法: python tests/cdp_shot.py <scenario>
"""
import base64
import json
import os
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.request

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_ALT = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
DEBUG_PORT = 9347
PROFILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_edge_profile")
BASE = os.environ.get("O2O_BASE", "http://127.0.0.1:8765").rstrip("/")


class WS:
    def __init__(self, url):
        # ws://127.0.0.1:port/path
        rest = url[len("ws://"):]
        hostport, _, path = rest.partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port)), timeout=30)
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        req = (
            "GET /%s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, hostport, key)
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        assert b"101" in buf.split(b"\r\n")[0], buf[:200]
        self._buf = buf.split(b"\r\n\r\n", 1)[1]
        self._id = 0

    def _recv_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _send_frame(self, opcode, payload: bytes):
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        mask = secrets.token_bytes(4)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_message(self):
        data = b""
        while True:
            b0, b1 = self._recv_exact(2)
            fin, opcode = b0 & 0x80, b0 & 0x0F
            ln = b1 & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self._recv_exact(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self._recv_exact(8))[0]
            payload = self._recv_exact(ln)
            if opcode == 0x9:  # ping
                self._send_frame(0xA, payload)
                continue
            if opcode == 0x8:
                raise ConnectionError("ws closed")
            if opcode in (0x1, 0x2, 0x0):
                data += payload
                if fin:
                    return data.decode("utf-8", "replace")

    def call(self, method, params=None, timeout=40):
        self._id += 1
        mid = self._id
        self._send_frame(0x1, json.dumps({"id": mid, "method": method, "params": params or {}}).encode())
        end = time.time() + timeout
        while time.time() < end:
            msg = json.loads(self._recv_message())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError("%s -> %s" % (method, msg["error"]))
                return msg.get("result", {})
        raise TimeoutError(method)


def http_json(url, method="GET"):
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    scenario = sys.argv[1] if len(sys.argv) > 1 else "all"
    here = os.path.dirname(os.path.abspath(__file__))
    shots = os.path.join(here, "shots")
    os.makedirs(shots, exist_ok=True)
    if os.path.isdir(PROFILE):
        shutil.rmtree(PROFILE, ignore_errors=True)
    exe = EDGE if os.path.isfile(EDGE) else EDGE_ALT
    proc = subprocess.Popen([
        exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        "--remote-debugging-port=%d" % DEBUG_PORT, "--user-data-dir=" + PROFILE,
        "--window-size=1500,1180", "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ws_url = None
        for _ in range(40):
            try:
                targets = http_json("http://127.0.0.1:%d/json" % DEBUG_PORT)
                pages = [t for t in targets if t.get("type") == "page"]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.25)
        assert ws_url, "no page target"
        ws = WS(ws_url)
        ws.call("Page.enable")
        ws.call("Runtime.enable")
        ws.call("DOM.enable")
        ws.call("Emulation.setDeviceMetricsOverride", {"width": 1500, "height": 1180, "deviceScaleFactor": 1, "mobile": False})
        ws.call("Page.navigate", {"url": BASE + "/"})
        time.sleep(2.0)

        def js(expr, awaitp=False):
            r = ws.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": awaitp})
            if "exceptionDetails" in r:
                raise RuntimeError("JS error: %s" % json.dumps(r["exceptionDetails"], ensure_ascii=False)[:400])
            return r.get("result", {}).get("value")

        def shot(name, full=False):
            params = {"format": "png", "captureBeyondViewport": full}
            r = ws.call("Page.captureScreenshot", params)
            p = os.path.join(shots, name)
            with open(p, "wb") as fh:
                fh.write(base64.b64decode(r["data"]))
            print("shot:", p)

        def set_file(selector, path):
            doc = ws.call("DOM.getDocument", {"depth": 1})
            node = ws.call("DOM.querySelector", {"nodeId": doc["root"]["nodeId"], "selector": selector})
            ws.call("DOM.setFileInputFiles", {"files": [path], "nodeId": node["nodeId"]})

        def wait_for(expr, timeout=15, desc=""):
            end = time.time() + timeout
            while time.time() < end:
                try:
                    if js(expr):
                        return True
                except Exception:
                    pass
                time.sleep(0.25)
            raise TimeoutError("wait_for timeout: " + (desc or expr))

        model = sys.argv[2] if len(sys.argv) > 2 else os.path.join(here, "tiny.onnx")
        if scenario in ("all", "upload", "localok"):
            set_file("#fileInput", model)
            wait_for("!document.querySelector('#modelCard').classList.contains('hidden') && !document.getElementById('convertBtn').disabled", 15, "model card")
            time.sleep(0.6)
            shot("02_loaded.png")
        if scenario in ("all", "aipp"):
            js("document.querySelector('#aippEnabled').click()")
            time.sleep(0.8)
            shot("03_aipp.png")
            js("document.querySelector('#aippEnabled').click()")
            time.sleep(0.5)
        if scenario in ("all", "export"):
            js("document.querySelector('.tab[data-mode=\"export\"]').click()")
            time.sleep(0.5)
            shot("04_export_tab.png")
            js("document.querySelector('#convertBtn').click()")
            wait_for("document.querySelector('#resultPanel') && !document.querySelector('#resultPanel').classList.contains('hidden')", 15, "export result")
            time.sleep(0.8)
            shot("05_export_result.png")
            print("result title:", js("document.querySelector('#resultTitle').textContent"))
        if scenario in ("all", "failed"):
            js("document.querySelector('.tab[data-mode=\"local\"]').click()")
            time.sleep(0.5)
            # 未配置本机环境且未填 atc 路径：应被前端拦截并提示，不发起转换
            js("var a=document.querySelector('#atcPath'); a.value=''; a.dispatchEvent(new Event('input',{bubbles:true}));")
            js("document.querySelector('#convertBtn').click()")
            time.sleep(0.4)
            print("blocked toast:", js("document.querySelector('#toast').textContent"))
            js("document.querySelector('#localEnv').scrollIntoView({block:'center'})")
            time.sleep(0.5)
            shot("06_local_blocked.png")
            # 指定一个会失败的 atc（模拟编译失败）：应得到失败结果卡
            atc_fail = os.path.join(here, "bin", "atc_fail.cmd")
            js("var a=document.querySelector('#atcPath'); a.value=" + json.dumps(atc_fail) + "; a.dispatchEvent(new Event('input',{bubbles:true}));")
            js("document.querySelector('#convertBtn').click()")
            wait_for("document.querySelector('#statusBadge').classList.contains('failed')", 15, "local failed")
            time.sleep(0.8)
            js("window.scrollTo(0, 99999)")
            time.sleep(0.5)
            shot("06_local_failed.png")
            print("status:", js("document.querySelector('#statusText').textContent"), "| error:", js("document.querySelector('#resultKv').textContent")[:90])
            js("var a=document.querySelector('#atcPath'); a.value=''; a.dispatchEvent(new Event('input',{bubbles:true}));")
        if scenario in ("localok",):
            atc_cmd = os.path.join(here, "bin", "atc.cmd")
            js("document.querySelector('.tab[data-mode=\"local\"]').click()")
            time.sleep(0.4)
            js("var a=document.querySelector('#atcPath'); a.value=" + json.dumps(atc_cmd) + "; a.dispatchEvent(new Event('input',{bubbles:true}));")
            js("document.querySelector('#convertBtn').click()")
            wait_for("document.querySelector('#statusBadge').classList.contains('success')", 20, "local success")
            time.sleep(0.8)
            js("window.scrollTo(0, 99999)")
            time.sleep(0.6)
            shot("08_local_success.png")
            print("result title:", js("document.querySelector('#resultTitle').textContent"), "| sub:", js("document.querySelector('#resultSub').textContent"))
        if scenario in ("all", "ssh"):
            js("document.querySelector('.tab[data-mode=\"ssh\"]').click()")
            time.sleep(0.4)
            js("var h=document.querySelector('#sshHost'); h.value='192.168.1.50'; h.dispatchEvent(new Event('input',{bubbles:true}));")
            js("document.querySelector('#panelRun') && 0")
            js("window.scrollTo(0, 99999)")
            time.sleep(0.7)
            shot("07_ssh_tab.png")
            js("window.scrollTo(0, 0)")
        if scenario in ("env", "envwsl", "envready", "envflow"):
            js("document.querySelector('.tab[data-mode=\"local\"]').click()")
            wait_for("typeof state !== 'undefined' && state.localDiag !== null", 20, "local diag")
            time.sleep(0.6)
            js("document.querySelector('#localEnv').scrollIntoView({block:'center'})")
            time.sleep(0.5)
            shot("09_localenv.png")
            print("badge:", js("document.querySelector('#leBadge').textContent"),
                  "| btn:", js("document.querySelector('#leSetupBtn').textContent"),
                  "| btnHidden:", js("document.querySelector('#leSetupBtn').classList.contains('hidden')"))
            print("desc:", (js("document.querySelector('#leDesc').textContent") or "")[:140])
            print("envPill:", js("document.querySelector('#envPillText').textContent"))
            if scenario == "envflow":
                js("document.querySelector('#leSetupBtn').click()")
                wait_for("state.localPolling === true", 10, "polling start")
                time.sleep(0.9)
                js("document.querySelector('#localEnv').scrollIntoView({block:'center'})")
                shot("10_localenv_running.png")
                wait_for("state.localPolling === false && document.querySelector('#localEnv').classList.contains('ok')", 90, "setup done")
                time.sleep(0.8)
                js("document.querySelector('#localEnv').scrollIntoView({block:'center'})")
                shot("11_localenv_ready.png")
                print("after: badge=", js("document.querySelector('#leBadge').textContent"),
                      "| pill=", js("document.querySelector('#envPillText').textContent"))
                print("steps:", js("Array.from(document.querySelectorAll('#leSteps .le-step')).map(function(n){return n.className.replace('le-step ','')}).join(',')"))
                print("logsTail:", " | ".join((js("(document.querySelector('#leLog').textContent || '').trim()") or "").split("\n")[-3:]))
        if scenario == "wslok":
            set_file("#fileInput", model)
            wait_for("!document.querySelector('#modelCard').classList.contains('hidden') && !document.getElementById('convertBtn').disabled", 15, "model card")
            time.sleep(0.5)
            js("var a=document.querySelector('#atcPath'); a.value=''; a.dispatchEvent(new Event('input',{bubbles:true}));")
            js("document.querySelector('.tab[data-mode=\"local\"]').click()")
            time.sleep(0.3)
            js("document.querySelector('#convertBtn').click()")
            wait_for("document.querySelector('#statusBadge').classList.contains('success')", 30, "wsl success")
            time.sleep(0.8)
            js("window.scrollTo(0, 99999)")
            time.sleep(0.5)
            shot("12_wsl_success.png")
            print("result:", js("document.querySelector('#resultTitle').textContent"),
                  "| kv:", (js("document.querySelector('#resultKv').textContent") or "")[:170])
        if scenario == "preset":
            js("try{localStorage.removeItem('onnx2om_preset')}catch(e){}")
            labels_model = os.path.join(here, "model_labels.onnx")
            set_file("#fileInput", labels_model)
            wait_for("!document.querySelector('#modelCard').classList.contains('hidden') && !document.getElementById('convertBtn').disabled", 15, "model card")
            time.sleep(0.8)
            info = js("JSON.stringify({preset:state.preset, soc:document.querySelector('#socInput').value, fmt:document.querySelector('#inputFormat').value, out:document.querySelector('#outputName').value, labels:document.querySelector('#labelsInput').value, shape:document.querySelector('.shape-input').value, cmd:document.querySelector('#cmdPreview').textContent, labelHint:document.querySelector('#labelsHint').textContent, presetHint:document.querySelector('#presetHint').textContent})")
            print("preset state:", info)
            js("window.scrollTo(0,0)")
            time.sleep(0.4)
            shot("13_preset_top.png", full=True)
            js("document.querySelector('#presetToggleBtn').click()")
            time.sleep(0.4)
            print("toggled off:", js("JSON.stringify({preset:state.preset, off:document.querySelector('#presetBox').classList.contains('off'), btn:document.querySelector('#presetToggleBtn').textContent})"))
            shot("13_preset_off.png")
            js("document.querySelector('#presetToggleBtn').click()")
            time.sleep(0.5)
            print("toggled on:", js("JSON.stringify({preset:state.preset, off:document.querySelector('#presetBox').classList.contains('off'), out:document.querySelector('#outputName').value, btn:document.querySelector('#presetToggleBtn').textContent})"))
        if scenario == "result3":
            js("try{localStorage.removeItem('onnx2om_preset')}catch(e){}")
            labels_model = os.path.join(here, "model_labels.onnx")
            set_file("#fileInput", labels_model)
            wait_for("!document.querySelector('#modelCard').classList.contains('hidden') && !document.getElementById('convertBtn').disabled", 15, "model card")
            time.sleep(0.6)
            js("document.querySelector('.tab[data-mode=\"export\"]').click()")
            time.sleep(0.4)
            js("document.querySelector('#convertBtn').click()")
            wait_for("document.querySelector('#resultPanel') && !document.querySelector('#resultPanel').classList.contains('hidden')", 20, "export result")
            time.sleep(0.8)
            print("result:", js("document.querySelector('#resultTitle').textContent"), "| kv:", (js("document.querySelector('#resultKv').textContent") or "")[:260])
            print("labelsBtn:", js("JSON.stringify({hidden:document.querySelector('#downloadLabelsBtn').classList.contains('hidden'), href:document.querySelector('#downloadLabelsBtn').getAttribute('href'), text:document.querySelector('#downloadLabelsBtn').textContent})"))
            print("guideBtnHidden:", js("document.querySelector('#copyGuideBtn').classList.contains('hidden')"), "| guide head:", (js("document.querySelector('#guideBox').textContent") or "")[:150].replace("\n", " / "))
            js("document.querySelector('#resultPanel').scrollIntoView({block:'start'})")
            time.sleep(0.6)
            shot("14_result_preset.png")
            shot("14_result_preset_full.png", full=True)
        if scenario == "diag":
            labels_model = os.path.join(here, "model_labels.onnx")
            set_file("#fileInput", labels_model)
            wait_for("!document.querySelector('#modelCard').classList.contains('hidden') && !document.getElementById('convertBtn').disabled", 15, "model card")
            time.sleep(0.6)
            js("document.querySelector('.tab[data-mode=\"local\"]').click()")
            time.sleep(0.4)
            bad = os.path.join(here, "bin", "atc_fail_e19015.cmd")
            js("var a=document.querySelector('#atcPath'); a.value=" + json.dumps(bad) + "; a.dispatchEvent(new Event('input',{bubbles:true}));")
            js("document.querySelector('#convertBtn').click()")
            wait_for("document.querySelector('#statusBadge').classList.contains('failed')", 20, "failed")
            time.sleep(0.9)
            print("diag title:", js("document.querySelector('#diagBox .diag-title').textContent"))
            print("diag steps:", js("Array.from(document.querySelectorAll('#diagBox .diag-steps li')).map(function(n){return n.textContent}).join(' || ')"))
            print("diag actions:", js("Array.from(document.querySelectorAll('#diagBox .diag-actions button')).map(function(n){return n.textContent}).join(' | ')"))
            print("diag excerpt:", (js("(document.querySelector('#diagBox .diag-ex')||{textContent:''}).textContent") or "")[:150])
            js("document.querySelector('#resultPanel').scrollIntoView({block:'start'})")
            time.sleep(0.6)
            shot("15_diag.png")
            js("Array.from(document.querySelectorAll('#diagBox .diag-actions button')).filter(function(b){return b.textContent.indexOf('导出')>=0})[0].click()")
            wait_for("document.querySelector('#statusBadge').classList.contains('success')", 20, "diag action export success")
            time.sleep(0.9)
            print("after action:", js("document.querySelector('#resultTitle').textContent"), "|", js("document.querySelector('#resultSub').textContent"))
            js("document.querySelector('#resultPanel').scrollIntoView({block:'start'})")
            time.sleep(0.5)
            shot("16_diag_action_export.png")
        logs = js("(window.__errors||[]).join('\\n')")
        print("done. mode:", js("document.querySelector('.tab.active').textContent"))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    main()
