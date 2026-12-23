"use strict";

/* ==========================================================================
   ONNX2OM Studio 前端逻辑（无依赖）
   ========================================================================== */
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => Array.from(root.querySelectorAll(s));

const state = {
  env: null,
  model: null,
  uploadId: null,
  mode: "local",
  busy: false,
  previewValid: false,
  previewTimer: null,
  previewSeq: 0,
  lastCommand: "",
  jobId: null,
  logs: 0,
  pollStopped: true,
  pollRetries: 0,
  result: null,
  localDiag: null,
  localSetup: null,
  localPolling: false,
  localLogs: 0,
  localLoading: false,
  preset: "",
  autoDownload: false,
  resultJobId: null,
  packName: null,
  zipName: null,
  lastDiag: null,
  busyTimer: null,
  busyStart: 0,
};

const PRESET_KEY = "onnx2om_preset";

const el = {
  envPill: $("#envPill"), envPillText: $("#envPillText"),
  dropzone: $("#dropzone"), fileInput: $("#fileInput"), dzTitle: $("#dzTitle"), dzSub: $("#dzSub"), dzBar: $("#dzBar"),
  modelCard: $("#modelCard"), modelMeta: $("#modelMeta"), fileName: $("#fileName"), fileSub: $("#fileSub"),
  modelKv: $("#modelKv"), inputList: $("#inputList"), outputList: $("#outputList"), modelWarn: $("#modelWarn"), clearModel: $("#clearModel"),
  opsetFix: $("#opsetFix"), opsetFixBtn: $("#opsetFixBtn"), opsetFixHint: $("#opsetFixHint"),
  labelsInput: $("#labelsInput"), labelsHint: $("#labelsHint"),
  presetBox: $("#presetBox"), presetName: $("#presetName"), presetHint: $("#presetHint"),
  presetApplyBtn: $("#presetApplyBtn"), presetToggleBtn: $("#presetToggleBtn"),
  socInput: $("#socInput"), socList: $("#socList"), socHint: $("#socHint"),
  outputName: $("#outputName"), precisionMode: $("#precisionMode"), inputFormat: $("#inputFormat"), outputType: $("#outputType"), logLevel: $("#logLevel"),
  aippEnabled: $("#aippEnabled"), aippBox: $("#aippBox"), aippFormat: $("#aippFormat"), aippW: $("#aippW"), aippH: $("#aippH"), aippHint: $("#aippHint"),
  dynBatch: $("#dynBatch"), dynDims: $("#dynDims"), extraArgs: $("#extraArgs"),
  modeTabs: $("#modeTabs"), atcPath: $("#atcPath"), localHint: $("#localHint"),
  atcPathField: $("#atcPathField"), localEnv: $("#localEnv"), leDot: $("#leDot"), leBadge: $("#leBadge"),
  leDesc: $("#leDesc"), leSteps: $("#leSteps"), lePkg: $("#lePkg"), leTip: $("#leTip"), leLog: $("#leLog"),
  leSetupBtn: $("#leSetupBtn"), leRefreshBtn: $("#leRefreshBtn"),
  sshHost: $("#sshHost"), sshPort: $("#sshPort"), sshUser: $("#sshUser"), sshPass: $("#sshPass"), sshKey: $("#sshKey"), sshDir: $("#sshDir"), sshEnv: $("#sshEnv"),
  sshTestBtn: $("#sshTestBtn"), sshProbe: $("#sshProbe"), sshLibHint: $("#sshLibHint"),
  cfgWarn: $("#cfgWarn"), convertBtn: $("#convertBtn"), convertBtnText: $("#convertBtnText"),
  cmdPreview: $("#cmdPreview"), copyCmdBtn: $("#copyCmdBtn"), chipAipp: $("#chipAipp"), chipFp16: $("#chipFp16"), chipDyn: $("#chipDyn"),
  statusBadge: $("#statusBadge"), statusText: $("#statusText"), logBox: $("#logBox"), logEmpty: $("#logEmpty"),
  resultPanel: $("#resultPanel"), resultTitle: $("#resultTitle"), resultSub: $("#resultSub"), resultKv: $("#resultKv"),
  diagBox: $("#diagBox"), downloadBtn: $("#downloadBtn"), downloadLabelsBtn: $("#downloadLabelsBtn"),
  downloadPackBtn: $("#downloadPackBtn"), packTip: $("#packTip"),
  fp16Btn: $("#fp16Btn"), deployBox: $("#deployBox"), devHost: $("#devHost"), devUser: $("#devUser"),
  devPass: $("#devPass"), deployBtn: $("#deployBtn"), deployHint: $("#deployHint"), deployProbe: $("#deployProbe"),
  convertTip: $("#convertTip"),
  errInput: $("#errInput"), errChips: $("#errChips"), errDiagBtn: $("#errDiagBtn"), errClearBtn: $("#errClearBtn"), errDiagBox: $("#errDiagBox"),
  copyGuideBtn: $("#copyGuideBtn"), guideBox: $("#guideBox"), copyPathBtn: $("#copyPathBtn"), toast: $("#toast"),
};

/* ------------------------------ 基础工具 ------------------------------ */
function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (v === null || v === undefined || v === false) continue;
    else node.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
async function api(path, opts = {}) {
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new Error("无法连接本地服务（请确认 ONNX2OM Studio 仍在运行）");
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* ignore */ }
  if (!res.ok || (data && data.ok === false)) throw new Error((data && data.error) || ("请求失败 HTTP " + res.status));
  return data;
}
let toastTimer = null;
function toast(msg, isErr = false) {
  el.toast.textContent = msg;
  el.toast.className = "toast show" + (isErr ? " err" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.toast.className = "toast" + (isErr ? " err" : ""); }, isErr ? 4200 : 2400);
}
async function copyText(text, okMsg) {
  if (!text) { toast("没有可复制的内容", true); return; }
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(text);
    else {
      const ta = document.createElement("textarea");
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove();
    }
    toast(okMsg || "已复制");
  } catch (e) {
    toast("复制失败，请手动复制", true);
  }
}
function fmtShape(shape) {
  if (!Array.isArray(shape)) return "";
  return shape.map((d) => (typeof d === "number" ? d : -1)).join(",");
}
function fmtShapeBracket(shape) {
  if (!Array.isArray(shape)) return "unknown";
  return "[" + shape.map((d) => (typeof d === "number" ? d : d || "?")).join(", ") + "]";
}
function stemOf(name) {
  return String(name || "").replace(/\.[^.]+$/, "").replace(/[^A-Za-z0-9_.-]+/g, "_").replace(/^[._-]+|[._-]+$/g, "").slice(0, 48) || "model";
}

/* ------------------------------ 初始化 ------------------------------ */
async function init() {
  bindEvents();
  try {
    const r = await api("/api/env");
    state.env = r.env;
    fillSelects();
    state.preset = loadPresetPref();
    renderPreset();
    renderEnv();
    onSocInput();
    onAippFormatChange();
    loadLocalEnv(true);
  } catch (e) {
    el.envPillText.textContent = "后端未连接";
    el.envPill.classList.add("warn");
    toast(e.message, true);
  }
  refreshPreview();
}

function fillSelects() {
  const env = state.env;
  // SOC 下拉建议
  el.socList.innerHTML = "";
  env.soc_versions.forEach((s) => el.socList.append(h("option", { value: s.value, label: s.hint })));
  const defPreset = (env.presets || []).find((p) => p.id === env.default_preset) || (env.presets || [])[0];
  el.socInput.value = (defPreset && defPreset.soc_version) || "Ascend310B1";
  // 精度模式
  el.precisionMode.innerHTML = "";
  env.precision_modes.forEach((m) => el.precisionMode.append(h("option", { value: m.value, text: m.label })));
  // 输入格式
  el.inputFormat.innerHTML = "";
  el.inputFormat.append(h("option", { value: "", text: "自动（默认 NCHW）" }));
  env.input_formats.forEach((f) => el.inputFormat.append(h("option", { value: f, text: f })));
  el.inputFormat.value = "NCHW";
  // 输出类型
  el.outputType.innerHTML = "";
  env.output_types.forEach((t) => el.outputType.append(h("option", { value: t, text: t || "默认（FP32）" })));
  // 日志级别
  el.logLevel.innerHTML = "";
  env.log_levels.forEach((l) => el.logLevel.append(h("option", { value: l, text: l === "error" ? "error（推荐）" : l })));
  el.logLevel.value = "error";
  // AIPP 格式
  el.aippFormat.innerHTML = "";
  env.aipp_formats.forEach((f) => el.aippFormat.append(h("option", { value: f.value, text: f.value })));
}

