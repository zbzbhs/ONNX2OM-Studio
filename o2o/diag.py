"""失败自诊断：把 atc.log / 本机环境配置日志里的关键报错翻译成中文原因 + 处理步骤。

纯字符串匹配，不依赖网络与外部服务。输出结构：
    {
      "context": "convert" | "setup" | "other",
      "matched": bool,           # 是否命中已知规则
      "id": "规则 id" | "",
      "title": "一句话结论",
      "cause": "为什么会这样",
      "steps": ["处理步骤", ...],
      "actions": [{"id": "retry", "label": "重试转换"}, ...],
      "excerpt": ["命中的原始日志行", ...],
    }
"""
from __future__ import annotations

import re

# 动作 id 约定（前端 web/app.js 的 runDiagAction 实现对应行为，新增动作必须两端同步）
#   retry          用当前参数重试转换
#   retry_debug    把 --log 调成 info 后重试（拿到更详细日志）
#   retry_no_aipp  关闭 AIPP 后重试
#   fix_shape      按模型真实输入重置输入 shape 后重试
#   fix_soc        soc_version 改回 Ascend310B1 后重试
#   clear_dyn      清空 dynamic_batch / dynamic_dims 后重试
#   no_fp16        取消所有「FP16 输入」勾选后重试
#   fp32_output    输出类型改回默认 FP32 后重算
#   fp16_output    输出类型改为 FP16 后重转
#   fix_opset      自动转 opset 13 后重试（opset 已 ≤13 则直接重试）
#   export         改为导出离线包（zip）
#   rescan         重新检测本机环境
#   setup_env      一键配置 / 重试本机环境（WSL2 + CANN）
#   copy_log       复制完整执行日志（前端本地）
#   copy_diag      复制排查说明（标题+原因+步骤）
#   download_log   下载 atc.log
#   download_pack  下载称重包 <stem>_om_labels.zip
#   copy_deploy_guide 复制上板步骤

_ACT_RETRY = {"id": "retry", "label": "重试转换"}
_ACT_DEBUG = {"id": "retry_debug", "label": "改用 info 日志重试"}
_ACT_EXPORT = {"id": "export", "label": "改为导出离线包"}
_ACT_NO_AIPP = {"id": "retry_no_aipp", "label": "关闭 AIPP 并重试"}
_ACT_FIX_SHAPE = {"id": "fix_shape", "label": "按模型输入重置 shape 并重试"}
_ACT_FIX_SOC = {"id": "fix_soc", "label": "改回 Ascend310B1 并重试"}
_ACT_CLEAR_DYN = {"id": "clear_dyn", "label": "清空动态参数并重试"}
_ACT_NO_FP16 = {"id": "no_fp16", "label": "取消 FP16 输入并重试"}
_ACT_FP32_OUT = {"id": "fp32_output", "label": "改 FP32 输出并重转"}
_ACT_FP16_OUT = {"id": "fp16_output", "label": "改 FP16 输出并重转"}
_ACT_FIX_OPSET = {"id": "fix_opset", "label": "自动转 opset 13 并重试"}
_ACT_SETUP = {"id": "setup_env", "label": "一键配置本机环境"}
_ACT_RESCAN = {"id": "rescan", "label": "重新检测本机环境"}
_ACT_COPY_LOG = {"id": "copy_log", "label": "复制完整日志"}
_ACT_COPY_DIAG = {"id": "copy_diag", "label": "复制排查说明"}
_ACT_DOWNLOAD_LOG = {"id": "download_log", "label": "下载 atc.log"}
_ACT_DOWNLOAD_PACK = {"id": "download_pack", "label": "下载称重包 (.zip)"}
_ACT_GUIDE = {"id": "copy_deploy_guide", "label": "复制上板步骤"}

