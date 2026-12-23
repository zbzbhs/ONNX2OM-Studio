# ONNX2OM Studio

把 **ONNX 模型转成华为昇腾 `.om` 离线模型** 的本地桌面工具：深色 Web 界面、拖拽导入、自动解析 shape/opset、实时生成 ATC 命令、支持本机 ATC / 远程 SSH / 导出离线包三种执行方式，可打包成单文件 exe。

**Windows 电脑没有装过 Linux / CANN 也能全程在本机完成**：v1.1 起，在「本机 ATC」里点 **一键配置本机环境**，会自动在 Windows 上搭好 WSL2 + Ubuntu 22.04 专用环境 + CANN Toolkit/算子包（缺什么自动下），之后转换直接走本机 WSL 里的 `atc`，模型不离开这台电脑。

**v1.2 面向「河北省高职 · 智能电子秤」比赛（启智01 / Ascend310B1）做了傻瓜式与自诊断增强**：默认启用比赛预设（一键套用 `Ascend310B1 · NCHW · best · log=error` 并按模型自动填输入 shape）、自动从 ONNX 元数据提取类别生成称重程序要的 `best.labels.json`、生成启智01 上板步骤、转换失败自动把 `atc.log` 报错翻译成中文原因与可点击的修复动作。详见「[比赛专用](#比赛专用河北省高职--智能电子秤启智01--ascend310b1)」一节。

![界面](docs/screenshot-preset.png)

> 实测模型：`best.onnx`（YOLO 检测，11.08 MB，opset 20，263 节点，输入 `images[1,3,640,640]`，输出 `output0[1,7,8400]`）。

---

## 先说清楚：为什么没有一个纯 Windows 的 ONNX→OM 工具

ONNX → OM 只能由昇腾 **CANN 的 ATC（Ascend Tensor Compiler）** 完成。它是闭源的 Linux 工具（x86_64 / aarch64），华为没有 Windows 版，也没有任何开源项目能脱离 CANN 独立产出真正可被 AscendCL 加载的 `.om`。模型转换本身是**离线编译**，不要求插 NPU 卡，但必须有一台装有 CANN Toolkit 的 Linux 环境。

所以本工具不做"重写 ATC"这种假事，而是把 ATC 包成一个好用的工作台：

| 执行方式       | 怎么工作                                                               | 适合场景                                                           |
| ---------- | ------------------------------------------------------------------ | -------------------------------------------------------------- |
| **本机 ATC** | 直接调用本机 PATH 里的 `atc`，或你填写的 atc 路径；Windows 上未装 CANN 时可点「一键配置本机环境」自动搭 WSL2 + Ubuntu 22.04 + CANN 8.3.RC1（仅 ATC），之后自动经 WSL 调用 `atc` | Linux 桌面、已在 WSL / 容器里装了 CANN、Windows 想全程本机完成（见下文「本机一键环境」） |
| **远程 SSH** | 填主机/账号/密码（或私钥），自动上传模型与脚本 → 远端执行 ATC → 回传 `.om` 与日志                 | Windows 电脑 + 局域网里的昇腾服务器 / 开发板 / Atlas 200 DK / Orange Pi AIpro |
| **导出离线包**  | 生成 `onnx2om_<name>.zip`（onnx + aipp.cfg + convert.sh + README.txt） | 偶尔转几个模型：拷到昇腾机器解压后 `bash convert.sh` 一条命令出 `.om`                |

---

## 界面与功能

| 区域        | 内容                                                                                                                                                                              |
| --------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 01 导入模型   | 拖拽 `.onnx`；内置纯标准库 Protobuf 解析器，不依赖 `onnx` 包；显示大小 / opset / IR / 节点数 / 权重张量 / 算子统计 / SHA-256；列出输入输出（名称、dtype、shape），**输入 shape 可直接改**，每个输入可勾选 `FP16`（对应 `--input_fp16_nodes`）；新增「识别类别」框：自动读取 ONNX 元数据 `names` 并生成 `<输出名>.labels.json`（v1.2） |
| 02 转换配置   | 顶部「比赛预设」卡片（v1.2，默认启用，可关闭/一键重套）；目标芯片 `--soc_version`（默认 `Ascend310B1`，常见型号下拉建议 + 可手填）、输出文件名、精度模式、输入格式、输出类型、**AIPP 预处理**（YUV420SP_U8 / RGB_U8 / BGR_U8，源图宽高，自动 crop 到模型输入尺寸）、高级参数（动态 batch、dynamic_dims、日志级别、附加参数） |
| ATC 命令预览  | 右侧实时生成，带语法着色：`atc --model=... --framework=5 --output=... --soc_version=... --input_shape="..."`，可一键复制；自动提示风险（opset 偏高、模型过小疑似空文件、预设 soc 被改动、AIPP 与 FP16/dynamic_dims 互斥、动态 batch 需把 batch 维写成 `-1` 等） |
| 03 执行方式   | 本机 ATC（含「本机环境卡片」：WSL2 / Ubuntu / CANN / atc 状态诊断、一键配置、步骤进度与安装日志）/ 远程 SSH（含"测试连接并探测 ATC"，会执行 `npu-smi info` 找芯片名）/ 导出离线包（zip 含 `.labels.json` 与上板 README） |
| 执行日志 & 结果 | 日志实时滚动并按类型着色（`ATC run success`、ERROR、`[ONNX2OM]` 前缀）；成功后展示 `.om` 文件名、大小、耗时、绝对路径、SHA-256、类别文件，可下载 `.om` / `.labels.json` / `.zip`、复制文件路径、复制上板步骤；**失败时结果卡显示「自动诊断」**（中文原因 + 步骤 + 原始 ERROR 行 + 重试/改 info 日志/关 AIPP/改为导出离线包 按钮，v1.2） |

### AIPP 自动生成的内容

- `YUV420SP_U8`：标准 BT.601 矩阵（`matrix_r0c0=256 ...`）+ `var_reci_chn=1/255` → 输出 **RGB、float32、0~1**（直接喂摄像头 NV12 帧）。
- `RGB_U8` / `BGR_U8`：`mean_chn=0`、`min_chn=0`、`var_reci_chn=1/255` → 输出 0~1。
- 源图尺寸与模型输入不一致时自动加 `crop : true` + `crop_size_w/h`。
- 约束已内置校验：AIPP 与 `--input_fp16_nodes` 互斥、与 `--dynamic_dims` 互斥、模型第一路输入必须是静态 4 维 3 通道图像。

### 生成的 convert.sh 做了什么

1. 当前目录执行，日志 `tee` 到 `atc.log`；
2. 若 `atc` 不在 PATH，自动尝试 source 常见的 CANN 环境脚本（`/usr/local/Ascend/ascend-toolkit/set_env.sh`、`/usr/local/Ascend/cann/set_env.sh`、`$HOME/Ascend/...` 等，也支持在界面里填自定义路径）；
3. 打印所用 `atc` 路径与 `soc_version`，执行 ATC；
4. 校验 `atc` 退出码与 `<output>.om` 是否真的生成，输出 `[ONNX2OM] 转换成功 -> ...` 或明确报错。

---

## 启动

### 方式 A：exe（推荐）

双击 `dist\ONNX2OM-Studio.exe`，浏览器会自动打开 `http://127.0.0.1:8765/`。数据（上传的模型、日志、产物、下载缓存）保存在 exe 同级的 `onnx2om-data\`。若 exe 位于项目的 `dist\` 目录且上一级已有 `onnx2om-data\downloads`（本仓库已预下载全部 5 个安装包），会直接复用上一级的数据目录，不用重新下载。也可用环境变量 `ONNX2OM_DATA=<目录>` 指定数据目录。

命令行参数：`--port 8800` 指定端口（被占用会顺延）、`--no-browser` 不自动开浏览器。

### 方式 B：源码

需要 Python 3.9+（实测 3.13）。

```bash
# Windows 双击 启动.bat 即可；或：
python app.py
# 或
python app.py --port 8800 --no-browser
```

- 仅"本机 / 导出离线包"两种模式：**零第三方依赖**（纯标准库）。
- 需要"远程 SSH"模式：`pip install paramiko`（国内可用 `-i https://mirrors.aliyun.com/pypi/simple/`）。缺少时界面会自动禁用 SSH 标签并提示。

---

## 使用步骤

1. **拖入模型** → 自动解析。若见到"动态维度已按 -1 预填"或"opset 偏高"提示，按提示调整。
2. **核对芯片型号**：在昇腾机器执行 `npu-smi info`，把 `Name` 前面加 `Ascend`（如 `310B4` → `Ascend310B4`、`310P3` → `Ascend310P3`）。型号填错是转换失败的头号原因。
3. **按需开启 AIPP**：模型输入是图像（YOLO 等）且希望板上直接喂原始图像/摄像头帧时打开；否则关闭，直接传预处理好的 NCHW float 张量。
4. **选执行方式**：
   - 昇腾机器就在手边且已装 CANN → 选「导出离线包」最稳；或把包拷过去 `bash convert.sh`。
   - 能 SSH 到昇腾机器 → 填地址/账号 → 点「测试连接并探测 ATC」确认 `atc: /usr/local/Ascend/...` 出现 → 开始转换。
   - 本机就是 Linux + CANN → 本机 ATC。
5. **看日志、取产物**：成功后面板给出绝对路径与下载按钮。

> 本机实测：你的 `best.onnx` 是 PyTorch 2.13 导出的 **opset 20**。界面会给出"opset 偏高，旧版 CANN 可能不识别部分算子，失败时可用 opset 11~13 重新导出"的提示。若昇腾侧 ATC 报不支持某算子，优先怀疑这一点。

---

## 比赛专用：河北省高职 · 智能电子秤（启智01 / Ascend310B1）

> 依据比赛资料：《YOLO模型训练手册.pdf》p28-29 转换命令、《智能电子秤模型转换教程》实操（`--output=best`、`--soc_version=Ascend310B1`、`ATC run success` 与典型报错 `E19015 size 0 is out of valid range`）、《01_称重界面使用手册》p7「加载商品模型并绑定识别类别」（`*.om` 与 `*.labels.json` 同目录同前缀）、《启智01 开发者套件快速指南》（Ubuntu 22.04 aarch64、用户 `HwHiAiUser`、root 密码 `Mind@123`、IP `192.168.137.100`、主机名 `BJJC-QiZhi01`）。

### 1. 傻瓜式：三步出 `best.om`

1. 拖入训练产出的 `best.onnx`（`weights/best.onnx`）；
2. 什么都不用改：**比赛预设默认启用**，自动填好 `soc_version=Ascend310B1`、`input_format=NCHW`、`output_name=best`、`log=error`、`input_shape="images:1,3,640,640"`（按模型真实输入自动填：静态维保留，如分类模型 1,3,224,224 不会被改；动态/未知维按 1/3/640/640 补齐），并从模型元数据读出类别名；
3. 点「开始转换」（本机 WSL 环境）或「生成离线转换包」→ 得到 `best.om`；结果卡一并给出 `best.labels.json`、下载按钮和「复制上板步骤」。

「02 转换配置」顶部会出现 **比赛预设** 卡片：`一键应用比赛预设` 重新套用；`关闭预设` 进入自由配置（偏好记在浏览器 localStorage，下次打开保持）。

生成的命令与手册一致（参数顺序不影响 atc）：

```bash
atc --model=best.onnx --framework=5 --output=best \
    --soc_version=Ascend310B1 --input_shape="images:1,3,640,640" \
    --input_format=NCHW --log=error
```

预设也可通过 API 显式使用：`params.preset = "hebei2026"`（留空的 `soc_version` / `input_format` / `output_name` / 空 shape 会被自动补齐；显式填了别的 `soc_version` 则保留，并在预览 warnings 里提示与预设不一致）。

### 2. 类别文件 `best.labels.json`（称重程序必需）

- 称重程序约定：`products.om` + `products.labels.json`（**同目录、同前缀**、JSON 数组如 `["apple","pear"]`）；「系统设置 → 模型设置 → 选择模型」选中 `.om` 显示「已加载」；「系统设置 → 商品管理 → 识别类别」填模型输出的类别名；**程序每次启动恢复出厂手部模型，需重新选择 `.om`**。
- 本工具从 ONNX 元数据 `names` 自动读类别（YOLOv8/v11 `yolo export` 自动写入；兼容 Python 字面量 `{0: 'apple', 1: 'pear'}`、JSON 数组、JSON 对象、逗号/换行分隔纯文本），在「识别类别」框预填；可手改（`，` `,` `;` 换行都能分隔、自动去重），**清空则不生成**。
- 本机 / 本机 WSL / SSH：`start_convert` 时把 `<output>.labels.json` 写进任务目录（与 `.om` 同层同前缀），结果卡出现「下载类别文件 .labels.json」；SSH 模式会一并上传到远端工作目录。
- 导出离线包：zip 内包含 `<output>.labels.json`，README 写明「与 .om 同目录同前缀」。
- 每次成功都会生成 `deploy_guide.txt`（结果卡「复制上板步骤」）：`scp best.om best.labels.json HwHiAiUser@192.168.137.100:/home/HwHiAiUser/Desktop/` → 设备上 root 转换时的 `source set_env.sh` + 手册同款 atc 命令 + `chown HwHiAiUser:HwHiAiUser best.om` → 模型设置 / 商品管理 / 重启重选三件套。

### 3. 解决报错：失败自动诊断

转换失败时结果卡除日志外自动出现「自动诊断」卡片（标题 + 原因 + 编号步骤 + 命中的原始 ERROR 行 + 动作按钮），并写入日志与 `meta.json`（刷新/重启服务仍在，`/api/job/<id>` 的 `diag` 字段）。动作按钮：**重试转换** / **改用 info 日志重试**（把 `--log` 改 info 重跑）/ **关闭 AIPP 并重试** / **改为导出离线包**（本机环境没弄好时一键降级，不卡流程）。

| 触发关键字（atc.log / 错误串） | 诊断结论 | 主要处理步骤 |
| --- | --- | --- |
| `E19015` / `size 0 is out of valid range` | 模型文件为空或输入节点名与 `--input_shape` 不匹配 | 确认是 `weights/best.onnx` → 一键应用比赛预设 → 用 `opset=11` 重导 `best.onnx` |
| `E10001` / `Invalid_Argument` / `support list` / soc 不匹配 | `soc_version` 与设备/算子包不匹配 | `npu-smi info` 看 Name；启智01 填 `Ascend310B1`（回显当前填的值）；WSL 换系列自动补装算子包 |
| `No supported op` / `unsupported op` / `opset` / `E10002` | opset 过高或算子当前 CANN 不支持 | `yolo export model=best.pt format=onnx opset=11` 重导（回显当前 opset） |
| `Parse model failed` / `protobuf` / `Invalid model` | ONNX 解析失败（损坏或版本过高） | 确认不是 .pt 改后缀；opset=11 重导；检查文件大小 |
| `input_shape` / `shape mismatch` / `dims not match` / `E19016` | 输入 shape / 节点名不匹配 | 一键预设自动重填（回显当前 input_shape）；分类 1,3,224,224；多输入分号分隔 |
| `aipp` / `insert_op_conf` | AIPP 配置错误或互斥 | 关闭 AIPP 重试（比赛不需要 AIPP）；检查源图尺寸与 FP16/dynamic_dims 互斥 |
| `atc: command not found` / `未找到 atc` / `ATC 只随 Linux` | CANN 环境未加载或本机未装 | `source set_env.sh`；Windows 一键配置本机环境；填 atc 路径 / SSH / 导出包 |
| `Out of memory` / `bad_alloc` / `Killed` | 内存不足 | 关程序、`C:\Users\<你>\.wslconfig` 加 `[wsl2] memory=8GB`、缩小输入尺寸或换 yolov8n |
| `No space left` / `ENOSPC` | 磁盘满 | 清理 `~/ascend/log`、`/tmp` 或 C 盘 |
| `Permission denied` / `EACCES` / `Read-only file system` | 权限不足 | 换可写目录；`chown HwHiAiUser:HwHiAiUser best.om` |
| `ModuleNotFoundError` / `GLIBC` / `libstdc++` | 依赖环境异常 | 重跑一键配置补装依赖 / 用 CANN 自带环境 |
| `timeout` / 超时中断 | 转换超时或被中断 | 重试；首次编译较慢属正常 |
| atc 返回 0 但没有 `.om` | 产物名/路径不符 | 改 info 日志重试看实际输出路径；或改为导出离线包 |
| 未命中任何规则 | 通用建议 | 看第一条 ERROR → info 日志重试 → 核对 soc/shape/opset → 导出离线包 |

本机环境配置（WSL2 + CANN）失败时卡片同样给出诊断：UAC 被取消/拒绝访问、VT-x 未开（`0x80370102`、virtualization）、下载失败（`DownloadError`/超时，重试自动续传）、WSL 导入/更新失败（`WSL_E`、`0x8007019e`）、磁盘不足。

也可直接调 `POST /api/diagnose {"text":"…","context":"convert|setup|auto"}` 拿结构化诊断与纯文本。

![失败自动诊断](docs/screenshot-diag.png)

---

## 本机一键环境（Windows：不用另装 Linux，缺什么自动下）

在「03 执行方式 → 本机 ATC」顶部的 **本机环境卡片** 会自动诊断并展示当前状态；未就绪时点 **一键配置本机环境**，剩下的全自动：

| 步骤 | 自动做什么 | 说明 |
| --- | --- | --- |
| 检查虚拟化与 WSL | 读取 `Win32_ComputerSystem.HypervisorPresent` / `Win32_Processor.VirtualizationFirmwareEnabled`，并尝试 `wsl --version` | 若固件没开 VT-x，会停下并给出对应品牌的 BIOS 按键指引（这一步软件代替不了） |
| 安装 / 更新 WSL2 | 弹出一次 UAC（管理员）运行 `scripts/wsl_bootstrap.ps1`：DISM 启用 `Microsoft-Windows-Subsystem-Linux` + `VirtualMachinePlatform`，再 `wsl --update --web-download` / `wsl --install --no-distribution` | 若系统提示需要重启，卡片变成「等待重启」，重启后点「已重启，继续配置」即可 |
| 导入 Ubuntu 22.04 | 下载 Ubuntu 官方 WSL 镜像 rootfs（`ubuntu-jammy-wsl-amd64-ubuntu22.04lts.rootfs.tar.gz`）并 `wsl --import ONNX2OM-Ubuntu <数据目录>\wsl\ONNX2OM-Ubuntu ... --version 2` | 专用发行版，不动你已有的其它 WSL 发行版；失败会自动 `wsl --update` 重试一次，疑似虚拟化平台未启用会再触发一次引导 |
| 下载 CANN 安装包 | 从华为云 OBS 公开直链免登录下载 Toolkit + 对应芯片算子包到 `onnx2om-data\downloads\` | 断点续传（HTTP Range）、大小校验、已完整下载的文件直接复用 |
| 安装 CANN 与依赖 | 在 WSL 内执行 `scripts/install_cann.sh`：apt 换阿里云镜像装 gcc/g++/make/cmake/python3 等 → pip 换阿里云镜像装 numpy<2 / sympy / protobuf / scipy 等 → Toolkit `--install --whitelist=atc` → 算子包 `--quiet --install --type=toolkit` | 首次约 5~15 分钟；日志实时滚动到卡片里 |
| 验证 atc | 在 WSL 内 source `set_env.sh`，检查 `atc` 可执行与 `opp/built-in/op_impl/ai_core/tbe` 存在，`atc --version` | 通过后写入 `onnx2om-data\localenv.json`，卡片变「已就绪」，顶部胶囊变「本机 WSL ATC 已就绪」 |

**需要你亲手做的只有两件事**（每台电脑一次）：
1. 如果卡片提示「需开启 VT-x」：重启 → 开机按 `F2`（机械革命等 AMI 机型多为 F2，部分机型 Del）→ `Advanced → CPU Configuration → Intel Virtualization Technology` 设为 `Enabled` → `F10` 保存重启 → 回页面点「重新检测」。
2. 点「一键配置本机环境」时在弹出的 UAC 窗口点「是」；若系统要求重启，重启后再点一次「已重启，继续配置」。

**自动下载的包（CANN 8.3.RC1，x86_64；公开 OBS 直链）**：

| 文件 | 大小 | 何时下载 |
| --- | --- | --- |
| `ubuntu-jammy-wsl-amd64-ubuntu22.04lts.rootfs.tar.gz` | 325 MB | 总是 |
| `Ascend-cann-toolkit_8.3.RC1_linux-x86_64.run` | 2.27 GB | 总是（仅安装 ATC 白名单） |
| `Ascend-cann-kernels-310b_8.3.RC1_linux-x86_64.run` | 815 MB | 目标芯片 `Ascend310B*` / `Ascend310*` |
| `Ascend-cann-kernels-310p_8.3.RC1_linux-x86_64.run` | 2.16 GB | 目标芯片 `Ascend310P*` |
| `Ascend-cann-kernels-910b_8.3.RC1_linux-x86_64.run` | 2.08 GB | 目标芯片 `Ascend910B*` |

**磁盘与耗时**：下载缓存（按实际用到的系列，一般 310B ≈ 3.4 GB、310P ≈ 4.7 GB）+ WSL 发行版与已解压 CANN 约 8~10 GB（在 `onnx2om-data\wsl\` 下）；建议 D 盘留 ≥ 20 GB。安装完成后再转换，就不需要联网了。

**装好之后怎么转换**：在「01 导入模型」拖入 `.onnx` → 选好芯片型号 → 「03 执行方式 → 本机 ATC」→ 直接点「开始转换」。任务实际执行过程是：把任务目录复制到 WSL 的 `/opt/onnx2om/work/<任务ID>` → `bash convert.sh` → 把 `*.om` 与 `atc.log` 拷回 Windows 任务目录并展示结果卡（执行方式显示为「本机 WSL（CANN ATC）」）。实时日志会流式显示在右侧。

**本机环境常见问题**：

| 现象 | 处理 |
| --- | --- |
| 换成 v1.2.4 后转换仍 `atc 退出码 127`、日志只有两条空行（且 WSL 里连 `/opt/onnx2om/work` 都没建出来） | **v1.2.5 已修**：诊断到这一步说明「脚本根本没被执行」——不只是双引号，把含 `$ ; [ ] ||` 的脚本整体塞进 `wsl -- bash -c '<脚本文本>'` 在 WSL 3.x 上同样会被弄坏（零输出、127；真机已证：`probe_cann.sh` 用文件方式能跑、`bash -c` 的转换脚本连 `mkdir` 都没执行）。现在**安装、转换、回拷**三段脚本全部落盘到 `onnx2om-data\wsl\run\*.sh`（LF），只传 `bash /mnt/d/.../xxx.sh` 一个路径参数，不再经 `bash -c`。`%W` 变量与路径仍在脚本内用 `shlex.quote` 单引号内嵌 |
| 转换失败：`atc 退出码 127`、日志区只有两条空行、卡片却诊断成「输入 shape / 输入节点名不匹配」 | **v1.2.4 已修**：`run_convert()` 经 `wsl … -- bash -c '<脚本>'` 跑的脚本里有 `"$W"` 双引号，wsl.exe 把 `\"` 转义坏掉 → 脚本被拆散，什么输出都没有、以 127 退出（`install_cann.sh` 那次能成功是因为它只用了单引号）。现在转换/回拷两段脚本**完全不含双引号**（`$W` 只含 `[A-Za-z0-9_./-]`，裸写安全；Windows 路径用 `shlex.quote` 单引号），`wsl_bash_c()` 见双引号直接 `ValueError` 兜底；诊断新增 `runner_127` 规则并把 `shape_mismatch` 里过宽的裸 `input_shape` 模式去掉（命令行回显里就有 `--input_shape=…`，以前会误判） |
| 安装日志明明 `installed in /usr/local/Ascend` / `install success`，却提示「安装后仍未找到可用的 atc（atc='', tbe=False）」 | **v1.2.3 已修**：以前探测用 `wsl … -- bash -c '<一大段带双引号的脚本>'`，wsl.exe 对 argv 里的 `\"` 转义处理不可靠，脚本到 Linux 侧会变形、输出为空 → 被误判没装好。现在探测脚本独立成 `scripts/probe_cann.sh`，宿主只传 `bash /mnt/.../bootstrap/probe_cann.sh`（命令行上没有任何引号需要转义），顺带用 `/var/log/ascend_seclog/ascend_kernels_<系列>_install.log` 识别已装算子包系列 |
| 安装停在 `toolkit installer exited with 1`，日志末尾是整篇 EULA（许可协议）| **v1.2.2 已修**：toolkit 的 `.run` 是 makeself 安装器，默认交互式——打印完 EULA 会等 `Please type y to accept`，而 WSL 里是经由管道无终端执行的，读不到输入直接退出 1。现在 toolkit 与 kernels 安装器都带 `--quiet`（makeself 帮助原文：*Using this option means accepting the EULA*）并重定向 `</dev/null`；顺带把 `0% 0% …` 的进度刷屏压成一行 |
| 双击 exe 后页面还停在旧状态 / 同时出现 8765 和 8766 | **v1.2.2 起单实例**：同一数据目录已有实例在运行（`onnx2om-data\instance.json` 记录端口，并探活 `/api/env`）时，新进程只把浏览器指向已有端口后退出，不再顺延端口双开——两个进程共用 `localenv.json`/`setup.log` 但内存状态各一份，正会出现「这个窗口说失败、其实另一个在跑」。若页面仍旧：任务管理器里结束所有 ONNX2OM-Studio 进程 → 重新双击 exe → 刷新页面 |
| 安装步骤报 `bash: : No such file or directory`、`CANN 安装失败（退出码 127）` | **v1.2.1 已修**：旧版把参数写在 `bash -c '<脚本>' onnx2om <参数...>` 后面，WSL 3.x（实测 3.0.5.0）会丢掉这些位置参数，`$1` 变空、脚本名变成空串。现在所有参数都用 `shlex.quote` 内嵌进脚本文本，`bash -c` 后不再跟位置参数（`_install_cann` / `run_convert` 两处）；确认 `…/dist/ONNX2OM-Studio.exe` 的界面右上角显示 `v1.2.1` 才是修复后的版本 |
| 转换日志里出现 `bash: /opt/onnx2om/...: No such file` 或任务秒失败 | 同上，属于旧版传参问题；换 v1.2.1 后重新点一次转换即可（任务目录每次都会重新 `cp -a`） |
| 卡片提示「需开启 VT-x」，而你在 BIOS 里确实开了 | 部分机器还需在 BIOS 关闭 `Hyper-V` 冲突项或开启 `VT-d`；开启后先点「重新检测」（诊断结果缓存 2 分钟） |
| 点配置后 UAC 点了「否」/ 无反应 | 日志会显示「管理员授权被取消…」，重试并在 UAC 窗口点「是」 |
| 下载很慢或断网 | 支持断点续传与缓存复用：重新点一次「一键配置本机环境」会从断点继续（已完整的文件不会重下） |
| 卡在「导入 Ubuntu」并报 `0x80370102` / 虚拟机平台 | WSL2 需要 Windows 虚拟机平台：按提示重启或让引导脚本再启用一次；仍失败检查 BIOS VT-x / 内存完整性（内核隔离）设置 |
| atc 报 `Invalid_Argument(E10001): ... support list of {}` | 算子包没装好：确认 `localenv.json` 的 `kernels` 含当前芯片系列，重新点「一键配置本机环境」会自动补装对应算子包 |
| 想彻底重来 | 关闭工具 → 删除 `onnx2om-data\wsl\ONNX2OM-Ubuntu`、`onnx2om-data\localenv.json`（可选：删 `downloads`）→ 管理员命令行执行 `wsl --unregister ONNX2OM-Ubuntu` → 重启工具再配置 |
| 运行环境变量（调试 / 自动化测试） | `ONNX2OM_WSL`：替换 wsl.exe 的命令（如 `"C://Python//python.exe" "D://fake_wsl.py"`）；`ONNX2OM_FAKE_VIRT=1/0`：伪造虚拟化探测结果；`ONNX2OM_DATA`：指定数据目录；`ONNX2OM_PORT`：默认端口（源码与 exe 均生效） |

> 说明：本机一键环境依赖 Windows 10 2004+ / Windows 11 的 WSL2（需 CPU 虚拟化）。工具无法替你改 BIOS 设置，也无法绕过 UAC；除这两点外无需手工敲任何命令。

---

## 界面参数 ↔ ATC 参数对照

| 界面项        | ATC 参数                      | 说明                                                                                                                                                   |
| ---------- | --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| 目标芯片       | `--soc_version`             | `Ascend310B4`（Atlas 200I A2 / 200I DK A2 / Orange Pi AIpro）、`Ascend310P3`（Atlas 300I Pro / Duo / 300V Pro）、`Ascend310`（Atlas 200 DK）、`Ascend910B4` 等 |
| 输出文件名      | `--output`                  | 不带 `.om` 后缀，产物为 `<name>.om`                                                                                                                          |
| 精度模式       | `--precision_mode`          | `force_fp16` / `allow_fp32_to_fp16` / `allow_mix_precision` / `must_keep_origin_dtype`，或不传由 CANN 决定                                                  |
| 输入格式       | `--input_format`            | `NCHW`（默认）/ `NHWC` / `ND`（动态 shape 时常用）                                                                                                              |
| 输出类型       | `--output_type`             | `FP32` / `FP16` / `UINT8` / `INT8`，不选为默认                                                                                                             |
| 输入 shape   | `--input_shape`             | 多输入用 `;` 分隔：`name1:d0,d1;name2:d0,d1`；动态维写 `-1`，范围写 `1~8`                                                                                            |
| 输入行里的 FP16 | `--input_fp16_nodes`        | 多个节点以 `;` 分隔（官方格式）；与 AIPP 互斥                                                                                                                         |
| AIPP       | `--insert_op_conf=aipp.cfg` | 见上文                                                                                                                                                  |
| 动态 Batch   | `--dynamic_batch_size`      | 如 `1,2,4,8`；需同时把输入的 batch 维写成 `-1`                                                                                                                   |
| 动态维度       | `--dynamic_dims`            | 如 `1,224,224;8,448,448`；与 AIPP 互斥                                                                                                                    |
| 日志级别       | `--log`                     | `error`（推荐）/ `warning` / `info` / `debug`                                                                                                            |
| 附加参数       | 追加到命令行末尾                    | 如 `--op_select_implmode=high_precision`；不允许覆盖 `--model/--framework/--output/--soc_version`                                                           |

完整命令示例（YOLO + AIPP）：

```bash
atc --model=best.onnx --framework=5 --output=best --soc_version=Ascend310B4 \
    --input_shape="images:1,3,640,640" --input_format=NCHW \
    --insert_op_conf=aipp.cfg --log=error
```

---

## 常见失败原因速查

| 现象（atc.log 关键字）                        | 原因 / 处理                                                                                                                                                    |
| -------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `atc: command not found` / 脚本提示未找到 atc | CANN 环境未加载：`source /usr/local/Ascend/ascend-toolkit/set_env.sh`（CANN 8.x 也可能是 `/usr/local/Ascend/cann/set_env.sh`），或在界面里手动填写 atc 路径、SSH 页填 CANN set_env.sh |
| `soc version` 不匹配 / `not support` 之类   | `--soc_version` 与板子不符：`npu-smi info` 看 `Name`，前面加 `Ascend`                                                                                                 |
| `No supported op` / 算子不支持              | CANN 版本偏旧或模型用了新算子：降低 ONNX opset 重新导出（11~13 兼容性最好）、升级 CANN / 内核包                                                                                            |
| 输入 shape 报错                            | `--input_shape` 与模型不一致；注意多输入分号分隔、动态维 `-1`、范围写法需 `--input_format=ND`                                                                                        |
| AIPP 相关校验失败                            | 模型输入不是 `[N,3,H,W]`；或同时开了 FP16 节点 / dynamic_dims（互斥）                                                                                                        |
| 环境类报错（Python / NumPy 版本等）              | 用 CANN 自带环境跑 `convert.sh`（它本身只用 bash，不依赖系统 Python 包）                                                                                                       |



---

## 现成方案对比（"找一个"的调研结论）

| 方案                                                                      | 形态                               | 依赖                                                                                    | 备注                                                     |
| ----------------------------------------------------------------------- | -------------------------------- | ------------------------------------------------------------------------------------- | ------------------------------------------------------ |
| **CANN ATC**（华为官方）                                                      | 命令行工具                            | Linux x86_64 / aarch64 + CANN Toolkit                                                 | 唯一官方转换器，本工具底层就是它                                       |
| **本工具 ONNX2OM Studio**                                                  | Windows 桌面 + Web 界面，exe          | 仅本机运行零依赖；实际转换需本机 atc / 遥控 SSH / 导出包                                                   | 图形化、参数校验、AIPP 生成、命令预览、日志与产物管理                          |
| [App1ePine/onnx2om](https://github.com/App1ePine/onnx2om)               | Docker + FastAPI HTTP 服务         | Linux arm64 + Docker；需自行从昇腾官网下载 CANN 8.3.RC1 toolkit + 310P kernels（约 4.5 GB）本地 build | `POST /convert` 返回 `.om`，无需 NPU 硬件；适合 Linux 服务器做服务化/批量 |
| [sunqiangAAA/onnx2om](https://gitee.com/sunqiangAAA/onnx2om)            | Docker 镜像 `sunqiang188/onnx2om`  | Docker                                                                                | 进容器直接跑 `atc`，示例 `Ascend310B4`；最省事的 Linux 容器方案          |
| [yinshunyao/model-manager](https://github.org/yinshunyao/model-manager) | 跨平台模型转化工具（Web + REST API + 任务队列） | 昇腾环境                                                                                  | YOLO→ONNX→OM、推理、任务管理一条龙，体量大                            |
| Ascend `atc-model-converter`（官方 agent-skills）                           | Agent Skill                      | 已有昇腾 + Python 环境                                                                      | 指导 AI 完成 PT→ONNX→OM 并用 `ais_bench` 做精度验证，偏工程流程         |
| whypoxic/Ascend-ATC-tool_onnx2om                                        | 自动化 shell 脚本                     | 昇腾开发板工具包 + conda                                                                      | 把 onnx 放 `run/` 目录执行 `all-run.sh`                      |

结论：**纯 Windows 一条龙不存在**；本工具覆盖 Windows 操作 + 三种落地路径。若之后要在 Linux 服务器批量/服务化转换，可再上 Docker 版 `onnx2om`。

---

## 目录结构

```
onnx2om-studio/
├─ app.py                 # HTTP 服务入口（标准库 ThreadingHTTPServer，127.0.0.1）
├─ 启动.bat / build_exe.bat
├─ o2o/
│  ├─ onnx_reader.py     # 零依赖 ONNX Protobuf 解析（含 metadata_props → names 类别名提取）
│  ├─ atc.py             # 参数校验、比赛预设、ATC 命令、labels.json、上板指引、AIPP cfg、convert.sh、README 生成
│  ├─ diag.py            # 报错自诊断：atc.log / 环境配置日志 → 中文原因 + 步骤 + 动作（纯字符串规则）
│  ├─ localenv.py        # Windows 本机一键环境：WSL2 诊断/引导、CANN 断点续传下载与安装状态机、WSL 内执行转换
│  └─ runner.py          # 上传、任务线程、本机（原生 atc / WSL）/SSH/导出执行器、labels.json 落盘、失败诊断、历史记录
├─ scripts/
│  ├─ wsl_bootstrap.ps1  # 管理员引导（DISM 启用 WSL 组件 + wsl --update/--install），纯 ASCII，结果写 bootstrap_result.json
│  └─ install_cann.sh    # WSL 内安装：apt/pip 阿里云镜像、依赖、Toolkit仅ATC、算子包，校验 atc 与 tbe
├─ web/                  # index.html + style.css + app.js（深色主题 #03234b / #28a6e2）
├─ docs/                 # 界面截图（preset / result / diag / localenv / export / model）
├─ tests/
│  ├─ make_test_onnx.py  # 纯手工拼测试 ONNX（不依赖 onnx 库；可带 metadata names）
│  ├─ model_labels.onnx  # 带 names={apple,pear,banana} 的测试夹具（446 B）
│  ├─ api_test.py        # 端到端 API 测试（上传/预设/类别/诊断/导出/失败/校验/静态资源）
│  ├─ test_preset.py     # v1.2 单元+集成测试（类别提取/预设/labels.json/上板指引/诊断规则/失败任务诊断）
│  ├─ test_localenv.py   # 本机环境单元测试（本地 HTTP + 假 wsl：诊断/续传/全流程/重启/BIOS/失败/runner 集成）
│  ├─ cdp_shot.py        # 无头 Edge + CDP 自动走查界面并截图（含 preset / result3 / diag / envflow / wslok 场景）
│  └─ bin/               # 模拟 atc（atc.cmd / atc_fail.cmd / atc_fail_e19015.cmd）、假 wsl（fake_wsl.py）
├─ dist/ONNX2OM-Studio.exe
└─ onnx2om-data/         # 运行时数据：jobs/、downloads/、wsl/、bootstrap/、localenv.json
```

### HTTP API（仅监听 127.0.0.1）

| 方法   | 路径                                    | 说明                                        |
| ---- | ------------------------------------- | ----------------------------------------- |
| GET  | `/api/env`                            | 环境探测 + 参数枚举（芯片/精度/AIPP 格式/比赛预设 `presets`、`default_preset`） |
| POST | `/api/upload?name=xx.onnx`            | 原始字节上传并解析，返回 `job_id` 与模型摘要（含 `labels`、`label_source`） |
| POST | `/api/preview`                        | `{job_id, params}` → 命令、aipp.cfg、warnings、`labels{name,classes,count}`、`board_guide`、`preset` |
| POST | `/api/convert`                        | 启动转换/导出任务（落盘 `labels.json`；`params.preset="hebei2026"` 生效） |
| GET  | `/api/job/<id>?since=N`               | 轮询状态与增量日志；失败时带 `diag` 诊断对象 |
| GET  | `/api/job/<id>/download?kind=om\|zip\|labels\|log` | 下载产物（`labels` 为 `<输出名>.labels.json`） |
| GET  | `/api/job/<id>/raw?name=…`            | 读任务目录文本：`aipp.cfg`/`atc.log`/`command.txt`/`convert.sh`/`deploy_guide.txt`/`*.labels.json` |
| POST | `/api/diagnose`                       | `{text, context}` → 结构化诊断 `diag` + 纯文本 `text` |
| POST | `/api/ssh/test`                       | 测试 SSH 并探测 `npu-smi` / `atc`              |
| GET  | `/api/history`                        | 最近任务                                      |
| GET  | `/api/localenv/diagnose`              | 本机环境诊断（WSL/发行版/CANN/虚拟化/包缓存/下一步动作） |
| POST | `/api/localenv/setup`                 | `{soc_version}` 启动一键配置（后台线程），返回初始快照 |
| GET  | `/api/localenv/setup/logs?since=N`    | 本机环境配置的增量日志、步骤状态、是否需重启；失败时带 `diag` |

---

## 自测与验证情况（如实记录）

已在本机（Windows 10/11，Python 3.13，无 CANN / 无 NPU）验证：

- [x] 解析真实模型 `D:\bimiusk\tomato-flower-detector\best.onnx`（11.08 MB、opset 20、263 节点、输入输出 shape 正确、解析约 0.1 s；**v1.2 从其 metadata 成功提取 `names = ['Immature', 'Mature', 'Aged']`**）
- [x] `tests/api_test.py` 全过：上传（含中文空格文件名清洗）、命令与 AIPP 预览、AIPP+FP16 互斥拦截、导出 zip 下载与内容校验、非法 ONNX / 非法 shape 的 400 提示、历史与静态资源
- [x] 本地成功链路：用 `tests/bin/atc.cmd`（模拟 atc）跑通 执行 → 日志流式回传 → 识别 `<output>.om` → 结果卡 → 下载 `.om`
- [x] 本地失败链路：模拟 atc 退出码 3 → 任务标记失败、日志与错误信息完整
- [x] 导出的真实模型 zip 解压后，`convert.sh` 通过 `bash -n`，并在 Git Bash + 模拟 atc 下执行成功产出 `best.om`
- [x] SSH 不可达（关闭端口）时 `ssh/test` 与转换任务都给出可读错误，不崩溃
- [x] 无头 Edge 实际操作界面截图（上传真实模型、开 AIPP、导出、失败态、成功态）无 JS 报错
- [x] PyInstaller 打包 `dist/ONNX2OM-Studio.exe` 启动、静态资源、上传、预览、paramiko 可用（v1.1 起内嵌 `scripts/`，首次运行自动释放到数据目录 bootstrap/）
- [x] `tests/test_localenv.py` 全过（离线：本地 HTTP 模拟 OBS + `tests/bin/fake_wsl.py` 模拟 wsl.exe）：Windows 路径→WSL 路径转换、`download_file` 200/206 断点续传与大小校验、就绪诊断、`run_convert` 经 WSL 产出 `.om`/`atc.log`、**从零全自动配置 6 步全部 done**（310P 系列按 `--soc_version` 自动选包）、runner 本机模式实际走 `local_wsl` 成功、重启分支（`reboot_required` → next_action=reboot）、BIOS 未开分支（next_action=bios + 引导文案）、缓存复用与 install 失败分支
- [x] 界面真实走查（无头 Edge，假 wsl + 假虚拟化钩子）：BIOS 状态卡片、待配置步骤/包缓存清单、点击「一键配置本机环境」→ 进度与日志轮询 → 全部 done → 卡片「已就绪」+ 顶部胶囊「本机 WSL ATC 已就绪」+ toast；未就绪时点开始转换被前端拦截提示
- [x] 本机已预先下载好 4 个安装包（Toolkit 2.27 GB、310B 815 MB、310P 2.16 GB、Ubuntu rootfs 325 MB）在 `onnx2om-data/downloads/`，校验字节数与 OBS 一致
- [x] 已实测 OBS 直链与 Ubuntu cloud-images 直链免登录可下（206 Partial Content，实测约 7.4 MB/s）
- [x] **v1.2 比赛场景**：`tests/test_preset.py` 全过——ONNX metadata `names`（Python 字面量/JSON 数组/纯文本）提取、`preset="hebei2026"` 生成与手册一致的命令、动态模型 shape 按 1,3,640,640 补齐而分类模型 224 保留、未知预设报错、显式 soc 覆盖并告警、上板指引含 `模型设置/商品管理/识别类别/chown HwHiAiUser/重新选择`、12 条转换诊断规则 + 4 条环境诊断规则 + 未命中兜底、本机成功时 `best.labels.json` 与 `best.om` 同目录同前缀且可下载、手改类别名覆盖与清空不生成、导出 zip 含 `best.labels.json` 且 README 含上板步骤、失败任务自动诊断（`E19015` → `empty_or_name_mismatch`，含重试动作，刷新 meta 后 `diag` 仍在）
- [x] `tests/api_test.py`（v1.2）：`/api/env` 含 `presets` + `default_preset`、预览返回 labels/board_guide、zip 含 `best.labels.json`、`download?kind=labels`、`raw?name=best.labels.json / deploy_guide.txt`（`../meta.json` 被拒）、`/api/diagnose`（convert/setup）、失败任务带 `diag`
- [x] 界面走查新增场景（无头 Edge）：`preset`（上传带 names 的夹具 → 自动套用 Ascend310B1/best/NCHW/1,3,640,640、类别预填 apple,pear,banana、命令与提示正确、关闭/重开预设切换正常）、`result3`（导出结果卡显示类别文件行、下载类别按钮、上板步骤全文）、`diag`（`E19015` 失败 → 诊断卡标题/3 条步骤/摘录/按钮 → 点击「改为导出离线包」→ 导出成功）
- [x] 打包后的 `dist/ONNX2OM-Studio.exe` v1.2.0 启动校验：`/api/env` 返回 `version=1.2.0`、`presets=[hebei2026]`、复用上级 `onnx2om-data` 缓存（diagnose 显示 rootfs/toolkit/310b/310p 已缓存）
- [x] **v1.2.1（WSL 3.x 传参修复）**：真实截图里 `[install] bash: : No such file or directory` / `退出码 127` 的根因是 `wsl -d … -- bash -c '<script>' onnx2om <a1> <a2>` 在 WSL 3.0.5.0 下位置参数丢失（`$1` 为空）。修复为 `wsl_bash_c(script)`：值全部 `shlex.quote` 内嵌进脚本文本、`bash -c` 后不带任何参数；`_install_cann` 与 `run_convert` 两处都改；`tests/bin/fake_wsl.py` 同步改为从脚本文本里解析出 `install_cann.sh` 的 3 个包名与 convert 的 `job_id` / 任务目录 / `set_env`，`tests/test_localenv.py` 1~9 项全过
- [x] 本机预下载补齐：5 个安装包全部在 `onnx2om-data/downloads/`（新增 `Ascend-cann-kernels-910b_8.3.RC1_linux-x86_64.run` 2.08 GB），字节数与期望一致（rootfs 341,130,963 / toolkit 2,438,325,381 / 310b 854,132,742 / 310p 2,323,916,653 / 910b 2,235,138,981）
- [x] 打包后的 `dist/ONNX2OM-Studio.exe` v1.2.1 启动校验：`/api/env` 返回 `version=1.2.1`，8765 端口正常监听
- [x] **v1.2.2**：① `install_cann.sh` 给 toolkit 安装器补 `--quiet --install --whitelist=atc </dev/null`（实测 v1.2.1 的真实失败：apt/pip 都过了，toolkit 安装器打印完整 EULA 后 `exit 1`，因为非交互 stdin 读不到 `y`）；`_log` 增加进度行压缩（`_squash`）与 4 秒内同文去重；② `app.py` 单实例保护（`instance.json` + `/api/env` 探活），二次启动直接复用已有端口并退出；③ `diag.py` 新增 setup 规则 `installer_eula`；④ `tests/test_localenv.py` 增加 [10]（安装脚本 `--quiet` 静态断言 + `_squash` + 安装器头含 `--quiet | -q` / `accepting the EULA`）；`tests/api_test.py` 版本断言改为 ≥1.2；`tests/test_exe_smoke.py` 清理改用 `taskkill /T` 杀整棵进程树（PyInstaller 父/子两进程，只 terminate 父会留下占端口的子进程）
- [x] **v1.2.3（真机实测后的两处修补）**：① `scripts/install_cann.sh` 被 v1.2.2 的补丁用 Windows 默认换行写成了 CRLF，bash 报 `$'\r': command not found` / `syntax error near unexpected token`（退出码 2）；已改回 LF，并让 `localenv.script_bytes()` 在拷进 bootstrap 前强制把 `.sh` 归一为 LF（`[10]` 有 CRLF 夹具断言）。② 真机上安装已成功（`CANN-runtime/compiler/hccl/opp ... install success`、`Ascend-cann-kernels-310b ... install success`、`atc = /usr/local/Ascend/ascend-toolkit/latest/bin/atc`、`opp built-in tbe`、`DONE`），但 verify 报 atc='' —— 原因是 `probe_cann()` 用 `bash -c '<含双引号的脚本>'`，wsl.exe 转义 `\"` 不可靠；改为 `scripts/probe_cann.sh` 文件方式（`wsl … -- bash /mnt/.../bootstrap/probe_cann.sh`），并解析 `ONNX2OM_KERNELS=`；verify 失败文案带上 raw 末行；`diagnose()` 探到 atc 时把 kernels 合并进状态文件；fake_wsl 支持 `bash <脚本路径>` 调用。
- [x] 打包后的 `dist/ONNX2OM-Studio.exe` v1.2.2：`/api/env` 返回 `version=1.2.2`；`tests/test_exe_smoke.py` 通过；第二次启动打印「已在运行：http://127.0.0.1:8765/（不重复启动，直接复用已有窗口）」并退出 0；`tests/api_test.py` 全过（含 [6] 本机失败自动诊断为「找不到 atc 命令」）
- [x] **v1.2.4（真机转换踩到的引号坑）**：`run_convert` 的 WSL 脚本去双引号（+ `wsl_bash_c` 守卫）；`diag` 新增 `runner_127`、收紧 `shape_mismatch`；`test_localenv [10]` 桩掉 `_stream_wsl` 断言两段脚本无 `"` 且形如 `['-d',DISTRO,'-u','root','--','bash','-c',…]`；`test_preset [4]` 新增 127/命令回显/真 shape/E19014/atc_missing 五个用例。
- [x] 打包后的 `dist/ONNX2OM-Studio.exe` v1.2.3：`/api/env` 返回 `version=1.2.3`；`tests/test_exe_smoke.py` 通过（文件式探测在假 wsl 下命中并写出 `ONNX2OM_KERNELS`）
- [x] **v1.2.5（转换 127 的最终修法：WSL 脚本全部落盘执行）**：`localenv._wsl_run_file(name, body)` 把脚本写到 `onnx2om-data\wsl\run\`（LF，带 shebang）并返回 `wsl … -- bash <linux路径>`；`run_convert` 的转换/回拷两段脚本与 `_install_cann` 的安装 wrapper 全改用它，`wsl_bash_c` 删除（不再有 `bash -c` 脚本文本过 argv）。真机证据链：`probe_cann.sh`（文件方式）在用户机器上被 diagnose 探到 atc（UI 显示「已就绪」），而 `bash -c` 版转换脚本连 `mkdir /opt/onnx2om/work` 都没执行 → 问题在传参方式而非脚本内容。`tests/test_localenv.py [10]` 改为断言两次调用都是 `['-d',DISTRO,'-u','root','--','bash','<run/*.sh>']`、脚本文件在 `wsl/run/` 下、内容 LF 且无 `"`、`job_run_*.sh` 含 `bash convert.sh`/`cp -a `/`rm -rf $W`、`job_collect_*.sh` 含 `atc.log`；`fake_wsl` 的 `bash <路径>` 分支泛化为读文件全文路由（probe / install wrapper / convert / collect），install 解析前先剔除 `#!` 注释行。
- [x] 打包后的 `dist/ONNX2OM-Studio.exe` v1.2.4：`/api/env` 返回 `version=1.2.4`；`tests/test_exe_smoke.py` 通过
- [x] 打包后的 `dist/ONNX2OM-Studio.exe` v1.2.5：`/api/env` 返回 `version=1.2.5`；`tests/test_exe_smoke.py` 通过
- [x] `tests/test_exe_smoke.py`：对**打包后的 exe** 注入假 wsl 走完整「一键配置本机环境」（缓存经目录联接复用），日志显示 `安装命令: bash '/mnt/.../install_cann.sh' '/mnt/.../downloads' Ascend-cann-toolkit_8.3.RC1_linux-x86_64.run Ascend-cann-kernels-310b_8.3.RC1_linux-x86_64.run` → 走 fake install 分支 → `[install] DONE` → `setup status=success`、`kernels=['310b']`，不再出现 `bash: : No such file or directory`（证明修复确实打进了 exe）

**未能在本机验证的部分（需要你的昇腾环境）**：

- [ ] 真实 CANN `atc` 的二进制执行与 `.om` 产物（参数按比赛手册/官方文档生成，脚本用模拟 atc 验证；真机首次使用请先看 `atc.log` 首条 ERROR，失败时结果卡会自动诊断）
- [ ] 真实 `best.onnx` 的类别数/顺序与称重程序训练配置完全一致（元数据提取本身已在真实 11MB 模型上验证：`Immature/Mature/Aged`；比赛模型以其 `names` 为准，界面可手改）
- [ ] 真机称重程序对 `best.om` + `best.labels.json` 的实际加载与识别类别绑定（流程依《01_称重界面使用手册》p7 编写，未接实物）
- [ ] 远程 SSH 到真实 Linux 昇腾主机的全流程（paramiko 5.1.0 连接/上传/回传代码已实现，仅验证到连接失败分支）
- [ ] 不同 CANN 版本对特定算子/AIPP 配置的兼容性（尤其该模型的 opset 20）
- [ ] **真实 WSL2 链路未在本机跑通**：开发机固件虚拟化未开启（`VirtualizationFirmwareEnabled=False`），且自动化环境禁止执行 `wsl.exe`；因此"启用 WSL 功能 → 重启 → `wsl --import` → 真实运行 `.run` 安装器 → 真实 `atc` 出 `.om`"整条链只做了语法检查（`bash -n` / PS 语法解析）与假 wsl 全流程仿真，需你在开启 VT-x 的这台电脑上实测一次；首次运行若某步报错，卡片日志与 `onnx2om-data\setup.log`、`bootstrap\bootstrap.log` 里有完整输出

---

## 更新记录：v1.2.6 ~ v1.2.9（真机跑通 + opset 降级 + 称重程序兼容）

- **v1.2.6**：转换包装脚本在 `set -u` 下 `source CANN set_env.sh`，而 `set_env.sh` 引用未定义的 `$LD_LIBRARY_PATH/$PYTHONPATH` → 非交互 bash 直接退出、stderr 被吞，表现为「退出码 1 + 日志空」。改为 `set +u; . set_env.sh; set -u` 包裹；诊断规则覆盖「退出码 1 且日志为空」。
- **v1.2.7**：真机随后暴露两处：
  1. `atc.bin: error while loading shared libraries: libascend_hal.so` —— WSL/无 NPU 驱动机器只有 `runtime/lib64/stub/libascend_hal.so`；转换脚本自动把该目录追加到 `LD_LIBRARY_PATH` 末尾（真机驱动环境不受影响）。
  2. `atc` 退出码 137（OOM Killed）—— WSL 默认 8GB 内存，TBE 默认按 CPU 核数并发编译；转换脚本自动设置 `TE_PARALLEL_COMPILER=1`、`MAX_COMPILE_CORE_NUMBER=1`。
  - 真机实测（CANN 8.3.RC1，WSL ONNX2OM-Ubuntu）：`ATC run success`，生成 `best.om` 7,162,278 字节，耗时约 93 秒；最终打包的 v1.2.7 exe 在干净环境（已还原临时修改的 `set_env.sh`）再次转换成功（任务 `20261219-180813-66e95a`，98.03 秒）。
- **v1.2.8**：新增 **opset 兼容降级**（`o2o/opset_conv.py`，纯标准库改写 ONNX Protobuf，不打包 torch/onnx）：
  - 界面：模型 opset 为 14~18 时，模型卡底部出现「**转为 opset 13 兼容版**」按钮；点击调用 `POST /api/opset/convert {"job_id","target":13}`，生成新任务副本 `xxx_opset13.onnx`（不覆盖原文件），自动刷新模型卡/预览。
  - 处理内容：主域 `opset_import.version` 18→13、`ir_version`→7；剥离/校验 opset 14~18 新属性（如 `Reshape.allowzero=0`、`Resize.antialias/axes`、`Reduce*.noop_with_empty_axes`、`Shape.start/end`、`Split.num_outputs`）；遇到无法安全降级的写法（新的算子或非默认属性）明确报错并建议回训练脚本用 opset=12 重新导出。
  - 验证：用户真实模型（YOLOv8n 检测，opset 18，263 节点）→ 降级到 opset 13 后经 `onnx.checker.check_model(full_check=True)` 与 `onnx.shape_inference` 全部通过；再经本工具真实 WSL ATC 转换成功：`ATC run success`，`best.om` 7,161,886 字节（任务 `20261219-182412-0061b4`）。
  - 训练侧配套：`D://UserData//Desktop//yolov8-test//run.py` 的 `export_onnx()` 已加 `opset=12`（备份 `run.py.bak_o2o`），并在 `output\train-5\weights\best.opset12.onnx` 放了一份现成 opset 12 导出。
- **v1.2.9**：称重机加载 opset 13 转换出的 `best.om` 报 **「沿用原模型 · OM 的 output 张量不兼容: (1, 7, 8400), ACL dtype=0」** 的排查与防呆：
  - `(1, 7, 8400)` = YOLOv8 输出 `[1, 4+3类, 8400]`、`ACL dtype=0` = FP32，均是 ATC 默认产物的正常值 → 问题不在转换本身，而在称重程序按「同目录同前缀 `*.labels.json`」核对输出通道/类别数：`best (1).om`（浏览器重名下载改名）找不到 `best (1).labels.json` 就会被判不兼容。
  - 新增 `runner.build_device_pack()` + `GET /api/job/<id>/download?kind=pack`：把 `best.om` 与 `best.labels.json` 打进 `<stem>_om_labels.zip`，解压即同前缀一对；界面结果卡新增「**下载 OM+类别包 (.zip)**」按钮和黄色提示（`.om`/`.labels.json` 必须同目录同前缀）。
  - `atc.build_board_guide()` 上板步骤补充：不要单独把 `.om` 改名成 `best (1).om`；前缀对齐后若仍报 `ACL dtype=0`，用「输出类型 `--output_type`」选 **FP16** 重新转换（界面该下拉旁已加提示）。
  - 单测：`tests/test_pack.py` 覆盖打包内容/命名/非法任务返回 None；`tests/test_exe_smoke.py` 版本号改 1.2.9。

## 更新记录：v1.3.0（小白一键式 + 预测踩坑自动处理）

目标：**拖入 `best.onnx` 后不用再点第二个按钮**，能预判的坑全部自动处理或给一键按钮；上板环节给出「一键传到称重机」。

| 可能遇到的问题 | v1.3.0 的处理 |
| --- | --- |
| 模型 opset 14~18，旧 CANN 不认 | `startConvert` 检测到 `opset 14~18` 时**自动**先调 `/api/opset/convert` 降级到 13（保留用户手改过的类别名），再继续转换；模型卡上的手动按钮仍保留 |
| 上传完还要再点「开始转换」 | 选完模型且预览合法（本机环境已就绪 / 填了 atc / 非 SSH 模式）即**自动开始转换**；本机环境没配好时只提示去点「一键配置本机环境」，不空转 |
| 转完还要手动点下载 | 成功后**自动下载** `<stem>_om_labels.zip`（`/api/job/<id>/download?kind=pack`，内含同前缀 `.om` + `.labels.json`）；导出模式自动下载离线包；浏览器拦截下载时按钮仍在 |
| 类别留空导致称重机报 output 张量不兼容 | 预设模式下「识别类别」**必填校验**：留空时 `previewValid=false`、按钮禁用并标红提示，`startConvert` 再拦一次并聚焦输入框；labels 文件强制 **LF** 换行写出 |
| 称重机拷文件麻烦 / 下载被改名成 `best (1).om` | 结果卡新增 **「一键传到称重机（SSH）」**：`POST /api/device/deploy {job_id, device{host,user,password}}`（默认 `192.168.137.100 / HwHiAiUser / Mind@123`）→ 上传 `best_om_labels.zip` 到 `/home/<user>/Desktop` → `unzip -o`（无 unzip 时 python zipfile 兜底）→ `chown` → 回读 `ls -l` + `cat *.labels.json` 校验；设备离线/连接失败时明确提示「改用 U 盘拷 zip 到桌面解压」 |
| 称重机仍报 `ACL dtype=0`（要 FP16 输出） | 结果卡新增 **「报 ACL dtype=0？一键转 FP16 版」**：同一模型把 `--output_type` 置为 `FP16` 重转并自动下载新包（表单输出类型同步改为 FP16） |
| 旧版窗口占着 8765，双击新 exe 还是旧界面 | `running_instance()` 比较 `/api/env` 返回的 `version`：版本不同不复用旧实例，新版本自动顺延到 8766… 并打开新标签页；同版本仍保持单实例复用 |
| 等转换时不知道还要多久 | 主按钮文案改为「一键转换并下载称重包」（按模式变化），忙碌时显示 `正在转换… 已 N s（约需 90~120 s）` |
| 界面上看不出「一键」包含什么 | 按钮下新增流程提示：自动降级 → ATC 转换 → 自动下载称重包 → 出现一键部署区 |

- 新增接口：`POST /api/device/deploy`；`runner.deploy_to_device(job_id, device)`（失败全返回 `{ok:false,error}`，不抛异常）。
- 新增测试：`tests/test_deploy.py`（无包/离线 U 盘提示/上传命令与成功判定/解压失败/上传异常）、`tests/test_api_v13.py`（版本、静态页标记、部署错误路径、旧版实例不复用+同版本复用退出）；`tests/test_e2e_v13.py` 为真机 WSL 端到端脚本（需在允许 `wsl.exe` 的环境执行）；`tests/test_exe_smoke.py` 版本改 1.3.0 并检查新路由/页面标记。

## 更新记录：v1.4.0（比赛现场报错 → 粘贴即诊断 + 一键修复按钮）

目标：**比赛时遇到任何没见过的报错，小白也不用读懂日志**——把报错原文粘贴进来，自动判断属于哪类问题，并给出可以直接点的修复按钮（改参数 → 刷新预览 → 自动重转）。

- **界面新增「遇到报错？粘贴文本 → 自动诊断 + 一键修复」面板**（结果卡下方，`#errPanel`）：
  - 6 个常见报错快捷芯片：称重机 output 不兼容 / 称重机加载模型失败 / 称重机连不上 / 输入 shape 不匹配 / 输入数据类型不匹配 / 算子·opset 不支持，点一下直接出诊断；
  - 任意报错文本框 `#errInput` + 「自动诊断并给修复按钮」（`POST /api/diagnose {text, context:"auto"}`，也支持 `context:"device"`）；
  - 诊断结果区 `#errDiagBox`：标题 + 原因 + 编号步骤 + 命中日志片段 + **修复按钮**（按钮带 `data-action`，与后端 diag.py 动作 id 一一对应）。
- **转换失败时结果卡自动诊断（`#diagBox`）同步升级**：不再只给 4 个固定按钮，所有新修复动作都会出现在失败卡里；修完自动重试转换。
- **新增/增强的「一键修复」动作**（全部在前端 `runDiagAction` 实现，后端 `o2o/diag.py` 输出，两端 id 由 `tests/test_diag_actions.py` 强校验一致）：

| 动作 id | 按钮 | 做了什么 |
| --- | --- | --- |
| `fix_shape` | 按模型输入重置 shape 并重试 | 按 ONNX 模型真实输入重填每个输入 shape（动态维固定为 1/3/640/640，静态 shape 保留）后重转 |
| `fix_soc` | 改回 Ascend310B1 并重试 | `--soc_version` 改回启智01 的 `Ascend310B1` 后重转 |
| `clear_dyn` | 清空动态参数并重试 | 清空 `dynamic_batch` / `dynamic_dims` 后重转 |
| `no_fp16` | 取消 FP16 输入并重试 | 取消所有「FP16 输入」勾选后重转 |
| `fp32_output` | 改 FP32 输出并重转 | 输出类型改回默认（FP32）重转 |
| `fp16_output` | 改 FP16 输出并重转 | 输出类型改为 `FP16` 重转（解决称重机 `ACL dtype=0` / 需要 FP16 输出） |
| `fix_opset` | 自动转 opset 13 并重试 | opset 14~18 先自动降级到 13 再重转（已 ≤13 直接重试） |
| `retry_no_aipp` | 关闭 AIPP 并重试 | 关闭 AIPP 开关后重转 |
| `retry_debug` | 改用 info 日志重试 | `--log=info` 重转，拿更详细日志 |
| `export` | 改为导出离线包 | 切到导出模式生成 zip（拷到任意 Linux 昇腾环境 `bash convert.sh`） |
| `setup_env` | 一键配置本机环境 | 切到本机 ATC，调用 `/api/localenv/setup` 自动配置/重试 WSL2+CANN |
| `rescan` | 重新检测本机环境 | 重新拉取 `/api/localenv/diagnose` |
| `download_pack` | 下载称重包 (.zip) | 下载 `<stem>_om_labels.zip`（同前缀 `.om`+`.labels.json`） |
| `download_log` | 下载 atc.log | 下载任务目录的 `atc.log` |
| `copy_deploy_guide` | 复制上板步骤 | 复制上板指引（scp/chown/称重程序选模型步骤） |
| `copy_log` | 复制完整日志 | 复制执行日志全文 |
| `copy_diag` | 复制排查说明 | 复制「标题+原因+步骤」，方便发给队友/搜索 |

- **诊断规则扩充**（`o2o/diag.py`）：
  - 转换侧新增 6 类：`input_dtype_mismatch`（FP16/FP32 输入或输出类型冲突）、`dynamic_shape_error`（动态 batch/dims 不被接受）、`precision_overflow`（FP16 溢出/precision_mode 非法）、`output_node_error`（输出节点/张量不被接受）、`model_missing_or_empty`（模型读不到/为空）、`model_too_large`（超出大小/维度上限）；原有 `shape_mismatch`/`empty_or_name_mismatch`/`soc_or_kernels`/`opset_or_unsupported_op`/`aipp_conflict`/`atc_missing`/`env_python`/`no_om_generated` 等均挂上对应修复按钮；`libascendcl` 归入环境规则（给「一键配置本机环境」）。
  - 新增称重机/设备侧 8 类规则（`_DEVICE_RULES` / `diagnose_device`）：`device_output_incompatible`（output 张量不兼容，dtype=0 → 可一键转 FP16）、`device_output_dtype_fp16`（dtype=1 → 一键改 FP32）、`device_model_load_failed`、`device_label_mismatch`、`device_unreachable`（SSH 连不上 → U 盘/改 IP 步骤）、`device_storage_full`、`device_acl_env`、`device_peripheral`（摄像头/传感器外设异常，与模型无关）。
  - 规则排序新增 `_CONVERT_PRIORITY`，细分类规则前置到 `opset`/`parse`/`shape` 等宽泛规则之前，避免「not supported」被通用规则误吞；`diagnose_generic` 路由顺序改为 转换 → 设备 → 本机环境 → 通用兜底（兜底也给 `retry/retry_debug/fix_shape/download_pack/copy_diag/export` 按钮）。
  - `POST /api/diagnose` 支持 `context: "auto" | "convert" | "setup" | "device"`。
- **本机环境配置失败卡也加按钮**：失败提示下方直接给「重新检测」「重试一键配置」。
- 测试：新增 `tests/test_diag_actions.py`（12 个转换规则 + 7 个设备规则命中 id/动作 + 兜底 + 前后端动作 id 集合完全一致 + 前端处理分支存在）；`tests/test_api_v13.py` 增 `/api/diagnose` 设备/转换/未知三路断言并升 1.4.0；`tests/cdp_v14.py`（无头 Edge 真界面）除 v1.3.0 全流程外，逐一点击验证 6 个修复场景：`fix_shape`（改坏 shape → 点按钮恢复 1,3,640,640 并重转成功）、`fp16_output`（设备报错 → 命令含 `--output_type=FP16` 并重转成功）、`copy_diag`/`copy_deploy_guide`（剪贴板内容断言）、快捷芯片「连不上」→ `download_pack`、`no_fp16`（勾上 FP16 → 被取消并重转）、`clear_dyn`（清掉 dynamic_batch 并重转）、未知报错兜底按钮；页面 0 JS 错误。`tests/test_exe_smoke.py` / `test_e2e_exe_v13.py` / `test_e2e_v13.py` 版本与页面标记同步 1.4.0。

## 打包 exe

```bat
build_exe.bat
```

或手动：

```bash
python -m pip install -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com paramiko pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --name "ONNX2OM-Studio" ^
  --add-data "web;web" --add-data "scripts;scripts" --hidden-import paramiko --collect-submodules paramiko app.py
```

## 运行测试

```bash
python tests/make_test_onnx.py tests/tiny.onnx
python tests/make_test_onnx.py tests/model_labels.onnx "{0: 'apple', 1: 'pear', 2: 'banana'}"   # 带类别夹具
python tests/test_preset.py                  # v1.2 比赛场景单测+集成（离线，Windows 用模拟 atc）
python tests/test_localenv.py                # 本机环境单元测试（离线，无需真实 WSL）
python tests/test_exe_smoke.py               # 打包后 exe 冒烟：假 wsl 跑一键配置（不碰真实 WSL/数据）
python app.py --no-browser --port 8765       # 另开一个终端
python tests/api_test.py http://127.0.0.1:8765 tests/model_labels.onnx
O2O_BASE=http://127.0.0.1:8765 python tests/cdp_shot.py preset    # 可选：界面走查，场景 all|preset|result3|diag|...
```