/* ------------------------------ 比赛预设（启智01 · 智能电子秤） ------------------------------ */
function presetDef() {
  const env = state.env;
  if (!env || !Array.isArray(env.presets) || !state.preset) return null;
  return env.presets.find((p) => p.id === state.preset) || null;
}
function defaultPresetId() {
  return (state.env && state.env.default_preset) || (state.env && state.env.presets && state.env.presets[0] && state.env.presets[0].id) || "";
}
function loadPresetPref() {
  let v = null;
  try { v = localStorage.getItem(PRESET_KEY); } catch (e) { /* ignore */ }
  if (v === "") return "";          // 用户主动关闭过
  if (v) return v;
  return defaultPresetId();         // 首次使用：默认启用比赛预设
}
function savePresetPref(v) {
  try { localStorage.setItem(PRESET_KEY, v || ""); } catch (e) { /* ignore */ }
}
function presetShapeFor(model, def) {
  const tgt = (def && def.input_shape) || [1, 3, 640, 640];
  return ((model && model.inputs) || []).map((inp, idx) => {
    const shp = inp.shape;
    if (Array.isArray(shp) && shp.length) {
      const dims = shp.map((d, i) => (typeof d === "number" && d > 0) ? d : (shp.length === tgt.length ? tgt[i] : 1));
      return dims.join(",");
    }
    if (idx === 0) return tgt.join(",");
    return "1";
  });
}
function renderPreset() {
  if (!el.presetBox) return;
  const def = presetDef();
  el.presetBox.classList.toggle("off", !def);
  if (def) {
    el.presetName.textContent = def.label;
    el.presetHint.innerHTML = "已启用：<code>--soc_version=" + escapeHtml(def.soc_version) + "</code> · <code>--input_format=" +
      escapeHtml(def.input_format) + "</code> · 输出名 <code>" + escapeHtml(def.output_name) +
      "</code> · <code>--log=error</code>；上传模型后自动按模型输入填 shape，并生成 <code>" +
      escapeHtml(def.output_name) + ".labels.json</code> 类别文件。";
    el.presetApplyBtn.textContent = "一键应用比赛预设";
    el.presetToggleBtn.textContent = "关闭预设";
  } else {
    const env = state.env || {};
    const first = (env.presets || []).find((p) => p.id === defaultPresetId()) || {};
    el.presetName.textContent = first.label || "比赛预设";
    el.presetHint.textContent = "预设已关闭（自由配置）。点「启用预设」可自动套用启智01 · Ascend310B1 · NCHW · 输出 best 等比赛参数。";
    el.presetToggleBtn.textContent = "启用预设";
  }
}
function applyPresetToForm() {
  const def = presetDef();
  if (!def) { toast("请先启用比赛预设", true); return; }
  el.socInput.value = def.soc_version;
  el.inputFormat.value = def.input_format;
  el.outputName.value = def.output_name;
  el.outputName.dataset.touched = "1";
  el.precisionMode.value = def.precision_mode || "";
  el.outputType.value = def.output_type || "";
  el.logLevel.value = def.log_level || "error";
  el.aippEnabled.checked = false;
  el.aippBox.classList.add("hidden");
  $$(".fp16", el.inputList).forEach((lab) => {
    lab.classList.remove("disabled");
    const cb = $("input", lab);
    cb.disabled = false;
  });
  if (state.model) {
    const shapes = presetShapeFor(state.model, def);
    $$(".io-item[data-name]", el.inputList).forEach((item, i) => {
      const inp = $(".shape-input", item);
      if (inp && shapes[i] !== undefined) inp.value = shapes[i];
    });
  }
  updateLabelsHint();
  onSocInput();
  onAippFormatChange();
  renderPreset();
  schedulePreview();
}
function togglePreset() {
  if (state.preset) {
    state.preset = "";
    savePresetPref("");
    renderPreset();
    toast("已关闭比赛预设（自由配置）");
  } else {
    state.preset = defaultPresetId();
    savePresetPref(state.preset);
    renderPreset();
    applyPresetToForm();
    toast("已启用比赛预设");
  }
}

/* ------------------------------ 类别名（labels.json） ------------------------------ */
function splitLabels(text) {
  return String(text || "").replace(/，/g, ",").replace(/、/g, ",").replace(/;/g, ",")
    .split(/[,\r\n]+/).map((s) => s.trim()).filter(Boolean);
}
function updateLabelsHint() {
  if (!el.labelsHint) return;
  const names = splitLabels(el.labelsInput.value);
  const out = (el.outputName.value || "").trim() || "best";
  if (names.length) {
    el.labelsHint.textContent = "将生成 " + out + ".labels.json（" + names.length + " 类）· 与 .om 同目录同前缀，称重程序自动读取";
  } else {
    el.labelsHint.textContent = "称重程序必需，不能留空：按训练类别名填写，英文逗号分隔，将生成 " + out + ".labels.json";
  }
}

function renderEnv() {
  const env = state.env;
  if (!env) return;
  const wsl = env.local_env || {};
  if (env.local_atc) {
    el.envPill.className = "pill ok";
    el.envPillText.textContent = "本机 ATC 已就绪";
    el.localHint.innerHTML = "已检测到 atc：<code>" + escapeHtml(env.local_atc) + "</code>，可直接转换。";
  } else if (wsl.ready) {
    el.envPill.className = "pill ok";
    el.envPillText.textContent = "本机 WSL ATC 已就绪";
    el.localHint.innerHTML = "本机环境已就绪：通过 WSL（<code>" + escapeHtml(wsl.distro || "") + "</code>）中的 CANN ATC 转换，模型不离开这台电脑。";
  } else if (env.platform === "win32") {
    el.envPill.className = "pill warn";
    el.envPillText.textContent = "本机 ATC 未配置 · 可一键配置";
    el.localHint.innerHTML = "本机尚未配置 atc。点上方「一键配置本机环境」自动安装 WSL2 + CANN（仅需一次管理员授权）；也可用「远程 SSH」或「导出离线包」。";
  } else {
    el.envPill.className = "pill warn";
    el.envPillText.textContent = "未检测到本机 ATC · 可用 SSH / 离线包";
    el.localHint.innerHTML = "未检测到 atc。ATC 只随 <b>Linux 版 CANN Toolkit</b> 提供：请使用「远程 SSH」「导出离线包」，或在下方填写已有 atc 的完整路径。";
  }
  if (env.paramiko) {
    el.sshLibHint.textContent = "paramiko " + env.paramiko + " 已就绪";
    el.sshLibHint.className = "hint";
  } else {
    el.sshLibHint.textContent = "缺少 paramiko，SSH 模式不可用（pip install paramiko）";
    el.sshLibHint.className = "hint warn";
    const sshTab = $('.tab[data-mode="ssh"]', el.modeTabs);
    if (sshTab) { sshTab.disabled = true; sshTab.title = "需要先安装 paramiko"; }
  }
}

async function refreshEnv() {
  try {
    const r = await api("/api/env");
    state.env = r.env;
    renderEnv();
  } catch (e) { /* ignore */ }
}

/* ------------------------------ 本机环境（WSL2 + CANN） ------------------------------ */
const LE_DEFAULT_STEPS = [
  ["check", "检查虚拟化与 WSL"],
  ["wsl", "安装 / 更新 WSL2"],
  ["distro", "导入 Ubuntu 22.04"],
  ["download", "下载 CANN 安装包"],
  ["install", "安装 CANN 与依赖"],
  ["verify", "验证 atc"],
];

async function loadLocalEnv(silent) {
  if (state.localLoading || state.localPolling) return;
  state.localLoading = true;
  if (el.leRefreshBtn) el.leRefreshBtn.disabled = true;
  try {
    const r = await api("/api/localenv/diagnose");
    state.localDiag = r.diag;
    renderLocalEnv();
    const st = r.diag.setup || {};
    if (st.running && !state.localPolling) {
      state.localLogs = 0;
      startLocalPolling(0);
    }
  } catch (e) {
    if (!silent) toast("本机环境检测失败：" + e.message, true);
  } finally {
    state.localLoading = false;
    if (el.leRefreshBtn) el.leRefreshBtn.disabled = false;
  }
}