# 顺序敏感：越具体的规则越靠前
_CONVERT_RULES = [
    {
        "id": "runner_127",
        "title": "转换脚本没能跑起来（退出码 127/1，日志为空）",
        "patterns": [r"atc\s*退出码\s*127", r"退出码\s*127", r"atc\s*退出码\s*1\b",
                     r"exit\s+code\s*1\b"],
        "exclude": [r"未找到可执行的\s*atc", r"command\s+not\s+found", r"libascend_hal",
                    r"error while loading shared libraries", r"\[ERROR\]", r"\bE\d{5}\b",
                    r"No\s+supported\s+op", r"Traceback", r"\bFAILED\b", r"atc:\s*error"],
        "cause": "脚本在真正调用 atc 之前就退出了（日志没有 atc 输出、WSL 里也没留下 /opt/onnx2om/work）。"
                 "127 是 shell 的「找不到命令」（v1.2.4 及以前把脚本文本经 `wsl -- bash -c` 传进去会被 WSL 3.x 弄坏）；"
                 "退出码 1 是 v1.2.5 的坑：包装脚本带 `set -u` 又 source CANN 的 set_env.sh（它引用未定义的 $LD_LIBRARY_PATH），"
                 "非交互 bash 直接退出且 stderr 被吞。v1.2.6 已把 source 包在 set +u / set -u 之间。",
        "steps": [
            "确认工具为 v1.2.6 或更高（页面右上角版本号），再点「重试转换」",
            "若日志里出现「未找到可执行的 atc」：那是 CANN 环境没加载，回「本机 ATC」点「重新检测」确认环境已就绪",
            "仍为空日志：把任务目录里的 convert.sh 拷进 WSL 手动 bash convert.sh，能看到真实报错",
        ],
        "actions": [_ACT_RETRY, _ACT_DEBUG, _ACT_COPY_LOG, _ACT_EXPORT],
    },
    {
        "id": "empty_or_name_mismatch",
        "title": "模型文件为空 / 输入节点名与 --input_shape 不匹配",
        "patterns": [r"size\s+0\s+is\s+out\s+of\s+valid\s+range", r"\bE19015\b"],
        "cause": "ATC 读到的模型是空文件/损坏文件，或 --input_shape 里的输入节点名、维度与模型实际对不上"
                 "（例如模型输入不叫 images，或某维写了 0 / 与模型不符），ATC 解析出 size=0 后报错。",
        "steps": [
            "确认上传的是训练生成的 best.onnx（正常 YOLOv8n 约 6MB、YOLOv8s 约 22MB，不是 0 字节的占位文件）",
            "点「按模型输入重置 shape 并重试」：输入名与形状会按模型实际输入自动重填（YOLOv8 检测为 images:1,3,640,640）",
            "仍失败就让 YOLO 用 opset=11 重新导出 best.onnx：yolo export model=best.pt format=onnx opset=11，再重新拖入转换",
        ],
        "actions": [_ACT_FIX_SHAPE, _ACT_RETRY, _ACT_EXPORT],
    },
    {
        "id": "aipp_conflict",
        "title": "AIPP 配置有误或与其它参数冲突",
        "patterns": [r"aipp", r"insert_op_conf"],
        "exclude": [r"size\s+0\s+is\s+out\s+of\s+valid\s+range"],
        "cause": "AIPP 配置文件格式/尺寸不被接受，或与 FP16 输入节点、dynamic_dims 同时使用（三者互斥）。",
        "steps": [
            "比赛（智能电子秤）模型转换不需要 AIPP：点「关闭 AIPP 并重试」",
            "若确实需要 AIPP：输入格式选 YUV420SP_U8/RGB_U8/BGR_U8，源图宽高 16~8192，且不要同时勾 FP16 输入或填 dynamic_dims",
        ],
        "actions": [_ACT_NO_AIPP, _ACT_RETRY],
    },
    {
        "id": "soc_or_kernels",
        "title": "soc_version 与设备/算子包不匹配",
        "patterns": [r"\bE10001\b", r"Invalid_Argument", r"support\s+list", r"soc[\s_]*version.*(not|invalid|unsupport)", r"not\s+support.*soc"],
        "cause": "填写的 --soc_version 与板卡实际型号不一致，或当前 CANN 没装对应芯片系列的算子包（opp）。",
        "steps": [
            "点「改回 Ascend310B1 并重试」（启智01 智能电子秤套件就是 Ascend310B1）",
            "若在别的昇腾设备上转换：在设备执行 npu-smi info 看 Name（如 310B4 → Ascend310B4、310P3 → Ascend310P3），手动改「目标芯片」后重试",
            "本机 WSL 环境：换芯片系列后点「一键配置本机环境」，工具会自动补装对应算子包",
        ],
        "actions": [_ACT_FIX_SOC, _ACT_SETUP, _ACT_RETRY, _ACT_EXPORT],
    },
    {
        "id": "opset_or_unsupported_op",
        "title": "模型算子/opset 版本不被当前 CANN 支持",
        "patterns": [r"No\s+supported\s+op", r"unsupported\s+op", r"is\s+not\s+supported", r"\bE10002\b", r"opset", r"not\s+found\s+in\s+op\s+list", r"can't\s+find\s+op"],
        "cause": "ONNX 的 opset 过高或包含当前 CANN 版本还没有实现的算子（PyTorch 2.6+ 默认 opset 19~20 最容易触发）。",
        "steps": [
            "先点「自动转 opset 13 并重试」：本工具纯本地把模型改写成 opset 13 再转（不覆盖原文件）",
            "仍报某个算子不支持：用 opset 11 重新导出 ONNX（yolo export model=best.pt format=onnx opset=11），把新的 best.onnx 拖进来再转",
            "若设备上 CANN 很旧：升级设备 CANN，或改用本工具装好的 CANN 8.3.RC1 环境转换",
        ],
        "actions": [_ACT_FIX_OPSET, _ACT_RETRY, _ACT_EXPORT],
    },
    {
        "id": "parse_failed",
        "title": "ONNX 模型解析失败（文件损坏或版本过高）",
        "patterns": [r"Parse\s+model\s+failed", r"Invalid\s+model", r"protobuf", r"Failed\s+to\s+parse", r"onnx.*(parse|load).*fail", r"ir_version", r"corrupt"],
        "cause": "ATC 的 ONNX 解析器读不了这个文件：文件不完整、不是 ONNX 格式、或 opset/IR 版本高于 CANN 支持。",
        "steps": [
            "点「自动转 opset 13 并重试」：工具会把过高的 opset/IR 版本降到 13/7 再转",
            "仍失败：确认文件是 model.export 生成的标准 .onnx（不是 .pt/.om 改后缀），并用 yolo export model=best.pt format=onnx opset=11 重导",
            "校验文件大小是否正常（几 MB 到几十 MB）；为 0 字节说明导出失败，请重导",
        ],
        "actions": [_ACT_FIX_OPSET, _ACT_RETRY, _ACT_EXPORT],
    },
    {
        "id": "shape_mismatch",
        "title": "输入 shape / 输入节点名不匹配",
        # 不要用裸的 input_shape：日志回显的命令行里就有 --input_shape=...，会把「退出码 127／日志为空」误判成 shape 错误
        "patterns": [r"input\s+shape", r"shape.*(mismatch|not\s+match)", r"dims?.*(not\s+match|invalid)", r"\bE19016\b", r"\bE19014\b", r"size.*not\s+match", r"invalid\s+(input\s+)?shape"],
        "cause": "--input_shape 的节点名或维度与 ONNX 模型输入不一致（输入名写错、维度个数不对、把 NCHW 写成 NHWC 等）。",
        "steps": [
            "点「按模型输入重置 shape 并重试」：输入名/形状会按模型输入自动重填",
            "YOLOv8 检测模型：images:1,3,640,640；分类模型：1,3,224,224；输入格式 NCHW",
            "多输入用英文分号分隔，如 images:1,3,640,640;other:1,10；动态维写 -1",
        ],
        "actions": [_ACT_FIX_SHAPE, _ACT_RETRY, _ACT_EXPORT],
    },
    {
        "id": "hal_missing",
        "title": "缺少 NPU 驱动库 libascend_hal.so（纯 CPU / WSL 环境常见）",
        "patterns": [r"libascend_hal\.so"],
        "cause": "atc.bin 依赖驱动包里的 libascend_hal.so；WSL / 没装 NPU 驱动的 x86 服务器上只有 CANN 自带的 stub 副本（runtime/lib64/stub）。v1.2.7 起转换脚本会自动把该目录追加到 LD_LIBRARY_PATH。",
        "steps": [
            "确认工具为 v1.2.7 或更高（页面右上角版本号），再点「重试转换」",
            "手动验证：export LD_LIBRARY_PATH=$LD_LIBRARY_PATH:/usr/local/Ascend/ascend-toolkit/latest/runtime/lib64/stub 后再执行 atc",
        ],
        "actions": [_ACT_RETRY, _ACT_EXPORT],
    },
    {
        "id": "atc_missing",
        "title": "找不到 atc 命令（CANN 环境未加载）",
        "patterns": [r"atc:\s*command\s+not\s+found", r"未找到可执行的\s*atc", r"未找到\s*atc", r"找不到\s*atc",
                     r"未配置本机\s*atc", r"ATC\s*只随\s*Linux", r"No\s+such\s+file\s+or\s+directory.*\batc\b", r"atc.*No\s+such\s+file"],
        "cause": "当前 shell 没有加载 CANN 环境变量，或这台机器没装 CANN Toolkit。",
        "steps": [
            "手动执行 source /usr/local/Ascend/ascend-toolkit/set_env.sh（CANN 8.x 新装可能是 /usr/local/Ascend/cann/set_env.sh）后再运行 atc",
            "本机 Windows 可直接点「一键配置本机环境」（自动装 WSL2 + CANN）",
            "或在「本机 ATC」里填写 atc 的绝对路径 / 改用远程 SSH / 导出离线包",
        ],
        "actions": [_ACT_SETUP, _ACT_RETRY, _ACT_EXPORT],
    },
    {
        "id": "oom",
        "title": "内存不足（编译进程被终止）",
        "patterns": [r"Out\s+of\s+memory", r"Cannot\s+allocate\s+memory", r"bad_alloc", r"\bKilled\b", r"退出码\s*137\b", r"\bOOM\b", r"memory\s+limit"],
        "cause": "ATC 编译大模型（或大 batch / 大分辨率）时内存/内存上限不够，进程被系统杀掉。",
        "steps": [
            "v1.2.7 起本机 WSL 转换已自动设置 TE_PARALLEL_COMPILER=1 / MAX_COMPILE_CORE_NUMBER=1（单进程编译，8GB 内存即可跑通）；确认工具版本后再重试",
            "仍不足：关闭其它占内存的程序；或在 C:\\Users\\<你>\\.wslconfig 里加 [wsl2] memory=10GB 后 wsl --shutdown 再试",
            "把输入尺寸改小（如 640→416/320）或换更小的模型（yolov8n）",
            "在设备上转换时确认剩余内存：free -h",
        ],
        "actions": [_ACT_RETRY, _ACT_EXPORT],
    },
    {
        "id": "no_space",
        "title": "磁盘空间不足",
        "patterns": [r"No\s+space\s+left", r"ENOSPC", r"Disk\s+quota", r"not\s+enough\s+space"],
        "cause": "存放临时文件/产物的磁盘满了，写不出中间文件或 .om。",
        "steps": [
            "清理磁盘空间（Linux 可删 ~/ascend/log、/tmp 下的旧文件；Windows 清理 C 盘）",
            "WSL 环境可用 wsl --shutdown 后执行 diskpart 压缩虚拟磁盘，或把数据目录换到空间大的盘",
        ],
        "actions": [_ACT_RETRY],
    },
    {
        "id": "permission",
        "title": "权限不足",
        "patterns": [r"Permission\s+denied", r"\bEACCES\b", r"Operation\s+not\s+permitted", r"Read-only\s+file\s+system"],
        "cause": "当前用户对工作目录/模型文件/输出位置没有写权限。",
        "steps": [
            "换到有写权限的目录执行（如 /home/HwHiAiUser/Desktop 或 ~/onnx2om_work）",
            "root 转换出的文件属主是 root：chown HwHiAiUser:HwHiAiUser best.om",
            "检查模型文件权限：ls -l best.onnx，确保可读",
        ],
        "actions": [_ACT_RETRY],
    },
    {
        "id": "env_python",
        "title": "Python / 系统依赖环境异常",
        "patterns": [r"ModuleNotFoundError", r"No\s+module\s+named", r"ImportError", r"GLIBC", r"libstdc\+\+", r"cannot\s+open\s+shared\s+object", r"libascendcl", r"libascend_hal"],
        "cause": "ATC 依赖的 Python 包或系统库缺失/版本不匹配。",
        "steps": [
            "本机 WSL 环境：点「一键配置本机环境」重新自动配置（会补装依赖，离线包已缓存，很快）",
            "设备上：使用 CANN 自带环境，source set_env.sh 后再执行；不要混用其它 Python 环境变量",
        ],
        "actions": [_ACT_SETUP, _ACT_RETRY, _ACT_EXPORT],
    },
    {
        "id": "timeout",
        "title": "转换超时或被外部中断",
        "patterns": [r"timed?\s*out", r"timeout", r"中断", r"被终止"],
        "cause": "转换超过等待时间，或进程被手动/系统中断。",
        "steps": [
            "重新点「开始转换」再试一次（首次编译较慢，通常 10 秒~1 分钟）",
            "若设备上手动执行可加长等待时间；大模型请耐心等待并确认没有被安全软件拦截",
        ],
        "actions": [_ACT_RETRY, _ACT_EXPORT],
    },
    {
        "id": "no_om_generated",
        "title": "atc 返回成功，但没有生成 .om 文件",
        "patterns": [r"atc\s+返回\s+0.*(没有找到|未找到)", r"但没有找到生成的\s*\.om", r"但没有找到\s*[\w.-]+\.om", r"未生成\s*\.om"],
        "cause": "输出路径/文件名与预期不一致，或 atc 把模型输出到了别的目录/别的名字。",
        "steps": [
            "查看日志里 atc 的实际 --output 与最终生成路径",
            "确认任务目录是否有 *.om；若名字不同，把产物复制到称重程序期望的位置即可",
            "点「下载 atc.log」保存日志，或点「改用 info 日志重试」再跑一次看完整输出",
        ],
        "actions": [_ACT_DEBUG, _ACT_DOWNLOAD_LOG, _ACT_RETRY, _ACT_EXPORT],
    },
    {
        "id": "input_dtype_mismatch",
        "title": "输入数据类型不匹配（FP16 输入 / 输出类型与模型对不上）",
        "patterns": [r"input\s+data\s*type", r"input[_ ]dtype", r"input\s+dtype",
                     r"data\s*type\s*.*(not\s+match|mismatch|invalid)", r"input\s+.*expects?\s+.*(FP16|FP32)",
                     r"fp16.*input.*(mismatch|not\s+match)", r"Check\s+.*input\s+.*type\s+failed"],
        "cause": "模型的输入张量数据类型与转换参数里的「输入 FP16」/「输出类型」设置冲突："
                 "例如模型输入是 FP32 却勾了 FP16 输入，或 precision_mode / output_type 写了与模型不兼容的组合。",
        "steps": [
            "点「取消 FP16 输入并重试」：把每个输入前的 FP16 勾去掉（电子秤模型 images 输入就是 FP32）",
            "仍报类型不匹配：点「改 FP32 输出并重转」把 output_type 恢复默认（FP32）",
            "不要同时勾选 FP16 输入与 AIPP（两者互斥）；确认模型导出时没有把输入强制成 FP16",
        ],
        "actions": [_ACT_NO_FP16, _ACT_FP32_OUT, _ACT_RETRY, _ACT_DEBUG],
    },
    {
        "id": "dynamic_shape_error",
        "title": "动态 shape / 动态 batch 参数不被接受",
        "patterns": [r"dynamic\s+(dims|batch|shape).*(invalid|error|not\s+support|must|only|illegal|cannot)",
                     r"dynamic_dims.*(invalid|error|mismatch|not\s+support)",
                     r"dynamic_batch.*(invalid|error|not\s+support)",
                     r"cannot\s+set\s+dynamic", r"dynamic.*(unsupported|not\s+supported)"],
        "cause": "高级参数里填了 dynamic_batch / dynamic_dims（或输入 shape 里写了 -1 / ~），但模型或当前 CANN 不支持这种动态写法，或与 AIPP / FP16 输入冲突。",
        "steps": [
            "点「清空动态参数并重试」：把 dynamic_batch / dynamic_dims 清空，按固定输入（如 1,3,640,640）转换",
            "若输入 shape 里写了 -1 或 1~8：点「按模型输入重置 shape 并重试」改成固定值",
            "电子秤项目不需要动态 batch，固定 1 路即可；确实需要动态分辨率时请把输入格式改成 ND 并按 CANN 文档写对应参数",
        ],
        "actions": [_ACT_CLEAR_DYN, _ACT_FIX_SHAPE, _ACT_RETRY],
    },
    {
        "id": "precision_overflow",
        "title": "FP16 精度 / 溢出相关报错",
        "patterns": [r"must_keep_origin_dtype", r"allow_fp32_to_fp16", r"fp16.*(overflow|out\s+of\s+range)",
                     r"infinity|nan\s+detected", r"precision_mode.*(invalid|not\s+support|error)"],
        "cause": "当前精度模式（默认 force_fp16）在编译时出现数值溢出/不支持，或指定了 CANN 不接受的 precision_mode 组合。",
        "steps": [
            "点「改 FP32 输出并重转」：把输出类型恢复为默认（FP32），多数称重/检测模型用默认精度即可稳定",
            "若仍报溢出：取消输入 FP16 勾选，或用「改用 info 日志重试」找到具体是哪个算子/张量溢出",
            "模型本身含超大权重范围时，需要训练侧做量化感知训练或换更小的模型（yolov8n）",
        ],
        "actions": [_ACT_FP32_OUT, _ACT_NO_FP16, _ACT_DEBUG, _ACT_RETRY],
    },
    {
        "id": "output_node_error",
        "title": "输出节点名 / 输出张量不被接受",
        "patterns": [r"output\s+(node|tensor|name).*(not\s+found|invalid|not\s+exist|not\s+support|does\s+not\s+exist)",
                     r"out_nodes.*(invalid|not\s+found|not\s+support)", r"cannot\s+find\s+output", r"no\s+valid\s+output",
                     r"output.*(not\s+match|mismatch)"],
        "cause": "参数里指定了不存在的输出节点名（--out_nodes），或模型的输出结构不被当前 ATC 接受。",
        "steps": [
            "本工具默认不单独指定 out_nodes，点「重试转换」让 ATC 使用模型全部默认输出",
            "检查「输出文件名」不要带路径/中文/空格；检测模型保持 best 即可",
            "若「高级参数 → 附加参数」里被动改过 --out_nodes=...，先清空再重试",
        ],
        "actions": [_ACT_RETRY, _ACT_DEBUG, _ACT_EXPORT],
    },
    {
        "id": "model_missing_or_empty",
        "title": "模型文件读不到或为空",
        "patterns": [r"model\s+file.*(does\s+not\s+exist|not\s+found|invalid)", r"cannot\s+open.*\.onnx", r"\.onnx.*no\s+such\s+file",
                     r"模型文件不存在", r"Failed\s+to\s+open\s+.*onnx"],
        "cause": "ATC 要读的 .onnx 文件在任务目录里不存在/读不到（上传中断、被杀毒软件隔离、或文件只有 0 字节）。",
        "steps": [
            "点「改用导出离线包」生成 zip，解压后确认里面有 onnx 再拷到转换环境",
            "在页面上重新拖入 best.onnx（若之前清理过任务目录，需要重新导入）",
            "检查杀毒软件是否隔离了这个 .onnx；正常 YOLOv8n 检测模型约 6MB、12MB 左右",
        ],
        "actions": [_ACT_EXPORT, _ACT_RETRY],
    },
    {
        "id": "model_too_large",
        "title": "模型超出 ATC 支持的大小 / 维度上限",
        "patterns": [r"model\s+(file\s+)?(is\s+)?too\s+large", r"exceeds?\s+(the\s+)?(size|maximum|limit)", r"file\s+too\s+large", r"模型.*过大"],
        "cause": "模型文件或某个张量维度超过当前 CANN/ATC 版本上限（常见于大模型或把 batch 写太大）。",
        "steps": [
            "点「按模型输入重置 shape 并重试」把 batch 改回 1（不要一次转 batch>1）",
            "换更小的模型（yolov8n）或用 opset=11 重新导出后再试",
            "或点「改为导出离线包」到设备/服务器上转换，避免本机 WSL 内存/磁盘限制",
        ],
        "actions": [_ACT_FIX_SHAPE, _ACT_EXPORT, _ACT_RETRY],
    },
]

