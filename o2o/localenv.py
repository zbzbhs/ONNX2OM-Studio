"""本机一键环境：WSL2 + Ubuntu 22.04（专用发行版）+ CANN 8.3.RC1（ATC）。

只在 Windows 上生效。核心思路：
  - ONNX → OM 必须用 Linux 版 CANN 的 atc，Windows 原生没有。
  - 在 Windows 11 上用「专用 WSL2 发行版」跑 atc，用户不需要手动装 Linux / Docker。
  - 缺什么自动下什么：Ubuntu WSL rootfs、CANN Toolkit、对应芯片系列的算子包（公开 OBS 直链，免登录）。
  - 唯一需要人参与的：BIOS 开启 VT-x（若未开）、一次 UAC 管理员授权（启用 WSL 功能）、必要时重启一次。

所有对 wsl.exe 的调用都通过 wsl_bin()（可用环境变量 ONNX2OM_WSL 覆盖，便于自动化测试）。
"""
from __future__ import annotations

import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DISTRO = "ONNX2OM-Ubuntu"
CANN_VERSION = "8.3.RC1"
OBS_BASE = "https://ascend-repo.obs.cn-east-2.myhuaweicloud.com/CANN/CANN%208.3.RC1/"
ROOTFS_X64_NAME = "ubuntu-jammy-wsl-amd64-ubuntu22.04lts.rootfs.tar.gz"
ROOTFS_ARM_NAME = "ubuntu-jammy-wsl-arm64-ubuntu22.04lts.rootfs.tar.gz"
ROOTFS_X64_SIZE = 341130963
OBS_SIZES_X64 = {
    "toolkit": 2438325381,
    "310b": 854132742,
    "310p": 2323916653,
    "910b": 2235138981,
}
FAMILY_LABELS = {"310b": "310B 算子包", "310p": "310P 算子包", "910b": "910B 算子包"}
DEFAULT_SET_ENV = "/usr/local/Ascend/ascend-toolkit/set_env.sh"
FAMILIES = ("310b", "310p", "910b")

ROOT: Path | None = None
_SETUP_LOCK = threading.RLock()
_VIRT_CACHE = {"t": 0.0, "data": None}
_SETUP = {
    "status": "idle", "stage_key": "", "stage": "", "logs": [], "error": "",
    "reboot_required": False, "started": 0.0, "updated": 0.0, "family": "",
    "steps": [],
}
SETUP_STEPS = [
    ("check", "检查虚拟化与 WSL"),
    ("wsl", "安装 / 更新 WSL2"),
    ("distro", "导入 Ubuntu 22.04 专用环境"),
    ("download", "下载 CANN 安装包"),
    ("install", "安装 CANN 与依赖"),
    ("verify", "验证 atc"),
]
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# --------------------------------------------------------------------------
# 初始化与路径
# --------------------------------------------------------------------------
def script_bytes(name: str):
    """读取随包脚本的字节；.sh 一律转成 LF。

    坑：脚本一旦带了 CRLF，WSL 里的 bash 会把 \r 当普通字符，报
    `$'\r': command not found`、`syntax error near unexpected token`（v1.2.2 踩过）。
    所以不管磁盘上源文件是什么换行，拷进 bootstrap 前统一转 LF。
    """
    src = _resource_dir() / "scripts" / name
    if not src.is_file():
        return None
    data = src.read_bytes()
    if name.endswith(".sh"):
        data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return data


def init(data_root):
    global ROOT
    ROOT = Path(data_root)
    for d in (ROOT / "downloads", ROOT / "wsl", ROOT / "bootstrap"):
        d.mkdir(parents=True, exist_ok=True)
    # 把随包附带的脚本写到数据目录（exe 单文件模式下也能拿到磁盘路径）
    for name in ("wsl_bootstrap.ps1", "install_cann.sh", "probe_cann.sh"):
        data = script_bytes(name)
        if data is not None:
            dst = ROOT / "bootstrap" / name
            try:
                dst.write_bytes(data)
            except OSError:
                pass


def _resource_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent.parent


def downloads_dir() -> Path:
    return ROOT / "downloads"


def wsl_root() -> Path:
    return ROOT / "wsl"


def distro_dir() -> Path:
    return wsl_root() / DISTRO


def state_file() -> Path:
    return ROOT / "localenv.json"


def bootstrap_dir() -> Path:
    return ROOT / "bootstrap"


# --------------------------------------------------------------------------
# 状态读写
# --------------------------------------------------------------------------
def load_state() -> dict:
    try:
        data = json.loads(state_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict):
    try:
        tmp = state_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, state_file())
    except OSError:
        pass


def quick_status() -> dict:
    """给 /api/env 用的轻量状态（不调用 wsl.exe）。"""
    st = load_state()
    installed = bool(st.get("installed")) and distro_dir().exists()
    return {
        "ready": installed,
        "cann_version": st.get("cann_version", "") if installed else "",
        "kernels": st.get("kernels", []) if installed else [],
        "atc": st.get("atc", "") if installed else "",
        "distro": DISTRO,
    }


def ready_for_use() -> bool:
    return quick_status()["ready"]


# --------------------------------------------------------------------------
# 包信息（按宿主架构）
# --------------------------------------------------------------------------
def host_arch() -> str:
    m = (platform.machine() or "").lower()
    if m in ("arm64", "aarch64"):
        return "aarch64"
    return "x86_64"


def packages() -> dict:
    arch = host_arch()
    x64 = arch == "x86_64"
    pkgs = {
        "rootfs": {
            "key": "rootfs", "label": "Ubuntu 22.04 WSL 镜像",
            "file": ROOTFS_X64_NAME if x64 else ROOTFS_ARM_NAME,
            "url": "https://cloud-images.ubuntu.com/wsl/jammy/current/" + (ROOTFS_X64_NAME if x64 else ROOTFS_ARM_NAME),
            "size": ROOTFS_X64_SIZE if x64 else None,
            "required": True,
        },
        "toolkit": {
            "key": "toolkit", "label": "CANN Toolkit " + CANN_VERSION,
            "file": "Ascend-cann-toolkit_%s_linux-%s.run" % (CANN_VERSION, arch),
            "url": OBS_BASE + "Ascend-cann-toolkit_%s_linux-%s.run" % (CANN_VERSION, arch),
            "size": OBS_SIZES_X64.get("toolkit") if x64 else None,
            "required": True,
        },
    }
    for fam in FAMILIES:
        pkgs[fam] = {
            "key": fam, "label": FAMILY_LABELS[fam] + "（%s）" % ("Ascend" + fam.replace("b", "B").replace("p", "P").replace("910B", "910B")),
            "file": "Ascend-cann-kernels-%s_%s_linux-%s.run" % (fam, CANN_VERSION, arch),
            "url": OBS_BASE + "Ascend-cann-kernels-%s_%s_linux-%s.run" % (fam, CANN_VERSION, arch),
            "size": OBS_SIZES_X64.get(fam) if x64 else None,
            "required": False,
        }
    return pkgs