function renderLocalEnv() {
  const d = state.localDiag;
  if (!d || !el.localEnv) return;
  const sup = d.supported !== false;
  const na = d.next_action || "";
  const snap = state.localSetup;
  const polling = state.localPolling;
  const snapDone = snap && ["success", "failed", "reboot_required"].includes(snap.status);
  const running = polling || !!(snap && (snap.status === "queued" || snap.status === "running"));
  let cls = "localenv", badge = "", desc = "", tip = "", tipCls = "info";
  let showSetup = false, label = "一键配置本机环境";

  if (running) {
    cls += " busy";
    badge = (snap && snap.stage) || "配置中…";
  } else if (!sup) {
    badge = "不支持";
    desc = "本机一键环境仅支持 Windows（WSL2）。当前系统不是 Windows：若本机已有 atc 会自动识别，否则请用「远程 SSH」或「导出离线包」。";
  } else if (na === "ready") {
    cls += " ok";
    badge = "已就绪";
    desc = "WSL2 + Ubuntu 22.04 + CANN " + escapeHtml(d.cann_version || "8.3.RC1") + " 已就绪，可直接转换：模型临时复制到 WSL 内执行 atc，完成后自动清理，全程不离开这台电脑。";
    if (d.atc) desc += "\nWSL 内 atc：<code>" + escapeHtml(d.atc) + "</code>";
    tipCls = "info";
    tip = "已安装算子包系列：" + ((d.kernels_installed && d.kernels_installed.length) ? escapeHtml(d.kernels_installed.join(" / ")) : "按芯片自动") + "。更换目标芯片系列时会自动补装对应算子包。";
  } else if (na === "bios") {
    cls += " err";
    badge = "需开启 VT-x";
    desc = escapeHtml(d.bios_tip || "请重启进 BIOS 开启 CPU 虚拟化（Intel VT-x / AMD SVM）。");
    tipCls = "err";
    tip = "这一步只能手动进 BIOS 开启（软件无法代替）。开启并保存重启后回到本页点「重新检测」，之后即可一键自动完成剩余配置。";
  } else if (na === "reboot") {
    cls += " warn";
    badge = "等待重启";
    desc = "WSL2 系统组件已启用，需要重启电脑一次才能生效。\n重启后重新打开本工具回到本页，点「继续配置」即可接着装（已下载的安装包会自动复用）。";
    showSetup = true;
    label = "已重启，继续配置";
  } else if (na === "wsl") {
    cls += " warn";
    badge = "待配置";
    desc = "将自动完成：启用 WSL2 → 导入 Ubuntu 22.04 专用环境 → 下载并安装 CANN " + escapeHtml(d.cann_version || "8.3.RC1") + " Toolkit（仅 ATC）与对应芯片算子包 → 验证 atc 可用。";
    showSetup = true;
  } else if (na === "distro") {
    cls += " warn";
    badge = "待导入 Ubuntu";
    desc = "WSL2 已可用" + (d.wsl_version ? "（" + escapeHtml(d.wsl_version) + "）" : "") + "。还需导入 Ubuntu 22.04 专用发行版，并安装 CANN Toolkit 与对应芯片算子包。";
    showSetup = true;
  } else if (na === "cann") {
    cls += " warn";
    badge = "待安装 CANN";
    desc = "Ubuntu 环境已就绪。还需下载并安装 CANN " + escapeHtml(d.cann_version || "8.3.RC1") + " Toolkit（仅 atc）与对应芯片系列算子包（按 <code>--soc_version</code> 自动选择）。";
    showSetup = true;
    label = "安装 CANN 到本机 WSL";
  }

  if (snapDone && snap.status === "failed") {
    tipCls = "err";
    const dg = snap.diag;
    if (dg && dg.title) {
      tip = "配置失败：" + escapeHtml(dg.title) + (dg.cause ? "\n原因：" + escapeHtml(dg.cause) : "") +
        (dg.steps && dg.steps.length ? "\n" + dg.steps.map((s, i) => (i + 1) + ". " + escapeHtml(s)).join("\n") : "");
    } else {
      tip = "配置失败：" + escapeHtml(String(snap.error || "请查看下方日志").split("\n")[0]);
    }
  } else if (!running && sup && (na === "wsl" || na === "distro" || na === "cann" || na === "reboot")) {
    tipCls = "info";
    if (na !== "reboot") {
      tip = "开始配置时会弹出管理员授权（UAC），请点「是」；首次需下载约 5~6 GB 安装包，视网速约 10~30 分钟。下载目录：<code>" + escapeHtml(d.downloads_dir || "") + "</code>";
    }
  }

  el.localEnv.className = cls;
  el.leBadge.textContent = badge;
  el.leDesc.innerHTML = desc;
  el.leTip.className = "le-tip" + (tip ? " " + tipCls : " hidden");
  el.leTip.innerHTML = tip;
  // 配置失败时给可直接点的按钮：重新检测 / 重试一键配置
  if (snapDone && snap.status === "failed" && el.leTip) {
    const bar = h("div", { class: "diag-actions" });
    const mk = (label, fn) => {
      const b = h("button", { class: "btn tiny ghost", type: "button", text: label });
      b.addEventListener("click", fn);
      return b;
    };
    bar.append(mk("重新检测", () => loadLocalEnv(false)));
    bar.append(mk("重试一键配置", () => { setupLocalEnv(); }));
    el.leTip.append(bar);
  }

  // 步骤
  const steps = (snap && snap.steps && snap.steps.length) ? snap.steps : (sup && !running && na !== "ready" && na !== "bios" && na !== "reboot" ? LE_DEFAULT_STEPS.map(([k, l]) => ({ key: k, label: l, status: "pending" })) : []);
  const showSteps = sup && na !== "ready" && na !== "bios" && steps.length > 0;
  el.leSteps.innerHTML = "";
  el.leSteps.classList.toggle("hidden", !showSteps);
  if (showSteps) {
    steps.forEach((s) => {
      el.leSteps.append(h("div", { class: "le-step " + (s.status || "pending") },
        h("i"), h("span", { text: s.label || s.key, title: s.label || s.key })));
    });
  }

  // 安装包缓存情况
  const pkgs = (!running && sup && na !== "ready" && na !== "bios" && Array.isArray(d.packages)) ? d.packages : [];
  el.lePkg.innerHTML = "";
  el.lePkg.classList.toggle("hidden", pkgs.length === 0);
  pkgs.forEach((p) => {
    const txt = p.label + " " + (p.size_human || "") + (p.cached ? " · 已缓存" : " · 待下载");
    el.lePkg.append(h("span", { class: "le-pkg-item" + (p.cached ? " cached" : ""), text: txt, title: p.cached ? "上次已下载完成，将直接复用" : "配置时自动下载（支持断点续传）" }));
  });

  // 按钮（bios 时隐藏按钮，只留重新检测）
  const showBtn = showSetup || running;
  el.leSetupBtn.classList.toggle("hidden", !showBtn);
  el.leSetupBtn.classList.toggle("busy", running);
  el.leSetupBtn.textContent = running ? (snap && snap.stage ? snap.stage + "…" : "正在配置…") : label;
  el.leSetupBtn.disabled = running;

  // 就绪后不再需要手填 atc 路径
  el.atcPathField.classList.toggle("hidden", !!(sup && na === "ready"));
  if (na === "ready" && !running && state.localLogs === 0) el.leLog.classList.add("hidden");
}

async function setupLocalEnv() {
  if (state.localPolling) return;
  const d = state.localDiag || {};
  if (d.supported === false) return;
  if (d.next_action === "bios") { toast("请先重启进 BIOS 开启 CPU 虚拟化（VT-x）", true); return; }
  el.leSetupBtn.disabled = true;
  try {
    const r = await api("/api/localenv/setup", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ soc_version: el.socInput.value.trim() }),
    });
    state.localSetup = r.setup;
    state.localLogs = 0;
    el.leLog.textContent = "";
    el.leLog.classList.remove("hidden");
    startLocalPolling(0);
  } catch (e) {
    toast(e.message.length > 62 ? e.message.slice(0, 62) + "…" : e.message, true);
    loadLocalEnv(true);
  }
}

function appendLocalLogs(lines) {
  if (!lines || !lines.length) return;
  const box = el.leLog;
  const near = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  box.classList.remove("hidden");
  box.textContent += lines.join("\n") + "\n";
  if (near) box.scrollTop = box.scrollHeight;
}

function startLocalPolling(since) {
  state.localPolling = true;
  state.localLogs = since || 0;
  if (!state.localSetup) state.localSetup = { status: "queued", stage: "准备中", steps: [], logs: [], log_total: 0 };
  renderLocalEnv();
  pollLocalSetup();
}

async function pollLocalSetup() {
  if (!state.localPolling) return;
  try {
    const r = await api("/api/localenv/setup/logs?since=" + state.localLogs);
    const s = r.setup;
    state.localSetup = s;
    state.localLogs = s.log_total;
    appendLocalLogs(s.logs);
    const done = s.status === "success" || s.status === "failed" || s.status === "reboot_required";
    if (done) {
      state.localPolling = false;
      if (s.status === "success") state.localSetup = null;
      renderLocalEnv();
      await refreshEnv();
      loadLocalEnv(true);
      if (s.status === "success") toast("本机环境配置完成，可直接开始转换");
      else if (s.status === "reboot_required") toast("需要重启电脑后继续配置", true);
      else toast("本机环境配置失败：" + String(s.error || "").split("\n")[0].slice(0, 36), true);
    } else {
      renderLocalEnv();
      setTimeout(pollLocalSetup, 550);
    }
  } catch (e) {
    if (!state.localPolling) return;
    renderLocalEnv();
    setTimeout(pollLocalSetup, 1500);
  }
}

/* ------------------------------ 参数收集 ------------------------------ */
function collectSsh() {
  return {
    host: el.sshHost.value.trim(),
    port: el.sshPort.value.trim() || "22",
    user: el.sshUser.value.trim() || "root",
    password: el.sshPass.value,
    key_path: el.sshKey.value.trim(),
    remote_dir: el.sshDir.value.trim(),
    cann_env: el.sshEnv.value.trim(),
  };
}

function collectParams() {
  const aippOn = el.aippEnabled.checked;
  const inputs = $$(".io-item[data-name]", el.inputList).map((item) => ({
    name: item.dataset.name,
    shape: $(".shape-input", item).value.trim(),
    fp16: aippOn ? false : $(".fp16 input", item).checked,
  }));
  return {
    preset: state.preset || "",
    labels: el.labelsInput.value.trim(),
    soc_version: el.socInput.value.trim(),
    output_name: el.outputName.value.trim(),
    precision_mode: el.precisionMode.value,
    input_format: el.inputFormat.value,
    output_type: el.outputType.value,
    inputs,
    log_level: el.logLevel.value,
    dynamic_batch: el.dynBatch.value.trim(),
    dynamic_dims: el.dynDims.value.trim(),
    extra_args: el.extraArgs.value.trim(),
    aipp: {
      enabled: aippOn,
      format: el.aippFormat.value,
      src_width: el.aippW.value === "" ? null : Number(el.aippW.value),
      src_height: el.aippH.value === "" ? null : Number(el.aippH.value),
    },
    mode: state.mode,
    atc_path: state.mode === "local" ? el.atcPath.value.trim() : "",
    ssh: collectSsh(),
  };
}

