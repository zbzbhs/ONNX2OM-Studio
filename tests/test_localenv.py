"""localenv 单元测试：诊断 / 断点续传下载 / 一键配置状态机（含重启与 BIOS 分支）/ WSL 内转换。

全部离线运行：用本地 HTTP 服务模拟 OBS 下载，用 tests/bin/fake_wsl.py 模拟 wsl.exe
（通过环境变量 ONNX2OM_WSL="<python> <fake_wsl.py>" 注入），不会改动真实系统。
"""
import hashlib
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="onnx2om_localenv_"))
STATE_FILE = TMP / "fake_wsl_state.json"
os.environ["FAKE_WSL_STATE"] = str(STATE_FILE)
os.environ["ONNX2OM_WSL"] = '"%s" "%s"' % (sys.executable, HERE / "bin" / "fake_wsl.py")

from o2o import atc, localenv, runner  # noqa: E402

# ---------------------------------------------------------------- fake HTTP server
FILES = {
    "rootfs.tgz": b"R" * 20000,
    "toolkit.run": b"T" * 30000,
    "kernels-310b.run": b"B" * 15000,
    "kernels-310p.run": b"P" * 16000,
    "kernels-910b.run": b"N" * 17000,
    "data.bin": bytes(range(256)) * 200,
}


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        name = self.path.lstrip("/").split("?")[0]
        data = FILES.get(name)
        if data is None:
            self.send_response(404)
            self.end_headers()
            return
        rng = self.headers.get("Range") or ""
        start = 0
        if rng.startswith("bytes="):
            try:
                start = int(rng.split("=", 1)[1].split("-")[0] or 0)
            except ValueError:
                start = 0
        total = len(data)
        if start >= total:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % total)
            self.end_headers()
            return
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(total - start))
        if start:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, total - 1, total))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self.wfile.write(data[start:])


_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % _srv.server_address[1]


def fake_packages():
    files = {
        "rootfs": "rootfs.tgz",
        "toolkit": "toolkit.run",
        "310b": "kernels-310b.run",
        "310p": "kernels-310p.run",
        "910b": "kernels-910b.run",
    }
    names = {
        "rootfs": "Ubuntu 22.04 WSL 镜像",
        "toolkit": "CANN Toolkit 8.3.RC1",
        "310b": "310B 算子包", "310p": "310P 算子包", "910b": "910B 算子包",
    }
    out = {}
    for key, fn in files.items():
        out[key] = {
            "key": key, "label": names[key], "file": fn, "url": BASE + "/" + fn,
            "size": len(FILES[fn]), "required": key in ("rootfs", "toolkit"),
        }
    return out


localenv.packages = fake_packages

GOOD_VIRT = {"hypervisor": True, "firmware": True, "model": "FAKE", "ok": True}
BIOS_VIRT = {"hypervisor": False, "firmware": False, "model": "FAKE", "ok": False}
localenv.virt_info = lambda force=False: dict(GOOD_VIRT)


def set_wsl(**kw):
    STATE_FILE.write_text(json.dumps(kw, ensure_ascii=False), encoding="utf-8")


def fake_state():
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def wait_setup(timeout=30):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        snap = localenv.setup_snapshot(0)
        last = snap
        if snap["status"] not in ("queued", "running"):
            return snap
        time.sleep(0.1)
    raise TimeoutError("setup timeout: %r" % (last,))