def human_bytes(n) -> str:
    if not n:
        return "?"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%.0f %s" if unit == "B" else "%.2f %s") % (n, unit)
        n /= 1024.0
    return "%.2f TB" % n


def family_of_soc(soc: str) -> str:
    s = (soc or "").strip()
    if re.match(r"^Ascend310B", s, re.I):
        return "310b"
    if re.match(r"^Ascend310P", s, re.I):
        return "310p"
    if re.match(r"^Ascend910", s, re.I):
        return "910b"
    return "310b"


# --------------------------------------------------------------------------
# WSL 调用辅助
# --------------------------------------------------------------------------
def wsl_bin() -> str:
    return os.environ.get("ONNX2OM_WSL") or shutil.which("wsl.exe") or shutil.which("wsl") or r"C:\Windows\System32\wsl.exe"


def _wsl_prefix() -> list[str]:
    """返回 wsl 命令行前缀。ONNX2OM_WSL 可指向 wsl.exe 替代程序；带空格视为「命令 + 参数」（测试钩子）。"""
    override = (os.environ.get("ONNX2OM_WSL") or "").strip()
    if override:
        if os.path.isfile(override):
            return [override]
        try:
            parts = shlex.split(override, posix=(os.name != "nt"))
        except ValueError:
            parts = override.split()
        clean = []
        for p in parts:
            if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'":
                p = p[1:-1]
            clean.append(p)
        if clean:
            return clean
    return [wsl_bin()]


def _wsl_cmd(args: list[str]) -> list[str]:
    return _wsl_prefix() + list(args)


def _env():
    env = os.environ.copy()
    env["WSL_UTF8"] = "1"
    return env


def _decode(data: bytes) -> str:
    if not data:
        return ""
    if b"\x00" in data[:400]:
        try:
            return data.decode("utf-16-le", "replace").replace("\x00", "")
        except Exception:  # noqa: BLE001
            pass
    return data.decode("utf-8", "replace")


def wsl_capture(args: list[str], timeout: int = 30) -> tuple[int, str]:
    """执行 wsl.exe 并捕获输出；失败/超时返回 (-1, 错误文本) 而不抛异常。"""
    try:
        proc = subprocess.run(
            _wsl_cmd(args), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, env=_env(), creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return -1, "WSL 命令超时（%ds）: wsl %s" % (timeout, " ".join(args[:2]))
    except OSError as exc:
        return -1, "无法启动 WSL：%s" % exc
    return proc.returncode, _decode(proc.stdout or b"")


def _wsl_version():
    rc, out = wsl_capture(["--version"], 25)
    text = out or ""
    ok = rc == 0 and any(k in text for k in ("内核版本", "Kernel version", "WSL 版本", "WSL version"))
    ver = ""
    if ok:
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.lower().startswith("wsl") or "WSL" in line or "版本" in line:
                ver = line
                break
        if not ver:
            ver = text.splitlines()[0].strip()
    return ok, ver, text


def list_distros() -> list[str]:
    rc, out = wsl_capture(["-l", "-q"], 25)
    if rc != 0:
        return []
    names = []
    for line in (out or "").splitlines():
        name = line.replace("\x00", "").strip()
        if name and name.lower() not in ("windows subsystem for linux",):
            names.append(name)
    return names


def _has_distro(names: list[str], target: str = DISTRO) -> bool:
    return any(n.strip().lower() == target.lower() for n in names)


def virt_info(force: bool = False) -> dict:
    # 测试钩子：ONNX2OM_FAKE_VIRT=1/0 时跳过真实 PowerShell 探测
    fake = os.environ.get("ONNX2OM_FAKE_VIRT")
    if fake in ("0", "1"):
        ok = fake == "1"
        return {"hypervisor": ok, "firmware": ok, "model": "TEST (%s)" % "ONNX2OM_FAKE_VIRT", "ok": ok}
    now = time.time()
    if not force and _VIRT_CACHE["data"] and now - _VIRT_CACHE["t"] < 120:
        return _VIRT_CACHE["data"]
    ps = ("$c=Get-CimInstance Win32_ComputerSystem;"
          "$p=Get-CimInstance Win32_Processor | Select-Object -First 1;"
          "Write-Output ('{0}|{1}|{2}' -f $c.HypervisorPresent,$p.VirtualizationFirmwareEnabled,$c.Model)")
    data = {"hypervisor": None, "firmware": None, "model": "", "ok": None}
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=25, creationflags=CREATE_NO_WINDOW,
        )
        raw = proc.stdout or b""
        for enc in ("utf-8", "gbk", "latin-1"):
            try:
                text = raw.decode(enc)
                if "|" in text:
                    break
            except UnicodeDecodeError:
                continue
        line = next((l.strip() for l in text.splitlines() if "|" in l), "")
        if line:
            parts = line.split("|")
            if len(parts) >= 3:
                hv = parts[0].strip().lower() == "true" if parts[0].strip().lower() in ("true", "false") else None
                fw = parts[1].strip().lower() == "true" if parts[1].strip().lower() in ("true", "false") else None
                data["hypervisor"], data["firmware"], data["model"] = hv, fw, parts[2].strip()
                data["ok"] = True if (hv or fw) else (False if fw is False else None)
    except Exception:  # noqa: BLE001
        pass
    _VIRT_CACHE["t"], _VIRT_CACHE["data"] = now, data
    return data