/* ------------------------------ 模型展示 ------------------------------ */
function renderModel(model) {
  const stem = stemOf(model.file);
  el.modelMeta.textContent = "opset " + (model.opset || "?") + " · " + model.node_count + " nodes";
  el.fileName.textContent = model.original_name || model.file;
  el.fileName.title = model.original_name || model.file;
  el.fileSub.textContent = [model.size_human, "opset " + (model.opset || "?"), "IR " + (model.ir_version || "?"), model.node_count + " 节点"].join("  ·  ");

  el.modelKv.innerHTML = "";
  const kvItems = [
    ["文件大小", model.size_human],
    ["Opset", String(model.opset || "?")],
    ["IR 版本", String(model.ir_version || "?")],
    ["计算节点", String(model.node_count)],
    ["权重张量", String(model.initializer_count)],
    ["产出框架", model.producer || "—"],
  ];
  kvItems.forEach(([k, v]) => el.modelKv.append(
    h("div", { class: "kv-item" }, h("div", { class: "kv-k", text: k }), h("div", { class: "kv-v", text: v, title: v }))
  ));
  el.modelKv.append(h("div", { class: "kv-item wide" },
    h("div", { class: "kv-k", text: "SHA-256" }),
    h("div", { class: "kv-v", text: model.sha256.slice(0, 32) + "…", title: model.sha256 })
  ));

  // 输入
  el.inputList.innerHTML = "";
  if (!model.inputs || !model.inputs.length) {
    el.inputList.append(h("div", { class: "warn-item error", text: "未从模型中解析到输入节点，无法继续转换。" }));
  }
  (model.inputs || []).forEach((inp) => {
    const cb = h("input", { type: "checkbox", "data-fp16": inp.name });
    cb.addEventListener("change", () => { schedulePreview(); });
    const fp16 = h("label", { class: "fp16", title: "以 FP16 接收该输入（--input_fp16_nodes）。与 AIPP 互斥。" },
      cb, h("span", { class: "box" }), h("span", { class: "fp16-label", text: "FP16" }));
    const shapeInput = h("input", {
      class: "input mono shape-input", spellcheck: "false", autocomplete: "off",
      value: fmtShape(inp.shape), placeholder: "如 1,3,640,640", "aria-label": inp.name + " 的输入 shape",
    });
    shapeInput.addEventListener("input", () => schedulePreview());
    el.inputList.append(h("div", { class: "io-item", "data-name": inp.name },
      h("div", { class: "io-top" },
        h("span", { class: "io-name", text: inp.name, title: inp.name }),
        h("span", { class: "dtype", text: inp.dtype }),
        fp16
      ),
      shapeInput
    ));
  });

  // 输出
  el.outputList.innerHTML = "";
  (model.outputs || []).forEach((out) => {
    el.outputList.append(h("div", { class: "io-item output" },
      h("span", { class: "io-name", text: out.name, title: out.name }),
      h("span", { class: "dtype", text: out.dtype }),
      h("span", { class: "io-out-dims", text: fmtShapeBracket(out.shape) })
    ));
  });
  if (!model.outputs || !model.outputs.length) {
    el.outputList.append(h("div", { class: "hint", text: "未解析到输出节点（不影响转换，ATC 会使用模型默认输出）。" }));
  }

  // 提示
  const warns = [...(model.warnings || [])];
  const hasDyn = (model.inputs || []).some((x) => x.dynamic);
  if (hasDyn) warns.push("检测到动态维度（dim_param），已按 -1 预填；可按实际推理尺寸改成固定值，ATC 编译效果通常更好。");
  el.modelWarn.innerHTML = "";
  el.modelWarn.classList.toggle("hidden", warns.length === 0);
  warns.forEach((w) => el.modelWarn.append(h("div", { class: "warn-item", text: w })));

  // opset 14~18：提供一键转为 opset 13 兼容版（纯本地改写，不依赖 torch / onnx 库）
  const canFixOpset = typeof model.opset === "number" && model.opset >= 14 && model.opset <= 18;
  el.opsetFix.classList.toggle("hidden", !canFixOpset);
  el.opsetFixBtn.disabled = false;
  el.opsetFixBtn.textContent = canFixOpset ? ("转为 opset 13 兼容版（当前 opset " + model.opset + "）") : "转为 opset 13 兼容版";

  // 类别名：默认取 ONNX 元数据里的 names（YOLOv8/v11 导出自带）
  el.labelsInput.dataset.touched = "";
  const mlabels = Array.isArray(model.labels) ? model.labels : [];
  el.labelsInput.value = mlabels.join(",");
  updateLabelsHint();

  // 默认值：输出名 / AIPP 源尺寸
  if (!el.outputName.dataset.touched) el.outputName.value = stem;
  if (!el.aippW.dataset.touched && !el.aippH.dataset.touched) fillAippDefaults();
}

function firstInputHW() {
  const m = state.model;
  if (!m || !m.inputs || !m.inputs.length) return null;
  const shape = m.inputs[0].shape;
  if (!Array.isArray(shape) || shape.length !== 4) return null;
  const nchw = (el.inputFormat.value || "NCHW").toUpperCase() !== "NHWC";
  const hh = nchw ? shape[2] : shape[1];
  const ww = nchw ? shape[3] : shape[2];
  if (typeof hh === "number" && typeof ww === "number" && hh > 0 && ww > 0) return { w: ww, h: hh };
  return null;
}
function fillAippDefaults() {
  const hw = firstInputHW();
  if (hw) { el.aippW.value = hw.w; el.aippH.value = hw.h; }
}

function onAippToggle() {
  const on = el.aippEnabled.checked;
  el.aippBox.classList.toggle("hidden", !on);
  if (on && el.aippW.value === "" && el.aippH.value === "") fillAippDefaults();
  // AIPP 与 FP16 输入节点互斥：开启后禁用勾选
  $$(".fp16", el.inputList).forEach((lab) => {
    const cb = $("input", lab);
    lab.classList.toggle("disabled", on);
    cb.disabled = on;
    if (on) cb.checked = false;
  });
  onAippFormatChange();
  schedulePreview();
}
function onAippFormatChange() {
  if (!el.aippHint) return;
  const fmt = el.aippFormat.value;
  const meta = state.env ? state.env.aipp_formats.find((f) => f.value === fmt) : null;
  const hw = firstInputHW();
  el.aippHint.textContent = (meta ? meta.label : fmt) + "。" + (hw ? "输出裁剪为模型输入的 " + hw.w + "×" + hw.h + "，并归一化到 0~1。" : "裁剪尺寸取模型输入的高宽。");
}
function onSocInput() {
  const val = el.socInput.value.trim();
  const meta = state.env ? state.env.soc_versions.find((s) => s.value === val) : null;
  if (meta) el.socHint.textContent = "适用：" + meta.hint;
  else if (!val) el.socHint.textContent = "填写 npu-smi info 中的 Name，并在前面加 Ascend（如 310B4 → Ascend310B4）。";
  else el.socHint.textContent = "自定义型号：请确认与 npu-smi info 的 Name 一致（前面加 Ascend）。";
  schedulePreview();
}

/* ------------------------------ 命令预览 ------------------------------ */
function schedulePreview() {
  clearTimeout(state.previewTimer);
  state.previewTimer = setTimeout(refreshPreview, 140);
}

function setPreviewEmpty() {
  state.previewValid = false;
  state.lastCommand = "";
  el.cmdPreview.innerHTML = '<span class="cmd-empty">导入 ONNX 模型后，这里实时生成 ATC 转换命令</span>';
  el.chipAipp.classList.add("hidden");
  el.chipFp16.classList.add("hidden");
  el.chipDyn.classList.add("hidden");
  el.cfgWarn.classList.add("hidden");
  updateConvertBtn();
}

function highlightCommand(cmd) {
  let s = escapeHtml(cmd);
  s = s.replace(/^atc\b/, '<span class="c-bin">atc</span>');
  s = s.replace(/&quot;[^&]*?&quot;/g, (m) => '<span class="c-val">' + m + "</span>");
  s = s.replace(/(^|\s)(--[A-Za-z_][A-Za-z0-9_]*)/g, '$1<span class="c-flag">$2</span>');
  return s;
}

async function refreshPreview() {
  if (!state.uploadId || !state.model) { setPreviewEmpty(); return; }
  const seq = ++state.previewSeq;
  const params = collectParams();
  try {
    const r = await api("/api/preview", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job_id: state.uploadId, params }),
    });
    if (seq !== state.previewSeq) return;
    const pv = r.preview;
    state.previewValid = true;
    state.lastCommand = pv.command;
    el.cmdPreview.innerHTML = highlightCommand(pv.command);
    el.chipAipp.classList.toggle("hidden", !params.aipp.enabled);
    el.chipFp16.classList.toggle("hidden", !params.inputs.some((i) => i.fp16));
    el.chipDyn.classList.toggle("hidden", !(params.dynamic_batch || params.dynamic_dims || params.inputs.some((i) => /-1|~/.test(i.shape))));
    const warns = (pv.warnings || []).map((w) => ({ text: w, error: false }));
    // 小白防呆：称重程序需要同前缀 .labels.json 才能校验输出张量，预设模式下不允许留空就转换
    if (state.preset && !splitLabels(el.labelsInput.value).length) {
      warns.push({ text: "识别类别不能为空：称重程序需要 <输出名>.labels.json 来核对 output 张量（3 类模型为 (1, 7, 8400)）；请按训练类别名填写，英文逗号分隔（如 lan,LV,TEI）", error: true });
      state.previewValid = false;
    }
    setCfgWarn(warns);
  } catch (e) {
    if (seq !== state.previewSeq) return;
    state.previewValid = false;
    setCfgWarn([{ text: e.message, error: true }]);
  }
  updateConvertBtn();
}

function setCfgWarn(items) {
  el.cfgWarn.innerHTML = "";
  el.cfgWarn.classList.toggle("hidden", items.length === 0);
  items.forEach((it) => el.cfgWarn.append(h("div", { class: "warn-item" + (it.error ? " error" : ""), text: it.text })));
}

