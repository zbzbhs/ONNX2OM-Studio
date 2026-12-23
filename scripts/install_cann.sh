#!/usr/bin/env bash
# ONNX2OM Studio - install CANN Toolkit (ATC only) + kernels inside the WSL Ubuntu distro.
# Usage: install_cann.sh <downloads_dir_linux> <toolkit.run|-> <kernels.run|->
# Exit codes: 0 ok, 11 toolkit missing, 12 kernels missing, 20 atc not found after install.
set -u
DL="$1"
TOOLKIT="$2"
KERNELS="$3"

export DEBIAN_FRONTEND=noninteractive
export PIP_DISABLE_PIP_VERSION_CHECK=1

say() { echo "[install] $*"; }

if [ "$(id -u)" != "0" ]; then
  say "ERROR: must run as root inside WSL"
  exit 1
fi

ARCH="$(uname -m)"
case "$ARCH" in
  aarch64|arm64) APT_MIRROR="https://mirrors.aliyun.com/ubuntu-ports" ;;
  *)             APT_MIRROR="https://mirrors.aliyun.com/ubuntu" ;;
esac
CODENAME=""
if [ -r /etc/os-release ]; then
  # shellcheck disable=SC1091
  . /etc/os-release 2>/dev/null || true
  CODENAME="${VERSION_CODENAME:-}"
fi
[ -n "$CODENAME" ] || CODENAME="jammy"
say "arch=$ARCH codename=$CODENAME mirror=$APT_MIRROR"

# ---------------------------------------------------------------- apt sources
say "configuring apt mirror"
if [ -f /etc/apt/sources.list.d/ubuntu.sources ]; then
  mv -f /etc/apt/sources.list.d/ubuntu.sources /etc/apt/sources.list.d/ubuntu.sources.bak 2>/dev/null || true
fi
cat >/etc/apt/sources.list <<EOF
deb $APT_MIRROR $CODENAME main restricted universe multiverse
deb $APT_MIRROR $CODENAME-updates main restricted universe multiverse
deb $APT_MIRROR $CODENAME-security main restricted universe multiverse
EOF

apt_update() {
  for i in 1 2 3; do
    say "apt-get update (attempt $i)"
    if apt-get update -y -o Acquire::Retries=3; then
      return 0
    fi
    sleep 3
  done
  return 1
}

if ! apt_update; then
  say "ERROR: apt-get update failed"
  exit 2
fi

say "installing base packages (gcc/g++/make/cmake/python3/pip/...)"
PKGS="gcc g++ make cmake pkg-config libgomp1 libstdc++6 zlib1g xz-utils ca-certificates \
python3 python3-pip python3-dev python3-venv unzip file tar curl"
if ! apt-get install -y --no-install-recommends $PKGS; then
  say "first apt-get install failed, retry after apt update"
  apt_update || true
  apt-get install -y --no-install-recommends $PKGS || { say "ERROR: apt-get install failed"; exit 3; }
fi

if ! command -v pip3 >/dev/null 2>&1 && ! python3 -m pip --version >/dev/null 2>&1; then
  say "python3-pip not available, installing again"
  apt-get install -y --no-install-recommends python3-pip || { say "ERROR: python3-pip missing"; exit 3; }
fi

# ---------------------------------------------------------------- pip mirror
PIP_INDEX="https://mirrors.aliyun.com/pypi/simple/"
PIP_HOST="mirrors.aliyun.com"
mkdir -p /etc/pip 2>/dev/null || true
cat >/etc/pip.conf <<EOF
[global]
index-url = $PIP_INDEX
trusted-host = $PIP_HOST
timeout = 60
retries = 5
EOF

say "upgrading pip/setuptools/wheel"
python3 -m pip install -i "$PIP_INDEX" --trusted-host "$PIP_HOST" --disable-pip-version-check \
  --no-cache-dir -q --upgrade pip setuptools wheel 2>&1 | tail -n 5

