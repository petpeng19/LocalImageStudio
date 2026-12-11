"use strict";
// 로컬 스튜디오 화면 로직. 모델별 설정을 따로 보관해 다른 모델로 값이 넘어가지 않게 한다.
const $ = (id) => document.getElementById(id);
const SAMPLERS = ["euler", "euler_ancestral", "er_sde", "dpmpp_2m", "dpmpp_2m_sde_gpu", "res_multistep", "uni_pc"];
const SCHEDULERS = ["simple", "normal", "beta", "karras", "sgm_uniform", "exponential"];
let CFG = null, TOKEN = "", PROFILES = {}, MODEL_FILES = {};
let S = { family: "anima", per: {}, randomSeed: true };          // per[family] = 모델별 설정
let refs = [];                                  // 현재 모델의 참조 이미지 목록
let lastResult = null, watching = new Set(), lastStatus = null;

// 앱 안 대화상자(브라우저 기본 prompt/confirm 대신 사용)
function askDialog(message, withInput, def) {
  return new Promise((resolve) => {
    let m = document.getElementById("askModal");
    if (!m) {
      m = document.createElement("div"); m.id = "askModal"; m.className = "modal";
      m.innerHTML = '<div class="modalbox" style="width:min(480px,92vw)"><p id="askMsg"></p><input type="text" id="askInput" class="wide"><div class="row btnrow"><button class="primary small" id="askOk" style="width:auto">확인</button><button class="ghost" id="askCancel">취소</button></div></div>';
      document.body.appendChild(m);
    }
    m.hidden = false; document.getElementById("askMsg").textContent = message;
    const inp = document.getElementById("askInput"); inp.hidden = !withInput; inp.value = def || "";
    const done = (v) => { m.hidden = true; document.removeEventListener("keydown", key, true); resolve(v); };
    // 창을 닫은 키가 뒤의 화면까지 가지 않게 막는다(안 막으면 Enter 가 갤러리의 '크게 보기' 를 열고, Esc 가 여러 장 선택을 풀었다)
    const key = (e) => {
      if (e.key !== "Enter" && e.key !== "Escape") return;
      e.preventDefault(); e.stopImmediatePropagation();
      if (e.repeat) return;   // 누르고 있던 키로 뜨자마자 닫히지 않게
      done(e.key === "Enter" ? (withInput ? inp.value : true) : (withInput ? null : false));
    };
    document.addEventListener("keydown", key, true);
    document.getElementById("askOk").onclick = () => done(withInput ? inp.value : true);
    document.getElementById("askCancel").onclick = () => done(withInput ? null : false);
    setTimeout(() => (withInput ? inp : document.getElementById("askOk")).focus(), 30);
  });
}
const askText = (msg, def) => askDialog(msg, true, def);
const askConfirm = (msg) => askDialog(msg, false);
function toast(t, ms = 2600) { const el = $("toast"); el.textContent = t; el.classList.toggle("inview", !$("viewer").hidden && $("inpaintModal").hidden); el.classList.add("show"); clearTimeout(el._t); el._t = setTimeout(() => el.classList.remove("show"), ms); }
function gb(b) { return b == null ? "-" : (b / 1024 ** 3).toFixed(1); }
async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-LIS-Token": TOKEN }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  let j = {}; try { j = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error(j.error || `요청 실패 (${r.status})`);
  return j;
}
function fam() { return CFG.families[S.family]; }
function cur() { return S.per[S.family]; }
function variantCfg() { return fam().variants[cur().variant]; }

function defaultsFor(f) {
  const F = CFG.families[f];
  const preset = "default";
  const vk = F.presets[preset].variant;
  const v = F.variants[vk];
  return { variant: vk, mode: "t2i", prompt: "", negative: v.default_negative || "", steps: v.steps, cfg: v.cfg,
    sampler: v.sampler, scheduler: v.scheduler, size: "square", preset, width: null, height: null,
    denoise: 0.6, style: 1.0, randomSeed: true, seed: "", qualityPrefix: false, refs: [], exportId: "none", fitInput: true, assist: "none" };
}
function loadLocal() {
  try { const s = JSON.parse(localStorage.getItem("lis_state") || "null"); if (s && s.per) S = s; } catch (e) {}
  // 무작위 시드는 모델과 상관없이 하나로 기억한다. 예전 저장값(모델마다 따로, 설정 불러오기로 꺼진 값)은 켠 상태로 시작
  if (typeof S.randomSeed !== "boolean") S.randomSeed = true;
}
function saveLocal() { try { localStorage.setItem("lis_state", JSON.stringify(S)); } catch (e) {} }

function dimsFor(f, ratio, mp) {
  const F = CFG.families[f]; const m = F.size_multiple;
  const r = ratio[0] / ratio[1]; const area = mp * 1024 * 1024;
  let h = Math.sqrt(area / r), w = h * r;
  const snap = (x) => Math.max(F.min_side, Math.min(F.max_side, Math.round(x / m) * m));
  w = snap(w); h = snap(h);
  while (w * h > F.max_pixels) { if (w >= h) w -= m; else h -= m; }
  return [w, h];
}
function computeDims() {
  const c = cur(), F = fam();
  const mp = F.presets[c.preset] ? F.presets[c.preset].megapixels : 1.0;
  if ((c.mode !== "t2i") && c.fitInput && refs.length && refs[0].width) return dimsFor(S.family, [refs[0].width, refs[0].height], mp);
  const sp = CFG.size_presets.find((x) => x.id === c.size) || CFG.size_presets[0];
  return dimsFor(S.family, sp.ratio, mp);
}