/* ------------------------------ 上传模型 ------------------------------ */
function uploadFile(file) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload?name=" + encodeURIComponent(file.name));
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) setUploadBusy(true, e.loaded / e.total, "正在上传模型…");
      if (e.loaded >= e.total) setUploadBusy(true, 1, "正在解析 ONNX…");
    };
    xhr.onload = () => {
      let d = null;
      try { d = JSON.parse(xhr.responseText); } catch (e) { /* ignore */ }
      if (xhr.status >= 200 && xhr.status < 300 && d && d.ok) resolve(d);
      else reject(new Error((d && d.error) || ("上传失败 HTTP " + xhr.status)));
    };
    xhr.onerror = () => reject(new Error("上传中断：后端服务未响应"));
    xhr.send(file);
  });
}

function setUploadBusy(on, ratio, text) {
  el.dropzone.classList.toggle("busy", on);
  if (on) {
    el.dzTitle.textContent = text || "正在上传…";
    el.dzSub.textContent = ratio != null && ratio < 1 ? "已上传 " + Math.round(ratio * 100) + "%" : "请稍候";
    el.dzBar.style.width = (ratio != null ? Math.min(100, ratio * 100) : 100) + "%";
  } else {
    el.dzBar.style.width = "0%";
    el.dzTitle.innerHTML = '拖入 ONNX 模型，或 <span class="link">点击选择文件</span>';
    el.dzSub.textContent = "仅在本机处理 · YOLO / 分类 / 分割等标准 ONNX 均可";
  }
}

async function onFileSelected(file) {
  if (!file) return;
  if (!/\.onnx$/i.test(file.name)) { toast("请选择 .onnx 格式的模型文件", true); return; }
  setUploadBusy(true, 0, "正在上传模型…");
  try {
    const data = await uploadFile(file);
    state.uploadId = data.job_id;
    state.model = data.model;
    state.previewValid = false;
    el.dropzone.classList.add("hidden");
    el.modelCard.classList.remove("hidden");
    el.outputName.dataset.touched = "";
    el.aippW.dataset.touched = "";
    el.aippH.dataset.touched = "";
    renderModel(data.model);
    if (el.aippEnabled.checked) onAippFormatChange();
    if (state.preset) applyPresetToForm();
    else updateLabelsHint();
    resetRunState();
    await refreshPreview();
    await maybeAutoStart();
  } catch (e) {
    toast(e.message, true);
  } finally {
    setUploadBusy(false);
    el.fileInput.value = "";
  }
}

/* 选完模型且配置合法时自动开始一键转换（本地 ATC 未配置 / SSH 模式则只提示，不启动） */
async function maybeAutoStart() {
  if (state.busy || !state.uploadId || !state.previewValid) return;
  const env = state.env || {};
  if (state.mode === "local") {
    const ready = !!(env.local_atc || (env.local_env && env.local_env.ready)) || !!el.atcPath.value.trim();
    if (env.platform === "win32" && !ready) {
      toast("模型已就绪；还差本机环境：先点「一键配置本机环境」，完成后再点「一键转换并下载称重包」", true);
      return;
    }
  } else if (state.mode === "ssh") {
    return;
  }
  toast("已自动开始转换（约 1.5~2 分钟，完成后自动下载称重包）");
  startConvert();
}

async function doOpsetDowngrade(silent) {
  // 保留用户手改过的类别名（renderModel 会用 ONNX 元数据重填）
  const savedLabels = el.labelsInput.dataset.touched ? el.labelsInput.value : null;
  const r = await api("/api/opset/convert", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ job_id: state.uploadId, target: 13 }),
  });
  state.uploadId = r.job_id;
  state.model = r.model;
  state.previewValid = false;
  renderModel(r.model);
  if (savedLabels !== null) {
    el.labelsInput.value = savedLabels;
    el.labelsInput.dataset.touched = "1";
    updateLabelsHint();
  }
  resetRunState();
  toast(silent
    ? ("检测到 opset 偏高（" + (r.info && r.info.from_opset || "?") + "），已自动转为 opset " + r.model.opset + " 兼容版")
    : ("已生成 opset " + r.model.opset + " 兼容副本（新文件 " + r.model.file + "）"));
  await refreshPreview();
  return r;
}

async function fixOpset() {
  if (!state.uploadId || state.busy) return;
  const btn = el.opsetFixBtn;
  if (btn.disabled) return;
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = "正在转换 opset…";
  try {
    await doOpsetDowngrade(false);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
}

function clearModel() {
  state.uploadId = null;
  state.model = null;
  state.previewValid = false;
  stopPolling();
  $$(".io-item", el.inputList).forEach((n) => n.remove());
  el.modelCard.classList.add("hidden");
  el.dropzone.classList.remove("hidden");
  el.outputName.value = "";
  el.outputName.dataset.touched = "";
  el.aippW.value = "";
  el.aippH.value = "";
  el.aippW.dataset.touched = "";
  el.aippH.dataset.touched = "";
  el.labelsInput.value = "";
  el.labelsInput.dataset.touched = "";
  el.labelsHint.textContent = "";
  el.modelWarn.classList.add("hidden");
  el.modelWarn.innerHTML = "";
  resetRunState();
  refreshPreview();
}

/* ------------------------------ 运行状态 ------------------------------ */
function idleConvertText() {
  if (state.mode === "export") return "一键生成离线转换包";
  if (state.mode === "ssh") return "转换到远程主机（SSH）";
  return "一键转换并下载称重包";
}
function setBusy(on) {
  state.busy = on;
  if (state.busyTimer) { clearInterval(state.busyTimer); state.busyTimer = null; }
  el.convertBtn.classList.toggle("busy", on);
  if (on) {
    state.busyStart = Date.now();
    const base = state.mode === "export" ? "正在打包…" : "正在转换…";
    el.convertBtnText.textContent = base;
    state.busyTimer = setInterval(() => {
      const sec = Math.floor((Date.now() - state.busyStart) / 1000);
      el.convertBtnText.textContent = base + " 已 " + sec + " s（约需 90~120 s）";
    }, 1000);
  } else {
    el.convertBtnText.textContent = idleConvertText();
  }
  updateConvertBtn();
}
function updateConvertBtn() {
  el.convertBtn.disabled = state.busy || !state.uploadId || !state.previewValid;
}

function updateStatus(job) {
  const map = {
    uploaded: ["idle", "待命"],
    queued: ["running", "排队中"],
    running: ["running", job && job.stage ? job.stage + "…" : "执行中"],
    success: ["success", "已完成"],
    failed: ["failed", "失败"],
  };
  const [cls, text] = map[job && job.status] || ["idle", "待命"];
  el.statusBadge.className = "status " + cls;
  el.statusText.textContent = text;
}

function stopPolling() {
  state.pollStopped = true;
  state.jobId = null;
}

function clearLog() {
  $$(".log-line", el.logBox).forEach((n) => n.remove());
  el.logEmpty.classList.remove("hidden");
}

function classifyLog(line) {
  if (/^\[ONNX2OM\]/.test(line)) return /失败|未找到|错误|中断/.test(line) ? "err" : "accent";
  if (/ATC run success|转换成功/.test(line)) return "ok";
  if (/\b(ERROR|FAILED|FATAL|Traceback)\b|error:|Error:|failed/i.test(line)) return "err";
  if (/^WARNING|^WARN\b|warning:/i.test(line)) return "dim";
  return "";
}

function appendLogs(lines) {
  if (!lines || !lines.length) return;
  el.logEmpty.classList.add("hidden");
  const box = el.logBox;
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  const frag = document.createDocumentFragment();
  for (const raw of lines) frag.append(h("div", { class: "log-line " + classifyLog(raw), text: raw }));
  box.append(frag);
  if (nearBottom) box.scrollTop = box.scrollHeight;
}

function hideResult() {
  el.resultPanel.classList.add("hidden");
  el.resultPanel.classList.remove("fail");
  el.diagBox.classList.add("hidden");
  el.diagBox.innerHTML = "";
  el.guideBox.classList.add("hidden");
  el.guideBox.textContent = "";
  if (el.fp16Btn) el.fp16Btn.classList.add("hidden");
  if (el.deployBox) el.deployBox.classList.add("hidden");
  if (el.deployProbe) { el.deployProbe.classList.add("hidden"); el.deployProbe.textContent = ""; }
  state.result = null;
  state.packName = null;
}

function resetRunState() {
  stopPolling();
  state.logs = 0;
  state.pollRetries = 0;
  state.autoDownload = false;
  state.resultJobId = null;
  state.packName = null;
  setBusy(false);
  clearLog();
  hideResult();
  updateStatus({ status: "uploaded" });
}

/* ------------------------------ 转换 ------------------------------ */
async function startConvert() {
  if (state.busy || !state.uploadId || !state.previewValid) return;
  // 小白一键：opset 14~18 先自动降级到 13（纯本地改写，不丢用户改过的类别名），再转换
  if (state.model && typeof state.model.opset === "number" && state.model.opset >= 14 && state.model.opset <= 18) {
    setBusy(true);
    el.convertBtnText.textContent = "正在自动降级 opset…";
    try {
      await doOpsetDowngrade(true);
    } catch (e) {
      setBusy(false);
      toast("自动降级 opset 失败：" + e.message, true);
      return;
    }
    setBusy(false);
    if (!state.previewValid) { toast("请先修正左侧配置错误后再转换", true); return; }
  }
  if (state.preset && !splitLabels(el.labelsInput.value).length) {
    toast("请先填写「识别类别」：称重程序需要 <输出名>.labels.json，留空会报 output 张量不兼容", true);
    try { el.labelsInput.focus(); } catch (_) { /* ignore */ }
    return;
  }
  const params = collectParams();
  if (state.mode === "local") {
    const env = state.env || {};
    const ready = !!(env.local_atc || (env.local_env && env.local_env.ready)) || !!el.atcPath.value.trim();
    if (env.platform === "win32" && !ready) {
      toast("本机 ATC 尚未配置，请先点「一键配置本机环境」", true);
      return;
    }
  }
  if (state.mode === "ssh") {
    if (!params.ssh.host) { toast("请填写 SSH 主机地址", true); return; }
    if (!params.ssh.password && !params.ssh.key_path) { toast("请填写 SSH 密码或私钥文件", true); return; }
  }
  stopPolling();
  state.logs = 0;
  state.pollRetries = 0;
  state.autoDownload = true;
  clearLog();
  hideResult();
  setBusy(true);
  updateStatus({ status: "queued", stage: "排队中" });
  try {
    const r = await api("/api/convert", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job_id: state.uploadId, params }),
    });
    state.jobId = r.job_id;
    state.pollStopped = false;
    pollJob();
  } catch (e) {
    state.autoDownload = false;
    setBusy(false);
    updateStatus({ status: "failed", stage: "" });
    el.statusText.textContent = "失败";
    el.statusBadge.className = "status failed";
    el.logEmpty.classList.add("hidden");
    appendLogs(["[ONNX2OM] 失败: " + e.message]);
    toast("发起转换失败：" + (e.message.length > 46 ? e.message.slice(0, 46) + "…" : e.message), true);
  }
}