# 规则顺序：越具体越靠前。原有宽泛规则（opset/aipp/shape 等）会吞掉「...not supported」这类通用词，
# 因此把 v1.4.0 新增的细分类规则前置到 opset/parse/shape 之前，同时保持原有规则之间相对顺序不变。
_CONVERT_PRIORITY = [
    "runner_127", "empty_or_name_mismatch", "aipp_conflict", "soc_or_kernels",
    "input_dtype_mismatch", "dynamic_shape_error", "precision_overflow",
    "output_node_error", "model_missing_or_empty", "model_too_large",
]
_CONVERT_RULES.sort(key=lambda r: _CONVERT_PRIORITY.index(r["id"]) if r["id"] in _CONVERT_PRIORITY else len(_CONVERT_PRIORITY))

_GENERIC_STEPS = [
    "看日志里第一条 [ERROR] 行（通常是最根本原因，后面的报错多为连锁反应）",
    "点「改用 info 日志重试」拿到更详细的编译日志",
    "对照模型：确认 soc_version 为 Ascend310B1、输入为 images:1,3,640,640、opset 11~13",
    "仍无法解决时点「改为导出离线包」，把压缩包拷到设备 / 其它 Linux 昇腾环境执行 bash convert.sh",
]


def _excerpt(text: str, limit: int = 4) -> list[str]:
    out = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if re.search(r"ERROR|FAILED|FATAL|错误|失败|Traceback|Exception|Error", s):
            out.append(s[:300])
            if len(out) >= limit:
                break
    return out


