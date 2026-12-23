"""ONNX2OM Studio —— 本地 Web 服务入口（纯标准库实现，可打成单文件 exe）。

用法:
    python app.py [--port 8765] [--no-browser]
浏览器访问 http://127.0.0.1:8765
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_NAME = "ONNX2OM Studio"
VERSION = "1.4.0"

ROOT_DIR = Path(__file__).resolve().parent
FROZEN = bool(getattr(sys, "frozen", False))
WEB_DIR = (Path(sys._MEIPASS) if FROZEN and hasattr(sys, "_MEIPASS") else ROOT_DIR) / "web"

MAX_UPLOAD = 4 * 1024 ** 3
MAX_JSON = 2 * 1024 ** 2

from o2o import atc, diag, localenv, onnx_reader, runner  # noqa: E402
from o2o.onnx_reader import OnnxParseError  # noqa: E402


def data_root() -> Path:
    env_dir = (os.environ.get("ONNX2OM_DATA") or "").strip()
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    base = Path(sys.executable).resolve().parent if FROZEN else ROOT_DIR
    cand = base / "onnx2om-data"
    if FROZEN and not cand.exists():
        # 开发布局：exe 在 <项目>/dist 下，且上级已有数据目录（含预下载缓存）时直接复用
        sib = base.parent / "onnx2om-data"
        if sib.is_dir() and (sib / "downloads").is_dir():
            return sib
    try:
        cand.mkdir(parents=True, exist_ok=True)
        return cand
    except OSError:
        fb = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ONNX2OM-Studio"
        fb.mkdir(parents=True, exist_ok=True)
        return fb


def env_info() -> dict:
    local_atc = runner._which_atc()
    try:
        import paramiko
        pv = getattr(paramiko, "__version__", "ok")
    except ImportError:
        pv = ""
    return {
        "app": APP_NAME,
        "version": VERSION,
        "os": os.name,
        "platform": sys.platform,
        "local_atc": local_atc or "",
        "local_env": localenv.quick_status(),
        "paramiko": pv,
        "jobs_dir": str(runner.jobs_dir().resolve()),
        "soc_versions": atc.SOC_VERSIONS,
        "precision_modes": atc.PRECISION_MODES,
        "input_formats": atc.INPUT_FORMATS,
        "output_types": atc.OUTPUT_TYPES,
        "aipp_formats": [{"value": k, "label": v} for k, v in atc.AIPP_FORMATS.items()],
        "log_levels": atc.LOG_LEVELS,
        "presets": atc.PRESETS,
        "default_preset": atc.PRESET_COMPETITION,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "ONNX2OM/" + VERSION
    protocol_version = "HTTP/1.1"

    # ---------------------------------------------------------------- 基础输出
    def log_message(self, fmt, *args):  # 静默访问日志
        pass

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _json(self, obj, status: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _err(self, msg: str, status: int = 400):
        self._json({"ok": False, "error": msg}, status)

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Content-Length 非法")
        if length > MAX_JSON:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ValueError("请求体不是合法 JSON")
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    # ---------------------------------------------------------------- GET
    def do_GET(self):
        try:
            u = urllib.parse.urlparse(self.path)
            path = u.path
            query = urllib.parse.parse_qs(u.query)
            if path in ("/", "/index.html"):
                return self._serve_static("index.html")
            if path.startswith("/static/"):
                return self._serve_static(path[len("/static/"):])
            if path == "/api/env":
                return self._json({"ok": True, "env": env_info()})
            if path == "/api/history":
                return self._json({"ok": True, "items": runner.history(30)})
            if path == "/api/localenv/diagnose":
                return self._json({"ok": True, "diag": localenv.diagnose()})
            if path == "/api/localenv/setup/logs":
                try:
                    since = int(query.get("since", ["0"])[0])
                except ValueError:
                    since = 0
                return self._json({"ok": True, "setup": localenv.setup_snapshot(since)})
            m = re.match(r"^/api/job/([A-Za-z0-9-]+)(?:/(download|raw))?$", path)
            if m:
                jid, action = m.group(1), m.group(2)
                if action is None:
                    try:
                        since = int(query.get("since", ["0"])[0])
                    except ValueError:
                        since = 0
                    snap = runner.snapshot(jid, since)
                    if snap is None:
                        return self._err("任务不存在", 404)
                    return self._json({"ok": True, "job": snap})
                if action == "download":
                    kind = query.get("kind", ["om"])[0]
                    target = runner.download_target(jid, kind)
                    if target is None:
                        return self._err("产物不存在或尚未生成", 404)
                    return self._serve_file_download(target)
                if action == "raw":
                    # 读取任务目录内的文本文件（aipp.cfg / atc.log / command.txt / deploy_guide.txt / *.labels.json）
                    name = query.get("name", ["aipp.cfg"])[0]
                    allowed = name in ("aipp.cfg", "atc.log", "command.txt", "convert.sh", "deploy_guide.txt") or bool(
                        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\.labels\.json", name)
                    )
                    if not allowed:
                        return self._err("不允许读取该文件", 403)
                    p = runner.jobs_dir() / jid / name
                    if not p.is_file():
                        return self._err("文件不存在", 404)
                    return self._send(200, p.read_bytes(), "text/plain; charset=utf-8")
            return self._err("未找到", 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self._err("服务器错误: %s" % exc, 500)

    def _serve_static(self, name: str):
        if not re.match(r"^[A-Za-z0-9_.-]+$", name) or name.startswith("."):
            return self._err("非法路径", 400)
        fp = WEB_DIR / name
        if not fp.is_file():
            return self._err("资源不存在", 404)
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
            ".json": "application/json; charset=utf-8",
            ".png": "image/png",
            ".ico": "image/x-icon",
        }.get(fp.suffix.lower(), "application/octet-stream")
        self._send(200, fp.read_bytes(), ctype)

    def _serve_file_download(self, fp: Path):
        name = fp.name
        ascii_name = re.sub(r"[^A-Za-z0-9_.-]", "_", name) or "download.bin"
        quoted = urllib.parse.quote(name)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(fp.stat().st_size))
        self.send_header("Content-Disposition", "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, quoted))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            with open(fp, "rb") as fh:
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    # ---------------------------------------------------------------- POST
    def do_POST(self):
        try:
            u = urllib.parse.urlparse(self.path)
            path = u.path
            query = urllib.parse.parse_qs(u.query)
            if path == "/api/upload":
                name = query.get("name", ["model.onnx"])[0]
                return self._handle_upload(name)
            if path == "/api/preview":
                body = self._read_json()
                res = runner.preview(str(body.get("job_id") or ""), body.get("params") or {})
                return self._json({"ok": True, "preview": res})
            if path == "/api/convert":
                body = self._read_json()
                job = runner.start_convert(str(body.get("job_id") or ""), body.get("params") or {})
                return self._json({"ok": True, "job_id": job["id"]})
            if path == "/api/opset/convert":
                body = self._read_json()
                res = runner.convert_model_opset(str(body.get("job_id") or ""), body.get("target") or 13)
                return self._json({"ok": True, **res})
            if path == "/api/ssh/test":
                body = self._read_json()
                res = runner.ssh_test(body.get("ssh") or {})
                return self._json({"ok": True, "result": res})
            if path == "/api/device/deploy":
                body = self._read_json()
                res = runner.deploy_to_device(str(body.get("job_id") or ""), body.get("device") or {})
                return self._json({"ok": True, "deploy": res})
            if path == "/api/diagnose":
                body = self._read_json()
                text = str(body.get("text") or "")[:200000]
                ctx = str(body.get("context") or "auto")
                if ctx == "convert":
                    d = diag.diagnose_convert(text, error=str(body.get("error") or ""))
                elif ctx == "setup":
                    d = diag.diagnose_setup(text, error=str(body.get("error") or ""))
                elif ctx == "device":
                    d = diag.diagnose_device(text, error=str(body.get("error") or ""))
                else:
                    d = diag.diagnose_generic(text)
                return self._json({"ok": True, "diag": d, "text": diag.format_text(d)})
            if path == "/api/localenv/setup":
                body = self._read_json()
                if localenv.setup_running():
                    raise ValueError("本机环境配置正在进行中，请等待完成")
                if not body.get("force"):
                    dg = localenv.diagnose()
                    if dg.get("ready"):
                        raise ValueError("本机环境已就绪，无需再次配置")
                    if dg.get("next_action") == "bios":
                        raise ValueError(dg.get("bios_tip") or "请先在 BIOS 中开启 CPU 虚拟化（VT-x）")
                snap = localenv.start_setup(body)
                return self._json({"ok": True, "setup": snap})
            return self._err("未找到", 404)
        except (ValueError, OnnxParseError, runner.RunError) as exc:
            return self._err(str(exc), 400)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self._err("服务器错误: %s" % exc, 500)

    def _handle_upload(self, filename: str):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._err("Content-Length 非法", 400)
        if length <= 0:
            return self._err("模型文件为空", 400)
        if length > MAX_UPLOAD:
            return self._err("模型文件超过 4GB 上限", 413)
        jid, target, stored = runner.begin_upload(filename)
        tmp = target.with_name(target.name + ".part")
        try:
            remaining = length
            with open(tmp, "wb") as fh:
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    remaining -= len(chunk)
            if remaining != 0:
                raise ValueError("上传中断，文件不完整")
            os.replace(tmp, target)
            job = runner.finish_upload(jid, stored, target, filename)
        except Exception as exc:  # noqa: BLE001
            try:
                tmp.unlink(missing_ok=True)
                target.unlink(missing_ok=True)
            except OSError:
                pass
            import shutil
            shutil.rmtree(runner.jobs_dir() / jid, ignore_errors=True)
            if isinstance(exc, (ValueError, OnnxParseError)):
                return self._err(str(exc), 400)
            traceback.print_exc()
            return self._err("上传失败: %s" % exc, 500)
        return self._json({"ok": True, "job_id": jid, "model": job["model"]})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def instance_file() -> Path:
    return data_root() / "instance.json"


def running_instance() -> int | None:
    """同一数据目录已有实例在跑时返回它的端口。

    以前多开时第二个实例会自动顺延到 8766，但两个进程共用同一份数据目录（setup.log / localenv.json），
    页面各看各的内存状态，会出现「一个窗口说失败、另一个在跑」的错乱。现在只允许一个实例。
    """
    try:
        info = json.loads(instance_file().read_text(encoding="utf-8"))
        port = int(info.get("port") or 0)
    except (OSError, ValueError, TypeError):
        return None
    if not (1024 < port < 65536):
        return None
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/env" % port, timeout=1.5) as r:
            env = (json.loads(r.read().decode("utf-8")) or {}).get("env") or {}
    except Exception:  # noqa: BLE001
        return None
    if env.get("app") != APP_NAME:
        return None
    ver = str(env.get("version") or "")
    if ver and ver != VERSION:
        # 旧版本实例还占着 8765：不能再复用它（否则用户双击新 exe 看到的还是旧界面），
        # 返回 None 让当前版本另起一个端口（8766…）并在新标签页打开。
        print("检测到旧版实例 v%s 仍在端口 %d 运行；当前 v%s 将另起端口。" % (ver, port, VERSION))
        return None
    return port


def pick_port(preferred: int) -> int:
    for port in range(preferred, preferred + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main(argv=None):
    ap = argparse.ArgumentParser(description=APP_NAME + " - ONNX 转昇腾 OM 离线模型工具")
    ap.add_argument("--port", type=int, default=int(os.environ.get("ONNX2OM_PORT", "8765")), help="监听端口（默认 8765，被占用会自动顺延）")
    ap.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    args = ap.parse_args(argv)

    root = data_root()
    existing = running_instance()
    if existing:
        url = "http://127.0.0.1:%d/" % existing
        print("%s 已在运行：%s（不重复启动，直接复用已有窗口）" % (APP_NAME, url))
        if not args.no_browser:
            try:
                webbrowser.open(url)
            except Exception:  # noqa: BLE001
                pass
        return
    runner.init(root)
    localenv.init(root)
    port = pick_port(args.port)
    httpd = Server(("127.0.0.1", port), Handler)
    url = "http://127.0.0.1:%d/" % port
    try:
        instance_file().write_text(json.dumps({"port": port, "pid": os.getpid(), "version": VERSION,
                                               "started": time.time()}), encoding="utf-8")
    except OSError:
        pass
    print("=" * 62)
    print("  %s v%s" % (APP_NAME, VERSION))
    print("  地址   : %s" % url)
    print("  数据目录: %s" % runner.jobs_dir().resolve())
    if runner._which_atc():
        print("  本机 atc: %s" % runner._which_atc())
    elif localenv.ready_for_use():
        print("  本机 atc: 通过 WSL(%s) 中的 CANN 使用" % localenv.DISTRO)
    else:
        print("  本机 atc: 未配置（Windows 可在页面「本机 ATC」里一键配置 WSL2+CANN）")
    print("  按 Ctrl+C 退出")
    print("=" * 62, flush=True)

    if not args.no_browser:
        def _open():
            time.sleep(0.6)
            try:
                webbrowser.open(url)
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=_open, daemon=True).start()

    try:
        httpd.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\n已退出")
    finally:
        httpd.server_close()
        try:
            info = json.loads(instance_file().read_text(encoding="utf-8"))
            if int(info.get("port") or 0) == port:
                instance_file().unlink(missing_ok=True)
        except (OSError, ValueError, TypeError):
            pass


if __name__ == "__main__":
    main()