async function pollJob() {
  if (!state.jobId || state.pollStopped) return;
  const jobId = state.jobId;
  try {
    const r = await api(`/api/job/${jobId}?since=${state.logs}`);
    if (state.jobId !== jobId || state.pollStopped) return;
    state.pollRetries = 0;
    const job = r.job;
    appendLogs(job.logs);
    state.logs = job.log_total;
    updateStatus(job);
    if (job.status === "success") {
      state.pollStopped = true;
      setBusy(false);
      renderResult(job);
      if (state.autoDownload) setTimeout(autoDownloadResult, 260);
    } else if (job.status === "failed") {
      state.pollStopped = true;
      state.autoDownload = false;
      setBusy(false);
      renderFailure(job);
      const shortErr = (job.error || "请查看日志");
      toast("转换失败：" + (shortErr.length > 46 ? shortErr.slice(0, 46) + "…" : shortErr), true);
    } else {
      setTimeout(pollJob, 320);
    }
  } catch (e) {
    state.pollRetries += 1;
    if (state.pollRetries <= 6) setTimeout(pollJob, 600);
    else { setBusy(false); toast("获取任务状态失败：" + e.message, true); }
  }
}

function kvPairs(container, pairs) {
  container.innerHTML = "";
  pairs.forEach(([k, v, opts]) => {
    container.append(h("div", { class: "kv-item" + (opts && opts.wide ? " wide" : "") },
      h("div", { class: "kv-k", text: k }), h("div", { class: "kv-v", text: String(v) })));
  });
}

function renderResult(job) {
  const res = job.result || {};
  const params = job.params || {};
  state.resultJobId = job.id;
  state.packName = null;
  state.zipName = null;
  el.resultPanel.classList.remove("hidden", "fail");
  el.resultKv.innerHTML = "";
  el.diagBox.classList.add("hidden");
  el.diagBox.innerHTML = "";
  el.downloadLabelsBtn.classList.add("hidden");
  if (el.downloadPackBtn) el.downloadPackBtn.classList.add("hidden");
  if (el.packTip) el.packTip.classList.add("hidden");
  if (el.fp16Btn) el.fp16Btn.classList.add("hidden");
  if (el.deployBox) el.deployBox.classList.add("hidden");
  if (el.deployProbe) { el.deployProbe.classList.add("hidden"); el.deployProbe.textContent = ""; }
  if (el.deployHint) el.deployHint.innerHTML = "传完后到称重程序：系统设置 → 模型设置 → 选择模型… → 选 <code>best.om</code> → 打开 → 重新加载。";
  el.copyGuideBtn.classList.add("hidden");
  const linfo = res.labels || null;
  if (res.om) {
    const om = res.om;
    el.resultTitle.textContent = "OM 模型已生成";
    el.resultSub.textContent = om.name + " · " + om.size_human + " · 耗时 " + res.duration + " s";
    const pairs = [
      ["文件名", om.name],
      ["大小", om.size_human + "（" + Number(om.size).toLocaleString() + " 字节）"],
      ["耗时", res.duration + " s"],
      ["执行方式", res.mode === "ssh" ? "远程 SSH" : (res.mode === "local_wsl" ? "本机 WSL（CANN ATC）" : "本机 ATC")],
    ];
    if (res.remote) pairs.push(["远端产物", res.remote, { wide: true }]);
    pairs.push(["文件路径", om.path, { wide: true }], ["SHA-256", om.sha256, { wide: true }]);
    if (linfo) {
      pairs.push(["类别文件", linfo.name + "（" + linfo.count + " 类：" + (linfo.classes || []).slice(0, 8).join(", ") + ((linfo.classes || []).length > 8 ? " …" : "") + "）", { wide: true }]);
    }
    kvPairs(el.resultKv, pairs);
    el.downloadBtn.href = "/api/job/" + job.id + "/download?kind=om";
    el.downloadBtn.setAttribute("download", om.name);
    el.downloadBtn.textContent = "下载 .om";
    el.downloadBtn.classList.remove("hidden");
    if (el.fp16Btn) el.fp16Btn.classList.remove("hidden");
    if (linfo && el.deployBox && linfo.path) el.deployBox.classList.remove("hidden");
    state.result = { path: om.path, deploy: res.deploy || "" };
  } else if (res.zip) {
    const zip = res.zip;
    state.zipName = zip.name;
    el.resultTitle.textContent = "离线转换包已生成";
    el.resultSub.textContent = zip.name + " · " + zip.size_human;
    const inside = "onnx · convert.sh" + (params.aipp ? " · aipp.cfg" : "") + (linfo ? " · " + linfo.name : "") + " · README.txt";
    kvPairs(el.resultKv, [
      ["压缩包", zip.name],
      ["大小", zip.size_human],
      ["包内含", inside],
      ["使用方法", "解压后在昇腾环境执行 bash convert.sh"],
      ["文件路径", zip.path, { wide: true }],
      ["SHA-256", zip.sha256, { wide: true }],
    ]);
    el.downloadBtn.href = "/api/job/" + job.id + "/download?kind=zip";
    el.downloadBtn.setAttribute("download", zip.name);
    el.downloadBtn.textContent = "下载转换包 (.zip)";
    el.downloadBtn.classList.remove("hidden");
    state.result = { path: zip.path, deploy: res.deploy || "" };
  }
  if (linfo && linfo.path) {
    el.downloadLabelsBtn.href = "/api/job/" + job.id + "/download?kind=labels";
    el.downloadLabelsBtn.setAttribute("download", linfo.name);
    el.downloadLabelsBtn.classList.remove("hidden");
    if (res.om && el.downloadPackBtn) {
      el.downloadPackBtn.href = "/api/job/" + job.id + "/download?kind=pack";
      state.packName = res.om.name.replace(/\.om$/i, "_om_labels.zip");
      el.downloadPackBtn.setAttribute("download", state.packName);
      el.downloadPackBtn.classList.remove("hidden");
      if (el.packTip) el.packTip.classList.remove("hidden");
    }
  }
  if (res.deploy) {
    el.guideBox.textContent = res.deploy;
    el.guideBox.classList.remove("hidden");
    el.copyGuideBtn.classList.remove("hidden");
    if (state.result) state.result.deploy = res.deploy;
  } else {
    el.guideBox.classList.add("hidden");
    el.guideBox.textContent = "";
  }
  try { el.resultPanel.scrollIntoView({ behavior: "smooth", block: "nearest" }); } catch (e) { /* ignore */ }
}

function triggerDownload(url, name) {
  const a = document.createElement("a");
  a.href = url;
  if (name) a.download = name;
  a.style.display = "none";
  document.body.append(a);
  a.click();
  a.remove();
}

/* 转换成功后自动下载交付物：OM 模式下称重包（.om + .labels.json），导出模式下载离线包 */
function autoDownloadResult() {
  if (!state.autoDownload || !state.resultJobId) return;
  state.autoDownload = false;
  const jobId = state.resultJobId;
  if (state.packName) {
    triggerDownload("/api/job/" + jobId + "/download?kind=pack", state.packName);
    toast("转换完成，已自动下载 " + state.packName + "（解压即得同前缀 .om + .labels.json；若浏览器未弹下载请点「下载 OM+类别包」）");
    if (el.deployBox) el.deployBox.classList.remove("hidden");
  } else if (state.zipName) {
    triggerDownload("/api/job/" + jobId + "/download?kind=zip", state.zipName);
    toast("离线转换包已生成，已开始下载 " + state.zipName);
  }
}