def _match_rules(text: str, rules: list[dict]):
    for rule in rules:
        pats = rule.get("patterns") or []
        hit = None
        for p in pats:
            m = re.search(p, text, re.IGNORECASE)
            if m:
                hit = m.group(0)
                break
        if not hit:
            continue
        ex = rule.get("exclude") or []
        if any(re.search(p, text, re.IGNORECASE) for p in ex):
            continue
        return rule, hit
    return None, None


def diagnose_convert(log_text: str, error: str = "", cfg: dict | None = None, model: dict | None = None) -> dict:
    """针对 atc 转换失败日志做诊断。"""
    text = (log_text or "") + "\n" + (error or "")
    rule, hit = _match_rules(text, _CONVERT_RULES)
    ex = _excerpt(text)
    if rule is None:
        return {
            "context": "convert", "matched": False, "id": "",
            "title": "转换失败（未匹配到已知报错）",
            "cause": (error or "atc 返回了非零退出码，日志里没有命中常见错误特征。")[:300],
            "steps": list(_GENERIC_STEPS),
            "actions": [_ACT_DEBUG, _ACT_RETRY, _ACT_FIX_SHAPE, _ACT_COPY_DIAG, _ACT_EXPORT],
            "excerpt": ex, "hit": "",
        }
    steps = list(rule["steps"])
    # 结合当前参数给出更贴合的提示
    if rule["id"] == "soc_or_kernels" and cfg and cfg.get("soc_version"):
        steps.insert(0, "当前填写的 --soc_version=%s；请与 npu-smi info 的 Name 核对（启智01 为 Ascend310B1）" % cfg["soc_version"])
    if rule["id"] == "shape_mismatch" and cfg and cfg.get("input_shape"):
        steps.insert(0, "当前填写 --input_shape=%s" % cfg["input_shape"])
    if rule["id"] == "opset_or_unsupported_op" and model and model.get("opset"):
        steps.insert(0, "当前模型 opset=%s" % model["opset"])
    return {
        "context": "convert", "matched": True, "id": rule["id"],
        "title": rule["title"], "cause": rule["cause"], "steps": steps,
        "actions": rule.get("actions") or [_ACT_RETRY], "excerpt": ex, "hit": hit or "",
    }