say "installing python dependencies for ATC/te"
PY_DEPS="numpy<2 decorator sympy attrs cffi pyyaml psutil protobuf scipy requests absl-py typing_extensions"
if ! python3 -m pip install -i "$PIP_INDEX" --trusted-host "$PIP_HOST" --disable-pip-version-check \
      --no-cache-dir -q $PY_DEPS; then
  say "pinned python deps failed, retry with unpinned protobuf"
  if ! python3 -m pip install -i "$PIP_INDEX" --trusted-host "$PIP_HOST" --disable-pip-version-check \
        --no-cache-dir -q numpy decorator sympy attrs cffi pyyaml psutil scipy requests absl-py typing_extensions protobuf; then
    say "ERROR: python dependencies install failed"
    exit 4
  fi
fi

# ---------------------------------------------------------------- CANN toolkit
if [ "$TOOLKIT" != "-" ] && [ -n "$TOOLKIT" ]; then
  TK="$DL/$TOOLKIT"
  if [ ! -f "$TK" ]; then
    say "ERROR: toolkit installer not found: $TK"
    exit 11
  fi
  if [ -f /usr/local/Ascend/ascend-toolkit/latest/bin/atc ] || [ -f /usr/local/Ascend/cann/latest/bin/atc ]; then
    say "CANN Toolkit already present, skip toolkit installer"
  else
    say "installing CANN Toolkit (whitelist=atc): $TOOLKIT"
    say "this may take several minutes ..."
    # --quiet 必带：否则安装器打印完 EULA 会在交互确认处等待，非交互环境（管道/无 tty）
    # 读不到输入直接退出码 1（实测 v1.2.1 就是卡在这）；--quiet 同时表示接受 EULA。
    bash "$TK" --quiet --install --whitelist=atc </dev/null
    rc=$?
    if [ "$rc" != "0" ]; then
      say "ERROR: toolkit installer exited with $rc"
      exit "$rc"
    fi
    say "toolkit installer finished ok"
  fi
else
  say "skip toolkit install (already installed)"
fi

# ---------------------------------------------------------------- kernels (opp)
if [ "$KERNELS" != "-" ] && [ -n "$KERNELS" ]; then
  KN="$DL/$KERNELS"
  if [ ! -f "$KN" ]; then
    say "ERROR: kernels installer not found: $KN"
    exit 12
  fi
  say "installing kernels package: $KERNELS"
  bash "$KN" --quiet --install --type=toolkit </dev/null
  rc=$?
  if [ "$rc" != "0" ]; then
    say "ERROR: kernels installer exited with $rc"
    exit "$rc"
  fi
  say "kernels installer finished ok"
fi

# ---------------------------------------------------------------- verify layout
say "verifying installation"
ATC=""
for c in /usr/local/Ascend/ascend-toolkit/latest/bin/atc \
         /usr/local/Ascend/ascend-toolkit/latest/compiler/ccec_compiler/bin/atc \
         /usr/local/Ascend/cann/latest/bin/atc \
         /usr/local/Ascend/cann/bin/atc; do
  if [ -x "$c" ] || [ -f "$c" ]; then ATC="$c"; break; fi
done
if [ -z "$ATC" ]; then
  ATC="$(find /usr/local/Ascend -maxdepth 5 -type f -name atc 2>/dev/null | head -n 1 || true)"
fi
if [ -z "$ATC" ]; then
  say "ERROR: atc not found under /usr/local/Ascend after installation"
  ls -la /usr/local/Ascend 2>&1 | head -n 20
  exit 20
fi
say "atc = $ATC"

ROOT="$(cd "$(dirname "$ATC")/.." 2>/dev/null && pwd || true)"
TBE_FOUND=""
for d in "$ROOT/opp/built-in/op_impl/ai_core/tbe" \
         /usr/local/Ascend/ascend-toolkit/latest/opp/built-in/op_impl/ai_core/tbe \
         /usr/local/Ascend/cann/latest/opp/built-in/op_impl/ai_core/tbe \
         /usr/local/Ascend/ascend-toolkit/latest/opp/op_impl/built-in/ai_core/tbe; do
  if [ -d "$d" ]; then TBE_FOUND="$d"; break; fi
done
if [ -n "$TBE_FOUND" ]; then
  say "opp built-in tbe = $TBE_FOUND"
else
  say "WARNING: opp built-in tbe directory not found (atc may fail with Invalid_Argument E10001)"
fi

for f in /usr/local/Ascend/ascend-toolkit/set_env.sh /usr/local/Ascend/cann/set_env.sh; do
  if [ -f "$f" ]; then say "set_env = $f"; fi
done

say "DONE"
exit 0