/* 称重机报「OM 的 output 张量不兼容 … ACL dtype=0」：同一模型改按 FP16 输出重转 */
async function retryFp16() {
  if (state.busy || !state.uploadId) return;
  const btn = el.fp16Btn;
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = "正在按 FP16 重转…";
  try {
    el.outputType.value = "FP16";
    await refreshPreview();
    if (!state.previewValid) { toast("请先修正左侧配置错误后再重转", true); return; }
    toast("正在用同一模型改按 FP16 输出重转（约 1.5~2 分钟，完成后自动下载称重包）");
    await startConvert();
  } catch (e) {
    toast("重转 FP16 失败：" + e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
}

/* 一键把称重包传到称重机桌面并解压（失败时提示 U 盘方式） */
async function deployToDevice() {
  if (state.busy) return;
  if (!state.resultJobId) { toast("请先完成一次转换生成 OM 与类别文件", true); return; }
  const btn = el.deployBtn;
  if (!btn || btn.disabled) return;
  const host = (el.devHost.value || "").trim() || "192.168.137.100";
  const user = (el.devUser.value || "").trim() || "HwHiAiUser";
  const password = el.devPass.value || "";
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = "正在上传并解压…";
  el.deployProbe.classList.remove("hidden", "ok");
  el.deployProbe.textContent = "正在连接 " + user + "@" + host + " 并上传称重包…";
  try {
    const r = await api("/api/device/deploy", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job_id: state.resultJobId, device: { host, user, password } }),
    });
    const d = r.deploy || {};
    el.deployProbe.textContent = d.text || d.error || (d.ok ? "部署完成" : "部署失败");
    el.deployProbe.classList.toggle("ok", !!d.ok);
    if (d.ok) {
      el.deployHint.innerHTML = "已传到 <code>" + escapeHtml(d.workdir || "") + "</code>：<code>" + escapeHtml(d.om || "") +
        "</code> + <code>" + escapeHtml(d.labels || "") + "</code>。到称重程序：系统设置 → 模型设置 → 选择模型… → 选 <code>" +
        escapeHtml(d.om || "best.om") + "</code> → 打开 → 重新加载。";
      toast("已传到称重机桌面并解压：到称重程序重新选择模型 " + (d.om || "best.om"));
    } else {
      const msg = d.error || "部署失败";
      toast(msg.length > 58 ? msg.slice(0, 58) + "…" : msg, true);
    }
  } catch (e) {
    el.deployProbe.textContent = e.message;
    el.deployProbe.classList.remove("ok");
    toast("部署失败：" + (e.message.length > 46 ? e.message.slice(0, 46) + "…" : e.message), true);
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
}

/* 诊断动作：后端 diag.py 输出的 action.id 与这里一一对应（新增动作两端同步） */
const DIAG_ACTION_IDS = new Set([
  "retry", "retry_debug", "retry_no_aipp", "fix_shape", "fix_soc", "clear_dyn", "no_fp16",
  "fp32_output", "fp16_output", "fix_opset", "export", "rescan", "setup_env",
  "copy_log", "copy_diag", "download_log", "download_pack", "copy_deploy_guide",
]);

function renderDiagInto(box, d) {
  box.innerHTML = "";
  if (!d) { box.classList.add("hidden"); return; }
  box.classList.remove("hidden");
  box.append(h("div", { class: "diag-title" },
    h("span", { class: "diag-badge", text: d.matched ? "自动诊断" : "诊断建议" }),
    h("span", { text: d.title || "转换失败" })));
  if (d.cause) box.append(h("div", { class: "diag-cause", text: d.cause }));
  if (Array.isArray(d.steps) && d.steps.length) {
    const ol = h("ul", { class: "diag-steps" });
    d.steps.forEach((s, i) => ol.append(h("li", { "data-n": String(i + 1), text: s })));
    box.append(ol);
  }
  if (Array.isArray(d.excerpt) && d.excerpt.length) {
    box.append(h("pre", { class: "diag-ex", text: d.excerpt.join("\n") }));
  }
  const acts = (Array.isArray(d.actions) ? d.actions : []).filter((a) => a && DIAG_ACTION_IDS.has(a.id));
  if (acts.length) {
    const bar = h("div", { class: "diag-actions" });
    acts.forEach((a, i) => {
      const b = h("button", { class: "btn tiny " + (i === 0 ? "primary" : "ghost"), type: "button", "data-action": a.id, text: a.label || a.id });
      b.addEventListener("click", () => runDiagAction(a.id, d));
      bar.append(b);
    });
    box.append(bar);
  }
}

function renderDiag(d) {
  state.lastDiag = d || null;
  renderDiagInto(el.diagBox, d);
}

/* 按模型真实输入重置每个输入框的 shape（动态维按 1/3/640/640 固定，分类等静态 shape 原样保留） */
function resetShapesToModel() {
  const m = state.model;
  if (!m) return;
  const inputs = m.inputs || [];
  $$(".io-item[data-name]", el.inputList).forEach((item, i) => {
    const inp = inputs.find((x) => x.name === item.dataset.name) || inputs[i] || {};
    const shp = Array.isArray(inp.shape) ? inp.shape : [];
    const dflt = [1, 3, 640, 640];
    const dims = shp.map((d, k) => {
      if (typeof d === "number" && d > 0) return d;
      if (shp.length === 4) return dflt[k];
      return 1;
    });
    const inpEl = $(".shape-input", item);
    if (inpEl) inpEl.value = dims.length ? dims.join(",") : "1,3,640,640";
  });
}

/* 把后端诊断动作翻译成「改表单参数 → 刷新预览 → 一键重转」；所有按钮都不需要用户懂参数 */
async function runDiagAction(id, diag) {
  if (state.busy) { toast("正在转换中，请等当前任务结束（约 90~120 s）", true); return; }
  if (diag) state.lastDiag = diag;
  // —— 不需要上传模型的动作 ——
  if (id === "rescan") {
    await loadLocalEnv(false);
    toast("已重新检测本机环境，结果见 03 执行方式 → 本机 ATC");
    try { el.localEnv.scrollIntoView({ behavior: "smooth", block: "center" }); } catch (e) { /* ignore */ }
    return;
  }
  if (id === "setup_env") {
    setMode("local");
    if (!state.localDiag) await loadLocalEnv(true);
    const na = (state.localDiag && state.localDiag.next_action) || "";
    if (na === "ready") { toast("本机环境已就绪，无需再配置；直接点上面的转换/重试按钮即可"); return; }
    if (na === "bios") { toast("需先在 BIOS 开启 CPU 虚拟化（VT-x），重启后再配置本机环境", true); return; }
    if (state.localDiag && state.localDiag.supported === false) { toast("当前系统不支持一键本机环境，请改用「改为导出离线包」或远程 SSH", true); return; }
    try { el.localEnv.scrollIntoView({ behavior: "smooth", block: "center" }); } catch (e) { /* ignore */ }
    await setupLocalEnv();
    toast("已开始一键配置本机环境，完成后会自动刷新状态");
    return;
  }
  if (id === "copy_log") {
    const txt = (el.logBox.textContent || "").trim();
    if (!txt) { toast("还没有日志可复制", true); return; }
    copyText(txt, "完整日志已复制");
    return;
  }
  if (id === "copy_diag") {
    const d = state.lastDiag || {};
    const lines = ["【" + (d.title || "诊断") + "】", "原因：" + (d.cause || "")];
    (d.steps || []).forEach((s, i) => lines.push((i + 1) + ". " + s));
    copyText(lines.join("\n"), "排查说明已复制，可直接发给队友/搜索");
    return;
  }
  if (id === "download_log") {
    const jid = state.resultJobId || state.jobId || state.uploadId;
    if (!jid) { toast("还没有可下载的日志", true); return; }
    triggerDownload("/api/job/" + jid + "/raw?name=atc.log", "atc.log");
    return;
  }
  if (id === "download_pack") {
    if (state.packName && state.resultJobId) {
      triggerDownload("/api/job/" + state.resultJobId + "/download?kind=pack", state.packName);
      toast("已开始下载 " + state.packName + "（解压即得同前缀 .om + .labels.json）");
    } else if (state.uploadId) {
      toast("还没有生成称重包：先点「一键转换并下载称重包」完成一次转换，再下载", true);
    } else {
      toast("请先把 best.onnx 拖进本页并完成转换，再下载称重包", true);
    }
    return;
  }
  if (id === "copy_deploy_guide") {
    const txt = (state.result && state.result.deploy) || (el.guideBox.textContent || "").trim();
    if (!txt) { toast("还没生成 OM：先完成一次转换，再复制上板步骤", true); return; }
    copyText(txt, "上板步骤已复制");
    return;
  }
  // —— 以下动作都需要已上传模型，会改表单参数并重转 ——
  if (!state.uploadId || !state.model) {
    toast("请先把训练得到的 best.onnx 拖进本页（上传后这些按钮才能自动改参数重转）", true);
    return;
  }
  if (id === "export") {
    setMode("export");
    await refreshPreview();
    if (!state.previewValid) { toast("请先修正左侧配置错误", true); return; }
    toast("正在改为导出离线包（zip，解压后 bash convert.sh 即可）…");
    setTimeout(() => { startConvert(); }, 80);
    return;
  }
  let note = "";
  if (id === "retry_debug") { el.logLevel.value = "info"; note = "已改用 info 日志"; }
  else if (id === "retry_no_aipp") { el.aippEnabled.checked = false; onAippToggle(); note = "已关闭 AIPP"; }
  else if (id === "fix_shape") { resetShapesToModel(); note = "已按模型输入重置 shape"; }
  else if (id === "fix_soc") { el.socInput.value = "Ascend310B1"; onSocInput(); note = "已将 soc_version 改为 Ascend310B1"; }
  else if (id === "clear_dyn") { el.dynBatch.value = ""; el.dynDims.value = ""; note = "已清空动态 batch/dims"; }
  else if (id === "no_fp16") { $$(".fp16 input", el.inputList).forEach((cb) => { cb.checked = false; }); note = "已取消 FP16 输入"; }
  else if (id === "fp32_output") { el.outputType.value = ""; note = "已将输出类型改回默认 FP32"; }
  else if (id === "fp16_output") { el.outputType.value = "FP16"; note = "已将输出类型改为 FP16"; }
  else if (id === "fix_opset") {
    if (typeof state.model.opset === "number" && state.model.opset >= 14 && state.model.opset <= 18) {
      setBusy(true);
      el.convertBtnText.textContent = "正在自动降级 opset…";
      try { await doOpsetDowngrade(true); } catch (e) { setBusy(false); toast("自动降级 opset 失败：" + e.message, true); return; }
      setBusy(false);
      note = "已转为 opset " + state.model.opset + " 兼容版";
    } else {
      note = "当前模型 opset " + ((state.model && state.model.opset) || "?") + " 已够低，无需降级";
    }
  } else if (id !== "retry") {
    toast("未知修复动作：" + id, true);
    return;
  }
  await refreshPreview();
  if (!state.previewValid) { toast("修正后左侧仍有配置错误（见红字），请先处理", true); return; }
  toast(note ? note + "，正在重试转换…" : "正在用当前参数重试转换…");
  startConvert();
}