// ------------------------------------------------------------ render
// 모델 파일 상태: 변형(확산 모델)은 골라 받으므로 일부만 있어도 정상. got = 받은 변형 수, shared = 없는 공통 파일 수
const unetKey = (v) => "diffusion_models/" + v.unet;
function modelState(k) {
  const F = CFG.families[k], files = MODEL_FILES[k] || {};
  const uk = Object.values(F.variants).map(unetKey);
  return { got: uk.filter((x) => files[x] !== false).length, shared: Object.entries(files).filter(([n, ok]) => !uk.includes(n) && !ok).length };
}
const variantHas = (k, vk) => (MODEL_FILES[k] || {})[unetKey(CFG.families[k].variants[vk])] !== false;
function markVariants() {
  const F = fam(), vs = $("variant"), st = modelState(S.family);
  for (const o of vs.options) o.textContent = F.variants[o.value].label + (variantHas(S.family, o.value) ? "" : " (받지 않음)");
  const has = variantHas(S.family, vs.value || cur().variant), el = $("modelNeed");
  if (!el) return;
  el.hidden = has && !st.shared;
  $("modelNeedTxt").textContent = !has ? "이 변형은 아직 받지 않았습니다." : `${F.label} 공통 파일 ${st.shared}개가 없습니다.`;
}
// 이미지 모델 받기·지우기 창이 받은 파일이 바뀔 때 부른다
function refreshModelFiles(mf) { if (!CFG) return; MODEL_FILES = mf || {}; renderModels(); markVariants(); }
function renderModels() {
  const box = $("modelCards"); box.innerHTML = "";
  for (const [k, F] of Object.entries(CFG.families)) {
    const st = modelState(k), none = !st.got, missing = none ? 0 : st.shared;
    const b = document.createElement("button");
    b.className = "mcard" + (k === S.family ? " on" : "") + (missing ? " miss" : "") + (none ? " none" : ""); b.type = "button";
    b.title = F.subtitle + (none ? " — 받지 않은 모델(☰ → 이미지 모델 받기·지우기)" : missing ? ` — 공통 모델 파일 ${missing}개 없음` : "");
    b.innerHTML = `<b>${F.label}</b>` + (missing ? `<span class="missing" title="공통 모델 파일 ${missing}개 없음">!</span>` : none ? '<span class="notgot" title="받지 않은 모델" aria-label="받지 않음">↓</span>' : "");
    b.onclick = () => { collect(); S.family = k; if (!S.per[k]) S.per[k] = defaultsFor(k); refs = S.per[k].refs || []; renderAll(); };
    box.appendChild(b);
  }
}
function renderAll() {
  if (window.LORAUI && LIBUI.ready) LORAUI.render();
  const F = fam(), c = cur();
  renderModels();
  const vs = $("variant"); vs.innerHTML = "";
  for (const [k, v] of Object.entries(F.variants)) { const o = new Option(v.label, k); vs.add(o); }
  vs.value = c.variant;
  markVariants();
  $("licenseNote").textContent = "라이선스: " + F.license;
  const mt = $("modeTabs"); mt.innerHTML = "";
  for (const [k, m] of Object.entries(F.modes)) {
    const b = document.createElement("button"); b.type = "button";
    b.className = "mode" + (k === c.mode ? " on" : ""); b.textContent = m.label + (m.supported ? "" : " (미지원)");
    b.disabled = !m.supported; b.title = m.supported ? (m.note || "") : ("미지원: " + m.reason);
    b.onclick = () => { collect(); c.mode = k; renderAll(); if (window.UI) UI.onModeChange(k); };
    mt.appendChild(b);
  }
  const md = F.modes[c.mode];
  const unsupported = Object.values(F.modes).filter((m) => !m.supported).map((m) => `${m.label}: ${m.reason}`);
  $("modeNote").innerHTML = (md.note ? md.note : "") + (unsupported.length ? `<br><span>미지원 — ${unsupported.join(" / ")}</span>` : "");
  $("prompt").value = c.prompt; $("promptHint").textContent = F.prompt_hint;
  $("prompt").placeholder = c.mode === "edit" ? "예: image1 의 머그컵 색을 파란색으로 바꿔줘. 나머지는 그대로 유지." : "만들고 싶은 장면을 입력하세요. 한글도 그대로 전달됩니다.";
  const as = $("assist"); as.innerHTML = "";
  for (const [k, a] of Object.entries(CFG.prompt_assist || {})) { if (a.families && !a.families.includes(S.family)) continue; as.add(new Option(a.label, k)); }
  if (![...as.options].some((o) => o.value === c.assist)) c.assist = "none";
  as.value = c.assist || "none";
  $("assistNote").textContent = (CFG.prompt_assist[as.value] || {}).note || "원문이 그대로 모델에 전달됩니다.";
  const vq = (F.variants[c.variant] || {}), qpx = vq.quality_prefix ?? F.quality_prefix, qpn = vq.quality_prefix_note || F.quality_prefix_note;
  $("qualityPrefixRow").hidden = !qpx; $("qualityPrefix").checked = !!c.qualityPrefix;
  $("qualityPrefixText").textContent = qpx ? `“${qpx.trim()}” — ${qpn}` : "";
  renderNegative();
  // 참조 이미지
  const needRef = c.mode !== "t2i";
  $("refBlock").hidden = !needRef;
  $("denoiseRow").hidden = c.mode !== "img2img"; $("denoiseHint").hidden = c.mode !== "img2img";
  $("styleRow").hidden = !(c.mode === "reference" && S.family === "krea2");
  $("fitInputRow").hidden = !needRef;
  $("denoise").value = c.denoise; $("denoiseVal").textContent = Number(c.denoise).toFixed(2);
  $("styleStrength").value = c.style; $("styleVal").textContent = Number(c.style).toFixed(2);
  $("fitInput").checked = c.fitInput !== false;
  $("refEmpty").hidden = needRef;
  renderRefs();
  // 크기
  const sz = $("sizePresets"); sz.innerHTML = "";
  for (const p of CFG.size_presets) {
    const b = document.createElement("button"); b.type = "button"; b.className = "size" + (p.id === c.size ? " on" : "");
    b.textContent = p.label; b.onclick = () => { collect(); c.size = p.id; c.width = null; c.height = null; renderAll(); };
    sz.appendChild(b);
  }
  const qp = $("qualityPreset"); qp.innerHTML = "";
  for (const [k, p] of Object.entries(CFG.quality_presets)) {
    const fp = F.presets[k]; if (!fp) continue; qp.add(new Option(`${p.label} — ${F.variants[fp.variant].label.split(" — ")[0]}, ${fp.megapixels}MP`, k));
  }
  qp.value = c.preset;
  // 고급
  $("steps").value = c.steps; $("cfg").value = c.cfg;
  const v = variantCfg();
  $("steps").min = v.steps_min; $("steps").max = v.steps_max; $("cfg").min = v.cfg_min; $("cfg").max = v.cfg_max;
  $("refGuideRow").hidden = S.family !== "anima";
  $("refGuide").value = ((c.refGuides || {})[c.variant] ?? v.ref_guidance ?? 4.5);
  $("refStrRow").hidden = $("refEndRow").hidden = S.family !== "anima";
  $("refStr").value = c.refStrength ?? 1; $("refEnd").value = c.refEnd ?? 1;
  $("steps").disabled = v.steps_min === v.steps_max; $("cfg").disabled = v.cfg_min === v.cfg_max;
  fillSelect($("sampler"), v.scheduler === "manual_turbo" ? [v.sampler] : SAMPLERS, c.sampler);
  fillSelect($("scheduler"), v.scheduler === "manual_turbo" ? ["manual_turbo"] : SCHEDULERS, c.scheduler);
  $("advNote").textContent = `이 변형의 범위: 스텝 ${v.steps_min}~${v.steps_max}, CFG ${v.cfg_min}~${v.cfg_max}. 크기는 ${F.size_multiple}의 배수, 한 변 ${F.min_side}~${F.max_side}px.` + (v.scheduler === "manual_turbo" ? " Turbo 는 공식 고정 시그마 스케줄을 사용해 스텝·스케줄러를 바꿀 수 없습니다." : "");
  $("width").step = F.size_multiple; $("height").step = F.size_multiple;
  const [w, h] = c.width && c.height ? [c.width, c.height] : computeDims();
  $("width").value = w; $("height").value = h;
  $("dimsText").textContent = `실제 생성 해상도 ${w} × ${h}`;
  const ep = $("exportPreset"); ep.innerHTML = "";
  for (const e of CFG.export_presets) ep.add(new Option(e.label, e.id));
  ep.value = c.exportId || "none";
  c.randomSeed = S.randomSeed; $("randomSeed").checked = S.randomSeed; $("seed").disabled = S.randomSeed; $("seed").value = c.seed;
  $("escapeRow").hidden = false;
  if (window.LIBUI && LIBUI.ready) LIBUI.renderAll();
  saveLocal();
  if (window.UI && UI.ready) UI.afterRender();
}
function renderNegative() {
  const c = cur(), v = variantCfg();
  const cfgNow = Number($("cfg").value || c.cfg);
  const usable = v.cfg_max > 1.0;
  $("negBlock").hidden = !usable;
  $("negative").value = c.negative || "";
  $("negative").disabled = !(usable && cfgNow > 1.0);
  $("negNote").textContent = usable ? (cfgNow > 1.0 ? "현재 CFG 에서 네거티브 프롬프트가 적용됩니다." : (v.negative_note || "CFG 가 1 이면 적용되지 않습니다.")) : "";
  if (!usable && v.negative_note) $("negNote").textContent = v.negative_note;
}
// 한글 프롬프트 경고: 모델 설정에 hangul_warning 이 있고, 조합된 프롬프트에 한글이 있으며, 번역 도우미를 쓰지 않을 때만 보인다
function updateKoWarn() {
  if (!CFG) return;
  const F = fam(), w = $("koWarn"); if (!w) return;
  const text = $("prompt").value + " " + ((window.LIBUI && LIBUI.last() && LIBUI.last().prompt) || "");
  const show = !!F.hangul_warning && /[\u3131-\u318E\uAC00-\uD7A3]/.test(text) && ($("assist").value || "none") === "none";
  w.hidden = !show; w.textContent = show ? F.hangul_warning : "";
}
window.updateKoWarn = updateKoWarn;
function fillSelect(sel, items, val) { sel.innerHTML = ""; for (const x of items) sel.add(new Option(x, x)); if (!items.includes(val)) sel.add(new Option(val, val)); sel.value = val; }
function renderRefs() {
  const box = $("refList"); box.innerHTML = "";
  refs.forEach((r, i) => {
    const d = document.createElement("div"); d.className = "ref";
    d.innerHTML = `<img src="${r.thumb}" alt=""><span class="idx">image${i + 1}</span><span title="${r.orig_name || ""}">${r.orig_name || r.id} (${r.width}×${r.height})</span><button title="빼기">✕</button>`;
    d.querySelector("button").onclick = () => { collect(); refs.splice(i, 1); cur().refs = refs; renderAll(); };
    box.appendChild(d);
  });
}
function collect() {
  if (!CFG) return;
  const c = cur();
  c.variant = $("variant").value || c.variant;
  c.prompt = $("prompt").value; c.negative = $("negative").value;
  c.steps = Number($("steps").value) || c.steps; c.cfg = Number($("cfg").value);
  c.sampler = $("sampler").value || c.sampler; c.scheduler = $("scheduler").value || c.scheduler;
  c.denoise = Number($("denoise").value); c.style = Number($("styleStrength").value);
  S.randomSeed = c.randomSeed = $("randomSeed").checked; c.seed = $("seed").value; c.qualityPrefix = $("qualityPrefix").checked;
  c.preset = $("qualityPreset").value || c.preset; c.exportId = $("exportPreset").value; c.fitInput = $("fitInput").checked;
  c.assist = $("assist").value || "none";
  if (S.family === "anima" && $("refGuide").value !== "") { c.refGuides = c.refGuides || {}; c.refGuides[c.variant] = Number($("refGuide").value); }
  if (S.family === "anima") {
    if ($("refStr").value !== "") c.refStrength = Math.max(0, Math.min(2, Number($("refStr").value)));
    if ($("refEnd").value !== "") c.refEnd = Math.max(0, Math.min(1, Number($("refEnd").value)));
  }
  c.refs = refs; saveLocal();
}

