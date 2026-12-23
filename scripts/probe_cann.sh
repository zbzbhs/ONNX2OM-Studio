#!/bin/sh
# ONNX2OM Studio - 在 WSL 发行版内探测 CANN atc 是否可用。
# 由宿主以 `bash /mnt/.../probe_cann.sh` 的方式执行（真实文件，不走 bash -c，避免 wsl.exe 的引号转义问题）。
# 只输出 ONNX2OM_* 键值行给宿主解析，其它内容（如 atc --version）取第一行作为版本信息。
for f in /usr/local/Ascend/ascend-toolkit/set_env.sh /usr/local/Ascend/cann/set_env.sh \
         /usr/local/Ascend/ascend-toolkit/latest/set_env.sh /usr/local/Ascend/cann/latest/set_env.sh; do
  [ -f "$f" ] && . "$f" >/dev/null 2>&1
done

A="$(command -v atc 2>/dev/null || true)"
for c in /usr/local/Ascend/ascend-toolkit/latest/bin/atc /usr/local/Ascend/cann/latest/bin/atc; do
  [ -z "$A" ] && [ -f "$c" ] && A="$c"
done
echo "ONNX2OM_ATC=$A"

T=0
if [ -n "$A" ]; then
  R="$(cd "$(dirname "$A")/.." 2>/dev/null && pwd || true)"
  for d in "$R/opp/built-in/op_impl/ai_core/tbe" \
           /usr/local/Ascend/ascend-toolkit/latest/opp/built-in/op_impl/ai_core/tbe \
           /usr/local/Ascend/cann/latest/opp/built-in/op_impl/ai_core/tbe; do
    [ -d "$d" ] && T=1 && break
  done
fi
echo "ONNX2OM_TBE=$T"

S=""
for f in /usr/local/Ascend/ascend-toolkit/set_env.sh /usr/local/Ascend/cann/set_env.sh \
         /usr/local/Ascend/ascend-toolkit/latest/set_env.sh /usr/local/Ascend/cann/latest/set_env.sh; do
  [ -f "$f" ] && S="$f" && break
done
echo "ONNX2OM_SETENV=$S"

# 已装过哪些系列的算子包（按安装器留下的日志判断，供宿主写入状态）
K=""
for k in 310b 310p 910b; do
  if [ -f "/var/log/ascend_seclog/ascend_kernels_${k}_install.log" ]; then K="$K $k"; fi
done
echo "ONNX2OM_KERNELS=$K"

if [ -n "$A" ]; then
  atc --version 2>&1 | head -n 1
fi
exit 0