_SETUP_RULES = [
    {
        "id": "installer_eula",
        "title": "CANN 安装器非交互退出（未确认许可协议）",
        "patterns": [r"toolkit installer exited with 1\b", r"End User License Agreement", r"Please type y to accept"],
        "cause": "CANN 的 .run 安装器（makeself）在交互模式下会打印 EULA 并等待输入 y；无终端的管道环境读不到输入，直接以退出码 1 结束。v1.2.2 起安装脚本已给 toolkit 安装器加上 --quiet（该参数同时表示接受 EULA）。",
        "steps": [
            "确认工具是 v1.2.2 或更高（页面右上角版本号），再点「安装 CANN 到本机 WSL」重试；apt/pip 依赖已装好，会很快跳过",
            "若想手动验证：在 WSL 里执行 bash /mnt/d/.../downloads/Ascend-cann-toolkit_8.3.RC1_linux-x86_64.run --quiet --install --whitelist=atc",
        ],
        "actions": [{"id": "rescan", "label": "重新检测"}],
    },
    {
        "id": "uac_cancelled",
        "title": "管理员授权被取消 / 未获得管理员权限",
        "patterns": [r"拒绝访问", r"access\s+is\s+denied", r"用户取消", r"canceled\s+by\s+the\s+user", r"已取消", r"0x800704c7", r"elevat", r"UAC"],
        "cause": "启用 WSL2 功能需要一次管理员授权（UAC 弹窗），这次弹窗被取消或未点是。",
        "steps": [
            "点「继续配置」重试，在弹出「用户账户控制」时点「是」",
            "若弹窗一闪而过：右键开始菜单 → 终端(管理员)，到工具数据目录执行 bootstrap\\launch_bootstrap.ps1",
        ],
        "actions": [{"id": "rescan", "label": "重新检测"}],
    },
    {
        "id": "virt_disabled",
        "title": "CPU 虚拟化（VT-x / SVM）未开启",
        "patterns": [r"0x80370102", r"virtualiz", r"虚拟化", r"Hyper-V", r"虚拟机监控程序", r"hypervisor"],
        "cause": "WSL2 依赖硬件虚拟化，BIOS 里 CPU 虚拟化开关关闭（或系统里 Hyper-V/虚拟机平台组件未生效）。",
        "steps": [
            "重启电脑进 BIOS（机械革命等常见为开机按 F2 / Del）→ 开启 Intel VT-x（AMD 为 SVM Mode）→ 保存退出",
            "进入 Windows 后回到本页点「重新检测」/「继续配置」；若仍提示，确认「启用或关闭 Windows 功能」里虚拟机平台已勾选并已重启",
        ],
        "actions": [{"id": "rescan", "label": "重新检测"}],
    },
    {
        "id": "network",
        "title": "安装包下载失败（网络问题）",
        "patterns": [r"DownloadError", r"下载失败", r"URLError", r"timed?\s*out", r"超时", r"ConnectionReset", r"RemoteDisconnected", r"getaddrinfo", r"网络"],
        "cause": "从公开源下载 Ubuntu 镜像 / CANN 安装包时网络抖动或超时；已下载部分会保留，重试可断点续传。",
        "steps": [
            "直接再点一次配置（已下载的字节不会白下，会自动续传）",
            "若持续失败：切换网络/关闭代理软件后重试；也确认磁盘剩余空间 ≥ 15GB",
        ],
        "actions": [{"id": "rescan", "label": "重新检测"}],
    },
    {
        "id": "wsl_import",
        "title": "WSL 导入 / 更新失败",
        "patterns": [r"wsl\s+--import", r"wsl\s+--update", r"import\s+失败", r"0x8007019e", r"0x800701bc", r"WSL_E", r"未安装适用于 Linux 的 Windows 子系统"],
        "cause": "WSL2 内核组件未启用或 WSL 需要更新，也可能需要重启一次让组件生效。",
        "steps": [
            "按页面提示先重启一次电脑，开机后重新打开本工具点「继续配置」",
            "以管理员身份执行 wsl --update 后再试；若被安全软件拦截，请允许 wsl.exe / powershell 执行",
        ],
        "actions": [{"id": "rescan", "label": "重新检测"}],
    },
    {
        "id": "setup_disk",
        "title": "磁盘空间不足",
        "patterns": [r"No\s+space", r"ENOSPC", r"磁盘.*(满|不足)", r"space"],
        "cause": "下载与安装 CANN 需要约 15GB 空闲磁盘。",
        "steps": ["清理 C 盘 / 数据目录所在盘后重试（已下载的文件会复用）"],
        "actions": [{"id": "rescan", "label": "重新检测"}],
    },
]