def probe_cann(distro: str = DISTRO, timeout: int = 120) -> dict:
    """在 WSL 发行版内检查 atc 是否可用。

    这里走 **脚本文件**（`bash /mnt/.../bootstrap/probe_cann.sh`），不再用 `bash -c '<带双引号的脚本>'`：
    wsl.exe 对 argv 里的 \\" 转义处理不可靠，带双引号的 -c 脚本到 Linux 侧会变形（v1.2.2 实测探测恒为空，
    安装其实已经成功）。脚本文件里随便写引号，命令行上只有一个路径，不需要任何转义。
    """
    pf = bootstrap_dir() / "probe_cann.sh"
    if not pf.is_file():
        data = script_bytes("probe_cann.sh")
        if data is None:
            raise SetupFail("verify", "缺少探测脚本 probe_cann.sh")
        try:
            pf.parent.mkdir(parents=True, exist_ok=True)
            pf.write_bytes(data)
        except OSError:
            pass
    rc, out = wsl_capture(["-d", distro, "-u", "root", "--", "bash", win_to_wsl_path(str(pf))], timeout=timeout)
    res = {"ok": False, "rc": rc, "atc": "", "tbe": False, "set_env": "", "version": "", "kernels": [],
           "raw": (out or "")[-600:]}
    text = out or ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("ONNX2OM_ATC="):
            res["atc"] = s.split("=", 1)[1].strip()
        elif s.startswith("ONNX2OM_TBE="):
            res["tbe"] = s.split("=", 1)[1].strip() == "1"
        elif s.startswith("ONNX2OM_SETENV="):
            res["set_env"] = s.split("=", 1)[1].strip()
        elif s.startswith("ONNX2OM_KERNELS="):
            res["kernels"] = [k for k in s.split("=", 1)[1].split() if k]
        elif s and not res["version"] and "ONNX2OM_" not in s:
            res["version"] = s[:160]
    res["ok"] = bool(res["atc"]) and res["tbe"] and rc == 0
    return res


def win_to_wsl_path(path: str) -> str:
    p = os.path.abspath(path)
    drive, rest = os.path.splitdrive(p)
    if not drive or not rest:
        return p.replace("\\", "/")
    return "/mnt/" + drive[0].lower() + "/" + rest.lstrip("\\/").replace("\\", "/")


# --------------------------------------------------------------------------
# 诊断
# --------------------------------------------------------------------------
BIOS_TIP = (
    "检测到 CPU 硬件支持虚拟化，但固件里没有开启（固件中已启用虚拟化: 否）。\n"
    "请重启电脑：开机出现品牌 Logo 时连按 F2（机械革命等 AMI 机型通常是 F2，部分机型为 Del）进入 BIOS → "
    "找到 Advanced → CPU Configuration → Intel Virtualization Technology（或 VT-x / SVM）设为 Enabled → "
    "按 F10 保存并重启。重启后回到本页点「重新检测」，再点「一键配置本机环境」即可全自动继续。"
)


def diagnose() -> dict:
    if sys.platform != "win32":
        with _SETUP_LOCK:
            snap = {"running": _SETUP["status"] in ("queued", "running"), "status": _SETUP["status"],
                    "stage": _SETUP.get("stage", ""), "error": _SETUP.get("error", ""),
                    "reboot_required": _SETUP.get("reboot_required", False)}
        return {
            "supported": False, "distro": DISTRO, "cann_version": CANN_VERSION,
            "wsl_present": False, "wsl_ok": False, "wsl_version": "", "wsl_error": "",
            "distros": [], "distro_exists": False, "cann_ok": False, "atc": "", "set_env": "",
            "kernels_installed": [], "installed": False,
            "virt": {"hypervisor": None, "firmware": None, "model": ""},
            "ready": False, "next_action": "unsupported", "bios_tip": "",
            "reboot_required": False, "packages": [], "downloads_dir": str(downloads_dir()),
            "wsl_dir": str(distro_dir()), "setup": snap, "host_arch": host_arch(),
        }
    st = load_state()
    wsl_exists = os.path.isfile(wsl_bin()) or bool(shutil.which("wsl.exe")) or bool(shutil.which("wsl"))
    if os.environ.get("ONNX2OM_WSL"):
        first = _wsl_prefix()[0]
        wsl_exists = os.path.isfile(first) or bool(shutil.which(first))
    wsl_ok, wsl_ver, wsl_text = _wsl_version()
    wsl_err = ""
    if not wsl_exists:
        wsl_err = "系统里找不到 wsl.exe"
        wsl_ok = False

    distros = list_distros() if wsl_ok else []
    our_distro = _has_distro(distros)
    cann = {"ok": False, "atc": "", "tbe": False, "set_env": "", "version": "", "rc": -1, "raw": ""}
    if wsl_ok and our_distro:
        cann = probe_cann()
    elif wsl_ok and not distros and wsl_text.strip():
        # 通常是 WSL 已安装但尚未启用/需要重启/没有发行版，不算错误
        wsl_err = ""

    if not wsl_ok and not wsl_err:
        low = wsl_text.lower()
        if "wsl" in low and any(k in wsl_text for k in ("用法", "Usage", "未安装", "not installed", "wsl --install")):
            wsl_err = "WSL2 尚未安装"
        elif wsl_text.strip():
            wsl_err = wsl_text.strip().splitlines()[-1][:160]
        else:
            wsl_err = "WSL2 尚未安装"

    vin = virt_info()
    ready = bool(cann["ok"])

    if ready:
        next_action = "ready"
    elif wsl_ok:
        next_action = "cann" if our_distro else ("reboot" if st.get("reboot_required") else "distro")
    elif st.get("reboot_required"):
        next_action = "reboot"
    elif vin["firmware"] is False and not vin["hypervisor"]:
        next_action = "bios"
    else:
        next_action = "wsl"

    # 同步状态文件（探测到 atc 可用时）
    if ready and (not st.get("installed") or st.get("atc") != cann["atc"]):
        st.update({
            "installed": True, "distro": DISTRO, "cann_version": st.get("cann_version") or CANN_VERSION,
            "atc": cann["atc"], "set_env": cann["set_env"] or DEFAULT_SET_ENV,
            "reboot_required": False, "arch": host_arch(),
        })
        st["kernels"] = sorted(set(st.get("kernels") or []) | set(cann.get("kernels") or []))
        save_state(st)
        st = load_state()

    pkgs = []
    for key in ("rootfs", "toolkit", "310b", "310p", "910b"):
        p = packages()[key]
        f = downloads_dir() / p["file"]
        size = f.stat().st_size if f.is_file() else 0
        cached = bool(size > 0 and (p["size"] is None or size == p["size"]))
        pkgs.append({
            "key": key, "label": p["label"], "size": p["size"] or 0,
            "size_human": human_bytes(p["size"]) if p["size"] else "?",
            "cached": cached, "cached_size": size if cached else 0,
        })

    with _SETUP_LOCK:
        setup_snap = {"running": _SETUP["status"] in ("queued", "running"), "status": _SETUP["status"],
                      "stage": _SETUP.get("stage", ""), "error": _SETUP.get("error", ""),
                      "reboot_required": _SETUP.get("reboot_required", False)}

    return {
        "supported": True,
        "distro": DISTRO,
        "cann_version": st.get("cann_version") or CANN_VERSION,
        "wsl_present": wsl_exists,
        "wsl_ok": bool(wsl_ok),
        "wsl_version": wsl_ver,
        "wsl_error": wsl_err if not wsl_ok else "",
        "distros": distros,
        "distro_exists": our_distro,
        "cann_ok": bool(cann["ok"]),
        "atc": cann["atc"] or st.get("atc", ""),
        "set_env": cann["set_env"] or st.get("set_env", "") or DEFAULT_SET_ENV,
        "kernels_installed": st.get("kernels", []),
        "installed": bool(st.get("installed")),
        "virt": {"hypervisor": vin["hypervisor"], "firmware": vin["firmware"], "model": vin["model"]},
        "ready": ready,
        "next_action": next_action,
        "bios_tip": BIOS_TIP,
        "reboot_required": bool(st.get("reboot_required")),
        "packages": pkgs,
        "downloads_dir": str(downloads_dir().resolve()),
        "wsl_dir": str(distro_dir().resolve()),
        "setup": setup_snap,
        "host_arch": host_arch(),
    }


