"""v1.4.0 界面真机自测（无头 Edge + 假 WSL 转换，秒级完成）：
拖入 opset18 模型 → 自动降级 opset13 → 自动开始转换 → 自动下载称重包(拦截 triggerDownload 断言) →
类别必填防呆 → 「报 ACL dtype=0？一键转 FP16 版」→ 结果卡「一键传到称重机」对离线设备给 U 盘提示。
用法：python tests/cdp_v13.py
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from cdp_shot import WS, EDGE, EDGE_ALT, http_json  # noqa: E402
from make_test_onnx import build_model  # noqa: E402

PORT = 8787
DEBUG_PORT = 9352
BASE = "http://127.0.0.1:%d" % PORT
REAL_DL = ROOT / "onnx2om-data" / "downloads"


def wait_http(url, timeout=40):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.3)
    raise AssertionError("未就绪: " + url)


def main():
    exe_browser = EDGE if os.path.isfile(EDGE) else EDGE_ALT
    tmp = Path(tempfile.mkdtemp(prefix="onnx2om_ui14_"))
    data = tmp / "data"
    profile = tmp / "profile"
    model = tmp / "best_onnx_opset18.onnx"
    model.write_bytes(build_model(opset=18, metadata={"names": "{0: 'lan', 1: 'LV', 2: 'TEI'}"}))
    shots = HERE / "shots"
    shots.mkdir(exist_ok=True)
    srv = browser = None
    ok = False
    try:
        (data / "wsl" / "ONNX2OM-Ubuntu").mkdir(parents=True)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(data / "downloads"), str(REAL_DL)], check=True,
                       stdout=subprocess.DEVNULL)
        (data / "localenv.json").write_text(json.dumps({
            "installed": True, "distro": "ONNX2OM-Ubuntu", "cann_version": "8.3.RC1",
            "atc": "/usr/local/Ascend/ascend-toolkit/latest/bin/atc",
            "set_env": "/usr/local/Ascend/ascend-toolkit/set_env.sh",
            "kernels": ["310b"], "reboot_required": False,
        }), encoding="utf-8")
        state = data / "fake_wsl_state.json"
        state.write_text(json.dumps({"wsl_ok": True, "distros": ["ONNX2OM-Ubuntu"], "atc_ok": True}), encoding="utf-8")

        env = os.environ.copy()
        env.update({
            "ONNX2OM_DATA": str(data),
            "ONNX2OM_WSL": '"%s" "%s"' % (sys.executable, HERE / "bin" / "fake_wsl.py"),
            "FAKE_WSL_STATE": str(state),
            "ONNX2OM_FAKE_VIRT": "1",
        })
        srv = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "--no-browser", "--port", str(PORT)],
                               cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        wait_http(BASE + "/api/env")
        envj = json.loads(urllib.request.urlopen(BASE + "/api/env", timeout=5).read().decode())["env"]
        print("1) 服务:", envj["version"])
        assert envj["version"] == "1.4.0"

        browser = subprocess.Popen([
            exe_browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--remote-debugging-port=%d" % DEBUG_PORT, "--user-data-dir=" + str(profile),
            "--window-size=1500,1300", "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ws_url = None
        for _ in range(60):
            try:
                pages = [t for t in http_json("http://127.0.0.1:%d/json" % DEBUG_PORT) if t.get("type") == "page"]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.25)
        assert ws_url, "无页面目标"
        ws = WS(ws_url)
        ws.call("Page.enable")
        ws.call("Runtime.enable")
        ws.call("DOM.enable")
        ws.call("Emulation.setDeviceMetricsOverride", {"width": 1500, "height": 1300, "deviceScaleFactor": 1, "mobile": False})
        ws.call("Page.addScriptToEvaluateOnNewDocument", {"source": (
            "window.__errors=[];"
            "window.addEventListener('error',function(e){window.__errors.push(String(e.message))});"
            "window.addEventListener('unhandledrejection',function(e){window.__errors.push('rej:'+String(e.reason))});"
        )})
        ws.call("Page.navigate", {"url": BASE + "/"})
        time.sleep(1.8)

        def js(expr, awaitp=False):
            r = ws.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": awaitp}, timeout=60)
            if "exceptionDetails" in r:
                raise RuntimeError("JS 异常: %s" % json.dumps(r["exceptionDetails"], ensure_ascii=False)[:500])
            return r.get("result", {}).get("value")

        def wait_for(expr, timeout=30, desc=""):
            end = time.time() + timeout
            last = None
            while time.time() < end:
                try:
                    v = js(expr)
                    last = v
                    if v:
                        return v
                except Exception as exc:
                    last = str(exc)
                time.sleep(0.25)
            raise TimeoutError("等待超时 %s (last=%r)" % (desc or expr, last))

        def set_file(selector, path):
            doc = ws.call("DOM.getDocument", {"depth": 1})
            node = ws.call("DOM.querySelector", {"nodeId": doc["root"]["nodeId"], "selector": selector})
            ws.call("DOM.setFileInputFiles", {"files": [str(path)], "nodeId": node["nodeId"]})

        def shot(name):
            r = ws.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
            p = shots / name
            p.write_bytes(base64.b64decode(r["data"]))
            print("   截图:", p)

        # 拦截自动下载（记录调用参数，不真的落盘）
        js("window.__dl=[]; window.triggerDownload=function(u,n){ window.__dl.push([u,n]); };")
        set_file("#fileInput", str(model))

        # 上传 → 自动降级 → 自动转换 → 自动下载 全部无需点击
        wait_for("document.querySelector('#statusBadge').classList.contains('success') && window.__dl.length >= 1", 60, "自动全流程")
        time.sleep(0.8)
        info = json.loads(js("JSON.stringify({"
            "opset:state.model.opset, file:state.model.file, uploadId:state.uploadId, resultJobId:state.resultJobId,"
            "packName:state.packName, autoDownload:state.autoDownload, dl:window.__dl,"
            "title:document.querySelector('#resultTitle').textContent,"
            "kv:(document.querySelector('#resultKv').textContent||'').slice(0,260),"
            "packHidden:document.querySelector('#downloadPackBtn').classList.contains('hidden'),"
            "packHref:document.querySelector('#downloadPackBtn').getAttribute('href'),"
            "fp16Hidden:document.querySelector('#fp16Btn').classList.contains('hidden'),"
            "deployHidden:document.querySelector('#deployBox').classList.contains('hidden'),"
            "packTipHidden:document.querySelector('#packTip').classList.contains('hidden'),"
            "btnText:document.querySelector('#convertBtnText').textContent,"
            "status:document.querySelector('#statusText').textContent"
            "})"))
        print("2) 自动流程:", json.dumps(info, ensure_ascii=False)[:520])
        assert info["opset"] == 13 and "_opset13" in info["file"], info
        assert info["title"] == "OM 模型已生成", info
        assert info["uploadId"] == info["resultJobId"], info
        assert info["packName"] == "best_om_labels.zip", info
        assert info["dl"][0][0] == "/api/job/%s/download?kind=pack" % info["resultJobId"], info["dl"]
        assert info["dl"][0][1] == "best_om_labels.zip" and info["autoDownload"] is False, info
        assert not info["packHidden"] and not info["fp16Hidden"] and not info["deployHidden"] and not info["packTipHidden"], info
        assert info["packHref"].endswith("/download?kind=pack"), info
        assert "lan" in info["kv"] and "best.labels.json" in info["kv"], info["kv"]
        assert info["btnText"] == "一键转换并下载称重包", info["btnText"]
        js("document.querySelector('#resultPanel').scrollIntoView({block:'start'})")
        time.sleep(0.4)
        shot("v14_result.png")
        print("   结果卡截图已存")

        # 3) 类别留空防呆：按钮禁用 + 标红提示；填回后恢复
        js("(function(){var x=document.querySelector('#labelsInput'); x.value=''; x.dispatchEvent(new Event('input',{bubbles:true}));})()")
        wait_for("document.querySelector('#convertBtn').disabled === true", 5, "类别留空禁用按钮")
        warn = js("document.querySelector('#cfgWarn').textContent || ''")
        print("3) 类别留空:", ("禁用按钮 OK | 提示: " + warn[:70]))
        assert "识别类别不能为空" in warn, warn
        js("(function(){var x=document.querySelector('#labelsInput'); x.value='lan,LV,TEI'; x.dispatchEvent(new Event('input',{bubbles:true}));})()")
        wait_for("document.querySelector('#convertBtn').disabled === false", 5, "填回类别恢复按钮")
        print("   填回类别后按钮恢复可用 OK")

        # 4) 「报 ACL dtype=0？一键转 FP16 版」
        n_before = js("window.__dl.length")
        js("document.querySelector('#fp16Btn').click()")
        wait_for("window.__dl.length > %d && document.querySelector('#statusBadge').classList.contains('success')" % n_before, 45, "FP16 重转")
        time.sleep(0.7)
        fp = json.loads(js("JSON.stringify({outType:document.querySelector('#outputType').value,"
            "cmd:document.querySelector('#cmdPreview').textContent, dl:window.__dl[window.__dl.length-1],"
            "fp16Hidden:document.querySelector('#fp16Btn').classList.contains('hidden'),"
            "packHidden:document.querySelector('#downloadPackBtn').classList.contains('hidden'),"
            "deployHidden:document.querySelector('#deployBox').classList.contains('hidden'),"
            "outTouched:document.querySelector('#outputType').value})"))
        print("4) FP16 重转:", fp["outType"], "| 命令含 --output_type=FP16:", "--output_type=FP16" in fp["cmd"], "| 再次自动下载:", fp["dl"][1])
        assert fp["outType"] == "FP16" and "--output_type=FP16" in fp["cmd"], fp
        assert fp["dl"][0].endswith("kind=pack") and fp["dl"][1] == "best_om_labels.zip", fp["dl"]
        assert not fp["fp16Hidden"] and not fp["packHidden"] and not fp["deployHidden"], fp

        # 5) 一键传到称重机：指向本机未开的 22 端口 → 离线提示 U 盘
        js("(function(){var x=document.querySelector('#devHost'); x.value='127.0.0.1'; x.dispatchEvent(new Event('input',{bubbles:true}));})()")
        js("document.querySelector('#deployBox').scrollIntoView({block:'center'})")
        js("document.querySelector('#deployBtn').click()")
        wait_for("!document.querySelector('#deployProbe').classList.contains('hidden') && "
                 "document.querySelector('#deployBtn').disabled === false && "
                 "(document.querySelector('#deployProbe').textContent||'').length > 5", 25, "部署结果")
        time.sleep(0.4)
        dep = json.loads(js("JSON.stringify({probe:document.querySelector('#deployProbe').textContent,"
            "okCls:document.querySelector('#deployProbe').classList.contains('ok'),"
            "btn:document.querySelector('#deployBtn').textContent, toast:document.querySelector('#toast').textContent})"))
        print("5) 部署离线设备:", dep["probe"][:110], "| toast:", dep["toast"][:50])
        assert ("U 盘" in dep["probe"] and "best_om_labels.zip" in dep["probe"]) or "U 盘" in dep["toast"], dep
        assert dep["okCls"] is False and dep["btn"] == "传到称重机桌面并解压", dep
        js("document.querySelector('#resultPanel').scrollIntoView({block:'start'})")
        time.sleep(0.3)
        shot("v14_deploy_fail.png")

        # 6) v1.4.0 报错粘贴诊断面板：快捷芯片 / 修复按钮全部真点一遍
        js("window.__copied=''; try { Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:function(t){window.__copied=String(t); return Promise.resolve();}}}); } catch(e) {}")
        panel = json.loads(js("JSON.stringify({hidden:document.querySelector('#errPanel').classList.contains('hidden'),"
            "chips:document.querySelectorAll('#errChips .chip-btn').length})"))
        assert panel["hidden"] is False and panel["chips"] >= 5, panel
        js("document.querySelector('#errPanel').scrollIntoView({block:'start'})")
        time.sleep(0.3)
        shot("v14_err_panel.png")
        print("6) 诊断面板可见:", panel)

        def diagnose(text, expect_title):
            js("(function(){var x=document.querySelector('#errInput'); x.value=%s; x.dispatchEvent(new Event('input',{bubbles:true}));})()" % json.dumps(text))
            js("document.querySelector('#errDiagBtn').click()")
            wait_for("!document.querySelector('#errDiagBox').classList.contains('hidden') && "
                     "(document.querySelector('#errDiagBox .diag-title')||{textContent:''}).textContent.indexOf(%s) >= 0"
                     % json.dumps(expect_title), 15, "诊断 " + expect_title)
            return json.loads(js("JSON.stringify({title:document.querySelector('#errDiagBox .diag-title').textContent,"
                "acts:Array.from(document.querySelectorAll('#errDiagBox .diag-actions button')).map(function(b){return b.getAttribute('data-action')}),"
                "steps:document.querySelectorAll('#errDiagBox .diag-steps li').length})"))

        def click_action(sel, aid):
            q = json.dumps('%s [data-action="%s"]' % (sel, aid))
            js("(function(){var b=document.querySelector(%s); if(!b) throw new Error('missing action %s'); b.click();})()" % (q, aid))

        def wait_reconvert(n0, desc):
            wait_for("window.__dl.length > %d && document.querySelector('#statusBadge').classList.contains('success')" % n0, 45, desc)
            time.sleep(0.6)

        # 6a) 输入 shape 报错 → 「按模型输入重置 shape 并重试」
        js("(function(){var x=document.querySelector('.io-item[data-name] .shape-input'); x.value='1,3,224,224'; x.dispatchEvent(new Event('input',{bubbles:true}));})()")
        time.sleep(0.3)
        d1 = diagnose("[ERROR] E19014: Input shape 1,3,640,640 is invalid for input images", "输入 shape")
        assert "fix_shape" in d1["acts"] and "retry" in d1["acts"], d1
        n0 = js("window.__dl.length")
        click_action("#errDiagBox", "fix_shape")
        wait_reconvert(n0, "fix_shape 重转")
        shape_now = js("document.querySelector('.io-item[data-name] .shape-input').value")
        print("7) fix_shape:", d1["title"][:30], "| actions", d1["acts"], "| shape 恢复:", shape_now)
        assert shape_now == "1,3,640,640", shape_now

        # 6b) 称重机 output 张量不兼容 → 「改 FP16 输出并重转」
        d2 = diagnose("沿用原模型 · OM 的 output 张量不兼容: (1, 7, 8400), ACL dtype=0", "output 张量不兼容")
        for aid in ("fp16_output", "download_pack", "copy_deploy_guide", "copy_diag"):
            assert aid in d2["acts"], (aid, d2["acts"])
        n0 = js("window.__dl.length")
        click_action("#errDiagBox", "fp16_output")
        wait_reconvert(n0, "诊断按钮 fp16_output 重转")
        after_fp16 = json.loads(js("JSON.stringify({t:document.querySelector('#outputType').value, cmd:document.querySelector('#cmdPreview').textContent})"))
        assert after_fp16["t"] == "FP16" and "--output_type=FP16" in after_fp16["cmd"], after_fp16
        print("8) 设备报错→FP16 按钮:", d2["title"][:34], "| 重转成功, outputType=FP16")

        # 6c) 复制排查说明 / 复制上板步骤
        click_action("#errDiagBox", "copy_diag")
        time.sleep(0.3)
        cp1 = js("window.__copied")
        toast1 = js("document.querySelector('#toast').textContent")
        assert "【" in cp1 and "原因" in cp1 and "排查说明已复制" in toast1, (str(cp1)[:60], toast1)
        click_action("#errDiagBox", "copy_deploy_guide")
        time.sleep(0.3)
        cp2 = js("window.__copied")
        toast2 = js("document.querySelector('#toast').textContent")
        assert "上板步骤已复制" in toast2 and ("HwHiAiUser" in cp2 or "Desktop" in cp2 or "best.om" in cp2), (str(cp2)[:80], toast2)
        print("9) 复制按钮: 排查说明", len(cp1), "字 | 上板步骤", len(cp2), "字")

        # 6d) 快捷芯片「称重机连不上」→ 下载称重包按钮
        js("document.querySelector('#errChips .chip-btn[data-err*=\"SSH\"]').click()")
        wait_for("(document.querySelector('#errDiagBox .diag-title')||{textContent:''}).textContent.indexOf('连不上') >= 0", 15, "芯片-连不上")
        d3 = json.loads(js("JSON.stringify({title:document.querySelector('#errDiagBox .diag-title').textContent,"
            "acts:Array.from(document.querySelectorAll('#errDiagBox .diag-actions button')).map(function(b){return b.getAttribute('data-action')}),"
            "input:document.querySelector('#errInput').value})"))
        assert "download_pack" in d3["acts"] and "SSH" in d3["input"], d3
        n0 = js("window.__dl.length")
        click_action("#errDiagBox", "download_pack")
        time.sleep(0.5)
        assert js("window.__dl.length") == n0 + 1, js("window.__dl")
        dl3 = js("window.__dl[window.__dl.length-1]")
        assert "kind=pack" in dl3[0] and dl3[1] == "best_om_labels.zip", dl3
        print("10) 快捷芯片→连不上→下载称重包:", d3["title"][:30], "|", dl3[1])

        # 6e) 输入数据类型报错 → 「取消 FP16 输入并重试」
        js("(function(){var x=document.querySelector('.fp16 input'); if(!x.checked){x.checked=true; x.dispatchEvent(new Event('change',{bubbles:true}));}})()")
        time.sleep(0.3)
        d4 = diagnose("Check input data type failed: input images expects FP16, got FP32", "数据类型")
        assert "no_fp16" in d4["acts"] and "fp32_output" in d4["acts"], d4
        n0 = js("window.__dl.length")
        click_action("#errDiagBox", "no_fp16")
        wait_reconvert(n0, "no_fp16 重转")
        cb_now = js("document.querySelector('.fp16 input').checked")
        assert cb_now is False, cb_now
        print("11) 输入类型报错→取消 FP16:", d4["title"][:26], "| checkbox 已取消")

        # 6f) 动态参数报错 → 「清空动态参数并重试」
        js("(function(){var x=document.querySelector('#dynBatch'); x.value='2'; x.dispatchEvent(new Event('input',{bubbles:true}));})()")
        time.sleep(0.25)
        d5 = diagnose("dynamic_dims is not supported by this model", "动态")
        assert "clear_dyn" in d5["acts"] and "fix_shape" in d5["acts"], d5
        n0 = js("window.__dl.length")
        click_action("#errDiagBox", "clear_dyn")
        wait_reconvert(n0, "clear_dyn 重转")
        assert js("document.querySelector('#dynBatch').value") == "", "dynBatch 未清空"
        print("12) 动态参数报错→清空重转:", d5["title"][:24])

        # 6g) 未命中任何规则的文本也给通用按钮
        d6 = diagnose("foo bar totally unknown failure", "失败")
        for aid in ("retry", "fix_shape", "copy_diag", "download_pack", "export"):
            assert aid in d6["acts"], (aid, d6["acts"])
        js("document.querySelector('#errPanel').scrollIntoView({block:'start'})")
        time.sleep(0.3)
        shot("v14_err_diag.png")
        print("13) 未知报错兜底按钮:", d6["acts"])

        errs = js("window.__errors || []")
        assert not errs, errs
        print("6) 页面 JS 错误: 无")
        ok = True
        print("CDP v1.4.0 UI OK")
        return 0
    finally:
        for pr in (srv, browser):
            if pr is not None:
                try:
                    subprocess.run(["taskkill", "/PID", str(pr.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=10)
                except Exception:
                    pass
        time.sleep(0.4)
        subprocess.run(["cmd", "/c", "rmdir", str(data / "downloads")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
