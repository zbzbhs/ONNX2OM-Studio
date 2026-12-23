"""端到端 API 冒烟测试：上传 → 预览 → 导出包 → 本机(缺 atc) → 下载。需先启动 app.py。"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
MODEL = sys.argv[2] if len(sys.argv) > 2 else "tests/tiny.onnx"


def call(method, path, data=None, headers=None, raw=False):
    headers = headers or {}
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            return r.status, (body if raw else json.loads(body.decode("utf-8"))), dict(r.headers)
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body.decode("utf-8")), dict(e.headers)
        except ValueError:
            return e.code, body, dict(e.headers)


def jpost(path, obj):
    return call("POST", path, json.dumps(obj).encode("utf-8"), {"Content-Type": "application/json"})


def wait(job_id, timeout=20):
    logs, total, t0 = [], 0, time.time()
    while time.time() - t0 < timeout:
        st, r, _ = call("GET", "/api/job/%s?since=%d" % (job_id, total))
        assert st == 200, r
        job = r["job"]
        logs += job["logs"]
        total = job["log_total"]
        if job["status"] in ("success", "failed"):
            return job, logs
        time.sleep(0.15)
    raise TimeoutError("job timeout")


# 1. 上传
with open(MODEL, "rb") as fh:
    body = fh.read()
st, r, _ = call("POST", "/api/upload?name=" + urllib.parse.quote("测试 模型 best.onnx"), body, {"Content-Type": "application/octet-stream"})
assert st == 200 and r["ok"], (st, r)
job_id = r["job_id"]
m = r["model"]
print("[1] upload ok:", job_id, m["file"], m["size_human"], "inputs:", [(i["name"], i["shape"], i["dtype"]) for i in m["inputs"]], "opset", m["opset"])

# 2. 预览（比赛预设 + 手动类别名 + AIPP）
params = {
    "preset": "hebei2026", "labels": "apple,pear,banana",
    "soc_version": "Ascend310B1", "output_name": "best", "precision_mode": "",
    "input_format": "NCHW", "inputs": [{"name": "images", "shape": "1,3,640,640", "fp16": False}],
    "log_level": "error", "mode": "export",
    "aipp": {"enabled": True, "format": "YUV420SP_U8", "src_width": 1280, "src_height": 720},
}
st, r, _ = jpost("/api/preview", {"job_id": job_id, "params": params})
assert st == 200 and r["ok"], (st, r)
print("[2] preview cmd:", r["preview"]["command"])
print("    warnings:", r["preview"]["warnings"])
assert "aipp.cfg" in r["preview"]["command"] and "crop_size_w : 640" in r["preview"]["aipp_cfg"]
assert "Ascend310B1" in r["preview"]["command"] and "--input_format=NCHW" in r["preview"]["command"]
pv0 = r["preview"]
assert pv0["labels"]["name"] == "best.labels.json" and pv0["labels"]["classes"] == ["apple", "pear", "banana"], pv0["labels"]
assert "模型设置" in pv0["board_guide"] and "best.labels.json" in pv0["board_guide"]
print("    labels:", pv0["labels"], "| board_guide:", pv0["board_guide"].splitlines()[0])

# 2.1 环境里带比赛预设；诊断接口可用
st, r, _ = call("GET", "/api/env")
assert st == 200 and any(p["id"] == "hebei2026" and p["soc_version"] == "Ascend310B1" for p in r["env"]["presets"])
assert r["env"]["default_preset"] == "hebei2026" and tuple(int(x) for x in r["env"]["version"].split(".")[:2]) >= (1, 2), r["env"]["version"]
st, r, _ = jpost("/api/diagnose", {"text": "[ERROR] E19015: size 0 is out of valid range(0, 2147483647)", "context": "convert"})
assert st == 200 and r["diag"]["id"] == "empty_or_name_mismatch" and r["text"].startswith("【"), r
st, r, _ = jpost("/api/diagnose", {"text": "0x80370102 virtualization", "context": "setup"})
assert st == 200 and r["diag"]["id"] == "virt_disabled", r["diag"]
print("    /api/diagnose ok:", r["text"].splitlines()[0])

# 3. 错误预览（AIPP + FP16）
bad = json.loads(json.dumps(params)); bad["inputs"][0]["fp16"] = True
st, r, _ = jpost("/api/preview", {"job_id": job_id, "params": bad})
assert st == 400 and "互斥" in r["error"], (st, r)
print("[3] conflict rejected:", r["error"])

# 4. 导出离线包
st, r, _ = jpost("/api/convert", {"job_id": job_id, "params": params})
assert st == 200 and r["ok"], (st, r)
job, logs = wait(job_id)
print("[4] export status:", job["status"], "| logs:", len(logs))
assert job["status"] == "success" and job["result"]["zip"], job
zip_info = job["result"]["zip"]
print("    zip:", zip_info["path"], zip_info["size_human"])

st, zbytes, headers = call("GET", "/api/job/%s/download?kind=zip" % job_id, raw=True)
assert st == 200, st
out_zip = "tests/out_export.zip"
open(out_zip, "wb").write(zbytes)
print("    downloaded zip bytes:", len(zbytes), headers.get("Content-Disposition", "")[:80])

# 5. 导出包内容校验
import zipfile
with zipfile.ZipFile(out_zip) as zf:
    names = zf.namelist()
    print("    zip entries:", names)
    assert set(names) >= {"best.onnx", "convert.sh", "aipp.cfg", "README.txt", "best.labels.json"}, names
    sh = zf.read("convert.sh").decode("utf-8")
    assert "aipp.cfg" in sh and "Ascend310B1" in sh
    assert json.loads(zf.read("best.labels.json").decode("utf-8")) == ["apple", "pear", "banana"]
    readme = zf.read("README.txt").decode("utf-8-sig")
    assert "模型设置" in readme and "商品管理" in readme and "best.labels.json" in readme
    open("tests/_export_convert.sh", "w", newline="\n").write(sh)
    print("    README head:", readme.splitlines()[0])
    print("    README has 上板步骤 / 类别文件说明: ok")

# 5.1 结果卡数据 & 类别文件下载
assert job["result"]["labels"]["name"] == "best.labels.json" and job["result"]["labels"]["count"] == 3, job["result"]
assert "模型设置" in job["result"]["deploy"]
st, lbytes, lhdr = call("GET", "/api/job/%s/download?kind=labels" % job_id, raw=True)
assert st == 200 and json.loads(lbytes.decode("utf-8")) == ["apple", "pear", "banana"], (st, lbytes[:80])
st, rbytes, _ = call("GET", "/api/job/%s/raw?name=best.labels.json" % job_id, raw=True)
assert st == 200 and json.loads(rbytes.decode("utf-8")) == ["apple", "pear", "banana"]
st, gbytes, _ = call("GET", "/api/job/%s/raw?name=deploy_guide.txt" % job_id, raw=True)
assert st == 200 and "启智01" in gbytes.decode("utf-8")
st, ebytes, _ = call("GET", "/api/job/%s/raw?name=../meta.json" % job_id, raw=True)
assert st == 403 or st == 404, st
print("[5.1] labels download / raw / deploy guide ok")

# 6. 本机模式：本机无 atc，应明确失败且日志可读；失败应带自动诊断
p_local = dict(params); p_local["mode"] = "local"; p_local["aipp"] = {"enabled": False}
st, r, _ = jpost("/api/convert", {"job_id": job_id, "params": p_local})
assert st == 200, (st, r)
job, logs = wait(job_id)
print("[6] local status:", job["status"], "| error:", job["error"][:60], "| logs:", len(logs))
assert job["status"] == "failed" and "atc" in job["error"]
assert job["diag"] and job["diag"]["steps"], job.get("diag")
print("    failure diag:", job["diag"]["title"], "| actions:", [a["id"] for a in job["diag"]["actions"]])

# 7. 上传非 ONNX 应被拒绝且不残留目录
st, r, _ = call("POST", "/api/upload?name=bad.onnx", b"not an onnx model", {"Content-Type": "application/octet-stream"})
print("[7] bad upload:", st, r.get("error"))
assert st == 400 and r["ok"] is False

# 8. 参数校验
bad2 = json.loads(json.dumps(params)); bad2["inputs"][0]["shape"] = "1,3,abc,640"; bad2["mode"] = "export"
st, r, _ = jpost("/api/preview", {"job_id": job_id, "params": bad2})
print("[8] bad shape:", st, r["error"])
assert st == 400

# 9. 历史 & 静态资源
st, r, _ = call("GET", "/api/history")
print("[9] history items:", len(r["items"]), r["items"][0]["file"], r["items"][0]["status"])
for path in ("/", "/static/style.css", "/static/app.js"):
    st, body, hdr = call("GET", path, raw=True)
    assert st == 200 and len(body) > 100, (path, st)
print("    static assets ok")
print("\nALL API TESTS PASSED")