# --------------------------------------------------------------------------
# 下载（断点续传 + 进度）
# --------------------------------------------------------------------------
class DownloadError(Exception):
    pass


def download_file(url: str, dest: Path, expected: int | None = None, timeout: int = 40,
                  on_progress=None, retries: int = 4) -> int:
    """断点续传下载到 dest；on_progress(done, total, speed_bps, pct) 会被节流调用。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_err = ""
    for attempt in range(retries):
        existing = dest.stat().st_size if dest.is_file() else 0
        if expected and existing == expected:
            return existing
        if expected and existing > expected:
            dest.unlink(missing_ok=True)
            existing = 0
        headers = {"User-Agent": "ONNX2OM-Studio/1.1"}
        if existing > 0:
            headers["Range"] = "bytes=%d-" % existing
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                total = expected
                cr = resp.headers.get("Content-Range") or ""
                m = re.search(r"/(\d+)\s*$", cr)
                if m:
                    total = int(m.group(1))
                elif status == 206 and resp.headers.get("Content-Length"):
                    total = existing + int(resp.headers["Content-Length"])
                elif resp.headers.get("Content-Length"):
                    total = existing + int(resp.headers["Content-Length"]) if status == 206 else int(resp.headers["Content-Length"])
                if status == 200:
                    mode, base = "wb", 0
                elif status == 206 and existing > 0:
                    mode, base = "ab", existing
                else:
                    mode, base = "wb", 0
                t0, done, last_cb = time.time(), base, 0.0
                with open(dest, mode) as fh:
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        done += len(chunk)
                        now = time.time()
                        if on_progress and now - last_cb >= 0.8:
                            last_cb = now
                            speed = (done - base) / max(0.001, now - t0)
                            on_progress(done, total or 0, speed, (done / total * 100.0) if total else 0.0)
                size = dest.stat().st_size
                if total and size != total:
                    raise DownloadError("下载不完整：%s/%s 字节" % (size, total))
                if expected and size != expected:
                    raise DownloadError("文件大小不符：%s（期望 %s）" % (size, expected))
                if on_progress:
                    on_progress(size, total or size, 0, 100.0)
                return size
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and existing > 0 and (expected is None or existing == expected):
                return existing
            last_err = "HTTP %s" % exc.code
            if exc.code in (401, 403, 404):
                break
        except (urllib.error.URLError, OSError, DownloadError) as exc:
            last_err = str(exc)
            if isinstance(exc, DownloadError) and "不完整" in last_err and attempt == retries - 1:
                pass
        time.sleep(min(8, 2 + attempt * 2))
    raise DownloadError("下载失败：%s（%s）" % (url.rsplit("/", 1)[-1], last_err or "未知错误"))


# --------------------------------------------------------------------------
# 安装脚本与引导脚本
# --------------------------------------------------------------------------
class SetupFail(Exception):
    def __init__(self, step: str, message: str):
        super().__init__(message)
        self.step = step
        self.message = message


class SetupReboot(Exception):
    pass


_PCT_RUN = re.compile(r"(?:\s*\d{1,3}%){4,}")
_LOG_LAST = {"msg": "", "t": 0.0}


def _squash(msg: str) -> str:
    """把安装器刷屏的进度行（`0%    0%    0% ...`）压成一行，避免几百行重复进度灌满日志。"""
    msg = str(msg).replace("\r", "")
    if "%" in msg:
        msg = _PCT_RUN.sub(" …", msg).rstrip()
    return msg


def _log(msg: str):
    msg = _squash(msg)
    now = time.time()
    with _SETUP_LOCK:
        # 4 秒内完全相同的行只记一次（进度/重试刷屏）
        if msg and msg == _LOG_LAST["msg"] and now - _LOG_LAST["t"] < 4.0:
            _SETUP["updated"] = now
            return
        _LOG_LAST["msg"], _LOG_LAST["t"] = msg, now
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
        _SETUP["logs"].append(line)
        _SETUP["updated"] = now
    try:
        with open(ROOT / "setup.log", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _set_stage(key: str, text: str, step_status: str | None = None):
    with _SETUP_LOCK:
        _SETUP["stage_key"] = key
        _SETUP["stage"] = text
        _SETUP["updated"] = time.time()
        for s in _SETUP["steps"]:
            if s["key"] == key and step_status:
                s["status"] = step_status


def _step(key: str, status: str):
    with _SETUP_LOCK:
        for s in _SETUP["steps"]:
            if s["key"] == key:
                s["status"] = status
        _SETUP["updated"] = time.time()


def _steps_init():
    return [{"key": k, "label": label, "status": "pending"} for k, label in SETUP_STEPS]


def setup_running() -> bool:
    with _SETUP_LOCK:
        return _SETUP["status"] in ("queued", "running")


def setup_snapshot(since: int = 0) -> dict:
    with _SETUP_LOCK:
        logs = _SETUP["logs"]
        since = max(0, min(int(since or 0), len(logs)))
        out = {
            "status": _SETUP["status"], "stage_key": _SETUP["stage_key"], "stage": _SETUP["stage"],
            "error": _SETUP["error"], "reboot_required": _SETUP["reboot_required"],
            "family": _SETUP["family"], "steps": [dict(s) for s in _SETUP["steps"]],
            "logs": logs[since:], "log_total": len(logs),
            "started": _SETUP["started"], "updated": _SETUP["updated"],
        }
        err_text = ""
        if _SETUP["status"] == "failed":
            err_text = (_SETUP["error"] or "") + "\n" + "\n".join(logs[-60:])
    if err_text:
        try:
            from . import diag as _diag
            out["diag"] = _diag.diagnose_setup(err_text, error=_SETUP["error"] or "")
        except Exception:  # noqa: BLE001
            out["diag"] = None
    return out


def start_setup(payload: dict | None = None) -> dict:
    if sys.platform != "win32":
        raise ValueError("本机一键环境仅支持 Windows（需要 WSL2）；当前系统请直接使用本机 atc")
    payload = payload or {}
    family = str(payload.get("family") or "").strip().lower()
    if family not in FAMILIES:
        family = family_of_soc(str(payload.get("soc_version") or ""))
    with _SETUP_LOCK:
        if _SETUP["status"] in ("queued", "running"):
            raise ValueError("本机环境配置正在进行中，请等待完成")
        _SETUP.update({
            "status": "queued", "stage_key": "", "stage": "准备中", "logs": [], "error": "",
            "reboot_required": False, "started": time.time(), "updated": time.time(),
            "family": family, "steps": _steps_init(),
        })
        try:
            (ROOT / "setup.log").write_text("", encoding="utf-8")
        except OSError:
            pass
    t = threading.Thread(target=_setup_worker, args=(family,), daemon=True, name="onnx2om-setup")
    t.start()
    return setup_snapshot(0)


# --------------------------------------------------------------------------
# 管理员引导（启用 WSL 功能 / 安装 WSL）
# --------------------------------------------------------------------------
def _poll_file_lines(path: Path, pos: int, on_line):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            fh.seek(pos)
            chunk = fh.read()
            new_pos = fh.tell()
    except OSError:
        return pos
    for line in chunk.splitlines():
        line = line.strip()
        if line:
            on_line(line)
    return new_pos


def _run_bootstrap() -> dict:
    """弹出 UAC 运行引导脚本（启用 WSL 功能 + 安装/更新 WSL）。返回结果 dict。"""
    bdir = bootstrap_dir()
    bdir.mkdir(parents=True, exist_ok=True)
    ps1 = bdir / "wsl_bootstrap.ps1"
    if not ps1.is_file():
        src = _resource_dir() / "scripts" / "wsl_bootstrap.ps1"
        if not src.is_file():
            raise SetupFail("wsl", "缺少引导脚本 wsl_bootstrap.ps1")
        ps1.write_bytes(src.read_bytes())
    cfg = bdir / "bootstrap_config.json"
    cfg.write_text(json.dumps({"data_dir": str(ROOT), "distro": DISTRO}, ensure_ascii=False), encoding="utf-8")
    res_file = bdir / "bootstrap_result.json"
    log_file = bdir / "bootstrap.log"
    for f in (res_file, log_file):
        try:
            f.unlink()
        except OSError:
            pass

    launcher = bdir / "launch_bootstrap.ps1"
    launcher_src = (
        "$ErrorActionPreference = 'Continue'\r\n"
        "$ps1 = Join-Path $PSScriptRoot 'wsl_bootstrap.ps1'\r\n"
        "$cfg = Join-Path $PSScriptRoot 'bootstrap_config.json'\r\n"
        "$log = Join-Path $PSScriptRoot 'bootstrap.log'\r\n"
        "$arg = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \"' + $ps1 + '\" -ConfigPath \"' + $cfg + '\"'\r\n"
        "try {\r\n"
        "  Start-Process -FilePath 'powershell.exe' -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList $arg\r\n"
        "} catch {\r\n"
        "  $m = '[launcher] ' + $_.Exception.Message\r\n"
        "  try { [System.IO.File]::AppendAllText($log, $m + \"`r`n\") } catch { }\r\n"
        "  Write-Output $m\r\n"
        "  exit 1\r\n"
        "}\r\n"
    )
    launcher.write_bytes(launcher_src.encode("ascii"))

    _log("[ONNX2OM] 即将弹出管理员授权（UAC）。这一步用于启用 WSL2 系统组件，只做一次；请在弹出的窗口点「是」。")
    try:
        proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(launcher)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )
    except OSError as exc:
        raise SetupFail("wsl", "无法启动管理员授权窗口：%s" % exc)

    pos = 0
    deadline = time.time() + 1500
    out_tail = ""
    while True:
        pos = _poll_file_lines(log_file, pos, lambda l: _log("[WSL] " + l))
        if proc.poll() is not None:
            break
        if time.time() > deadline:
            try:
                proc.kill()
            except OSError:
                pass
            out_tail = "timeout"
            break
        time.sleep(0.4)
    try:
        rest = _decode(proc.stdout.read() if proc.stdout else b"").strip()
        if rest:
            out_tail += rest[-600:]
    except Exception:  # noqa: BLE001
        pass
    pos = _poll_file_lines(log_file, pos, lambda l: _log("[WSL] " + l))

    if not res_file.is_file():
        low = out_tail.lower()
        if "canceled" in low or "取消" in out_tail or "拒绝" in out_tail or proc.returncode in (1, 1223):
            raise SetupFail("wsl", "管理员授权被取消（UAC 点了「否」）。需要管理员权限才能启用 WSL2，请重试并在弹窗中点「是」。")
        raise SetupFail("wsl", "管理员引导未生成结果：%s" % (out_tail[-300:] or ("退出码 %s" % proc.returncode)))
    try:
        res = json.loads(res_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise SetupFail("wsl", "引导结果解析失败：%s" % exc)
    return res


# --------------------------------------------------------------------------
# 安装流程
# --------------------------------------------------------------------------
def _ensure_download(key: str, label: str) -> Path:
    pkg = packages()[key]
    dest = downloads_dir() / pkg["file"]
    expected = pkg["size"]
    if dest.is_file() and (expected is None or dest.stat().st_size == expected) and dest.stat().st_size > 0:
        _log("[ONNX2OM] 使用已缓存：%s（%s）" % (pkg["file"], human_bytes(dest.stat().st_size)))
        return dest
    if dest.is_file() and expected and dest.stat().st_size > expected:
        try:
            dest.unlink()
        except OSError:
            pass
    _log("[ONNX2OM] 开始下载 %s：%s（约 %s）" % (label, pkg["file"], human_bytes(expected) if expected else "大小未知"))

    last = {"t": 0.0, "milestone": -1, "start": time.time()}

    def on_progress(done, total, speed, pct):
        if pct >= 100:
            return
        now = time.time()
        milestone = int(pct // 10)
        if milestone > last["milestone"] or now - last["t"] >= 8:
            last["milestone"] = milestone
            last["t"] = now
            _log("  下载 %s  %d%%  (%s / %s)  %s/s" % (
                label, int(pct), human_bytes(done), human_bytes(total) if total else "?",
                human_bytes(speed) if speed else "…"))

    t0 = time.time()
    try:
        size = download_file(pkg["url"], dest, expected=expected, on_progress=on_progress, retries=5)
    except DownloadError as exc:
        raise SetupFail("download", "%s 下载失败：%s" % (label, exc))
    _log("[ONNX2OM] 下载完成 %s（%s，耗时 %.0fs）" % (pkg["file"], human_bytes(size), max(1, time.time() - t0)))
    return dest


def _stream_wsl(args: list[str], on_line, timeout: int = 3600) -> int:
    """运行 wsl.exe 并逐行回调输出。Popen 失败抛 SetupFail('wsl', ...)。"""
    try:
        proc = subprocess.Popen(
            _wsl_cmd(args), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=_env(), creationflags=CREATE_NO_WINDOW, bufsize=0,
        )
    except OSError as exc:
        raise SetupFail("wsl", "无法启动 WSL：%s" % exc)
    timer = threading.Timer(timeout, lambda: _safe_kill(proc))
    timer.daemon = True
    timer.start()
    try:
        assert proc.stdout is not None
        for raw in iter(proc.stdout.readline, b""):
            line = _decode(raw).rstrip("\r\n")
            if line.strip():
                on_line(line)
        rc = proc.wait()
    finally:
        timer.cancel()
    return rc


def _safe_kill(proc):
    try:
        proc.kill()
    except OSError:
        pass


def _wip_running() -> bool:
    """设置里用于日志输出：包装 _log 并带缩进清理。"""
    return setup_running()


def _ensure_distro():
    names = list_distros()
    if _has_distro(names):
        _step("distro", "done")
        _log("[ONNX2OM] 专用发行版 %s 已存在" % DISTRO)
        return
    _step("distro", "running")
    _set_stage("distro", "下载 Ubuntu 22.04 WSL 镜像（约 325 MB）")
    rootfs = _ensure_download("rootfs", "Ubuntu 22.04 WSL 镜像")
    ddir = distro_dir()
    if ddir.exists() and any(ddir.iterdir()):
        # 已不存在注册记录但目录残留：清掉重新导入
        _log("[ONNX2OM] 发现未注册的残留目录，清理后重新导入: %s" % ddir)
        shutil.rmtree(ddir, ignore_errors=True)
    ddir.mkdir(parents=True, exist_ok=True)
    _set_stage("distro", "导入 WSL 发行版 %s…" % DISTRO)
    rc, out = wsl_capture(["--import", DISTRO, str(ddir), str(rootfs), "--version", "2"], timeout=900)
    if rc != 0 or not _has_distro(list_distros()):
        tail = (out or "").strip().splitlines()[-1][:200] if (out or "").strip() else ("退出码 %s" % rc)
        _log("[ONNX2OM] 导入失败：%s，尝试更新 WSL 内核后重试…" % tail)
        up_rc, up_out = wsl_capture(["--update", "--web-download"], timeout=900)
        if up_rc != 0:
            up_rc, up_out = wsl_capture(["--update"], timeout=900)
        if up_rc == 0:
            shutil.rmtree(ddir, ignore_errors=True)
            ddir.mkdir(parents=True, exist_ok=True)
            rc, out = wsl_capture(["--import", DISTRO, str(ddir), str(rootfs), "--version", "2"], timeout=900)
        if rc != 0 or not _has_distro(list_distros()):
            # 常见原因：虚拟机平台 / WSL 功能实际未启用（需要管理员启用并可能重启）
            if re.search(r"(?i)virtual|hyper|0x80370102|HCS_E|虚拟机|WSL 2|wsl2|BIOS", out or ""):
                _log("[ONNX2OM] 导入失败疑似虚拟化/WSL 平台未启用，尝试启用系统组件…")
                res = _run_bootstrap()
                if res.get("reboot_required"):
                    st = load_state()
                    st["reboot_required"] = True
                    save_state(st)
                    with _SETUP_LOCK:
                        _SETUP["reboot_required"] = True
                    raise SetupReboot()
                if res.get("ok"):
                    shutil.rmtree(ddir, ignore_errors=True)
                    ddir.mkdir(parents=True, exist_ok=True)
                    rc, out = wsl_capture(["--import", DISTRO, str(ddir), str(rootfs), "--version", "2"], timeout=900)
                    if rc == 0 and _has_distro(list_distros()):
                        _log("[ONNX2OM] 发行版 %s 导入完成（目录: %s）" % (DISTRO, ddir))
                        _step("distro", "done")
                        return
            tail2 = (out or "").strip().splitlines()[-1][:200] if (out or "").strip() else tail
            raise SetupFail("distro", "导入 Ubuntu 失败：%s。可尝试重启电脑后重试，或执行 wsl --update 后重试。" % tail2)
    _log("[ONNX2OM] 发行版 %s 导入完成（目录: %s）" % (DISTRO, ddir))
    _step("distro", "done")


def _wsl_run_file(name: str, body: str) -> list[str]:
    """把一段 bash 脚本写成数据目录里的 .sh 文件（LF），返回 `wsl … -- bash <linux 路径>` 参数。

    ⚠️ 为什么不直接 `bash -c '<脚本>'`：实测 WSL 3.x（3.0.5.0）下，把带 `$ ; [ ] ||` 等元字符的
    脚本文本作为 argv 传进去会被破坏 —— 转换任务表现为「零输出 + 退出码 127」（v1.2.3/v1.2.4 连踩两次，
    一次是带双引号、一次是纯单引号仍然 127）。改成脚本落盘后命令行上只有一个路径参数，
    probe_cann.sh 用同样方式在真机上已稳定工作。脚本里的值一律用 shlex.quote 的单引号写法内嵌。
    """
    p = wsl_root() / "run" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    data = ("#!/usr/bin/env bash\n" + body.replace("\r\n", "\n").strip("\n") + "\n").encode("utf-8")
    p.write_bytes(data)
    return ["-d", DISTRO, "-u", "root", "--", "bash", win_to_wsl_path(str(p))]


def _install_cann(family: str, need_toolkit: bool, kernels_list: list[str]):
    """在 WSL 里执行 install_cann.sh；kernels_list 为需要安装的算子包 key 列表。"""
    script = str(bootstrap_dir() / "install_cann.sh")
    if not Path(script).is_file():
        src = _resource_dir() / "scripts" / "install_cann.sh"
        if src.is_file():
            Path(script).write_bytes(src.read_bytes())
    if not Path(script).is_file():
        raise SetupFail("install", "缺少安装脚本 install_cann.sh")
    _step("install", "running")

    # 需要安装的包先放进 downloads（已缓存则秒过）
    ddir = downloads_dir()
    for key in (["toolkit"] if need_toolkit else []) + kernels_list:
        _ensure_download(key, packages()[key]["label"])

    linux_dl = win_to_wsl_path(str(ddir))
    linux_script = win_to_wsl_path(script)
    toolkit_file = packages()["toolkit"]["file"] if need_toolkit else "-"
    kernels_file = packages()[kernels_list[0]]["file"] if kernels_list else "-"
    q = shlex.quote
    inner = "bash %s %s %s %s" % (q(linux_script), q(linux_dl), q(toolkit_file), q(kernels_file))
    _log("[ONNX2OM] 开始安装（apt 依赖 + pip 依赖 + CANN）…首次约需 5~15 分钟")
    _log("[ONNX2OM] 安装命令: %s" % inner)
    _set_stage("install", "在 Ubuntu 环境中安装依赖与 CANN（约 5~15 分钟）")
    rc = _stream_wsl(_wsl_run_file("install_%s.sh" % family, inner), lambda l: _log("[install] " + l), timeout=3600)
    if rc != 0:
        raise SetupFail("install", "CANN 安装失败（退出码 %d），详见上方 install 日志" % rc)
    _step("install", "done")


def _mark_all_steps_skipped():
    for k, _ in SETUP_STEPS:
        _step(k, "skipped")


def _setup_worker(family: str):
    with _SETUP_LOCK:
        _SETUP["status"] = "running"
        _SETUP["updated"] = time.time()
    try:
        _log("[ONNX2OM] 开始配置本机环境：WSL2 + Ubuntu 22.04 + CANN %s（算子包系列 %s）" % (CANN_VERSION, family))
        # ---------- 1. 检查 / 2. WSL ----------
        _step("check", "running")
        _set_stage("check", "检查虚拟化与 WSL 状态")
        wsl_ok, wsl_ver, _txt = _wsl_version()
        if not wsl_ok:
            vin = virt_info(force=True)
            _log("[ONNX2OM] WSL 尚不可用；固件虚拟化=%s，Hypervisor=%s" % (vin["firmware"], vin["hypervisor"]))
            if vin["firmware"] is False and not vin["hypervisor"]:
                raise SetupFail("bios", BIOS_TIP)
            _step("check", "done")
            _step("wsl", "running")
            _set_stage("wsl", "请求管理员权限启用并安装 WSL2")
            res = _run_bootstrap()
            if res.get("reboot_required"):
                # 有些情况下 wsl --version 还不可用但确实需要重启
                wsl_ok2, _, _ = _wsl_version()
                if not wsl_ok2:
                    st = load_state()
                    st["reboot_required"] = True
                    save_state(st)
                    with _SETUP_LOCK:
                        _SETUP["reboot_required"] = True
                    raise SetupReboot()
            wsl_ok, wsl_ver, _ = _wsl_version()
            if not wsl_ok:
                err_tail = "；".join(res.get("errors") or []) or "未知原因"
                raise SetupFail("wsl", "WSL2 安装未完成（%s）。若系统提示需要重启，请重启电脑后再点一次「一键配置本机环境」。" % err_tail)
        else:
            _step("check", "done")
        _log("[ONNX2OM] WSL 可用：%s" % (wsl_ver or "已安装"))
        _step("wsl", "done")

        st = load_state()
        if st.get("reboot_required"):
            st["reboot_required"] = False
            save_state(st)

        # ---------- 3. 发行版 ----------
        _ensure_distro()

        # ---------- 4+5. CANN ----------
        _set_stage("verify", "检查已安装的 CANN 状态")
        st = load_state()
        installed_kernels = list(st.get("kernels") or [])
        probe = probe_cann() if _has_distro(list_distros()) else {"ok": False}
        cann_ready = bool(probe.get("ok"))
        need_toolkit = not cann_ready
        need_kernels = [family] if family not in installed_kernels or not cann_ready and family not in installed_kernels else []
        if cann_ready and family in installed_kernels:
            _mark_all_steps_skipped()
            _step("verify", "done")
            _log("[ONNX2OM] 环境已就绪（CANN 已安装，%s 算子包已存在），无需重复安装" % family)
        else:
            if cann_ready and family not in installed_kernels:
                _log("[ONNX2OM] 检测到 CANN 已安装，补装 %s 算子包…" % family)
                _step("download", "running")
                _set_stage("download", "下载 %s 算子包" % family)
                _ensure_download(family, packages()[family]["label"])
                _step("download", "done")
                _step("check", "skipped")
                _step("wsl", "skipped")
                _step("distro", "skipped")
            else:
                _step("download", "running")
                _set_stage("download", "下载 CANN Toolkit 与算子包")
                _ensure_download("toolkit", packages()["toolkit"]["label"])
                _ensure_download(family, packages()[family]["label"])
                _step("download", "done")
                if probe_cann().get("ok") is False and installed_kernels and family in installed_kernels:
                    need_toolkit = True
            _install_cann(family, need_toolkit=need_toolkit, kernels_list=[family])
            installed_kernels = sorted(set(installed_kernels) | {family})

        # ---------- 6. 验证 ----------
        _step("verify", "running")
        _set_stage("verify", "验证 atc 可用性")
        probe = probe_cann()
        if not probe["ok"]:
            raise SetupFail("verify", "安装后仍未找到可用的 atc（atc=%r, tbe=%s, rc=%s）。探测输出最后一行：%s。请把上方日志发给开发者。" % (probe.get("atc"), probe.get("tbe"), probe.get("rc"), ((probe.get("raw") or "").strip().splitlines() or ["(空)"])[-1][:160]))
        st = load_state()
        st.update({
            "installed": True, "distro": DISTRO, "cann_version": CANN_VERSION,
            "atc": probe["atc"], "set_env": probe["set_env"] or DEFAULT_SET_ENV,
            "kernels": installed_kernels, "installed_at": time.time(),
            "reboot_required": False, "arch": host_arch(),
        })
        save_state(st)
        _step("verify", "done")
        _log("[ONNX2OM] atc 已就绪：%s" % probe["atc"])
        _log("[ONNX2OM] 本机环境配置完成。现在回到「03 执行方式」直接点「开始转换」即可，模型无需离开这台电脑。")
        with _SETUP_LOCK:
            _SETUP["status"] = "success"
            _SETUP["stage"] = "环境已就绪"
            _SETUP["updated"] = time.time()
    except SetupReboot:
        _log("[ONNX2OM] WSL 组件已启用，需要重启电脑。重启后重新打开本工具，再点一次「一键配置本机环境」继续（已下载内容会复用）。")
        with _SETUP_LOCK:
            _SETUP["status"] = "reboot_required"
            _SETUP["stage"] = "等待重启"
            _SETUP["error"] = "需要重启电脑后继续环境配置"
            _SETUP["reboot_required"] = True
            _SETUP["updated"] = time.time()
    except SetupFail as exc:
        _step(exc.step, "failed")
        _log("[ONNX2OM] 配置失败：%s" % exc.message.splitlines()[0])
        with _SETUP_LOCK:
            _SETUP["status"] = "failed"
            _SETUP["stage"] = "配置失败"
            _SETUP["error"] = exc.message
            _SETUP["updated"] = time.time()
    except Exception as exc:  # noqa: BLE001
        _log("[ONNX2OM] 内部错误：%r" % exc)
        with _SETUP_LOCK:
            _SETUP["status"] = "failed"
            _SETUP["stage"] = "配置失败"
            _SETUP["error"] = "内部错误：%s" % exc
            _SETUP["updated"] = time.time()


# --------------------------------------------------------------------------
# 通过 WSL 执行转换
# --------------------------------------------------------------------------


def run_convert(jd, job_id: str, on_line, timeout: int = 3600) -> int:
    """把任务目录复制进 WSL ext4 工作区执行 convert.sh，结束后把 .om 与 atc.log 拷回。

    执行脚本走 `_wsl_run_file()` 落盘（`bash /mnt/.../wsl/run/job_run_<id>.sh`），不走 `bash -c`。
    """
    st = load_state()
    set_env = st.get("set_env") or DEFAULT_SET_ENV
    linux_jd = win_to_wsl_path(str(Path(jd).resolve()))
    safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", str(job_id))
    work = "/opt/onnx2om/work/" + safe_id
    q = shlex.quote
    body = (
        "set -u\n"
        # ⚠️ v1.2.6 实测根因：CANN 的 set_env.sh 是 `export LD_LIBRARY_PATH=...:$LD_LIBRARY_PATH` 这种写法，
        # 全新 WSL 会话里 LD_LIBRARY_PATH / PYTHONPATH 未定义；外层带 `set -u` 时 source 它会在第 2 行
        # 报 "unbound variable" 并让非交互 bash 直接退出（stderr 被吞掉 → 日志只有空行、退出码 1、
        # 连 W= / mkdir / cp / convert.sh 都没执行）。source 前后必须 set +u / set -u 包裹。
        "if [ -f %(se)s ]; then set +u; . %(se)s >/dev/null 2>&1 || true; set -u; fi\n"
        # 无 NPU 驱动的机器（WSL / 纯 CPU 服务器）：atc.bin 依赖 libascend_hal.so，只有 runtime/lib64/stub 里有；追加在末尾，不影响真机驱动环境
        "for d in ${ASCEND_TOOLKIT_HOME:-}/runtime/lib64/stub /usr/local/Ascend/ascend-toolkit/latest/runtime/lib64/stub /usr/local/Ascend/cann/latest/runtime/lib64/stub; do\n"
        "  if [ -f $d/libascend_hal.so ]; then case :${LD_LIBRARY_PATH:-}: in *:$d:*) ;; *) export LD_LIBRARY_PATH=${LD_LIBRARY_PATH:-}:$d ;; esac; break; fi\n"
        "done\n"
        # TBE 默认按 CPU 核数并发编译算子，8GB 内存的 WSL 里 atc 会被 OOM killer 杀掉（退出码 137）；限制为单进程即可跑通
        "export TE_PARALLEL_COMPILER=1\n"
        "export MAX_COMPILE_CORE_NUMBER=1\n"
        "W=%(w)s\n"
        "rm -rf $W\n"
        "mkdir -p $W || exit 97\n"
        "cp -a %(jd)s/. $W/ || exit 98\n"
        "cd $W || exit 99\n"
        "bash convert.sh\n"
        "exit $?\n"
    ) % {"se": q(set_env), "w": q(work), "jd": q(linux_jd)}
    rc = _stream_wsl(_wsl_run_file("job_run_%s.sh" % safe_id, body), on_line, timeout=timeout)
    # 无论成败都取回产物与日志
    cb = (
        "W=%(w)s\n"
        "cp -f $W/*.om %(jd)s/ 2>/dev/null\n"
        "cp -f $W/atc.log %(jd)s/ 2>/dev/null\n"
        "rm -rf $W\n"
        "exit 0\n"
    ) % {"w": q(work), "jd": q(linux_jd)}
    try:
        _stream_wsl(_wsl_run_file("job_collect_%s.sh" % safe_id, cb), lambda l: None, timeout=180)
    except SetupFail:
        pass
    return rc
