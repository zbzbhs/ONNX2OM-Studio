"""任务执行器：上传解析、三种执行方式（本机 ATC / 远程 SSH / 导出离线包）、作业状态与历史。"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

from . import atc, diag, localenv, onnx_reader, opset_conv

# 由 app.py 在启动时初始化
ROOT: Path | None = None
JOBS: dict[str, dict] = {}
_LOCK = threading.RLock()


class RunError(Exception):
    pass


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def init(root):
    global ROOT
    ROOT = Path(root)
    jobs_dir().mkdir(parents=True, exist_ok=True)


def jobs_dir() -> Path:
    assert ROOT is not None, "runner 未初始化"
    return ROOT / "jobs"


def new_job_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def safe_model_name(filename: str) -> str:
    """把上传的模型文件名清洗成 ATC 友好的 ASCII 文件名（保留 .onnx 后缀）。"""
    base = os.path.basename((filename or "").replace("\\", "/")).strip()
    stem, ext = os.path.splitext(base)
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("._-") or "model"
    return stem[:64] + ".onnx"


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json(path: Path, data: dict):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _save_meta(job: dict):
    jid = job["id"]
    jd = jobs_dir() / jid
    meta = {k: v for k, v in job.items() if k != "logs"}
    meta["log_total"] = len(job.get("logs") or [])
    try:
        _write_json(jd / "meta.json", meta)
    except OSError:
        pass


def _load_meta(job_id: str) -> dict | None:
    path = jobs_dir() / job_id / "meta.json"
    if not path.is_file():
        return None
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    meta.setdefault("logs", [])
    return meta


def get_job(job_id: str) -> dict | None:
    with _LOCK:
        if job_id in JOBS:
            return JOBS[job_id]
        meta = _load_meta(job_id)
        if meta is not None:
            meta["logs"] = []
            JOBS[job_id] = meta
        return meta


def _append_log(job: dict, line: str):
    logs = job.setdefault("logs", [])
    logs.append(line)
    job["updated"] = time.time()


# --------------------------------------------------------------------------
# 上传
# --------------------------------------------------------------------------
def begin_upload(filename: str):
    """返回 (job_id, 目标文件路径, 存储文件名)。调用方负责写入数据后调 finish_upload。"""
    jid = new_job_id()
    jd = jobs_dir() / jid
    jd.mkdir(parents=True, exist_ok=False)
    stored = safe_model_name(filename)
    return jid, jd / stored, stored


def finish_upload(job_id: str, stored: str, abs_path: Path, original_name: str) -> dict:
    jd = jobs_dir() / job_id
    try:
        model = onnx_reader.parse_onnx_file(str(abs_path))
    except Exception:
        shutil.rmtree(jd, ignore_errors=True)
        raise
    model["file"] = stored
    model["original_name"] = original_name
    model["abs_path"] = str(abs_path)
    job = {
        "id": job_id,
        "created": time.time(),
        "updated": time.time(),
        "status": "uploaded",
        "stage": "",
        "model": model,
        "params": None,
        "command": "",
        "result": None,
        "error": "",
        "logs": [],
        "mode": "",
    }
    with _LOCK:
        JOBS[job_id] = job
        _save_meta(job)
    return job


def convert_model_opset(job_id: str, target: int = opset_conv.TARGET_OPSET) -> dict:
    """把已上传模型无损改写为低 opset（默认 13），生成一个新任务/新副本，不改原文件。"""
    job = get_job(job_id)
    if not job:
        raise ValueError("找不到已上传的模型，请重新导入")
    model = job["model"]
    src = jobs_dir() / job_id / model["file"]
    if not src.is_file():
        raise ValueError("模型文件不存在，请重新导入")
    data = src.read_bytes()
    new_data, info = opset_conv.convert_bytes(data, int(target or opset_conv.TARGET_OPSET))
    orig_name = model.get("original_name") or model["file"]
    stem, _ext = os.path.splitext(orig_name)
    new_name = (stem + "_opset%d.onnx" % info["to_opset"])[:120]
    jid, dest, stored = begin_upload(new_name)
    dest.write_bytes(new_data)
    try:
        new_job = finish_upload(jid, stored, dest, new_name)
    except Exception:
        shutil.rmtree(jobs_dir() / jid, ignore_errors=True)
        raise
    return {"job_id": jid, "model": new_job["model"], "from_job_id": job_id, "info": info}


# --------------------------------------------------------------------------
# 预览（命令 / AIPP / 脚本）
# --------------------------------------------------------------------------
def preview(job_id: str, payload: dict) -> dict:
    job = get_job(job_id)
    if not job:
        raise ValueError("找不到已上传的模型，请重新导入")
    model = job["model"]
    model_name = model["file"]
    cfg = atc.build_config(payload, model)
    aipp_cfg = atc.build_aipp_cfg(cfg["aipp"]) if cfg["aipp"] else ""
    warnings = _collect_warnings(cfg, model)
    classes = _resolve_labels(payload or {}, model, cfg)
    command = atc.display_command(cfg, model_name)
    return {
        "command": command,
        "aipp_cfg": aipp_cfg,
        "output_name": cfg["output_name"],
        "input_shape": cfg["input_shape"],
        "warnings": warnings,
        "argv": atc.build_atc_argv(cfg, model_name),
        "preset": cfg.get("preset") or "",
        "labels": {"name": cfg["output_name"] + ".labels.json", "classes": classes, "count": len(classes)},
        "board_guide": atc.build_board_guide(cfg, model_name, bool(classes), classes, command),
    }


def _resolve_labels(payload: dict, model: dict, cfg: dict) -> list[str]:
    """类别名：界面显式提交的 labels 优先（允许清空）；没有提交该字段时回退到 ONNX 元数据里的 names。"""
    if isinstance(payload, dict) and "labels" in payload and payload.get("labels") is not None:
        return atc.clean_labels(payload.get("labels"))
    return atc.clean_labels(model.get("labels") or [])


def _deploy_info(jd: Path, cfg: dict, model_name: str, labels: list[str]):
    """写出 deploy_guide.txt，并返回 (labels 文件信息 | None, 上板指引文本)。"""
    lpath = jd / (cfg["output_name"] + ".labels.json")
    linfo = None
    if labels and lpath.is_file():
        linfo = _file_info(lpath)
        linfo["count"] = len(labels)
        linfo["classes"] = labels[:200]
    guide = atc.build_board_guide(cfg, model_name, bool(linfo), labels, atc.display_command(cfg, model_name))
    try:
        (jd / "deploy_guide.txt").write_text(guide, encoding="utf-8")
    except OSError:
        pass
    return linfo, guide


def _collect_warnings(cfg: dict, model: dict) -> list[str]:
    warns = []
    if cfg["aipp"]:
        warns.append("已启用 AIPP：模型输入将按 UINT8 图像处理（输入格式 %s），推理时直接喂原始图像即可。" % cfg["aipp"]["format"])
    if "~" in cfg["input_shape"] and cfg["input_format"] != "ND":
        warns.append("input_shape 使用了范围写法（如 1~8），通常需要把输入格式设为 ND。")
    opset = model.get("opset")
    if isinstance(opset, int) and opset >= 18:
        warns.append("模型 opset=%d 偏高，旧版 CANN 可能不识别部分算子；可点下方「转为 opset 13 兼容版」一键降级（或训练时用 opset=12 重新导出 ONNX）。" % opset)
    if cfg["soc_version"].startswith("Ascend310") and model.get("size", 0) > 2 * 1024 ** 3:
        warns.append("模型超过 2GB，310 系列板端内存可能不足，建议先简化/量化模型。")
    if not cfg["aipp"] and any(it["fp16"] for it in cfg["inputs"]):
        warns.append("已指定 FP16 输入节点：模型输入将按 FP16 接收数据，请确认推理侧数据格式一致。")
    if model.get("size", 0) < 1024:
        warns.append("模型文件仅 %s，远小于正常训练产物（YOLOv8n best.onnx 约 6MB）；请确认不是空文件/占位文件。" % model.get("size_human", "0 B"))
    preset = atc.PRESET_MAP.get(cfg.get("preset") or "")
    if preset and cfg["soc_version"] != preset["soc_version"]:
        warns.append("当前预设面向 %s，但 soc_version 被改成了 %s；请确认与设备的 npu-smi info 一致。" % (preset["short"], cfg["soc_version"]))
    return warns


# --------------------------------------------------------------------------
# 开始转换
# --------------------------------------------------------------------------
def _sanitized_payload(payload: dict) -> dict:
    """写入 meta 的参数副本：去掉密码等敏感信息。"""
    p = {k: v for k, v in (payload or {}).items() if k != "ssh"}
    ssh = (payload or {}).get("ssh") or {}
    p["ssh"] = {k: ssh.get(k) for k in ("host", "port", "user", "remote_dir", "cann_env") if ssh.get(k) not in (None, "")}
    return p


def start_convert(job_id: str, payload: dict) -> dict:
    with _LOCK:
        job = get_job(job_id)
        if not job:
            raise ValueError("找不到模型，请重新导入")
        if job["status"] in ("queued", "running"):
            raise ValueError("该任务正在转换中，请等待完成")
        model = job["model"]
        cfg = atc.build_config(payload or {}, model)
        model_name = model["file"]
        jd = jobs_dir() / job_id
        ssh = (payload or {}).get("ssh") or {}

        # 落盘本次转换的配套文件
        aipp_path = jd / "aipp.cfg"
        if cfg["aipp"]:
            aipp_path.write_text(atc.build_aipp_cfg(cfg["aipp"]), encoding="utf-8")
        elif aipp_path.exists():
            aipp_path.unlink()
        sh_text = atc.build_convert_sh(
            cfg, model_name,
            cann_env=str(ssh.get("cann_env") or "").strip(),
            atc_path=(cfg["atc_path"] if cfg["mode"] in ("ssh", "local") else ""),
        )
        (jd / "convert.sh").write_text(sh_text.replace("\r\n", "\n"), encoding="utf-8", newline="\n")
        command = atc.display_command(cfg, model_name)
        (jd / "command.txt").write_text(command + "\n", encoding="utf-8")

        # 类别文件：与 .om 同目录、同前缀（称重程序约定 <name>.labels.json）
        labels = _resolve_labels(payload or {}, model, cfg)
        labels_path = jd / (cfg["output_name"] + ".labels.json")
        try:
            if labels:
                labels_path.write_text(atc.build_labels(labels), encoding="utf-8", newline="\n")
            elif labels_path.exists():
                labels_path.unlink()
        except OSError:
            pass

        job["logs"] = []
        job["status"] = "queued"
        job["stage"] = "准备中"
        job["error"] = ""
        job["result"] = None
        job["diag"] = None
        job["labels"] = labels
        job["params"] = cfg
        job["mode"] = cfg["mode"]
        job["command"] = command
        job["payload"] = _sanitized_payload(payload or {})
        job["updated"] = time.time()
        _save_meta(job)

    t = threading.Thread(target=_run_job, args=(job, cfg, payload or {}, model), daemon=True)
    t.start()
    return job


def _set_status(job: dict, status: str, stage: str = "", error: str = ""):
    with _LOCK:
        job["status"] = status
        job["stage"] = stage
        job["error"] = error
        job["updated"] = time.time()
        _save_meta(job)


def _file_info(path: Path) -> dict:
    return {
        "name": path.name,
        "path": str(path.resolve()),
        "size": path.stat().st_size,
        "size_human": onnx_reader.human_size(path.stat().st_size),
        "sha256": sha256_file(path),
    }


def _find_om(jd: Path, out_name: str) -> Path | None:
    cand = jd / (out_name + ".om")
    if cand.is_file() and cand.stat().st_size > 0:
        return cand
    oms = sorted(glob.glob(str(jd / "*.om")), key=lambda p: os.path.getmtime(p), reverse=True)
    for p in oms:
        if os.path.getsize(p) > 0:
            return Path(p)
    return None


def _run_job(job: dict, cfg: dict, payload: dict, model: dict):
    t0 = time.time()
    jd = jobs_dir() / job["id"]
    model_name = model["file"]
    _set_status(job, "running", "执行中")
    try:
        mode = cfg["mode"]
        if mode == "export":
            _run_export(job, cfg, payload, model, jd, model_name, t0)
        elif mode == "local":
            _run_local(job, cfg, payload, model, jd, model_name, t0)
        elif mode == "ssh":
            _run_ssh(job, cfg, payload, model, jd, model_name, t0)
        else:
            raise RunError("未知的执行方式")
    except RunError as exc:
        _append_log(job, "[ONNX2OM] 失败: %s" % exc)
        job["diag"] = _diagnose_failure(job, jd, cfg, model, str(exc))
        _set_status(job, "failed", "失败", str(exc))
    except Exception as exc:  # noqa: BLE001 —— 线程里任何异常都要落到任务状态上
        _append_log(job, "[ONNX2OM] 内部错误: %r" % exc)
        job["diag"] = _diagnose_failure(job, jd, cfg, model, "内部错误: %s" % exc)
        _set_status(job, "failed", "失败", "内部错误: %s" % exc)


def _diagnose_failure(job: dict, jd: Path, cfg: dict | None, model: dict | None, error: str) -> dict:
    """读取 atc.log 并生成诊断；自身绝不能抛异常。"""
    try:
        text = ""
        lp = jd / "atc.log"
        if lp.is_file():
            try:
                text = lp.read_text(encoding="utf-8", errors="replace")[-400_000:]
            except OSError:
                text = ""
        if not text:
            text = "\n".join(str(x) for x in (job.get("logs") or [])[-80:])
        d = diag.diagnose_convert(text, error=error or "", cfg=cfg, model=model)
        _append_log(job, "[ONNX2OM] 自动诊断: %s" % d["title"])
        for i, s in enumerate(d.get("steps") or [], 1):
            _append_log(job, "[ONNX2OM]   建议%d: %s" % (i, s))
        return d
    except Exception:  # noqa: BLE001
        return {
            "context": "convert", "matched": False, "id": "",
            "title": "转换失败", "cause": error or "请查看日志",
            "steps": ["查看日志中第一条 ERROR 行", "确认 soc_version 与输入 shape 后重试"],
            "actions": [{"id": "retry", "label": "重试转换"}], "excerpt": [],
        }


# ------------------------------ 导出离线包 ------------------------------
def _run_export(job, cfg, payload, model, jd: Path, model_name: str, t0: float):
    _append_log(job, "[ONNX2OM] 正在生成离线转换包 ...")
    out = cfg["output_name"]
    zip_path = jd / ("onnx2om_%s.zip" % out)
    preview_cmd = atc.display_command(cfg, model_name)
    labels = job.get("labels") or []
    linfo, guide = _deploy_info(jd, cfg, model_name, labels)
    readme = atc.build_readme(cfg, model_name, model, preview_cmd, labels=labels, board_guide=guide)
    files = [(jd / model_name, model_name), (jd / "convert.sh", "convert.sh")]
    if cfg["aipp"]:
        files.append((jd / "aipp.cfg", "aipp.cfg"))
    if linfo:
        files.append((jd / linfo["name"], linfo["name"]))
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for src, arc in files:
            zf.write(src, arc)
        zf.writestr("README.txt", readme.encode("utf-8-sig"))
    contents = [model_name, "convert.sh"] + (["aipp.cfg"] if cfg["aipp"] else []) + ([linfo["name"]] if linfo else []) + ["README.txt"]
    _append_log(job, "[ONNX2OM] 包内容: %s" % ", ".join(contents))
    if linfo:
        _append_log(job, "[ONNX2OM] 类别文件: %s（%d 类，与 .om 同目录同前缀）" % (linfo["name"], linfo["count"]))
    _append_log(job, "[ONNX2OM] 转换包已生成: %s" % zip_path.resolve())
    _append_log(job, "[ONNX2OM] 用法: 解压后进入目录执行  bash convert.sh")
    info = _file_info(zip_path)
    job["result"] = {"mode": "export", "zip": info, "labels": linfo, "deploy": guide, "duration": round(time.time() - t0, 2)}
    _set_status(job, "success", "已生成")


# ------------------------------ 本机 ATC ------------------------------
def _which_atc():
    for name in ("atc", "atc.exe", "atc.bat", "atc.cmd"):
        p = shutil.which(name)
        if p:
            return p
    return None


def _run_local_wsl(job, cfg, payload, model, jd: Path, model_name: str, t0: float):
    """Windows + WSL2 一键环境：在本机 WSL 发行版里调用 CANN atc 转换。"""
    st = localenv.quick_status()
    _append_log(job, "[ONNX2OM] 执行方式: 本机 WSL（%s）+ CANN %s" % (localenv.DISTRO, st.get("cann_version") or localenv.CANN_VERSION))
    _append_log(job, "[ONNX2OM] WSL 内 atc: %s" % (st.get("atc") or "?"))
    _append_log(job, "[ONNX2OM] 命令: %s" % job.get("command", ""))
    _append_log(job, "")
    try:
        rc = localenv.run_convert(jd, job["id"], lambda line: _append_log(job, line), timeout=3600)
    except localenv.SetupFail as exc:
        raise RunError(exc.message)
    except Exception as exc:  # noqa: BLE001
        raise RunError("WSL 转换执行失败：%s" % exc)
    _append_log(job, "")
    if rc != 0:
        raise RunError("atc 退出码 %d，详见上方日志或 %s" % (rc, jd / "atc.log"))
    om = _find_om(jd, cfg["output_name"])
    if om is None:
        raise RunError("atc 返回 0，但没有找到生成的 .om 文件（检查 atc.log 中的输出路径）")
    info = _file_info(om)
    linfo, guide = _deploy_info(jd, cfg, model_name, job.get("labels") or [])
    job["result"] = {"mode": "local_wsl", "om": info, "rc": rc, "duration": round(time.time() - t0, 2),
                     "labels": linfo, "deploy": guide}
    _append_log(job, "[ONNX2OM] 转换成功 -> %s  (%s)" % (info["path"], info["size_human"]))
    if linfo:
        _append_log(job, "[ONNX2OM] 类别文件 -> %s  (%d 类)" % (linfo["path"], linfo["count"]))
    _set_status(job, "success", "已完成")


def _run_local(job, cfg, payload, model, jd: Path, model_name: str, t0: float):
    atc_bin = cfg["atc_path"] or _which_atc()
    if not atc_bin and sys.platform == "win32" and localenv.ready_for_use():
        return _run_local_wsl(job, cfg, payload, model, jd, model_name, t0)
    if not atc_bin:
        hint = ""
        if sys.platform == "win32":
            try:
                dg = localenv.diagnose()
                na = dg.get("next_action")
                if na == "bios":
                    hint = "本机环境尚未可用：需要先在 BIOS 开启 CPU 虚拟化（VT-x）；"
                elif not dg.get("ready"):
                    hint = "可在「03 执行方式 → 本机 ATC」点「一键配置本机环境」自动安装 WSL2 + CANN；"
            except Exception:  # noqa: BLE001
                hint = ""
        raise RunError(
            "未找到 atc 可执行文件。ATC 只随 Linux 版 CANN Toolkit 提供，Windows 无法直接运行；"
            + hint + "也可改用「远程 SSH」或「导出离线包」，或安装 CANN / WSL 后在此填写 atc 路径。"
        )
    if os.path.sep in atc_bin or "/" in atc_bin:
        if not os.path.isfile(atc_bin):
            raise RunError("指定的 atc 路径不存在：%s" % atc_bin)
    argv = [atc_bin] + atc.build_atc_argv(cfg, model_name)
    _append_log(job, "[ONNX2OM] 执行: %s" % job.get("command", ""))
    _append_log(job, "[ONNX2OM] 工作目录: %s" % jd.resolve())
    _append_log(job, "")

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    log_path = jd / "atc.log"
    try:
        proc = subprocess.Popen(
            argv, cwd=str(jd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=creationflags,
        )
    except OSError as exc:
        raise RunError("启动 atc 失败：%s" % exc)

    with open(log_path, "w", encoding="utf-8", errors="replace") as logf:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            logf.write(line + "\n")
            logf.flush()
            _append_log(job, line)
    rc = proc.wait()
    _append_log(job, "")
    if rc != 0:
        raise RunError("atc 退出码 %d，详见上方日志或 %s" % (rc, log_path))

    om = _find_om(jd, cfg["output_name"])
    if om is None:
        raise RunError("atc 返回 0，但没有找到生成的 .om 文件（检查 atc.log 中的输出路径）")
    info = _file_info(om)
    linfo, guide = _deploy_info(jd, cfg, model_name, job.get("labels") or [])
    job["result"] = {"mode": "local", "om": info, "rc": rc, "duration": round(time.time() - t0, 2),
                     "labels": linfo, "deploy": guide}
    _append_log(job, "[ONNX2OM] 转换成功 -> %s  (%s)" % (info["path"], info["size_human"]))
    if linfo:
        _append_log(job, "[ONNX2OM] 类别文件 -> %s  (%d 类)" % (linfo["path"], linfo["count"]))
    _set_status(job, "success", "已完成")


# ------------------------------ 远程 SSH ------------------------------
def _ssh_connect(ssh: dict, timeout: int = 15):
    try:
        import paramiko  # 延迟导入：没装也不影响本机 / 导出模式
    except ImportError:
        raise RunError("缺少 paramiko 库，SSH 模式不可用。请执行: pip install paramiko")
    host = str(ssh.get("host") or "").strip()
    if not host:
        raise RunError("请填写 SSH 主机地址")
    try:
        port = int(ssh.get("port") or 22)
    except (TypeError, ValueError):
        raise RunError("SSH 端口必须是数字")
    user = str(ssh.get("user") or "root").strip() or "root"
    password = ssh.get("password") or None
    key_path = str(ssh.get("key_path") or "").strip() or None
    passphrase = ssh.get("passphrase") or None
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            hostname=host, port=port, username=user,
            password=password, key_filename=key_path, passphrase=passphrase,
            timeout=timeout, banner_timeout=timeout, auth_timeout=timeout,
            allow_agent=True, look_for_keys=not (password or key_path),
        )
    except Exception as exc:  # noqa: BLE001
        raise RunError("SSH 连接 %s@%s:%s 失败：%s" % (user, host, port, exc))
    return client


def _exec_capture(client, cmd: str, timeout: int = 20) -> tuple[int, str]:
    """执行远端命令并收集全部输出，返回 (退出码, 文本)。"""
    chan = client.get_transport().open_session()
    chan.settimeout(0.5)
    chan.exec_command(cmd)
    out = b""
    start = time.time()
    while True:
        if chan.recv_ready():
            data = chan.recv(65536)
            if data:
                out += data
        if chan.recv_stderr_ready():
            data = chan.recv_stderr(65536)
            if data:
                out += data
        if chan.exit_status_ready():
            while chan.recv_ready():
                out += chan.recv(65536)
            while chan.recv_stderr_ready():
                out += chan.recv_stderr(65536)
            break
        if time.time() - start > timeout:
            chan.close()
            raise RunError("远端命令超时：%s" % cmd)
        time.sleep(0.05)
    rc = chan.recv_exit_status()
    chan.close()
    return rc, out.decode("utf-8", "replace")


def _exec_stream(client, cmd: str, on_line, timeout: int = 3600) -> int:
    """执行远端命令并逐行回调输出，返回退出码。"""
    chan = client.get_transport().open_session()
    chan.settimeout(0.5)
    chan.exec_command(cmd)
    buf = b""
    start = time.time()
    last_data = start
    while True:
        got = False
        while chan.recv_ready():
            data = chan.recv(65536)
            if not data:
                break
            got = True
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                on_line(line.rstrip(b"\r").decode("utf-8", "replace"))
        while chan.recv_stderr_ready():
            data = chan.recv_stderr(65536)
            if not data:
                break
            got = True
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                on_line(line.rstrip(b"\r").decode("utf-8", "replace"))
        if got:
            last_data = time.time()
        if chan.exit_status_ready():
            # 排空剩余缓冲
            while chan.recv_ready():
                buf += chan.recv(65536)
            while chan.recv_stderr_ready():
                buf += chan.recv_stderr(65536)
            break
        if time.time() - start > timeout:
            chan.close()
            raise RunError("远端转换超时（超过 %d 秒）" % timeout)
        time.sleep(0.05)
    if buf:
        on_line(buf.rstrip(b"\r").decode("utf-8", "replace"))
    rc = chan.recv_exit_status()
    chan.close()
    return rc


def _expand_remote(p: str, home: str) -> str:
    p = (p or "").strip()
    if not p:
        return home.rstrip("/") + "/onnx2om_work"
    if p == "~":
        return home
    if p.startswith("~/"):
        return home.rstrip("/") + p[1:]
    if not p.startswith("/"):
        return home.rstrip("/") + "/" + p
    return p.rstrip("/") or "/"


def ssh_test(ssh: dict) -> dict:
    """测试连接并探测远端环境：主机、架构、npu-smi、atc 路径。"""
    try:
        client = _ssh_connect(ssh, timeout=12)
    except RunError as exc:
        return {"ok": False, "text": str(exc)}
    try:
        lines = []
        rc, out = _exec_capture(client, "echo \"host: $(hostname 2>/dev/null)\"; echo \"arch: $(uname -m 2>/dev/null)\"; echo \"home: $HOME\"", timeout=12)
        lines.append(out.strip())
        rc, out = _exec_capture(
            client,
            "if command -v npu-smi >/dev/null 2>&1; then npu-smi info 2>&1 | head -22; else echo 'npu-smi: 未安装（纯离线编译环境可不装 NPU 驱动）'; fi",
            timeout=20,
        )
        lines.append(out.strip())
        steps = []
        cann_env = str(ssh.get("cann_env") or "").strip()
        if cann_env:
            steps.append(". %s >/dev/null 2>&1 || true" % shlex.quote(cann_env))
        steps += [
            'if ! command -v atc >/dev/null 2>&1; then for f in /usr/local/Ascend/ascend-toolkit/set_env.sh '
            '/usr/local/Ascend/ascend-toolkit/latest/set_env.sh /usr/local/Ascend/cann/set_env.sh '
            '/usr/local/Ascend/cann-*/set_env.sh "$HOME/Ascend/ascend-toolkit/set_env.sh"; do '
            '[ -f "$f" ] && . "$f" >/dev/null 2>&1 || true; command -v atc >/dev/null 2>&1 && break; done; fi',
            'A=$(command -v atc 2>/dev/null || true)',
            'if [ -n "$A" ]; then echo "atc: $A"; (atc --version 2>&1 | head -2) || true; '
            'else echo "atc: 未找到（请检查 CANN Toolkit 是否安装 / cann_env 路径是否正确）"; fi',
        ]
        probe = "; ".join(steps)
        rc, out = _exec_capture(client, probe, timeout=40)
        lines.append(out.strip())
        ok = ("atc: /" in out) or ("atc: ~" in out) or (bool(re.search(r"atc:\s+\S+", out)) and "未找到" not in out)
        return {"ok": bool(ok), "text": "\n".join(x for x in lines if x)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "text": "探测失败：%s" % exc}
    finally:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


def _run_ssh(job, cfg, payload, model, jd: Path, model_name: str, t0: float):
    ssh = payload.get("ssh") or {}
    host = str(ssh.get("host") or "").strip()
    _append_log(job, "[ONNX2OM] 连接远程主机 %s@%s:%s ..." % (ssh.get("user") or "root", host, ssh.get("port") or 22))
    client = _ssh_connect(ssh)
    sftp = None
    try:
        rc, out = _exec_capture(client, "echo $HOME", timeout=12)
        home = out.strip().splitlines()[-1].strip() if out.strip() else "/root"
        rdir = _expand_remote(str(ssh.get("remote_dir") or ""), home) + "/" + job["id"]
        q = shlex.quote(rdir)
        _append_log(job, "[ONNX2OM] 远端工作目录: %s" % rdir)
        rc, out = _exec_capture(client, "mkdir -p %s" % q, timeout=15)
        if rc != 0:
            raise RunError("创建远端目录失败：%s" % (out.strip() or "rc=%d" % rc))

        sftp = client.open_sftp()
        _set_status(job, "running", "上传文件")
        uploads = [(jd / model_name, model_name), (jd / "convert.sh", "convert.sh")]
        if cfg["aipp"]:
            uploads.append((jd / "aipp.cfg", "aipp.cfg"))
        if job.get("labels"):
            lname = cfg["output_name"] + ".labels.json"
            uploads.append((jd / lname, lname))
        for local, name in uploads:
            _append_log(job, "[ONNX2OM] 上传 %s (%s)" % (name, onnx_reader.human_size(local.stat().st_size)))
            sftp.put(str(local), rdir + "/" + name)
        try:
            sftp.chmod(rdir + "/convert.sh", 0o755)
        except OSError:
            pass

        _set_status(job, "running", "远程编译")
        _append_log(job, "[ONNX2OM] 开始远程执行 convert.sh ...")
        _append_log(job, "")
        rc = _exec_stream(client, "bash %s/convert.sh" % q, lambda line: _append_log(job, line), timeout=3600)
        # 取回 atc.log
        log_local = jd / "atc.log"
        try:
            sftp.get(rdir + "/atc.log", str(log_local))
        except OSError:
            pass
        _append_log(job, "")

        # 下载 om
        _set_status(job, "running", "取回产物")
        remote_om = rdir + "/" + cfg["output_name"] + ".om"
        try:
            sftp.stat(remote_om)
        except OSError:
            rc_ls, ls_out = _exec_capture(client, "ls -1 %s/*.om 2>/dev/null | head -1" % q, timeout=10)
            cand = ls_out.strip().splitlines()[0].strip() if ls_out.strip() else ""
            if cand:
                remote_om = cand
            else:
                remote_om = ""
        if not remote_om:
            raise RunError("远程 atc 未生成 .om 文件（退出码 %d），请查看上方日志" % rc)
        local_om = jd / (cfg["output_name"] + ".om")
        sftp.get(remote_om, str(local_om))
        if rc != 0:
            raise RunError("远程 convert.sh 退出码 %d" % rc)
        if not local_om.is_file() or local_om.stat().st_size == 0:
            raise RunError("取回的 .om 文件为空")
        info = _file_info(local_om)
        linfo, guide = _deploy_info(jd, cfg, model_name, job.get("labels") or [])
        job["result"] = {"mode": "ssh", "om": info, "rc": rc, "duration": round(time.time() - t0, 2),
                         "remote": "%s:%s" % (host, remote_om), "labels": linfo, "deploy": guide}
        _append_log(job, "[ONNX2OM] 转换成功 -> %s  (%s)" % (info["path"], info["size_human"]))
        if linfo:
            _append_log(job, "[ONNX2OM] 类别文件 -> %s  (%d 类)" % (linfo["path"], linfo["count"]))
        _set_status(job, "success", "已完成")
    finally:
        for c in (sftp, client):
            if c is not None:
                try:
                    c.close()
                except Exception:  # noqa: BLE001
                    pass


# --------------------------------------------------------------------------
# 查询 / 下载 / 历史
# --------------------------------------------------------------------------
def snapshot(job_id: str, since: int = 0) -> dict | None:
    job = get_job(job_id)
    if not job:
        return None
    logs = job.get("logs") or []
    since = max(0, min(int(since or 0), len(logs)))
    return {
        "id": job["id"],
        "status": job["status"],
        "stage": job.get("stage", ""),
        "error": job.get("error", ""),
        "mode": job.get("mode", ""),
        "command": job.get("command", ""),
        "model": job.get("model"),
        "params": job.get("params"),
        "result": job.get("result"),
        "diag": job.get("diag"),
        "created": job.get("created"),
        "updated": job.get("updated"),
        "log_total": len(logs),
        "logs": logs[since:],
    }


def build_device_pack(job_id: str) -> Path | None:
    """把 .om 与同名 .labels.json 打成一个 zip，解压就是「同目录、同前缀」的一对文件。

    浏览器/Windows 重复下载时会把第二次的 .om 自动改名成 ``best (1).om``，
    而同名 .labels.json 仍是 ``best.labels.json``，称重程序按同前缀找不到类别文件，
    会把模型判成「OM 的 output 张量不兼容」。用打包下载可避免这一类改名失配。
    """
    job = get_job(job_id)
    if not job or not job.get("result"):
        return None
    res = job["result"]
    om = res.get("om") or {}
    jd = (jobs_dir() / job_id).resolve()
    try:
        om_path = Path(om["path"]).resolve() if om.get("path") else None
    except (KeyError, OSError):
        om_path = None
    if not om_path or not om_path.is_file() or jd not in om_path.parents:
        return None
    om_name = om.get("name") or om_path.name
    zip_path = jd / (Path(om_name).stem + "_om_labels.zip")
    labels = res.get("labels") or None
    lp = None
    if labels and labels.get("path"):
        try:
            cand = Path(labels["path"]).resolve()
            if cand.is_file() and jd in cand.parents:
                lp = cand
        except OSError:
            lp = None
    try:
        tmp = zip_path.with_suffix(".zip.tmp")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(om_path, om_name)
            if lp is not None:
                zf.write(lp, labels.get("name") or lp.name)
        os.replace(tmp, zip_path)
    except OSError:
        return None
    return zip_path if zip_path.is_file() else None


def deploy_to_device(job_id: str, device: dict | None = None) -> dict:
    """一键部署：把称重包(zip)通过 SSH 传到启智01桌面并解压，文件归属保持 HwHiAiUser。"""
    pack = build_device_pack(job_id)
    if not pack:
        return {"ok": False, "error": "尚未生成可部署的 OM/类别包，请先完成转换并确保已生成 .labels.json"}
    job = get_job(job_id) or {}
    res = job.get("result") or {}
    om = res.get("om") or {}
    linfo = res.get("labels") or {}
    dev = device or {}
    host = str(dev.get("host") or dev.get("ip") or "192.168.137.100").strip()
    user = str(dev.get("user") or "HwHiAiUser").strip() or "HwHiAiUser"
    password = str(dev.get("password") or "Mind@123")
    try:
        port = int(dev.get("port") or 22)
    except (TypeError, ValueError):
        port = 22
    workdir = str(dev.get("workdir") or "/home/%s/Desktop" % user).rstrip("/") or "/home/%s/Desktop" % user
    try:
        client = _ssh_connect({"host": host, "port": port, "user": user, "password": password}, timeout=8)
    except RunError as exc:
        return {
            "ok": False,
            "error": "%s。若设备未开机/网线未接/IP 不是 %s：请改用 U 盘把 %s 拷到设备桌面再解压。"
            % (exc, host, pack.name),
        }
    try:
        sftp = client.open_sftp()
        try:
            remote_zip = workdir.rstrip("/") + "/" + pack.name
            sftp.put(str(pack), remote_zip)
        finally:
            try:
                sftp.close()
            except Exception:  # noqa: BLE001
                pass
        qdir = shlex.quote(workdir)
        qzip = shlex.quote(pack.name)
        cmd = (
            "cd %s && (unzip -o %s >/dev/null 2>&1 || python3 -c \"import zipfile;zipfile.ZipFile('%s').extractall('.')\") "
            "&& (chown %s:%s %s %s 2>/dev/null || true) "
            "&& echo '--- 已部署文件 ---' && ls -l %s %s "
            "&& echo '--- 类别文件 ---' && cat %s"
            % (
                qdir, qzip, pack.name.replace("'", ""),
                shlex.quote(user), shlex.quote(user),
                shlex.quote(om.get("name") or "best.om"),
                shlex.quote(linfo.get("name") or "best.labels.json"),
                shlex.quote(om.get("name") or "best.om"),
                shlex.quote(linfo.get("name") or "best.labels.json"),
                shlex.quote(linfo.get("name") or "best.labels.json"),
            )
        )
        rc, out = _exec_capture(client, cmd, timeout=30)
        text = out.strip()
        ok = rc == 0 and (om.get("name") or "best.om") in text
        return {
            "ok": bool(ok),
            "text": text,
            "workdir": workdir,
            "om": om.get("name") or "best.om",
            "labels": linfo.get("name") or "best.labels.json",
            "classes": linfo.get("classes") or [],
            "error": "" if ok else ("设备端解压/校验失败（退出码 %d），可改用 U 盘解压 %s" % (rc, pack.name)),
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "上传/解压到称重机失败：%s" % exc}
    finally:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


def download_target(job_id: str, kind: str) -> Path | None:
    if kind in ("pack", "devicezip", "omzip"):
        return build_device_pack(job_id)
    job = get_job(job_id)
    if not job or not job.get("result"):
        return None
    res = job["result"]
    key = {"om": "om", "zip": "zip", "log": "log", "labels": "labels"}.get(kind, kind)
    if key == "log":
        p = jobs_dir() / job_id / "atc.log"
        return p if p.is_file() else None
    info = res.get(key)
    if not info:
        return None
    p = Path(info["path"]).resolve()
    base = (jobs_dir() / job_id).resolve()
    if base not in p.parents and p.parent != base:
        return None
    return p if p.is_file() else None


def history(limit: int = 30) -> list[dict]:
    items = []
    base = jobs_dir()
    if not base.is_dir():
        return items
    for d in sorted(base.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
        meta = _load_meta(d.name)
        if not meta:
            continue
        model = meta.get("model") or {}
        res = meta.get("result") or {}
        items.append({
            "id": meta["id"],
            "created": meta.get("created"),
            "status": meta.get("status"),
            "mode": meta.get("mode", ""),
            "file": model.get("file", ""),
            "size_human": model.get("size_human", ""),
            "soc": (meta.get("params") or {}).get("soc_version", ""),
            "output_name": (meta.get("params") or {}).get("output_name", ""),
            "has_om": bool(res.get("om")),
            "has_zip": bool(res.get("zip")),
            "duration": res.get("duration"),
        })
    return items


def remove_job(job_id: str) -> bool:
    """删除一条历史任务及其目录（仅当不在运行中）。"""
    with _LOCK:
        job = JOBS.get(job_id)
        if job and job.get("status") in ("queued", "running"):
            raise ValueError("任务运行中，不能删除")
        jd = jobs_dir() / job_id
        if not jd.is_dir():
            return False
        JOBS.pop(job_id, None)
        shutil.rmtree(jd, ignore_errors=True)
        return True
