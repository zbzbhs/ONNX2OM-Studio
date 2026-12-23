"""Fake wsl.exe used by tests/test_localenv.py (run as: python fake_wsl.py <wsl args>).

State is kept in JSON at %FAKE_WSL_STATE%:
  wsl_ok(bool) distros(list) atc_ok(bool) update_rc(int) import_rc(int) import_error(str)
  install_rc(int) convert_rc(int) toolkit_ok(bool) kernels_ok(list) imports(int)
"""
import json
import os
import re
import shlex
import sys
from pathlib import Path

STATE = Path(os.environ["FAKE_WSL_STATE"])


def load():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save(s):
    STATE.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")


def mnt_to_win(p):
    p = str(p).replace("\\", "/")
    if p.startswith("/mnt/") and len(p) > 6 and p[6] == "/":
        return p[5].upper() + ":\\" + p[7:].replace("/", "\\")
    return p


def handle_bash(script, params, s, argv):
    if "ONNX2OM_ATC=" in script:
        if s.get("atc_ok"):
            print("ONNX2OM_ATC=/usr/local/Ascend/ascend-toolkit/latest/bin/atc")
            print("ONNX2OM_TBE=1")
            print("ONNX2OM_SETENV=/usr/local/Ascend/ascend-toolkit/set_env.sh")
            print("Version=8.3.RC1")
        else:
            print("ONNX2OM_ATC=")
            print("ONNX2OM_TBE=0")
            print("ONNX2OM_SETENV=")
        print("ONNX2OM_KERNELS=" + " ".join(s.get("kernels_ok") or []))
        return 0

    # 新写法（WSL 3.x 安全）：bash <install_cann.sh> <downloads> <toolkit> <kernels>，值内嵌在脚本文本里
    parts = []
    try:
        # 去掉 #! / 注释行再拆（脚本现在是落盘的 .sh，带 shebang）
        parts = shlex.split("\n".join(l for l in script.splitlines() if l.strip() and not l.lstrip().startswith("#")))
    except ValueError:
        parts = []
    if len(parts) >= 5 and parts[0] == "bash" and parts[1].endswith("install_cann.sh"):
        dl, toolkit, kernels = parts[2], parts[3], parts[4]
        print("[install] fake install dl=%s toolkit=%s kernels=%s" % (dl, toolkit, kernels))
        if not dl.startswith("/mnt/"):
            print("[install] ERROR: bad downloads path %r" % dl)
            return 2
        rc = int(s.get("install_rc", 0))
        if rc != 0:
            print("[install] ERROR: fake install failure")
            return rc
        print("[install] apt/pip dependencies ok")
        print("[install] toolkit installer ok")
        print("[install] kernels installer ok")
        if toolkit != "-":
            s["toolkit_ok"] = True
        if kernels != "-":
            fam = "310b" if "310b" in kernels else ("310p" if "310p" in kernels else "910b")
            ks = list(s.get("kernels_ok") or [])
            if fam not in ks:
                ks.append(fam)
            s["kernels_ok"] = ks
        s["atc_ok"] = bool(s.get("toolkit_ok")) and bool(s.get("kernels_ok"))
        save(s)
        print("[install] DONE")
        return 0

    # 新写法：convert 脚本内嵌 jd / job_id / set_env
    if "cp -a" in script and "/opt/onnx2om/work/" in script:
        m = re.search(r"cp -a (.+?)/\. \$W/", script) or re.search(r"cp -a (.+?)/\. \"\$W\"", script)
        if not m:
            print("[convert] ERROR: cannot parse jd from script")
            return 96
        raw = m.group(1).strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] == "'":
            raw = raw[1:-1]
        jd = Path(mnt_to_win(raw))
        mj = re.search(r"W=(?:'([^']*)'|([^;\s]+))", script)
        work = (mj.group(1) or mj.group(2)) if mj else ""
        job_id = work.rsplit("/", 1)[-1] if work else "?"
        ms = re.search(r"if \[ -f ('[^']*'|\S+) \]", script)
        se = ms.group(1).strip("'") if ms else "?"
        print("[convert] fake workdir=%s job=%s set_env=%s" % (jd, job_id, se))
        if not jd.is_dir():
            print("[convert] ERROR: job dir not found: %s" % jd)
            return 98
        (jd / "atc.log").write_text("fake atc: compiling %s\n" % job_id, encoding="utf-8")
        rc = int(s.get("convert_rc", 0))
        if rc == 0:
            (jd / "best.om").write_bytes(b"FAKE-OM-" + job_id.encode())
            print("ATC run success")
        else:
            print("[convert] fake atc failed rc=%d" % rc)
        return rc

    # 兼容旧写法：位置参数
    if 'bash "$1" "$2" "$3" "$4"' in script:
        dl, toolkit, kernels = params[1], params[2], params[3]
        print("[install] fake install dl=%s toolkit=%s kernels=%s" % (dl, toolkit, kernels))
        rc = int(s.get("install_rc", 0))
        if rc != 0:
            print("[install] ERROR: fake install failure")
            return rc
        print("[install] apt/pip dependencies ok")
        print("[install] toolkit installer ok")
        print("[install] kernels installer ok")
        if toolkit != "-":
            s["toolkit_ok"] = True
        fam = "-"
        if kernels != "-":
            fam = "310b" if "310b" in kernels else ("310p" if "310p" in kernels else "910b")
            ks = list(s.get("kernels_ok") or [])
            if fam not in ks:
                ks.append(fam)
            s["kernels_ok"] = ks
        s["atc_ok"] = bool(s.get("toolkit_ok")) and bool(s.get("kernels_ok"))
        save(s)
        print("[install] DONE")
        return 0

    if "cp -a" in script and "/opt/onnx2om/work/" in script:
        jd = Path(mnt_to_win(params[0]))
        job_id = params[1]
        print("[convert] fake workdir=%s job=%s set_env=%s" % (jd, job_id, params[2] if len(params) > 2 else "?"))
        if not jd.is_dir():
            print("[convert] ERROR: job dir not found: %s" % jd)
            return 98
        (jd / "atc.log").write_text("fake atc: compiling %s\n" % job_id, encoding="utf-8")
        rc = int(s.get("convert_rc", 0))
        if rc == 0:
            (jd / "best.om").write_bytes(b"FAKE-OM-" + job_id.encode())
            print("ATC run success")
        else:
            print("[convert] fake atc failed rc=%d" % rc)
        return rc

    if "cp -f" in script and "/opt/onnx2om/work/" in script:
        return 0

    print("fake wsl: unsupported bash -c script")
    return 1