def diagnose_setup(text: str, error: str = "") -> dict:
    """针对本机环境配置（WSL2 + CANN）失败做诊断。"""
    text = (text or "") + "\n" + (error or "")
    rule, hit = _match_rules(text, _SETUP_RULES)
    if rule is None:
        return {
            "context": "setup", "matched": False, "id": "",
            "title": "本机环境配置失败",
            "cause": (error or "配置过程中出现错误，请查看日志。")[:300],
            "steps": [
                "点「重新检测」查看当前进度，再点继续配置（已下载的包会自动复用）",
                "仍失败请把下方日志最后几行截图/复制保存，对照日志中的 ERROR 行处理",
                "期间想先转换模型：可改用「导出离线包」，把包拷到任意 Linux 昇腾环境执行",
            ],
            "actions": [{"id": "rescan", "label": "重新检测"}],
            "excerpt": _excerpt(text), "hit": "",
        }
    return {
        "context": "setup", "matched": True, "id": rule["id"],
        "title": rule["title"], "cause": rule["cause"], "steps": rule["steps"],
        "actions": rule.get("actions") or [{"id": "rescan", "label": "重新检测"}],
        "excerpt": _excerpt(text), "hit": hit or "",
    }


# ------------------------------ 称重机 / 上板后报错（设备端） ------------------------------
_DEVICE_RULES = [
    {
        "id": "device_output_dtype_fp16",
        "title": "称重机要的是 FP16 输出（ACL dtype=1），当前 OM 输出类型不匹配",
        "patterns": [r"ACL\s*dtype\s*=\s*1\b", r"ACL_FLOAT16\b"],
        "cause": "称重程序按类别文件校验输出张量时，发现 OM 的实际输出数据类型与期望（报错里 ACL dtype=1 即 FP16）不一致；"
                 "也可能只是同名类别文件没找到导致回退到默认校验。",
        "steps": [
            "先确认 best.om 与 best.labels.json 在桌面同目录、同前缀（不要出现 best (1).om / best (1).labels.json）；点「下载称重包 (.zip)」解压整对拷贝",
            "若前缀已对齐仍报：点「改 FP32 输出并重转」（输出类型恢复默认 FP32）重新生成 OM",
            "把新 OM 重新传到称重机桌面后，在称重程序：系统设置 → 模型设置 → 选择模型… → 选 best.om → 打开 → 重新加载",
        ],
        "actions": [_ACT_DOWNLOAD_PACK, _ACT_FP32_OUT, _ACT_GUIDE, _ACT_COPY_DIAG],
    },
    {
        "id": "device_output_incompatible",
        "title": "称重机报「OM 的 output 张量不兼容」",
        "patterns": [r"output\s*张量不兼容", r"output\s+tensor.*(incompat|not\s+match)", r"沿用原模型",
                     r"ACL\s*dtype\s*=\s*0\b", r"tensor.*不兼容", r"output.*不兼容"],
        "cause": "称重程序（AI_SmartScale_V1）按「同目录同前缀的类别文件 <名>.labels.json」核对输出张量形状/通道数。"
                 "报错里的 (1, 7, 8400), ACL dtype=0 本身是 3 类 YOLOv8 的 FP32 正常输出，真正原因通常是："
                 "1) 浏览器重复下载把 .om 改名成 best (1).om，同前缀类别文件找不到；2) 类别数/类别文件没放对；"
                 "3) 该设备版本要求输出 FP16（ACL dtype=1）。",
        "steps": [
            "看报错 dtype：ACL dtype=0（FP32）→ 可点「改 FP16 输出并重转」；ACL dtype=1（FP16）→ 点「改 FP32 输出并重转」",
            "点「下载称重包 (.zip)」得到 best_om_labels.zip（内含同前缀 best.om + best.labels.json），解压整对放到 /home/HwHiAiUser/Desktop（或点「复制上板步骤」照做）；不要把 .om 单独改名成带 (1) 的名字",
            "本模型训练为 lan, LV, TEI 共 3 类（(1, 7, 8400) 中 7 = 4 坐标 + 3 类）；类别数不同时在「识别类别」按训练顺序填对后重转",
            "换好模型后在称重程序：系统设置 → 模型设置 → 选择模型… → 选 best.om → 打开 → 重新加载（程序每次启动会恢复手部模型，需重新选择）",
        ],
        "actions": [_ACT_FP16_OUT, _ACT_DOWNLOAD_PACK, _ACT_GUIDE, _ACT_COPY_DIAG],
    },
    {
        "id": "device_model_load_failed",
        "title": "称重机加载模型失败 / 模型文件异常",
        "patterns": [r"模型.*(加载失败|加载不成功|无效|不存在|格式不正确)", r"init\s+model.*fail", r"aclmdl.*(fail|error)",
                     r"模型文件不存在", r"model\s+file.*(invalid|not\s+found|missing)", r"failed\s+to\s+load\s+model", r"加载模型失败"],
        "cause": "称重程序找不到/打不开 best.om：文件不在桌面、文件名带空格/括号/中文、权限不是 HwHiAiUser、文件损坏（拷贝中断），或没有同前缀的 best.labels.json。",
        "steps": [
            "桌面只保留一套干净文件：best.om + best.labels.json（删掉 best (1).om 之类的重复文件）",
            "重新点「下载称重包 (.zip)」解压后整对拷过去，或回结果卡点「传到称重机桌面并解压」自动上传 + chown HwHiAiUser",
            "手动修权限：sudo chown HwHiAiUser:HwHiAiUser /home/HwHiAiUser/Desktop/best.om /home/HwHiAiUser/Desktop/best.labels.json",
            "在称重程序：系统设置 → 模型设置 → 选择模型… → 选 best.om → 打开 → 重新加载；不行就完全退出称重程序再开",
        ],
        "actions": [_ACT_DOWNLOAD_PACK, _ACT_GUIDE, _ACT_COPY_DIAG],
    },
    {
        "id": "device_label_mismatch",
        "title": "类别文件缺失 / 类别数或类别名不匹配",
        "patterns": [r"labels?\.json.*(不存在|缺失|missing|not\s+found)", r"类别文件", r"类别.*(数量|不匹配|不一致|错误)",
                     r"label\s+(count|mismatch|file)", r"识别类别.*(不对|错误|错位)"],
        "cause": "称重程序用同前缀的 .labels.json 核对类别数并显示识别类别名；缺失或顺序/数量与训练不一致时会报错或识别结果错乱。",
        "steps": [
            "点「下载称重包 (.zip)」：zip 里 best.om 与 best.labels.json 成对，一起解压到桌面",
            "核对类别：本模型为 lan, LV, TEI（3 类）；在页面「识别类别」按训练 names 的顺序填，重新转换后下载",
            "称重程序：商品管理 → 编辑 → 识别类别，按同样顺序绑定类别名",
        ],
        "actions": [_ACT_DOWNLOAD_PACK, _ACT_GUIDE, _ACT_COPY_DIAG],
    },
    {
        "id": "device_unreachable",
        "title": "称重机连不上（SSH / 网络）",
        "patterns": [r"Unable\s+to\s+connect.*(ssh|port\s*22)", r"SSH\s+连接.*失败", r"connection\s+refused", r"no\s+route\s+to\s+host",
                     r"Network\s+is\s+unreachable", r"无法连接.*(称重机|设备)", r"ping.*不通", r"Name\s+or\s+service\s+not\s+known"],
        "cause": "电脑与称重机不在同一网段 / 网线没插好 / 设备没开机，或设备 IP 不是默认的 192.168.137.100，导致「一键传到称重机」连不上。",
        "steps": [
            "确认称重机已开机，网线接在设备网口与电脑/路由器对应口，网卡灯亮",
            "在设备屏幕或系统设置里查看实际 IP；把结果卡「称重机 IP / 用户 / 密码」改成实际值再点「传到称重机桌面并解压」",
            "临时直连调试：给电脑有线网卡配一个与设备同网段的静态 IP（如 192.168.137.10 / 255.255.255.0），不能只靠自动获取",
            "实在连不上：用 U 盘把 best_om_labels.zip 拷到设备桌面解压，效果一样（点「下载称重包 (.zip)」）",
        ],
        "actions": [_ACT_DOWNLOAD_PACK, _ACT_GUIDE, _ACT_COPY_DIAG],
    },
    {
        "id": "device_storage_full",
        "title": "称重机磁盘空间不足",
        "patterns": [r"No\s+space\s+left", r"ENOSPC", r"磁盘(已满|空间不足|满)", r"Disk\s+full"],
        "cause": "设备 /home 或根分区写满了，解压 / 拷贝模型失败。",
        "steps": [
            "在设备上删除桌面旧的 best*.om / best*.zip 重复文件与 /tmp 大文件后重试",
            "用 df -h 查看哪个分区满；空间不足时桌面只保留当前 best.om + best.labels.json",
        ],
        "actions": [_ACT_COPY_DIAG],
    },
    {
        "id": "device_acl_env",
        "title": "称重机端 ACL / CANN 运行库异常",
        "patterns": [r"ACL\s*ERROR", r"aclError", r"aclrt.*(fail|error)", r"CANN.*(版本|不兼容)",
                     r"ascend.*(version|库).*(mismatch|incompat)"],
        "cause": "设备端 AscendCL 运行库 / 驱动与 OM 或程序不匹配（或 OM 不是 Ascend310B1 的）。",
        "steps": [
            "确认转换用的 --soc_version 是 Ascend310B1（本工具预设默认就是它），重新转换后再拷到设备",
            "确认拷贝完整：重新「下载称重包 (.zip)」解压，不要用浏览器改名过的旧文件",
            "重启称重机后再打开称重程序；仍报 ACL 错误请看 runtime.log（在称重程序点击版本号两次可看告警信息/运行日志）并联系设备厂家",
        ],
        "actions": [_ACT_GUIDE, _ACT_DOWNLOAD_PACK, _ACT_COPY_DIAG],
    },
    {
        "id": "device_peripheral",
        "title": "称重机摄像头 / 称重传感器等外设异常（与模型转换无关）",
        "patterns": [r"摄像头.*(打不开|失败|无画面|黑屏|离线|错误)", r"camera.*(fail|error|not\s+found|offline)", r"采集不到.*(画面|图像)",
                     r"称重传感器.*(异常|无读数|错误)", r"电子秤.*(无读数|不显示|无法读取)", r"串口.*(打开失败|异常)"],
        "cause": "这类报错来自设备硬件 / 外设连接，不是 OM 模型或转换的问题。",
        "steps": [
            "摄像头：重新插拔 USB 线 / 换一个 USB 口，确认设备能识别到相机；重启称重程序",
            "称重传感器 / 串口：检查传感器接线与供电，确认串口号没被其它程序占用",
            "比赛现场先保证供电稳定；硬件恢复后再到模型设置重新选择 best.om 试识别",
        ],
        "actions": [_ACT_COPY_DIAG],
    },
]


