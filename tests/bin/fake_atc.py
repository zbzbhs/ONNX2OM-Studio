"""模拟 atc：用于在没有昇腾环境的 Windows 上验证 ONNX2OM Studio 的本地成功/失败链路。

行为与真实 atc 约定一致：--output=<name> 成功时在当前目录写出 <name>.om，打印 ATC run success。
环境变量 FAKE_ATC_FAIL=1 时模拟失败（打印 ERROR 并以 1 退出）。
"""
import os
import sys

args = sys.argv[1:]
out = ""
soc = ""
for a in args:
    if a.startswith("--output="):
        out = a.split("=", 1)[1]
    if a.startswith("--soc_version="):
        soc = a.split("=", 1)[1]

print("ATC fake: args =", " ".join(args))
print("[INFO] target soc_version = %s" % soc)
if os.environ.get("FAKE_ATC_FAIL") == "1":
    print("[ERROR] E19999: fake atc failure for testing")
    sys.exit(1)
if not out:
    print("[ERROR] --output is required")
    sys.exit(2)
with open(out + ".om", "wb") as fh:
    fh.write(b"FAKE-OM\x00" + os.urandom(256 * 1024))
print("ATC run success, welcome to the next use.")