// ------------------------------------------------------------ events
function bind() {
  if ($("modelNeedGo")) $("modelNeedGo").onclick = () => window.IMGMODELS && IMGMODELS.open(S.family);
  $("variant").onchange = () => {
    collect(); const c = cur(), v = fam().variants[$("variant").value];
    c.variant = $("variant").value; c.steps = v.steps; c.cfg = v.cfg; c.sampler = v.sampler; c.scheduler = v.scheduler;
    if (v.default_negative && !c.negative) c.negative = v.default_negative; renderAll();
  };
  $("qualityPreset").onchange = () => {
    collect(); const c = cur(), fp = fam().presets[$("qualityPreset").value];
    c.preset = $("qualityPreset").value; c.width = null; c.height = null;
    if (fp.variant !== c.variant) { const v = fam().variants[fp.variant]; c.variant = fp.variant; c.steps = v.steps; c.cfg = v.cfg; c.sampler = v.sampler; c.scheduler = v.scheduler; if (v.default_negative && !c.negative) c.negative = v.default_negative; }
    renderAll();
  };
  $("assist").onchange = () => { collect(); renderAll(); updateKoWarn(); };
  // 프롬프트·네거티브는 입력할 때마다 상태에 반영한다(어떤 동작이 화면을 다시 그려도 입력이 사라지지 않게)
  for (const id of ["prompt", "negative"]) $(id).addEventListener("input", () => { if (!CFG) return; cur()[id] = $(id).value; saveLocal(); if (id === "prompt") updateKoWarn(); });
  $("cfg").oninput = () => { cur().cfg = Number($("cfg").value); renderNegative(); };
  $("denoise").oninput = () => { $("denoiseVal").textContent = Number($("denoise").value).toFixed(2); };
  $("styleStrength").oninput = () => { $("styleVal").textContent = Number($("styleStrength").value).toFixed(2); };
  $("fitInput").onchange = () => { collect(); cur().width = null; cur().height = null; renderAll(); };
  $("width").onchange = $("height").onchange = () => { const c = cur(); c.width = Number($("width").value); c.height = Number($("height").value); $("dimsText").textContent = `요청 ${c.width} × ${c.height} → 서버에서 ${fam().size_multiple}의 배수로 맞춤`; };
  $("randomSeed").onchange = () => { $("seed").disabled = $("randomSeed").checked; if (!$("randomSeed").checked && !$("seed").value) $("seed").value = Math.floor(Math.random() * 4294967295); collect(); };
  $("btnDice").onclick = () => { $("randomSeed").checked = false; $("seed").disabled = false; $("seed").value = Math.floor(Math.random() * 4294967295); collect(); };
  $("btnLastSeed").onclick = () => { if (!lastResult) return toast("아직 결과가 없습니다"); $("randomSeed").checked = false; $("seed").disabled = false; $("seed").value = lastResult.effective.seed; collect(); };
  const drop = $("drop");
  drop.onclick = () => $("fileInput").click();
  drop.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") $("fileInput").click(); };
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); uploadFiles(e.dataTransfer.files); };
  $("fileInput").onchange = (e) => uploadFiles(e.target.files);
  $("btnPath").onclick = async () => {
    const p = $("pathInput").value.trim(); if (!p) return;
    try { const r = await api("/api/upload_path", { path: p }); addRef(r); $("pathInput").value = ""; toast("불러왔습니다: " + r.orig_name); } catch (e) { toast(e.message, 5000); }
  };
  $("btnGenerate").onclick = () => generate(false);
  $("btnPriority").onclick = () => generate(true);
  $("btnCancel").onclick = async () => { const id = $("btnCancel").dataset.id; if (!id) return; const r = await api("/api/cancel", { id }); toast(r.message); };
  $("btnCancelAll").onclick = async () => {
    // 몇 시간짜리 대기열을 한 번의 잘못 누름으로 잃지 않게, 10개 이상이면 한 번 묻는다
    const n = lastStatus ? lastStatus.jobs.queue.length : 0;
    if (n >= 10 && !(await askConfirm(`대기 중인 작업 ${n.toLocaleString()}개를 모두 취소할까요? 지금 생성 중인 장도 멈춥니다. 이미 만든 이미지는 그대로 남습니다.`))) return;
    const r = await api("/api/cancel_all", {});
    // 취소한 대기 작업은 결과를 기다리지 않는다(하나씩 취소할 때와 같게). 수천 건을 한꺼번에 취소해도 작업마다 결과·히스토리를 다시 받아 오느라 화면이 굳지 않는다
    const curId = $("btnCancel").dataset.id; watching.clear(); if (curId) watching.add(curId);
    toast(r.message);
  };
  $("btnFree").onclick = async () => { try { const r = await api("/api/free", {}); toast(r.message); } catch (e) { toast(e.message); } };
  $("btnQuit").onclick = async () => { if (!(await askConfirm("앱과 내부 엔진을 종료할까요?"))) return; await api("/api/shutdown", {}); document.body.innerHTML = "<p style='padding:40px'>종료했습니다. 다시 쓰려면 바탕화면의 '로컬 스튜디오' 를 실행하세요.</p>"; };
  $("btnProfile").onclick = async () => { try { const r = await api("/api/restart_engine", { profile: $("profile").value }); toast(r.message, 4000); } catch (e) { toast(e.message, 5000); } };
  $("btnOutputs").onclick = () => api("/api/open_folder", {});
  $("btnOpenFolder").onclick = () => lastResult && api("/api/open_folder", { rel: lastResult.outputs[0].rel });
  $("btnUseAsRef").onclick = async () => {
    if (!lastResult) return;
    try { const r = await api("/api/upload_from_output", { rel: lastResult.outputs[0].rel }); if (cur().mode === "t2i") toast("참조 이미지를 쓰는 모드를 먼저 고르세요. 이미지는 목록에 넣어 두었습니다."); addRef(r); } catch (e) { toast(e.message); }
  };
  $("btnReload").onclick = () => lastResult && reloadSettings(lastResult);
  $("btnInpaint").onclick = () => {
    if (!lastResult || !window.INPAINT) return;
    const j = lastResult, o = j.outputs[0], e = j.effective || {}, p = j.params || {};
    INPAINT.open({ rel: o.rel, path: o.rel_current || o.rel, job: j.id, family: p.family, variant: p.variant, seed: e.seed, size: [e.width, e.height],
      prompt: e.prompt_effective, negative: e.negative_effective || p.negative || "", steps: e.steps, cfg: e.cfg, sampler: e.sampler,
      scheduler: e.scheduler, scene: (p.compose_info || {}).scene });
  };
  $("histHideAll").onclick = async () => {
    const n = $("histGrid").children.length; if (!n) return toast("숨길 기록이 없습니다");
    if (!(await askConfirm("히스토리를 모두 숨길까요? 히스토리 패널만 비우고, 이미지 파일과 선별 갤러리는 그대로 둡니다. 히스토리 위 '다시 보이기' 로 되돌릴 수 있습니다."))) return;
    await api("/api/history/hide_all", {}); toast("히스토리를 모두 숨겼습니다(파일·선별 갤러리는 그대로)"); loadHistory();
  };
  $("histRestore").onclick = async () => {
    const n = Number($("histRestore").dataset.n || 0); if (!n) return;
    if (!(await askConfirm(`숨긴 기록 ${n}개를 다시 보이게 할까요?`))) return;
    const r = await api("/api/history/unhide_all", {}); toast(`${r.count}개를 다시 보이게 했습니다`); loadHistory();
    if (!$("side-gallery").hidden) GALLERY.refresh();
  };
}
async function uploadFiles(files) {
  for (const f of files) {
    try {
      const r = await fetch("/api/upload", { method: "POST", headers: { "X-LIS-Token": TOKEN, "X-Filename": encodeURIComponent(f.name) }, body: f });
      const j = await r.json(); if (!r.ok) throw new Error(j.error || "업로드 실패");
      addRef(j);
    } catch (e) { toast(f.name + ": " + e.message, 5000); }
  }
  $("fileInput").value = "";
}
function addRef(r) {
  collect(); // 화면에서 고친 프롬프트·강도 등을 먼저 상태에 담아 둔다(다시 그릴 때 이전 값으로 되돌아가지 않게)
  const maxN = { img2img: 1, edit: 4, reference: S.family === "qwen21" ? 4 : 2 }[cur().mode] || 4;
  if (cur().mode === "img2img") refs = [r]; else { refs.push(r); if (refs.length > maxN) refs = refs.slice(-maxN); }
  cur().refs = refs; cur().width = null; cur().height = null; renderAll();
}
function reloadSettings(rec) {
  const p = rec.params || {};
  if (!CFG.families[p.family]) return;
  collect(); S.family = p.family; if (!S.per[p.family]) S.per[p.family] = defaultsFor(p.family);
  const c = S.per[p.family];
  Object.assign(c, { variant: p.variant, mode: p.mode, prompt: p.prompt, negative: p.negative || c.negative, steps: p.steps, cfg: p.cfg,
    sampler: p.sampler, scheduler: p.scheduler, width: p.width, height: p.height, denoise: p.denoise ?? c.denoise,
    style: p.style_strength ?? c.style, randomSeed: S.randomSeed, seed: p.seed, qualityPrefix: !!p.quality_prefix,
    refs: p.refs_info || [] });
  // 그때 쓴 LoRA 도 불러온다(지금 목록에 없던 것은 새로 넣고, 그때 안 쓴 것은 끈다)
  if (Array.isArray(p.loras)) {
    const used = new Map(p.loras.map((x) => [x.file, x.weight]));
    c.loras = (c.loras || []).map((x) => (used.has(x.file) ? { ...x, on: true, weight: used.get(x.file) } : { ...x, on: false }));
    for (const [f, w] of used) if (!c.loras.some((x) => x.file === f)) c.loras.push({ file: f, weight: w, on: true });
  }
  if (p.mode === "inpaint") { c.mode = "t2i"; c.refs = []; c.prompt = p.prompt || ""; c.sel = { fixed_id: null, character_ids: [], scene_id: null }; refs = []; renderAll(); return toast("인페인트 결과의 프롬프트·시드를 불러왔습니다(텍스트→이미지)"); }
  if (p.compose) { c.prompt = p.compose.extra || ""; c.negative = p.compose.extra_negative || ""; c.sel = { fixed_id: p.compose.fixed_id || null, character_ids: p.compose.character_ids || [], scene_id: p.compose.scene_id || null, scene_ids: p.compose.scene_id ? [p.compose.scene_id] : [] }; c.escapeParens = !!p.escape_parens; }
  refs = c.refs; renderAll();
  toast(S.randomSeed ? `이전 설정을 불러왔습니다. 무작위 시드는 그대로이고, 그때 시드 ${p.seed} 는 시드 칸에 넣어 두었습니다(같은 그림을 다시 만들려면 무작위를 끄세요)` : "이전 설정을 불러왔습니다(시드 고정)", 5000);
}