def diagnose_device(text: str, error: str = "") -> dict:
    """针对称重机（上板后）弹窗 / 日志报错做诊断。"""
    raw = (text or "") + "\n" + (error or "")
    rule, hit = _match_rules(raw, _DEVICE_RULES)
    ex = _excerpt(raw)
    if not ex:
        ex = [ln.strip()[:300] for ln in raw.splitlines() if ln.strip()][:4]
    if rule is None:
        return {
            "context": "device", "matched": False, "id": "",
            "title": "未能自动识别的称重机报错",
            "cause": (text or error or "").strip()[:300] or "粘贴的文本里没有命中已知的设备端报错特征。",
            "steps": [
                "确认 best.om 与 best.labels.json 在称重机桌面同目录同前缀（删掉 best (1).om 之类的改名文件），点「下载称重包 (.zip)」解压整对拷过去",
                "到称重程序：系统设置 → 模型设置 → 选择模型… → 选 best.om → 打开 → 重新加载；再不行完全退出称重程序重开",
                "把完整报错与 runtime.log（点版本号两次可看告警信息/运行日志）发给队友或搜索；也可把更完整的原文重新粘贴到上面的诊断框",
            ],
            "actions": [_ACT_DOWNLOAD_PACK, _ACT_GUIDE, _ACT_COPY_DIAG],
            "excerpt": ex, "hit": "",
        }
    return {
        "context": "device", "matched": True, "id": rule["id"],
        "title": rule["title"], "cause": rule["cause"], "steps": list(rule["steps"]),
        "actions": rule.get("actions") or [_ACT_COPY_DIAG],
        "excerpt": ex, "hit": hit or "",
    }