/* 粘贴任意报错 → 后端规则匹配 → 渲染原因/步骤/修复按钮 */
async function diagnosePastedError() {
  const text = (el.errInput.value || "").trim();
  if (!text) {
    toast("请先把报错原文粘贴进来（转换日志第一条 ERROR 行，或称重机弹窗整句）", true);
    try { el.errInput.focus(); } catch (e) { /* ignore */ }
    return;
  }
  const btn = el.errDiagBtn;
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = "正在诊断…";
  try {
    const r = await api("/api/diagnose", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, context: "auto" }),
    });
    state.lastDiag = r.diag || null;
    renderDiagInto(el.errDiagBox, r.diag);
    try { el.errDiagBox.scrollIntoView({ behavior: "smooth", block: "nearest" }); } catch (e) { /* ignore */ }
    if (r.diag && r.diag.matched) toast("已识别报错：" + String(r.diag.title).slice(0, 26) + "（下面有可点的修复按钮）");
    else toast("未命中已知报错特征，已给出通用排查步骤和按钮");
  } catch (e) {
    toast("诊断请求失败：" + (e.message.length > 50 ? e.message.slice(0, 50) + "…" : e.message), true);
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

function renderFailure(job) {
  const dir = (state.env && state.env.jobs_dir ? state.env.jobs_dir : "") + "\\" + job.id;
  el.resultPanel.classList.remove("hidden");
  el.resultPanel.classList.add("fail");
  el.resultTitle.textContent = "转换失败";
  el.resultSub.textContent = (job.diag && job.diag.title) || "atc 或执行环境返回了错误，详情见上方日志";
  kvPairs(el.resultKv, [
    ["失败原因", job.error || "请查看执行日志", { wide: true }],
    ["任务目录", dir, { wide: true }],
  ]);
  el.downloadBtn.classList.add("hidden");
  el.downloadLabelsBtn.classList.add("hidden");
  if (el.downloadPackBtn) el.downloadPackBtn.classList.add("hidden");
  if (el.packTip) el.packTip.classList.add("hidden");
  if (el.fp16Btn) el.fp16Btn.classList.add("hidden");
  if (el.deployBox) el.deployBox.classList.add("hidden");
  if (el.deployProbe) { el.deployProbe.classList.add("hidden"); el.deployProbe.textContent = ""; }
  state.resultJobId = null;
  el.copyGuideBtn.classList.add("hidden");
  el.guideBox.classList.add("hidden");
  el.guideBox.textContent = "";
  renderDiag(job.diag || null);
  state.result = { path: dir };
  try { el.resultPanel.scrollIntoView({ behavior: "smooth", block: "nearest" }); } catch (e) { /* ignore */ }
}

/* ------------------------------ SSH 探测 ------------------------------ */
async function testSsh() {
  const ssh = collectSsh();
  if (!ssh.host) { toast("请先填写 SSH 主机地址", true); return; }
  const btn = el.sshTestBtn;
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = "探测中…";
  el.sshProbe.classList.remove("hidden", "ok");
  el.sshProbe.textContent = "正在连接 " + (ssh.user || "root") + "@" + ssh.host + ":" + ssh.port + " ...";
  try {
    const r = await api("/api/ssh/test", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ssh }),
    });
    el.sshProbe.textContent = r.result.text || "(无输出)";
    el.sshProbe.classList.toggle("ok", !!r.result.ok);
  } catch (e) {
    el.sshProbe.textContent = e.message;
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
}

/* ------------------------------ 事件绑定 ------------------------------ */
function bindEvents() {
  // 文件选择 / 拖拽
  el.dropzone.addEventListener("click", () => el.fileInput.click());
  el.dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); el.fileInput.click(); }
  });
  el.fileInput.addEventListener("change", () => onFileSelected(el.fileInput.files[0]));
  let dragDepth = 0;
  el.dropzone.addEventListener("dragenter", (e) => { e.preventDefault(); dragDepth++; el.dropzone.classList.add("dragover"); });
  el.dropzone.addEventListener("dragover", (e) => { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; });
  el.dropzone.addEventListener("dragleave", (e) => { e.preventDefault(); dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) el.dropzone.classList.remove("dragover"); });
  el.dropzone.addEventListener("drop", (e) => {
    e.preventDefault(); dragDepth = 0; el.dropzone.classList.remove("dragover");
    const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (f) onFileSelected(f);
  });
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());
  el.clearModel.addEventListener("click", clearModel);
  el.opsetFixBtn.addEventListener("click", fixOpset);

  // 表单联动
  el.socInput.addEventListener("input", onSocInput);
  el.outputName.addEventListener("input", () => { el.outputName.dataset.touched = "1"; updateLabelsHint(); schedulePreview(); });
  if (el.labelsInput) el.labelsInput.addEventListener("input", () => { el.labelsInput.dataset.touched = "1"; updateLabelsHint(); schedulePreview(); });
  if (el.presetApplyBtn) el.presetApplyBtn.addEventListener("click", () => {
    if (!state.preset) { state.preset = defaultPresetId(); savePresetPref(state.preset); }
    renderPreset();
    if (state.model) applyPresetToForm();
    else { renderPreset(); }
    toast("已应用比赛预设：" + ((presetDef() || {}).short || "启智01") + " · Ascend310B1 · NCHW · 输出 best");
  });
  if (el.presetToggleBtn) el.presetToggleBtn.addEventListener("click", togglePreset);
  el.copyGuideBtn.addEventListener("click", () => copyText((state.result && state.result.deploy) || el.guideBox.textContent, "上板步骤已复制"));
  [el.precisionMode, el.inputFormat, el.outputType, el.logLevel].forEach((n) => n.addEventListener("change", () => {
    if (n === el.inputFormat && el.aippEnabled.checked) { onAippFormatChange(); }
    schedulePreview();
  }));
  el.aippEnabled.addEventListener("change", onAippToggle);
  el.aippFormat.addEventListener("change", () => { onAippFormatChange(); schedulePreview(); });
  [el.aippW, el.aippH].forEach((n) => n.addEventListener("input", () => { n.dataset.touched = "1"; schedulePreview(); }));
  [el.dynBatch, el.dynDims, el.extraArgs].forEach((n) => n.addEventListener("input", schedulePreview));
  el.atcPath.addEventListener("input", () => { /* 仅影响执行，不影响命令预览 */ });

  // 执行方式
  el.modeTabs.addEventListener("click", (e) => {
    const tab = e.target.closest(".tab");
    if (!tab || tab.disabled) return;
    setMode(tab.dataset.mode);
  });

  // 操作按钮
  el.convertBtn.addEventListener("click", startConvert);
  el.copyCmdBtn.addEventListener("click", () => copyText(state.lastCommand, "命令已复制"));
  el.copyPathBtn.addEventListener("click", () => copyText(state.result && state.result.path, "路径已复制"));
  el.sshTestBtn.addEventListener("click", testSsh);
  if (el.fp16Btn) el.fp16Btn.addEventListener("click", retryFp16);
  if (el.deployBtn) el.deployBtn.addEventListener("click", deployToDevice);
  // 报错粘贴诊断 + 常见报错快捷芯片
  if (el.errDiagBtn) el.errDiagBtn.addEventListener("click", diagnosePastedError);
  if (el.errClearBtn) el.errClearBtn.addEventListener("click", () => {
    el.errInput.value = "";
    state.lastDiag = null;
    renderDiagInto(el.errDiagBox, null);
    el.errDiagBox.innerHTML = "";
  });
  if (el.errChips) el.errChips.addEventListener("click", (e) => {
    const b = e.target.closest(".chip-btn");
    if (!b) return;
    el.errInput.value = b.dataset.err || b.textContent || "";
    diagnosePastedError();
  });
  if (el.errInput) el.errInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); diagnosePastedError(); }
  });
  if (el.leSetupBtn) el.leSetupBtn.addEventListener("click", setupLocalEnv);
  if (el.leRefreshBtn) el.leRefreshBtn.addEventListener("click", () => { if (!state.localPolling) { state.localSetup = null; loadLocalEnv(false); } });
}

function setMode(mode) {
  if (mode === "ssh" && state.env && !state.env.paramiko) { toast("SSH 模式需要 paramiko（pip install paramiko）", true); return; }
  state.mode = mode;
  $$(".tab", el.modeTabs).forEach((t) => t.classList.toggle("active", t.dataset.mode === mode));
  ["local", "ssh", "export"].forEach((m) => { const n = $("#tab-" + m); if (n) n.classList.toggle("hidden", m !== mode); });
  if (!state.busy) el.convertBtnText.textContent = idleConvertText();
  if (mode === "local" && !state.localDiag) loadLocalEnv(true);
  updateConvertBtn();
}

document.addEventListener("DOMContentLoaded", init);