function baseBody() {
  collect();
  const c = cur(), F = fam();
  const ex = CFG.export_presets.find((e) => e.id === c.exportId);
  const cr = LIBUI.composeRequest();
  return { family: S.family, variant: c.variant, mode: c.mode, negative: c.negative, steps: c.steps, cfg: c.cfg,
    sampler: c.sampler, scheduler: c.scheduler, width: Number($("width").value), height: Number($("height").value),
    denoise: c.denoise, style_strength: c.style, quality_prefix: c.qualityPrefix && !!F.quality_prefix,
    refs: c.mode === "t2i" ? [] : refs.map((r) => r.id), refs_info: c.mode === "t2i" ? [] : refs,
    export: ex && ex.w ? { w: ex.w, h: ex.h } : null, preset: c.preset, prompt_assist: c.assist || "none",
    compose: cr.compose, escape_parens: cr.escape_parens, ref_guidance: S.family === "anima" ? Number($("refGuide").value) : null,
    ref_strength: S.family === "anima" ? Number($("refStr").value) : null, ref_end: S.family === "anima" ? Number($("refEnd").value) : null,
    loras: LORAUI.request(), detailer: window.DETAILUI ? DETAILUI.request() : null };
}
// 일괄 생성 확인 창에 붙이는 요약(변형·캐릭터·고정 프롬프트·LoRA): 몇 시간짜리 묶음을 엉뚱한 설정으로 돌리는 일을 줄인다
function batchSummary() {
  let chars = [], fx = "", lor = [], vl = "";
  try {
    const L = LIBUI.lib(), s = LIBUI.sel();
    chars = (s.character_ids || []).map((id) => (L.characters.find((c) => c.id === id) || {}).name).filter(Boolean);
    fx = (L.fixed.find((f) => f.id === s.fixed_id) || {}).name || "";
    lor = LORAUI.request() || [];
    vl = (variantCfg().label || "").split(" — ")[0];
  } catch (e) {}
  return `\n· 모델: ${fam().label}${vl ? " " + vl : ""}`
    + `\n· 캐릭터: ${chars.length ? chars.join(", ") : "없음 — 켠 캐릭터가 없습니다"}`
    + `\n· 고정 프롬프트: ${fx || "사용 안 함"}`
    + `\n· LoRA: ${lor.length ? lor.map((x) => String(x.file).split(/[\\/]/).pop().replace(/\.safetensors$/i, "")).join(", ") : "없음"}`;
}
async function generateScenes(group, sceneIds) {
  // group: 그룹 전체 / sceneIds: 고른 씬들(그룹 상관없이). 카드의 매수만큼, 시드는 장마다 무작위
  const L = LIBUI.lib();
  if (!group && !(sceneIds && sceneIds.length)) return toast("씬을 고르세요");
  const list = sceneIds && sceneIds.length ? sceneIds.map((id) => L.scenes.find((x) => x.id === id)).filter(Boolean)
    : L.scenes.filter((x) => x.group_id === group.id);
  const total = list.reduce((a, x) => a + Math.max(1, x.count || 1), 0);
  const what = group ? `'${group.name}' 의 씬 ${list.length}개` : `고른 씬 ${list.length}개(${list.slice(0, 4).map((x) => x.name).join(", ")}${list.length > 4 ? " 등" : ""})`;
  collect();
  if (!(await askConfirm(`${what}를 ${fam().label} 로 총 ${total}장 생성합니다. 대기열에 넣을까요?${batchSummary()}`))) return;
  const body = baseBody(); body.use_scene_size = $("useSceneSize").checked;
  if (group) body.group_id = group.id; else body.scene_ids = list.map((x) => x.id);
  try {
    const r = await api("/api/generate_scenes", body);
    r.jobs.forEach((j) => watching.add(j.id));
    toast(`씬 ${r.scenes}개 · ${r.jobs.length}장을 대기열에 넣었습니다`, 4000);
  } catch (e) { $("formError").textContent = e.message; }
}
async function generate(priority) {
  priority = priority === true;
  collect();
  const c = cur(), F = fam();
  $("formError").textContent = "";
  const [w, h] = [Number($("width").value), Number($("height").value)];
  const ex = CFG.export_presets.find((e) => e.id === c.exportId);
  const body = { family: S.family, variant: c.variant, mode: c.mode, prompt: c.prompt, negative: c.negative,
    steps: c.steps, cfg: c.cfg, sampler: c.sampler, scheduler: c.scheduler, width: w, height: h,
    denoise: c.denoise, style_strength: c.style, random_seed: c.randomSeed, seed: c.randomSeed ? null : c.seed,
    quality_prefix: c.qualityPrefix && !!F.quality_prefix, count: Number($("count").value) || 1,
    refs: c.mode === "t2i" ? [] : refs.map((r) => r.id), refs_info: c.mode === "t2i" ? [] : refs,
    export: ex && ex.w ? { w: ex.w, h: ex.h } : null, preset: c.preset, prompt_assist: c.assist || "none",
    ref_guidance: S.family === "anima" ? Number($("refGuide").value) : null,
    ref_strength: S.family === "anima" ? Number($("refStr").value) : null, ref_end: S.family === "anima" ? Number($("refEnd").value) : null,
    loras: LORAUI.request(), detailer: window.DETAILUI && c.mode !== "inpaint" && c.mode !== "edit" ? DETAILUI.request() : null, priority };
  const cr = LIBUI.composeRequest(); body.compose = cr.compose; body.escape_parens = cr.escape_parens;
  $("btnGenerate").disabled = $("btnPriority").disabled = true;
  const pre = priority ? "우선 예약: 대기열 맨 앞에 " : "";
  try {
    if (cr.scene_ids.length > 1) {
      // 씬을 여러 개 골랐으면 씬마다 '개수' 만큼. 시드를 고정했으면 모든 씬에 같은 시드(씬끼리 비교용)
      body.scene_ids = cr.scene_ids; body.count_each = body.count; body.keep_seed = !c.randomSeed; body.use_scene_size = $("useSceneSize").checked;
      const n = cr.scene_ids.length * Math.max(1, Math.min(50, body.count));
      if (n > 300 && !(await askConfirm(`씬 ${cr.scene_ids.length}개 × ${body.count}장 = 총 ${n}장을 대기열에 넣습니다. 계속할까요?${batchSummary()}`))) return;
      const r = await api("/api/generate_scenes", body);
      r.jobs.forEach((j) => watching.add(j.id));
      return toast(`${pre}씬 ${r.scenes}개 × ${body.count}장 = ${r.jobs.length}장을 대기열에 넣었습니다${body.keep_seed ? ` (시드 ${c.seed} 고정)` : ""}`, 4500);
    }
    const r = await api("/api/generate", body);
    r.jobs.forEach((j) => watching.add(j.id));
    toast(`${pre}${r.jobs.length}개 작업을 대기열에 넣었습니다 (${r.jobs[0].width}×${r.jobs[0].height}, 시드 ${r.jobs.map((j) => j.seed).join(", ")})`, 4000);
  } catch (e) { $("formError").textContent = e.message; }
  finally { $("btnGenerate").disabled = $("btnPriority").disabled = false; }
}