def diagnose_generic(text: str) -> dict:
    """任意报错文本（含称重机弹窗）：依次按 转换 → 称重机/设备 → 本机环境 规则匹配，都不中给通用建议。"""
    text = text or ""
    d = diagnose_convert(text)
    if d["matched"]:
        return d
    dev = diagnose_device(text)
    if dev["matched"]:
        return dev
    s = diagnose_setup(text)
    if s["matched"]:
        return s
    d["context"] = "other"
    d["steps"] = list(_GENERIC_STEPS) + [
        "若这是称重机（上板后）的报错：先确认 best.om 与 best.labels.json 同目录同前缀（不要出现 best (1).om），点「下载称重包」解压整对拷过去；仍报可点「改 FP16 输出并重转」",
    ]
    d["actions"] = [_ACT_RETRY, _ACT_DEBUG, _ACT_FIX_SHAPE, _ACT_DOWNLOAD_PACK, _ACT_COPY_DIAG, _ACT_EXPORT]
    return d


def format_text(d: dict) -> str:
    """把诊断结果拼成纯文本（写日志 / 复制用）。"""
    lines = ["【%s】" % (d.get("title") or "诊断"), "原因: " + (d.get("cause") or "")]
    for i, s in enumerate(d.get("steps") or [], 1):
        lines.append("%d. %s" % (i, s))
    ex = d.get("excerpt") or []
    if ex:
        lines.append("关键日志:")
        lines += ["  " + x for x in ex]
    return "\n".join(lines)