def main():
    args = sys.argv[1:]
    s = load()
    if not args:
        print("usage: wsl.exe [args]")
        return 1
    a0 = args[0]
    if a0 == "--version":
        if s.get("wsl_ok"):
            print("WSL 版本：2.3.26.0\n内核版本：5.15.153.1-2\nWSLg 版本：1.0.65\nWindows 版本：10.0.22631.4317")
            return 0
        print("版权所有 (c) Microsoft Corporation。保留所有权利。\n\n用法: wsl.exe [Argument]\n\n运行 Linux 二进制文件的参数:")
        return 1
    if a0 in ("-l", "--list"):
        if not s.get("wsl_ok"):
            print("适用于 Linux 的 Windows 子系统没有已安装的分发。")
            return 0
        for d in s.get("distros") or []:
            print(d)
        return 0
    if a0 == "--import":
        rc = int(s.get("import_rc", 0))
        if rc != 0:
            print(s.get("import_error", "导入失败: 请启用虚拟机平台 Windows 功能并确保在 BIOS 中启用虚拟化 (0x80370102)"))
            return rc
        name = args[1]
        ds = list(s.get("distros") or [])
        if name not in ds:
            ds.append(name)
        s["distros"] = ds
        s["imports"] = int(s.get("imports", 0)) + 1
        save(s)
        print("操作成功完成。")
        return 0
    if a0 in ("--update", "--install"):
        return int(s.get("update_rc", 0))
    if a0 == "--status":
        print("默认版本：2\nWSL 版本：2.3.26.0")
        return 0
    if a0 == "-d":
        if "--" not in args:
            return 1
        i = args.index("--")
        cmd = args[i + 1:]
        # 脚本文件方式：wsl -d X -u root -- bash /mnt/.../<xxx>.sh
        # （probe_cann.sh 自 v1.2.3、install wrapper 自 v1.2.5、转换/回拷脚本自 v1.2.5 全部走文件）
        if len(cmd) >= 2 and cmd[0] == "bash" and cmd[1] != "-c":
            sp = Path(mnt_to_win(cmd[1]))
            try:
                script = sp.read_text(encoding="utf-8", errors="replace") if sp.is_file() else ""
            except OSError:
                script = ""
            if not script:
                print("fake wsl: script not found: %s" % cmd[1])
                return 2
            return handle_bash(script, [], s, [])
        if len(cmd) < 3 or cmd[0] != "bash" or cmd[1] != "-c":
            print("fake wsl: unsupported command: %s" % " ".join(cmd[:3]))
            return 1
        params = cmd[4:]
        return handle_bash(cmd[2], params, s, cmd[3:])
    print("fake wsl: unsupported args %r" % (args[:3],))
    return 1


if __name__ == "__main__":
    sys.exit(main())
