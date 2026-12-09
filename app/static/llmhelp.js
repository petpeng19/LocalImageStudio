"use strict";
// LLM 도우미: ☰ → 'LLM 도우미' 또는 프롬프트 칸 바로 아래 오른쪽 ✨ 단추.
// 받아 둔 로컬 LLM 을 llama.cpp(llama-server)로 켜서 설명 → 프롬프트, 다듬기, NAI 정리, 자유 지시를 시킨다(서버: llm_run.py).
// 지시·결과는 이 PC 밖으로 나가지 않는다. 고른 모델·할 일은 localStorage 'lis_llmhelp' 에 둔다.
window.LLMHELP = (() => {
  const q = (id) => document.getElementById(id);
  const escH = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const MB = (b) => `${Math.round(b / 1024 ** 2).toLocaleString()} MB`;
  const FIELDS = [["prompt", "추가 프롬프트"], ["negative", "추가 네거티브"], ["fixedFront", "고정 프롬프트(앞)"], ["fixedBack", "고정 프롬프트(뒤)"],
    ["fixedNeg", "고정 네거티브"], ["charPrompt", "캐릭터 프롬프트"], ["charNeg", "캐릭터 네거티브"], ["scenePrompt", "씬 프롬프트"],
    ["sceneNeg", "씬 네거티브"], ["optPrompt", "옵션 프롬프트"], ["optNeg", "옵션 네거티브"], ["ipPrompt", "인페인트 프롬프트"], ["ipNeg", "인페인트 네거티브"]];
  const LBL = Object.fromEntries(FIELDS);
  const RT = "_runtime";
  const TASK = {
    ko2tag: { lbl: "설명 (한국어로 적어도 됩니다)", ph: "예: 비 오는 밤 골목, 우산을 쓴 은발 여자가 뒤돌아보며 웃는다. 네온 불빛" },
    refine: { lbl: "다듬을 프롬프트", ph: "'칸 내용 가져오기' 를 누르거나 붙여 넣으세요" },
    nai: { lbl: "NAI 프롬프트", ph: "NovelAI 에서 쓰던 프롬프트를 붙여 넣으세요 (1.2::태그:: · {태그} · artist: 그대로 넣어도 됩니다)" },
    free: { lbl: "대상 글 (없어도 됩니다)", ph: "지시할 대상 프롬프트·글 (비워 두면 지시만 보냅니다)" },
  };

  let P = { id: "", quant: "", task: "ko2tag", idle: null, float: true, build: "" };
  try { Object.assign(P, JSON.parse(localStorage.getItem("lis_llmhelp") || "{}")); } catch (e) {}
  const save = () => { try { localStorage.setItem("lis_llmhelp", JSON.stringify(P)); } catch (e) {} };

  let CAT = null, D = null, old = false, style = "tags", target = "prompt", lastField = "prompt";
  let sending = false, sendT0 = 0, pollT = null, tickT = null;
  const isOpen = () => !q("llmHelpModal").hidden;
  const visible = (el) => !!(el && el.offsetParent !== null && !el.disabled && !el.readOnly);
  const nctx = () => ([8192, 16384, 32768].includes(P.ctx) ? { n_ctx: P.ctx } : {});   // 고른 기억 길이(문맥)

  // ------------------------------------------------------------ 상태 읽기
  async function loadCat() {
    if (CAT) return CAT;
    try { CAT = await (await fetch("/static/llm_catalog.json", { cache: "no-store" })).json(); } catch (e) { CAT = { models: [] }; }
    return CAT;
  }
  async function refresh() {
    try {
      const r = await fetch("/api/llm/status", { cache: "no-store" });
      if (r.status === 404) { D = null; old = true; }
      else if (r.ok) { D = await r.json(); old = !D.run; }
    } catch (e) {}
    if (D && D.run && P.idle != null && D.run.idle_min !== P.idle && !refresh.idleSent) {   // 앱을 다시 켜면 서버 값이 기본(10분)으로 돌아가므로 맞춰 준다
      refresh.idleSent = true; api("/api/llm/run", { action: "idle", minutes: P.idle }).catch(() => {});
    }
    if (isOpen()) render();
    clearTimeout(pollT);
    if (isOpen()) {
      const fast = sending || (D && ((D.run && D.run.state === "starting") || (D.current && D.current.id === RT)));
      pollT = setTimeout(refresh, fast ? 1000 : 4000);
    }
  }
  const installed = () => (D ? D.files.filter((f) => f.installed && f.id !== RT) : []);
  const modelName = (id) => ((CAT && CAT.models.find((m) => m.id === id)) || {}).name || id;
  const rtReady = () => !!(D && D.runtime && Object.values(D.runtime.builds || {}).some((b) => b.installed));

  // ------------------------------------------------------------ 그리기
  function renderRt() {
    const box = q("lhRt");
    q("lhOld").hidden = !old;
    if (old || !D) { box.hidden = true; return; }
    const parts = [];
    if (!installed().length) {
      parts.push(`<div class="lhmsg"><span>아직 받은 LLM 모델이 없습니다. 먼저 모델을 받아 주세요.</span><button type="button" class="ghost small" data-a="models">모델 고르러 가기</button></div>`);
    }
    const rt = D.runtime || {};
    const c = D.current && D.current.id === RT ? D.current : null;
    const queued = (D.queue || []).find((k) => k.id === RT);
    if (c) {
      const b = (rt.builds || {})[c.quant] || {};
      const pct = c.total ? Math.min(100, c.done / c.total * 100) : 0;
      const txt = c.state === "extracting" ? "압축 푸는 중…" : c.state === "verifying" ? `파일 확인 중(sha256) ${c.step || ""} ${pct.toFixed(0)}%`
        : `받는 중 ${c.step || ""} · ${pct.toFixed(1)}% · ${MB(c.done)} / ${MB(c.total || 0)}${c.speed ? ` · ${(c.speed / 1024 ** 2).toFixed(1)} MB/s` : ""}`;
      parts.push(`<div class="lhmsg"><span>실행 프로그램 llama.cpp ${escH(rt.tag || "")} (${escH(b.name || c.quant)})</span></div>
        <div class="llmdl run"><div class="llmprog"><i style="width:${c.state === "extracting" ? 100 : pct}%"></i></div><span class="llmdltxt">${txt}</span>
        <button type="button" class="ghost small" data-a="rtcancel">취소</button></div>`);
    } else if (queued) {
      parts.push(`<div class="lhmsg"><span>실행 프로그램 받기가 차례를 기다리는 중입니다(모델 받기가 끝나면 시작).</span><button type="button" class="ghost small" data-a="rtcancel">빼기</button></div>`);
    } else if (!rtReady()) {
      const builds = rt.builds || {}, auto = rt.auto;
      const sel = P.build && builds[P.build] ? P.build : auto;
      const opts = Object.entries(builds).map(([k, b]) => `<option value="${k}"${k === sel ? " selected" : ""}>${escH(b.name)}${k === auto ? " · 이 PC 추천" : ""} · ${MB(b.size)}</option>`).join("");
      const g = rt.gpu && rt.gpu.name ? ` 그래픽카드: ${escH(rt.gpu.name)}.` : "";
      const res = Object.entries(D.results || {}).filter(([k]) => k.startsWith(RT + "/")).sort((a, b) => b[1].at - a[1].at)[0];
      const err = res && res[1].state === "error" ? `<p class="llmerr">받기 실패: ${escH(res[1].error)}</p>` : "";
      const part = (builds[sel] || {}).part ? ` (받아 둔 ${MB(builds[sel].part)} 에서 이어받기)` : "";
      parts.push(`<div class="lhmsg"><span>LLM 을 돌릴 실행 프로그램 <b>llama.cpp</b> 가 필요합니다(한 번만 받기).${g}</span></div>
        <div class="lhmsg"><select id="lhBuild" aria-label="실행 프로그램 판">${opts}</select><button type="button" class="primary small" data-a="rtget">실행 프로그램 받기</button><span class="hint">${escH((builds[sel] || {}).desc || "")}${part}</span></div>${err}`);
    }
    box.innerHTML = parts.join("");
    box.hidden = !parts.length;
  }

  function renderBar() {
    const sel = q("lhModel"), list = installed();
    const want = `${P.id}|${P.quant}`;
    const opts = list.map((f) => `<option value="${f.id}|${f.quant}">${escH(modelName(f.id))} · ${f.quant}</option>`).join("") || `<option value="">받은 모델 없음</option>`;
    if (sel.dataset.sig !== opts) { sel.innerHTML = opts; sel.dataset.sig = opts; }
    if (list.some((f) => `${f.id}|${f.quant}` === want)) sel.value = want;
    else if (list.length) { [P.id, P.quant] = sel.value.split("|"); save(); }
    sel.disabled = !list.length;
    const R = D && D.run, st = q("lhState"), pw = q("lhPower");
    let txt = "꺼짐", cls = "off";
    if (!R) { txt = old ? "앱 재시작 필요" : "상태 읽는 중"; }
    else if (R.state === "starting") { txt = `켜는 중… ${R.since ? Math.round(Date.now() / 1000 - R.since) : 0}초`; cls = "wait"; }
    else if (R.state === "ready") {
      const other = R.model && (R.model.id !== P.id || R.model.quant !== P.quant);
      txt = other ? `${modelName(R.model.id)} ${R.model.quant} 켜짐 (보낼 때 고른 모델로 바꿈)` : R.busy ? "켜짐 · 처리 중" :
        `켜짐${R.idle_left != null ? ` · ${Math.ceil(R.idle_left / 60)}분 뒤 자동 끄기` : ""}`;
      cls = "on";
    } else if (R.state === "error") { txt = `오류: ${R.detail}`; cls = "err"; }
    else if (R.detail) txt = `꺼짐 · ${R.detail}`;
    st.textContent = txt; st.className = "lhstate " + cls; st.title = txt;
    const on = R && (R.state === "starting" || R.state === "ready");
    pw.textContent = on ? "끄기" : "켜기";
    pw.title = on ? "LLM 을 꺼서 그래픽카드 메모리를 돌려줍니다" : "고른 모델을 미리 그래픽카드에 올려 둡니다";
    pw.disabled = !R || (!on && (!list.length || !rtReady()));
    const idle = q("lhIdle");
    if (R && document.activeElement !== idle) idle.value = String(R.idle_min);
    idle.disabled = !R;
    const cx = q("lhCtx");
    if (cx) {
      if (R && document.activeElement !== cx) cx.value = String(P.ctx || R.ctx_want || 16384);
      cx.disabled = !R || !R.ctx_choices;   // 앱을 다시 켜기 전(옛 서버)에는 못 바꾼다
    }
  }

  function renderTask() {
    for (const b of q("lhTask").querySelectorAll("button")) b.classList.toggle("on", b.dataset.v === P.task);
    for (const b of q("lhStyle").querySelectorAll("button")) b.classList.toggle("on", b.dataset.v === style);
    const t = TASK[P.task] || TASK.ko2tag;
    q("lhInLbl").textContent = t.lbl; q("lhIn").placeholder = t.ph;
    q("lhInstr").hidden = P.task !== "free";
  }

  function renderTarget() {
    const sel = q("lhTarget");
    const vis = FIELDS.filter(([id]) => id === target || id === "prompt" || visible(q(id)));
    const opts = vis.map(([id, l]) => `<option value="${id}">${escH(l)}</option>`).join("");
    if (sel.dataset.sig !== opts) { sel.innerHTML = opts; sel.dataset.sig = opts; }
    sel.value = target;
  }

  function renderSend() {
    const ready = D && D.run && installed().length && rtReady();
    q("lhSend").disabled = sending || !ready;
    q("lhSend").firstChild.textContent = sending ? "처리 중… " : "보내기 ";
    if (sending) {
      const R = D && D.run, s = Math.round((Date.now() - sendT0) / 1000);
      q("lhInfo").textContent = R && R.state === "starting" ? `모델을 그래픽카드에 올리는 중… ${s}초 (처음 한 번만 걸립니다)` : `LLM 이 쓰는 중… ${s}초`;
    }
  }

  function render() { renderRt(); renderBar(); renderTask(); renderTarget(); renderSend(); }

  // ------------------------------------------------------------ 동작
  async function getRuntime() {
    const rt = D.runtime || {}, k = (q("lhBuild") || {}).value || rt.auto, b = (rt.builds || {})[k];
    if (!b) return;
    P.build = k; save();
    const files = (CAT.runtime && CAT.runtime.builds[k] ? CAT.runtime.builds[k].files : []).map((f) => `· ${f.name} — ${MB(f.size)}`).join("\n");
    const ok = await askConfirm(`LLM 실행 프로그램 llama.cpp ${rt.tag} (${b.name}) 를 GitHub(github.com/ggml-org/llama.cpp 공식 릴리스)에서 받습니다.\n${files}\n합계 약 ${MB(b.size)}. 받은 뒤 sha256 을 확인하고 앱 폴더 llm_runtime 에 풉니다(라이선스 MIT).\n\n받는 동안에도 이미지 생성은 계속됩니다.`);
    if (!ok) return;
    try { await api("/api/llm/download", { items: [{ id: RT, quant: k }] }); toast("실행 프로그램 받기를 시작했습니다"); }
    catch (e) { toast(e.message); }
    refresh();
  }

  async function power() {
    const R = D && D.run; if (!R) return;
    const on = R.state === "starting" || R.state === "ready";
    try {
      if (on) await api("/api/llm/run", { action: "stop" });
      else await api("/api/llm/run", { action: "start", id: P.id, quant: P.quant, build: P.build || null, ...nctx() });
    } catch (e) { toast(e.message); }
    refresh();
  }

  function pull() {
    const el = q(target);
    if (!el) return;
    q("lhIn").value = el.value;
    q("lhIn").focus();
  }

  async function send() {
    if (sending || q("lhSend").disabled) return;
    let text = q("lhIn").value.trim();
    const ins = q("lhInstr").value.trim();
    if (P.task === "free" ? !ins : !text) { toast(P.task === "free" ? "지시 내용을 적어 주세요" : "바꿀 내용을 적어 주세요"); (P.task === "free" ? q("lhInstr") : q("lhIn")).focus(); return; }
    if (P.task === "nai" && window.NAI) text = NAI.convert(text).text;   // 문법(가중치·{}·artist:)은 규칙으로 먼저 바꾸고 나머지를 LLM 에게
    sending = true; sendT0 = Date.now();
    q("lhUnk").hidden = true;
    renderSend();
    clearInterval(tickT); tickT = setInterval(renderSend, 1000);
    setTimeout(refresh, 300);
    try {
      const r = await api("/api/llm/chat", { task: P.task, text, instruction: ins, style, id: P.id, quant: P.quant, build: P.build || null, ...nctx() });
      q("lhOut").value = r.text;
      q("lhInfo").textContent = `${r.sec < 1 ? "1초 안에 끝남" : r.sec + "초"}${r.tokens ? ` · ${r.tokens} 토큰` : ""}${r.finish === "length" ? " · 길이 제한에 걸려 끝이 잘렸을 수 있습니다" : ""}`;
      if (Array.isArray(r.tagfix) && r.tagfix.length) {   // 서버가 단부루 목록에 맞춰 고친 태그
        const t = r.tagfix.map((x) => `${x[0]} → ${x[1]}`).join(" · ");
        q("lhInfo").textContent += ` · 단부루 태그로 맞춤 ${r.tagfix.length}개: ${t.length > 160 ? t.slice(0, 160) + "…" : t}`;
        q("lhInfo").title = t;
      } else q("lhInfo").title = "";
      checkUnknown();
    } catch (e) {
      q("lhInfo").textContent = "";
      toast(e.message, 5000);
      q("lhInfo").textContent = e.message;
    } finally {
      sending = false; clearInterval(tickT);
      renderSend(); refresh();
    }
  }

  async function checkUnknown() {
    const box = q("lhUnk");
    box.hidden = true;
    if (style !== "tags" || !window.TAGAC || !TAGAC.has) return;
    await TAGAC.load();
    const bad = [];
    for (let p of q("lhOut").value.split(/\s*,\s*/)) {
      p = p.trim();
      if (!p || TAGAC.has(p)) continue;   // 원문 그대로 있으면 통과(이름 속 \( \) 포함)
      // 이스케이프되지 않은 바깥 괄호·끝의 :가중치만 벗겨서 다시 본다
      p = p.replace(/^(?:[({[](?!\\))+/, "").replace(/(?<!\\)[)}\]]+$/, "").replace(/:\s*-?[\d.]+$/, "").trim();
      if (!p || TAGAC.has(p)) continue;
      if (p.startsWith("@") || p.split(/\s+/).length > 5 || /[가-힣]/.test(p)) continue;
      const h = TAGAC.has(p);
      if (h === null) return;
      if (!h) bad.push(p);
    }
    if (bad.length) { box.textContent = `목록에 없는 태그 ${bad.length}개: ${bad.join(", ")}`; box.hidden = false; }
  }

  function put(mode) {
    const t = q("lhOut").value.trim();
    if (!t) { toast("넣을 결과가 없습니다"); return; }
    const el = q(target);
    if (!visible(el)) { toast(`'${LBL[target]}' 칸이 지금 화면에 없습니다. 그 칸이 있는 창을 열고 다시 누르세요`); return; }
    close();
    el.focus();
    if (mode === "replace") el.select(); else el.setSelectionRange(el.value.length, el.value.length);
    const pre = mode === "append" && el.value.trim() && !/[,\n]\s*$/.test(el.value) ? ", " : "";
    let ok = false;
    try { ok = document.execCommand("insertText", false, pre + t); } catch (e) {}
    if (!ok) { el.value = mode === "replace" ? t : el.value + pre + t; el.dispatchEvent(new Event("input", { bubbles: true })); }
    if (window.TAGAC && TAGAC.hush) TAGAC.hush();
    toast(`'${LBL[target]}' 칸에 ${mode === "replace" ? "바꿔 넣었습니다" : "붙였습니다"} (Ctrl+Z 로 되돌림)`);
  }

  // ------------------------------------------------------------ 열기·닫기
  async function open(field) {
    const am = q("appMenu"); if (am) am.hidden = true;
    target = field && LBL[field] ? field : (LBL[lastField] && visible(q(lastField)) ? lastField : "prompt");
    style = typeof S !== "undefined" && S.family && S.family !== "anima" ? "nl" : "tags";
    hideFb();
    await Promise.all([loadCat(), refresh()]);
    q("llmHelpModal").hidden = false;
    render();
    if ((P.task === "refine" || P.task === "nai") && !q("lhIn").value.trim()) pull();
    (P.task === "free" ? q("lhInstr") : q("lhIn")).focus();
    refresh();
  }
  function close() { q("llmHelpModal").hidden = true; clearTimeout(pollT); }

  // ------------------------------------------------------------ ✨ 단추 (포커스한 프롬프트 칸 바로 아래 오른쪽)
  let fb = null, fbFor = null;
  function hideFb() { if (fb) fb.hidden = true; fbFor = null; }
  function placeFb() {
    const el = fbFor && q(fbFor);
    if (!fb || !el || !P.float || !visible(el) || isOpen()) { if (fb) fb.hidden = true; return; }
    const r = (el.closest(".hlwrap") || el).getBoundingClientRect();
    if (r.bottom < 0 || r.top > innerHeight || r.width < 60) { fb.hidden = true; return; }
    fb.style.left = `${Math.round(r.right - 28)}px`;
    fb.style.top = `${Math.round(r.bottom + 2)}px`;   // 칸 바로 아래 오른쪽(칸 안의 글·스크롤바를 가리지 않게)
    fb.hidden = false;
  }
  function initFb() {
    fb = document.createElement("button");
    fb.type = "button"; fb.className = "lhfloat"; fb.hidden = true; fb.textContent = "✨";
    fb.title = "LLM 도우미 — 결과를 이 칸에 넣습니다";
    fb.setAttribute("aria-label", "LLM 도우미");
    document.body.appendChild(fb);
    fb.addEventListener("mousedown", (e) => e.preventDefault());   // 칸의 포커스를 뺏지 않는다
    fb.addEventListener("click", () => open(fbFor));
    document.addEventListener("focusin", (e) => {
      const t = e.target;
      if (t && t.tagName === "TEXTAREA" && LBL[t.id]) { lastField = t.id; fbFor = t.id; placeFb(); }
      else if (t !== fb) hideFb();
    });
    document.addEventListener("focusout", (e) => {
      if (e.target && e.target.id === fbFor) setTimeout(() => { if (document.activeElement !== q(fbFor) && document.activeElement !== fb) hideFb(); }, 120);
    });
    addEventListener("scroll", () => { if (fbFor) placeFb(); }, true);
    addEventListener("resize", () => { if (fbFor) placeFb(); });
    // 칸 크기가 바뀌어도(줄 수 자동 늘림 등) 따라간다
    document.addEventListener("input", (e) => { if (e.target && e.target.id === fbFor) placeFb(); });
  }

  function init() {
    if (!q("llmHelpModal")) return;
    q("btnLlmHelp").onclick = () => open();
    q("lhModel").onchange = (e) => { [P.id, P.quant] = e.target.value.split("|"); save(); renderBar(); };
    q("lhPower").onclick = power;
    if (q("lhCtx")) q("lhCtx").onchange = (e) => {
      P.ctx = Number(e.target.value); save();
      toast(D && D.run && (D.run.state === "ready" || D.run.state === "starting") && D.run.ctx !== P.ctx
        ? "기억 길이를 바꿨습니다. 다음에 LLM 을 쓸 때 모델을 다시 올려 적용합니다(약 10초)" : "기억 길이를 바꿨습니다");
    };
    q("lhIdle").onchange = async (e) => {
      P.idle = Number(e.target.value); save();
      try { await api("/api/llm/run", { action: "idle", minutes: P.idle }); } catch (err) { toast(err.message); }
      refresh();
    };
    for (const b of q("lhTask").querySelectorAll("button")) b.onclick = () => {
      P.task = b.dataset.v; save(); renderTask();
      if ((P.task === "refine" || P.task === "nai") && !q("lhIn").value.trim()) pull();
      (P.task === "free" ? q("lhInstr") : q("lhIn")).focus();
    };
    for (const b of q("lhStyle").querySelectorAll("button")) b.onclick = () => { style = b.dataset.v; renderTask(); checkUnknown(); };
    q("lhTarget").onchange = (e) => { target = e.target.value; };
    q("lhPull").onclick = pull;
    q("lhSend").onclick = send;
    for (const id of ["lhIn", "lhInstr"]) q(id).addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); } });
    // 이 창 안의 키는 뒤 창(인페인트·갤러리 등)의 단축키로 새지 않게 막는다. Esc 는 이 창만 닫는다
    q("llmHelpModal").addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !e.isComposing) { e.preventDefault(); close(); }
      e.stopPropagation();
    });
    q("lhReplace").onclick = () => put("replace");
    q("lhAppend").onclick = () => put("append");
    q("lhCopy").onclick = async () => {
      const t = q("lhOut").value; if (!t) return;
      try { await navigator.clipboard.writeText(t); toast("복사했습니다"); } catch (e) { q("lhOut").select(); document.execCommand("copy"); toast("복사했습니다"); }
    };
    q("lhOut").addEventListener("input", () => { clearTimeout(q("lhOut")._t); q("lhOut")._t = setTimeout(checkUnknown, 600); });
    q("lhRt").addEventListener("click", async (e) => {
      const b = e.target.closest("button[data-a]"); if (!b) return;
      if (b.dataset.a === "models") { close(); if (window.LLM) LLM.open(); }
      else if (b.dataset.a === "rtget") getRuntime();
      else if (b.dataset.a === "rtcancel") {
        try { await api("/api/llm/cancel", { id: RT }); } catch (err) { toast(err.message); }
        refresh();
      }
    });
    q("lhRt").addEventListener("change", (e) => { if (e.target.id === "lhBuild") { P.build = e.target.value; save(); renderRt(); } });
    q("lhFloat").checked = P.float !== false;
    q("lhFloat").onchange = (e) => { P.float = e.target.checked; save(); if (!P.float) hideFb(); };
    // 닫기(✕·Esc)는 ui.js 가 hidden 으로 처리 → 감시해서 폴링을 멈춘다
    new MutationObserver(() => { if (!isOpen()) clearTimeout(pollT); }).observe(q("llmHelpModal"), { attributes: true, attributeFilter: ["hidden"] });
    initFb();
  }
  init();
  return { open, refresh };
})();