// ------------------------------------------------------------ status polling
function setMeter(id, used, total, tid) {
  const el = $(id); if (!total) { el.style.width = "0"; $(tid).textContent = "-"; return; }
  const p = Math.min(100, used / total * 100); el.style.width = p + "%";
  el.className = p > 92 ? "hot" : p > 80 ? "warm" : ""; $(tid).textContent = `${gb(used)} / ${gb(total)} GB`;
}
let pollBusy = false, pollN = 0;
// 대기열이 수백 건이면 상태 응답만 수 MB 라서 받을 때마다 화면이 잠깐 멈춘다.
// 선별 갤러리를 보는 동안에는 3초(2,000건이 넘으면 5초)에 한 번만 받는다 — 생성·씬 화면은 그대로 1초
function pollTick() {
  const n = lastStatus ? lastStatus.jobs.queue.length : 0;
  const every = n > 300 && document.body.dataset.view === "gallery" ? (n > 2000 ? 5 : 3) : 1;
  if (++pollN % every) return;
  poll();
}
async function poll() {
  if (pollBusy) return; // 앞의 응답을 아직 처리 중이면 겹쳐 받지 않는다
  pollBusy = true;
  try {
    const s = await api("/api/status"); lastStatus = s;
    const e = s.engine;
    $("engineDot").className = "dot " + (e.state === "ready" ? "ready" : e.state === "error" ? "error" : "");
    $("engineText").textContent = { ready: "엔진 준비됨", starting: "엔진 시작 중…", restarting: "엔진 재시작 중…", error: "엔진 오류", stopped: "엔진 중지" }[e.state] + ` · ${e.profile_label}`;
    $("engineBox").title = e.detail + (e.ready_seconds ? ` (시작 ${e.ready_seconds}s)` : "");
    const m = s.memory;
    setMeter("mVram", m.vram_used, m.vram_total, "tVram"); setMeter("mRam", m.ram_used, m.ram_total, "tRam");
    setMeter("mCommit", m.commit_total, m.commit_limit, "tCommit");
    $("loadedModel").textContent = "적재 모델: " + (s.jobs.loaded_desc || "없음");
    const nx = m.external || {}; const seen = Object.keys(nx.seen || {});
    const ns = $("netState");
    if (!nx.checks) { ns.textContent = "외부 연결: 확인 중"; ns.className = "net"; }
    else if (seen.length) { ns.textContent = `외부 연결 감지 ${seen.length}건`; ns.className = "net alert"; ns.title = "이 PC 밖 주소: " + seen.map((k) => `${k} (${nx.seen[k]} 처음)`).join(", ") + " — logs/external_connections.log"; }
    else { ns.textContent = "외부 연결: 없음"; ns.className = "net"; ns.title = `실행 후 ${nx.checks}회 확인, 127.0.0.1 밖으로 나간 연결 없음`; }
    if ($("profile").value !== e.profile && document.activeElement !== $("profile")) $("profile").value = e.profile;
    const j = s.jobs.current;
    if (j) {
      $("jobTitle").textContent = `${CFG.families[j.params.family].label} · ${modeLabel(j.params)} · 시드 ${j.params.seed}`;
      $("jobMsg").textContent = j.message || "";
      const pr = j.progress; $("progBar").style.width = pr && pr.max ? (pr.value / pr.max * 100) + "%" : "4%";
      $("btnCancel").disabled = false; $("btnCancel").dataset.id = j.id;
    } else {
      $("jobTitle").textContent = s.jobs.queue.length ? "대기열 처리 중" : "대기 중인 작업 없음";
      $("jobMsg").textContent = e.state !== "ready" ? e.detail : ""; $("progBar").style.width = "0";
      $("btnCancel").disabled = true; $("btnCancel").dataset.id = "";
    }
    renderBatch(s.jobs.batch, !!j || s.jobs.queue.length > 0);
    renderQueue(s.jobs.queue);
    $("btnCancelAll").disabled = !j && !s.jobs.queue.length;
    const queued = watching.size ? new Set(s.jobs.queue.map((q) => q.id)) : null; // 수천 건일 때 작업마다 대기열을 처음부터 훑지 않게
    for (const id of Array.from(watching)) {
      if ((j && j.id === id) || queued.has(id)) continue;
      watching.delete(id);
      const job = await api("/api/job/" + id); showJob(job); loadHistory();
    }
  } catch (e) {
    $("engineDot").className = "dot error"; $("engineText").textContent = "앱 서버에 연결할 수 없음(종료되었을 수 있음)";
  } finally { pollBusy = false; }
}
// 대기열: 항목마다 ⤒ 맨 앞으로 · ↑ · ↓ · ✕ 취소. 내용이 그대로면 다시 그리지 않는다(버튼 누르는 중 깜빡임 방지)
let queueSig = "";
function queueLabel(q) {
  const p = q.params || {}, ci = p.compose_info || {};
  const what = ci.scene_name || ci.scene || (ci.characters && ci.characters.length ? ci.characters.join("·") : "") || (p.prompt || "").slice(0, 40);
  return `${CFG.families[p.family] ? CFG.families[p.family].label : p.family} · ${modeLabel(p)}${what ? " · " + what : ""} · 시드 ${p.seed}`;
}
const QUEUE_SHOW = 200;
let queueAll = false;
function renderQueue(list) {
  const ql = $("queueList"); ql.dataset.n = list.length;
  // 수천 건을 한 장 끝날 때마다 다시 그리면 화면이 멈칫하므로 앞의 200개만 그린다. 나머지는 '모두 보기' 로 펼친다
  const vis = queueAll ? list : list.slice(0, QUEUE_SHOW), more = list.length > QUEUE_SHOW;
  const sig = list.length + (queueAll ? "a:" : ":") + vis.map((q) => q.id + (q.priority ? "!" : "")).join(",");
  if (sig === queueSig && ql.children.length === vis.length + (more ? 1 : 0)) return; queueSig = sig;
  ql.innerHTML = vis.map((q, i) => `<li data-id="${q.id}"><span class="qi">${i + 1}</span><span class="qt" title="${esc(queueLabel(q))}">${q.priority ? '<b class="qprio">우선</b>' : ""}${esc(queueLabel(q))}</span>
    <span class="qb"><button class="iconbtn" data-a="front" title="맨 앞으로"${i === 0 ? " disabled" : ""}>⤒</button><button class="iconbtn" data-a="up" title="한 칸 앞으로"${i === 0 ? " disabled" : ""}>↑</button><button class="iconbtn" data-a="down" title="한 칸 뒤로"${i === list.length - 1 ? " disabled" : ""}>↓</button><button class="iconbtn qx" data-a="cancel" title="이 작업 취소">✕</button></span></li>`).join("")
    + (more ? `<li class="qmore"><span class="qt">${queueAll ? `전체 ${list.length.toLocaleString()}개를 펼쳤습니다` : `… 뒤의 ${(list.length - vis.length).toLocaleString()}개는 줄였습니다 (전체 ${list.length.toLocaleString()}개)`}</span><button class="ghost small" data-a="${queueAll ? "less" : "all"}">${queueAll ? `앞의 ${QUEUE_SHOW}개만 보기` : "모두 보기"}</button></li>` : "");
}
async function queueAction(e) {
  const b = e.target.closest("button[data-a]"); if (!b) return;
  if (b.dataset.a === "all" || b.dataset.a === "less") { queueAll = b.dataset.a === "all"; queueSig = ""; if (lastStatus) renderQueue(lastStatus.jobs.queue); return; }
  const id = b.closest("li").dataset.id, a = b.dataset.a;
  b.disabled = true;
  try {
    if (a === "cancel") { await api("/api/cancel", { id }); watching.delete(id); toast("대기 중인 작업 1개를 취소했습니다"); }
    else await api("/api/queue/move", { id, where: a });
  } catch (err) { toast(err.message); }
  queueSig = ""; poll();
}
function fmtDur(sec) {
  sec = Math.round(sec);
  if (sec < 60) return `${sec}초`;
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), r = sec % 60;
  return h ? `${h}시간 ${m}분` : (m < 10 && r ? `${m}분 ${r}초` : `${m}분`);
}
function renderBatch(b, active) {
  // 대기열 전체 취소 왼쪽: 이번 묶음의 뽑은 장수 / 전체, 분당 장수, 남은 시간
  const box = $("qStat");
  if (!b || !active || !b.total) { box.hidden = true; return; }
  box.hidden = false;
  $("qCount").textContent = `${b.done} / ${b.total}장` + (b.failed ? ` (실패 ${b.failed})` : "");
  const pm = b.per_min;
  $("qRate").textContent = pm ? (pm >= 1 ? `분당 ${pm.toFixed(pm >= 10 ? 0 : 1)}장` : `장당 ${fmtDur(b.sec_per_image)}`) + (b.estimated ? "(추정)" : "") : "속도 계산 중";
  $("qEta").textContent = b.eta_sec != null ? `남은 시간 약 ${fmtDur(b.eta_sec)}` : (b.remaining ? "남은 시간 계산 중" : "");
  box.title = `이번 묶음: 완료 ${b.done} · 실패 ${b.failed} · 남음 ${b.remaining} · 경과 ${fmtDur(b.elapsed)}` + (b.sec_per_image ? ` · 장당 평균 ${b.sec_per_image}초(최근 ${Math.min(8, b.done)}장)` : "");
}
function modeLabel(p) { if (p.mode === "inpaint") return "인페인트"; return (CFG.families[p.family].modes[p.mode] || {}).label || p.mode; }
function showJob(job) {
  $("errBox").hidden = true;
  if (job.status === "done" && job.outputs && job.outputs.length) {
    lastResult = job;
    const o = job.outputs[0];
    const relNow = o.rel_current || o.rel;
    $("imgWrap").innerHTML = `<img src="/outputs/${encodeURI(relNow)}?t=${Date.now()}" alt="생성 결과">`;
    const saveRel = (o.export && (o.export.rel_current || o.export.rel)) || relNow; // 제외 폴더로 옮겨진 경우에도 현재 위치로
    $("btnSave").href = "/outputs/" + encodeURI(saveRel);
    $("btnSave").download = saveRel.split("/").pop();
    $("resultBtns").hidden = false;
    if (o.check && !o.check.ok) { $("errBox").hidden = false; $("errBox").innerHTML = "<b>결과 이미지 이상 의심</b><br>" + o.check.flags.join(", "); }
    renderInfo(job);
  } else if (job.status === "failed") {
    $("errBox").hidden = false;
    $("errBox").innerHTML = `<b>생성 실패</b><br>${esc(job.error_ko || "")}<details><summary>원문 오류</summary><pre>${esc(job.error_raw || "")}\n${esc(job.traceback || "")}</pre></details><button class="ghost small" id="btnLog">엔진 로그 보기</button>`;
    $("btnLog").onclick = async () => { const r = await api("/api/engine_log"); $("errBox").insertAdjacentHTML("beforeend", `<pre>${esc(r.path)}\n${esc(r.log.slice(-5000))}</pre>`); };
    renderInfo(job);
  } else if (job.status === "cancelled") { toast("작업이 취소되었습니다"); }
}
function esc(s) { return String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
function renderInfo(job) {
  const e = job.effective || {}, t = job.timing || {}, m = (job.memory || {}).peak || {}, o = (job.outputs || [])[0] || {};
  const rows = [
    ["모델", `${e.model_label || ""} · ${e.variant_label || ""}`],
    ["가중치 파일", `${e.diffusion_model || ""} / TE ${e.text_encoder || ""} / VAE ${e.vae || ""}`],
    ["모드", `${modeLabel(job.params)}${e.i2i_method ? " — " + e.i2i_method : ""}${e.denoise != null ? ` (강도 ${e.denoise})` : ""}`],
    ["워크플로 근거", esc(e.workflow_basis || "-")],
    ["생성 해상도", `${e.width} × ${e.height}` + (o.check ? ` (파일 ${o.check.width}×${o.check.height})` : "") + (o.export ? ` → 최종 출력 ${o.export.export_size.join("×")} (${o.export.method})` : "")],
    ["스텝 · CFG · 샘플러", `${e.steps} · ${e.cfg} · ${e.sampler} / ${e.scheduler}`],
    ["시드", e.seed],
    ["입력 프롬프트(원문)", `<pre>${esc(e.prompt_original)}</pre>`],
    ["프롬프트 조합", (() => { const ci = (job.params || {}).compose_info; if (!ci) return "추가 프롬프트만"; return `고정: ${esc(ci.fixed || "-")} · 캐릭터: ${esc((ci.characters || []).join(", ") || "-")} · 씬: ${esc(ci.scene || "-")}${ci.escape_parens ? " · 괄호 글자 처리" : ""}` + (ci.notes || []).map((n) => `<br>${n.level === "warn" ? "⚠" : "ℹ"} ${esc(n.text)}`).join(""); })()],
    ["후보정", (() => { const d = e.detailer; if (!d) return "사용 안 함"; const o = d.opts || {};
      const ks = [o.face ? "얼굴" : "", o.hand ? "손" : ""].filter(Boolean).join("·");
      const det = (job.outputs || [])[0] && job.outputs[0].detailer;
      const sec = det && det.sec != null ? ` · ${det.sec}s` : "";
      const sk = det && (det.skipped || []).length ? ` · 건너뜀 ${det.skipped.length}(${[...new Set(det.skipped.map((x) => x.why))].join(", ")})` : "";
      return `${ks} · 세기 ${o.denoise} · 둘레 ${o.crop}배 — ${esc((d.summary || []).join(" / "))}${sec}${sk}`; })()],
    ["프롬프트 도우미", job.assist ? `${esc(job.assist.label)} (${job.assist.sec}s, ${esc(job.assist.llm)})` : "사용 안 함(원문 그대로)"],
    ["실제 전달 프롬프트", `<pre>${esc(e.prompt_effective)}</pre>`],
    ["네거티브", e.negative_used ? `<pre>${esc(e.negative_effective)}</pre>` : "적용 안 됨(CFG 1 또는 미지원)"],
    ["참조 이미지", (job.params.refs || []).length ? (job.params.refs || []).map((r, i) => `image${i + 1}`).join(", ") + (e.lora ? ` · LoRA ${Object.entries(e.lora).map(([k, v]) => k + "×" + v).join(", ")}` : "") : "없음"],
    ["LoRA", (() => { const u = e.user_loras; if (!u) return "없음";
      const ap = (u.applied || []).map((x) => `${esc(x.name)} ×${x.weight}`).join(", ") || "적용한 LoRA 없음";
      return ap + (u.notes || []).map((n) => `<br>⚠ ${esc(n)}`).join(""); })()],
    ["시간", `전체 ${t.total_sec}s · 모델 파일 읽기 ${t.loader_nodes_sec}s · 텍스트 인코딩 ${t.text_encode_sec}s · 확산 모델 GPU 적재(추정) ${t.diffusion_to_gpu_sec_est ?? "-"}s · 샘플링 ${t.sampling_sec_est ?? "-"}s (${t.steps_per_sec ?? "-"} step/s)` + (job.first_run ? " · 첫 실행" : " · 재실행")],
    ["최대 메모리", `VRAM ${gb(m.vram_used)} GB · RAM ${gb(m.ram_used)} GB · 커밋 ${gb(m.commit_total)}/${gb(m.commit_limit)} GB · 엔진 프로세스 ${gb(m.engine_private)} GB`],
    ["모델 전환", job.model_switch ? `${job.model_switch.from} → ${job.model_switch.to}, 해제 전 VRAM ${gb(job.model_switch.vram_before)}GB → 후 ${gb(job.model_switch.vram_after)}GB` : "-"],
    ["이미지 확인", (o.check ? (o.check.ok ? `정상 (평균 밝기 ${o.check.mean}, 표준편차 ${o.check.std})` : o.check.flags.join(", ")) : "-")
      + (o.alpha ? (o.alpha.kept_rgba ? ` · 투명 영역이 있어 RGBA 로 저장(알파 최소 ${o.alpha.alpha_min})` : ` · 모델이 낸 알파(${o.alpha.alpha_min}~${o.alpha.alpha_max})에 의도한 투명 영역이 없어 RGB 로 저장`) : "")],
    ["저장 위치", o.file ? esc(o.file) : "-"],
  ];
  $("infoBody").innerHTML = "<table>" + rows.map(([k, v]) => `<tr><td>${k}</td><td>${v ?? ""}</td></tr>`).join("") + "</table>";
  $("infoBox").hidden = false;
}
async function loadHistory() {
  try {
    const h = await api("/api/history?limit=60"); const g = $("histGrid"); g.innerHTML = "";
    const hr = $("histRestore"); hr.dataset.n = h.hidden_count || 0; hr.hidden = !h.hidden_count;
    hr.textContent = `숨긴 기록 ${h.hidden_count || 0}개 · 다시 보이기`;
    for (const it of h.items) {
      const d = document.createElement("div");
      if (it.status === "done" && it.outputs && it.outputs.length) {
        const o0 = it.outputs[0], cmark = { pick: "★ ", hold: "보류 · ", reject: "✕ " }[o0.curation] || "";
        d.className = "hitem"; d.innerHTML = `<img loading="lazy" src="/thumbs/${encodeURI(o0.rel_current || o0.rel)}" alt=""><span>${cmark}${CFG.families[it.params.family]?.label || ""} · ${it.params.seed}</span>`;
        d.onclick = () => { showJob({ ...it, status: "done" }); };
      } else {
        d.className = "hitem fail"; d.textContent = (it.status === "cancelled" ? "취소됨 · " : "실패 · ") + (CFG.families[it.params.family]?.label || "");
        d.title = it.error_ko || ""; d.onclick = () => showJob(it);
      }
      d.ondblclick = () => reloadSettings(it);
      d.title = (d.title ? d.title + "\n" : "") + "더블클릭: 이 설정 다시 불러오기";
      const x = document.createElement("button"); x.className = "hx"; x.type = "button"; x.textContent = "✕";
      x.title = "히스토리에서 숨기기 — 파일은 지우지 않고 이 앱에서만 안 보이게 합니다";
      x.onclick = async (e) => {
        e.stopPropagation();
        const st = ((it.outputs || [])[0] || {}).curation;
        if ((st === "pick" || st === "hold") && !(await askConfirm(`'${st === "pick" ? "★ 선별" : "보류"}' 로 표시한 이미지입니다. 숨기면 선별 갤러리에서도 안 보입니다(파일은 그대로, 히스토리 위 '다시 보이기' 로 되돌릴 수 있음). 숨길까요?`))) return;
        await api("/api/history/hide", { ids: [it.id], hidden: true }); d.remove(); loadHistory();
        if (!$("side-gallery").hidden) GALLERY.refresh();
      };
      d.appendChild(x);
      g.appendChild(d);
    }
  } catch (e) {}
}

async function init() {
  const r = await api("/api/config");
  CFG = r.config; TOKEN = r.token; PROFILES = r.profiles; MODEL_FILES = r.model_files || {};
  loadLocal();
  for (const k of Object.keys(CFG.families)) if (!S.per[k]) S.per[k] = defaultsFor(k);
  if (!CFG.families[S.family]) S.family = "anima";
  refs = cur().refs || [];
  const ps = $("profile"); ps.innerHTML = ""; for (const [k, v] of Object.entries(PROFILES)) ps.add(new Option(v, k));
  // 상단 막대 높이(창 폭에 따라 줄바꿈되어 달라짐)를 CSS 변수로 넘겨 라이브러리 패널 고정 위치를 맞춘다
  const top = document.querySelector(".top");
  const setTop = () => document.documentElement.style.setProperty("--toph", (top ? top.offsetHeight : 56) + "px");
  setTop(); if (top && window.ResizeObserver) new ResizeObserver(setTop).observe(top);
  bind(); await LIBUI.init(); LIBUI.ready = true; LORAUI.init(); $("queueList").addEventListener("click", queueAction); GALLERY.init(); if (window.UI) UI.init(); renderAll(); loadHistory(); poll(); setInterval(pollTick, 1000);
}
init().catch((e) => { document.body.insertAdjacentHTML("afterbegin", `<p style="color:#ff7b7b;padding:12px">초기화 실패: ${esc(e.message)}</p>`); });