def wait_job(job, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if job["status"] in ("success", "failed"):
            return job
        time.sleep(0.1)
    raise TimeoutError("job timeout: %s" % job["status"])


# ================================================================ 1. 纯函数
assert localenv.win_to_wsl_path(r"D:\WorkBuddy  file\a.onnx") == "/mnt/d/WorkBuddy  file/a.onnx"
assert localenv.win_to_wsl_path("C:/x/y") == "/mnt/c/x/y"
assert localenv.family_of_soc("Ascend310B4") == "310b"
assert localenv.family_of_soc("Ascend310P3") == "310p"
assert localenv.family_of_soc("Ascend910B2") == "910b"
assert localenv.family_of_soc("") == "310b"
assert localenv.human_bytes(2438325381).startswith("2.27")
print("[1] pure helpers ok")

# ================================================================ 2. 断点续传下载
dl_tmp = TMP / "dl"
dl_tmp.mkdir()
data = FILES["data.bin"]

dest = dl_tmp / "full.bin"
progress = []
localenv.download_file(BASE + "/data.bin", dest, expected=len(data), on_progress=lambda *a: progress.append(a))
assert dest.read_bytes() == data and progress, "full download failed"

dest2 = dl_tmp / "resume.bin"
dest2.write_bytes(data[:1234])
localenv.download_file(BASE + "/data.bin", dest2, expected=len(data))
assert dest2.read_bytes() == data, "resume download mismatch"

try:
    localenv.download_file(BASE + "/data.bin", dl_tmp / "bad.bin", expected=len(data) + 123, retries=1)
    raise AssertionError("expected DownloadError for size mismatch")
except localenv.DownloadError:
    pass

try:
    localenv.download_file(BASE + "/missing.bin", dl_tmp / "missing.bin", retries=1)
    raise AssertionError("expected DownloadError for 404")
except localenv.DownloadError:
    pass
print("[2] download_file resume/range/error ok")

# ================================================================ 3. 假 wsl 探测：已就绪环境
localenv.init(TMP / "root")
localenv.ROOT = TMP / "root"
localenv.distro_dir().mkdir(parents=True, exist_ok=True)
set_wsl(wsl_ok=True, distros=[localenv.DISTRO], atc_ok=True)
d = localenv.diagnose()
assert d["wsl_ok"] and d["distro_exists"] and d["cann_ok"] and d["ready"], d
assert d["next_action"] == "ready", d["next_action"]
assert d["atc"].endswith("/bin/atc") and d["kernels_installed"] == []
assert localenv.ready_for_use(), "state file not synced"
pkg = {p["key"]: p for p in d["packages"]}
assert pkg["rootfs"]["cached"] is False and pkg["toolkit"]["size_human"] == "29.30 KB", pkg["toolkit"]
print("[3] diagnose ready ok:", d["atc"], "| wsl", d["wsl_version"][:24])

# ================================================================ 4. WSL 内转换（run_convert）
jd = TMP / "conv_job"
jd.mkdir()
(jd / "convert.sh").write_text("#!/bin/bash\necho fake atc run\n", encoding="utf-8")
lines = []
rc = localenv.run_convert(jd, "job-test-001", lambda l: lines.append(l))
assert rc == 0, (rc, lines)
assert (jd / "best.om").read_bytes() == b"FAKE-OM-job-test-001"
assert "fake atc: compiling job-test-001" in (jd / "atc.log").read_text(encoding="utf-8")
assert any("fake workdir" in l for l in lines), lines
print("[4] run_convert (fake WSL) ok:", lines[0][:90])

# ================================================================ 5. 全自动配置流程（从零开始，310P）
set_wsl(wsl_ok=False, distros=[], atc_ok=False)
state_file = localenv.state_file()
if state_file.exists():
    state_file.unlink()
dl_dir = localenv.downloads_dir()
shutil.rmtree(dl_dir, ignore_errors=True)
dl_dir.mkdir(parents=True, exist_ok=True)
ddir = localenv.distro_dir()
shutil.rmtree(ddir, ignore_errors=True)
localenv._SETUP["status"] = "idle"

boot_calls = []


def stub_bootstrap_ok():
    boot_calls.append(1)
    st = fake_state()
    st["wsl_ok"] = True
    STATE_FILE.write_text(json.dumps(st), encoding="utf-8")
    localenv._log("[ONNX2OM] (stub) bootstrap enabled WSL2")
    return {"ok": True, "reboot_required": False}


localenv._run_bootstrap = stub_bootstrap_ok
d = localenv.diagnose()
assert not d["wsl_ok"] and d["next_action"] == "wsl", d["next_action"]

snap = localenv.start_setup({"soc_version": "Ascend310P3"})
assert snap["status"] in ("queued", "running")
snap = wait_setup()
assert snap["status"] == "success", (snap["status"], snap["error"], snap["logs"][-8:])
assert all(s["status"] in ("done", "skipped") for s in snap["steps"]), snap["steps"]
st = json.loads(state_file.read_text(encoding="utf-8"))
assert st["installed"] and st["cann_version"] == localenv.CANN_VERSION and st["kernels"] == ["310p"], st
fs = fake_state()
assert fs["imports"] == 1 and fs["kernels_ok"] == ["310p"] and boot_calls == [1], fs
assert (dl_dir / "rootfs.tgz").stat().st_size == len(FILES["rootfs.tgz"])
assert (dl_dir / "kernels-310p.run").stat().st_size == len(FILES["kernels-310p.run"])
assert ddir.is_dir() and localenv.ready_for_use() is True
qs = localenv.quick_status()
assert qs["ready"] and qs["kernels"] == ["310p"] and qs["atc"].endswith("/bin/atc"), qs
d = localenv.diagnose()
assert d["ready"] and d["next_action"] == "ready" and d["kernels_installed"] == ["310p"], d
print("[5] full setup flow ok: steps=%s" % [s["status"] for s in snap["steps"]])

# ================================================================ 6. 本机 WSL 转换（runner 集成）
runner.init(str(TMP / "root"))
jid, target, stored = runner.begin_upload("tiny.onnx")
target.write_bytes((HERE / "tiny.onnx").read_bytes())
job = runner.finish_upload(jid, stored, target, "tiny.onnx")
job = runner.start_convert(jid, {"soc_version": "Ascend310B4", "output_name": "best", "mode": "local",
                                 "inputs": [{"name": "images", "shape": "1,3,640,640", "fp16": False}],
                                 "aipp": {"enabled": False}})
job = wait_job(job)
assert job["status"] == "success", (job["status"], job["error"], job["logs"][-8:])
assert job["result"]["mode"] == "local_wsl", job["result"]
assert Path(job["result"]["om"]["path"]).read_bytes().startswith(b"FAKE-OM-")
assert any("本机 WSL" in l for l in job["logs"]), job["logs"][:4]
print("[6] runner local mode via WSL ok:", job["result"]["om"]["name"], job["result"]["om"]["path"])

# ================================================================ 7. 重启分支
set_wsl(wsl_ok=False, distros=[], atc_ok=False)
if state_file.exists():
    state_file.unlink()
localenv.virt_info = lambda force=False: dict(GOOD_VIRT)
localenv._run_bootstrap = lambda: {"ok": False, "reboot_required": True, "errors": []}
localenv._SETUP["status"] = "idle"
snap = localenv.start_setup({"family": "310b"})
snap = wait_setup()
assert snap["status"] == "reboot_required" and snap["reboot_required"] is True, snap
st = json.loads(state_file.read_text(encoding="utf-8"))
assert st.get("reboot_required") is True
d = localenv.diagnose()
assert d["next_action"] == "reboot" and d["reboot_required"], d["next_action"]
print("[7] reboot branch ok")

# ================================================================ 8. BIOS 未开启分支
set_wsl(wsl_ok=False, distros=[], atc_ok=False)
state_file.unlink(missing_ok=True)
localenv.virt_info = lambda force=False: dict(BIOS_VIRT)
localenv._SETUP["status"] = "idle"
snap = localenv.start_setup({"family": "310b"})
snap = wait_setup()
assert snap["status"] == "failed" and "BIOS" in snap["error"], snap
d = localenv.diagnose()
assert d["next_action"] == "bios", d["next_action"]
assert "VT" in d["bios_tip"] and "F2" in d["bios_tip"]
print("[8] bios branch ok")

# ================================================================ 9. 安装失败分支
localenv.virt_info = lambda force=False: dict(GOOD_VIRT)
set_wsl(wsl_ok=True, distros=[], atc_ok=False)
state_file.unlink(missing_ok=True)
localenv._run_bootstrap = stub_bootstrap_ok
shutil.rmtree(ddir, ignore_errors=True)
for f in dl_dir.glob("*.run"):
    f.unlink()
snap = localenv.start_setup({"family": "310b"})
snap = wait_setup()
assert snap["status"] == "success", (snap["status"], snap["error"])  # 已缓存 rootfs，应能成功
# 再测 install 失败：清空状态并让假 wsl 安装返回非 0
state_file.unlink(missing_ok=True)
shutil.rmtree(ddir, ignore_errors=True)
set_wsl(wsl_ok=True, distros=[], atc_ok=False, install_rc=7)
localenv._SETUP["status"] = "idle"
snap = localenv.start_setup({"family": "310b"})
snap = wait_setup()
assert snap["status"] == "failed" and "退出码 7" in snap["error"], snap
failed_steps = [s["key"] for s in snap["steps"] if s["status"] == "failed"]
assert failed_steps == ["install"], snap["steps"]
print("[9] cached-reuse + install failure branch ok")

# ================================================================ 10. 安装脚本静态断言
sh_txt = (ROOT / "scripts" / "install_cann.sh").read_text(encoding="utf-8")
# CANN 的 .run 安装器非交互（无 tty）时不加 --quiet 会打印 EULA 后以退出码 1 结束（实测踩过）
assert "bash \"$TK\" --quiet --install --whitelist=atc </dev/null" in sh_txt, "toolkit 安装必须带 --quiet 并重定向 stdin"
assert "bash \"$KN\" --quiet --install --type=toolkit </dev/null" in sh_txt
assert localenv._squash("Verifying archive integrity...     0%     0%     0%     0%     0% 100%") == "Verifying archive integrity... …"
# 本机安装器（makeself）头里必须真的有 --quiet 选项
head = (localenv.downloads_dir() / "Ascend-cann-toolkit_8.3.RC1_linux-x86_64.run")
if head.is_file():
    with open(head, "rb") as fh:
        hdr = fh.read(400000).replace(b"\x00", b"").decode("latin-1", "ignore")
    assert "--quiet | -q" in hdr and "accepting the EULA" in hdr, "安装器应支持 --quiet 并视为接受 EULA"
# 换行符：.sh 带 CRLF 时 bash 会报 $'\r': command not found（v1.2.2 真实踩过）
assert b"\r" not in (ROOT / "scripts" / "install_cann.sh").read_bytes(), "install_cann.sh 必须 LF 换行"
import tempfile as _tf
_orig_rd = localenv._resource_dir
_rd = Path(_tf.mkdtemp(prefix="onnx2om_rd_"))
(_rd / "scripts").mkdir()
(_rd / "scripts" / "install_cann.sh").write_bytes(b"#!/usr/bin/env bash\r\necho hi\r\n")
try:
    localenv._resource_dir = lambda: _rd
    assert localenv.script_bytes("install_cann.sh") == b"#!/usr/bin/env bash\necho hi\n"
    _d = Path(_tf.mkdtemp(prefix="onnx2om_init_"))
    localenv.init(_d)
    assert (b"\r" not in (_d / "bootstrap" / "install_cann.sh").read_bytes())
    shutil.rmtree(_d, ignore_errors=True)
finally:
    localenv._resource_dir = _orig_rd
    shutil.rmtree(_rd, ignore_errors=True)
# 探测脚本必须走文件方式（v1.2.3）：脚本存在、LF 换行、不含双引号以外的坑由 bash -n 保证
_pb = (ROOT / "scripts" / "probe_cann.sh").read_bytes()
assert b"\r" not in _pb and b"ONNX2OM_ATC=" in _pb and b"ONNX2OM_KERNELS=" in _pb
# probe_cann 走脚本文件（命令里是 bash <路径>，不含 -c 引号串）；顺便验证 kernels 识别
set_wsl(wsl_ok=True, distros=["ONNX2OM-Ubuntu"], atc_ok=True, kernels_ok=["310b"])
_p = localenv.probe_cann()
assert _p["ok"] and _p["atc"].endswith("/bin/atc"), _p
assert _p["kernels"] == ["310b"], _p
assert (localenv.bootstrap_dir() / "probe_cann.sh").is_file()
# v1.2.5：WSL 里的安装/转换/回拷脚本一律落盘执行（wsl … -- bash /mnt/.../wsl/run/<文件>.sh），
# 不再把脚本文本塞进 `bash -c`（WSL 3.x 实测会把含 $ ; || 的脚本弄坏：零输出 + 127）
_cap = []
_orig_stream = localenv._stream_wsl
localenv._stream_wsl = lambda args, cb, timeout=3600: (_cap.append(args), 0)[1]
try:
    _jd = TMP / "script_probe_job"
    _jd.mkdir(exist_ok=True)
    localenv.run_convert(_jd, "job-127", lambda l: None)
finally:
    localenv._stream_wsl = _orig_stream
assert len(_cap) == 2, _cap


def _win_from_wsl(p):
    assert p.startswith("/mnt/") and p[6] == "/", p
    return Path(p[5].upper() + ":/" + p[7:])


for _args in _cap:
    assert len(_args) == 7 and _args[:6] == ["-d", localenv.DISTRO, "-u", "root", "--", "bash"], _args[:6]
    _f = _win_from_wsl(_args[6])
    assert _f.is_file() and _f.parent == localenv.wsl_root() / "run", _f
    _txt = _f.read_text(encoding="utf-8")
    assert "\r" not in _txt and '"' not in _txt, _txt
_run_txt = _win_from_wsl(_cap[0][6]).read_text(encoding="utf-8")
_col_txt = _win_from_wsl(_cap[1][6]).read_text(encoding="utf-8")
assert "bash convert.sh" in _run_txt and "cp -a " in _run_txt and "rm -rf $W" in _run_txt
# v1.2.6：包装脚本带 set -u 时，source CANN set_env.sh（引用未定义的 $LD_LIBRARY_PATH）会让非交互 bash 直接退出
assert "then set +u; . " in _run_txt and "; set -u; fi" in _run_txt, _run_txt
# v1.2.7：无 NPU 驱动时 atc.bin 缺 libascend_hal.so → 追加 runtime/lib64/stub；并限制 TBE 并发编译防 8GB WSL OOM(137)
assert "runtime/lib64/stub" in _run_txt and "libascend_hal.so" in _run_txt, _run_txt
assert "TE_PARALLEL_COMPILER=1" in _run_txt and "MAX_COMPILE_CORE_NUMBER=1" in _run_txt, _run_txt
assert "atc.log" in _col_txt and "cp -f $W/*.om" in _col_txt
assert "bash -c" not in _run_txt
print("[10] install_cann.sh --quiet / LF 换行归一 / probe_cann.sh / 转换脚本落盘执行 / log squash ok")

print("\nALL LOCALENV TESTS PASSED  (tmp: %s)" % TMP)
_srv.shutdown()
