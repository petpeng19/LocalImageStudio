"use strict";
// 인페인트: 이미지 위에 다시 그릴 곳을 칠하고(마스크), 그 부분만 새로 생성한다.
// 마스크 밖은 서버가 저장할 때 원본 픽셀로 다시 합성하므로 그대로 남는다.
// 흰색 검열 모드: 칠한 곳을 순백색으로 덮어 새 이미지로 저장(생성 없음, 원본 파일은 그대로).
window.INPAINT = (() => {
  const el = (id) => document.getElementById(id);
  let item = null, mc = null, mctx = null, drawing = false, erasing = false, last = null, undo = [], tool = "brush", mode = "inpaint";
  const MASK_COLOR = "rgb(255, 64, 110)";

  function fit() {
    const img = el("ipImg"); if (!img.naturalWidth) return;
    const st = el("ipStage"), W = img.naturalWidth, H = img.naturalHeight;
    const s = Math.min((st.clientWidth - 24) / W, (st.clientHeight - 24) / H);
    const wrap = el("ipWrap"); wrap.style.width = Math.round(W * s) + "px"; wrap.style.height = Math.round(H * s) + "px";
    wrap.dataset.scale = s; cursorSize();
  }
  function size() { return Number(el("ipSize").value); }
  function cursorSize() {
    const s = Number(el("ipWrap").dataset.scale || 1), d = size() * s, c = el("ipCursor");
    c.style.width = c.style.height = d + "px";
  }
  function pos(e) {
    const r = mc.getBoundingClientRect();
    return { x: (e.clientX - r.left) / r.width * mc.width, y: (e.clientY - r.top) / r.height * mc.height };
  }
  function snapshot() { undo.push(mctx.getImageData(0, 0, mc.width, mc.height)); if (undo.length > 12) undo.shift(); }
  function stroke(a, b) {
    mctx.globalCompositeOperation = erasing ? "destination-out" : "source-over";
    mctx.strokeStyle = mctx.fillStyle = MASK_COLOR; mctx.lineWidth = size(); mctx.lineCap = mctx.lineJoin = "round";
    mctx.beginPath(); mctx.moveTo(a.x, a.y); mctx.lineTo(b.x, b.y); mctx.stroke();
    mctx.beginPath(); mctx.arc(b.x, b.y, size() / 2, 0, Math.PI * 2); mctx.fill();
  }
  // 손떨림 보정: 붓 끝이 커서를 살짝 늦게 따라오게 해(지수 평활) 손 흔들림을 걸러 낸다.
  // 세기 n(0~10)은 따라오는 시간 n×12ms. 시간 기준이라 마우스·펜의 보고 속도와 상관없이 같은 느낌이다.
  let sm = null;
  function stab() { return Number(el("ipStab").value) || 0; }
  function stabLabel() { const n = stab(); el("ipStabVal").textContent = n ? n : "끔"; }
  function feed(e) {
    const evs = typeof e.getCoalescedEvents === "function" ? e.getCoalescedEvents() : [];
    for (const ev of evs.length ? evs : [e]) {
      const p = pos(ev), n = stab();
      if (!n || !sm) { stroke(last, p); last = p; continue; }
      const t = ev.timeStamp || performance.now(), dt = Math.max(1, t - sm.t); sm.t = t;
      const a = 1 - Math.exp(-dt / (n * 12));
      sm.x += (p.x - sm.x) * a; sm.y += (p.y - sm.y) * a; sm.raw = p;
      const q = { x: sm.x, y: sm.y }; stroke(last, q); last = q;
    }
  }
  function setTool(t) { tool = t; el("ipBrush").classList.toggle("on", t === "brush"); el("ipEraser").classList.toggle("on", t === "eraser"); }
  function painted() {
    const d = mctx.getImageData(0, 0, mc.width, mc.height).data; let n = 0;
    for (let i = 3; i < d.length; i += 16) if (d[i] > 20) n++;
    return n * 4 / (mc.width * mc.height);
  }
  function maskBlob() {
    const W = mc.width, H = mc.height;
    const t = document.createElement("canvas"); t.width = W; t.height = H;
    const tc = t.getContext("2d"); tc.drawImage(mc, 0, 0); tc.globalCompositeOperation = "source-in"; tc.fillStyle = "#fff"; tc.fillRect(0, 0, W, H);
    const o = document.createElement("canvas"); o.width = W; o.height = H;
    const oc = o.getContext("2d"); oc.fillStyle = "#000"; oc.fillRect(0, 0, W, H);
    const f = Number(el("ipFeather").value); if (f > 0) oc.filter = `blur(${f}px)`;
    oc.drawImage(t, 0, 0); oc.filter = "none";
    // 흐림은 칠한 곳 바깥으로만 퍼지게: 칠한 곳 자체는 흐림 위에 다시 100%(흰색)로 덮는다.
    // (예전엔 흐림이 칠한 곳 가운데까지 묽게 만들어, 브러시가 작거나 흐림이 크면 거의 다시 그리지 않았다)
    if (f > 0) { oc.globalCompositeOperation = "lighten"; oc.drawImage(t, 0, 0); oc.globalCompositeOperation = "source-over"; }
    return new Promise((res) => o.toBlob(res, "image/png"));
  }

  function setMode(m) {
    mode = m === "censor" ? "censor" : "inpaint";
    el("inpaintModal").classList.toggle("censor", mode === "censor");
    el("ipModeInpaint").classList.toggle("on", mode === "inpaint"); el("ipModeCensor").classList.toggle("on", mode === "censor");
    el("ipErr").textContent = "";
  }
  function censorBlob() {
    const img = el("ipImg"), W = mc.width, H = mc.height;
    const t = document.createElement("canvas"); t.width = W; t.height = H;
    const tc = t.getContext("2d"); tc.drawImage(mc, 0, 0); tc.globalCompositeOperation = "source-in"; tc.fillStyle = "#fff"; tc.fillRect(0, 0, W, H);
    const o = document.createElement("canvas"); o.width = W; o.height = H;
    const oc = o.getContext("2d"); oc.drawImage(img, 0, 0, W, H);
    // 가장자리 반투명 픽셀도 흰색으로 꽉 채워 비침이 없게 두 번 덮는다
    oc.drawImage(t, 0, 0); oc.drawImage(t, 0, 0);
    return new Promise((res) => o.toBlob(res, "image/png"));
  }
  async function censorGo() {
    if (!item || !mc) return;
    el("ipErr").textContent = "";
    const area = painted();
    if (area < 0.0002) { el("ipErr").textContent = "검열할 곳을 먼저 흰색으로 칠하세요."; return; }
    const b = el("ipCensorGo"); b.disabled = true; b.textContent = "저장 중…";
    try {
      const blob = await censorBlob();
      const ur = await fetch("/api/upload", { method: "POST", headers: { "X-LIS-Token": TOKEN, "X-Filename": encodeURIComponent("censor.png") }, body: blob });
      const uj = await ur.json(); if (!ur.ok) throw new Error(uj.error || "업로드 실패");
      const r = await api("/api/censor", { rel: item.rel, upload: uj.id, move_status: el("ipCensorMove").checked });
      const ST = { pick: "★선별", hold: "보류", reject: "제외", none: "미분류" };
      toast(`검열본을 저장했습니다: ${r.rel.split("/").pop()}` + (r.status !== "none" ? ` · 검열본 ${ST[r.status] || r.status}, 원본 ${ST[r.orig_status] || r.orig_status}` : ""), 5000);
      close();
      if (window.GALLERY && GALLERY.refresh) GALLERY.refresh();
    } catch (e) { el("ipErr").textContent = e.message; }
    finally { b.disabled = false; b.textContent = "흰색으로 검열 저장"; }
  }

  // 자동으로 찾아 칠하기: 검출 모델이 찾은 자리(조금 넓힌 상자)를 칠한다. 저장은 사람이 확인하고 누른다
  async function autoFind() {
    if (!item || !mc || !window.CENSORAUTO) return;
    const b = el("ipAutoFind"), msg = el("ipAutoMsg");
    msg.textContent = ""; b.disabled = true; b.textContent = "찾는 중…";
    try {
      const rel = item.rel;
      const r = await CENSORAUTO.detect(rel);
      if (!r) return;
      // 찾는 동안(처음엔 모델을 받느라 오래 걸릴 수 있다) 창을 닫았거나 다른 그림을 열었으면 칠하지 않는다
      if (el("inpaintModal").hidden || !item || item.rel !== rel || r.rel !== rel) return;
      const sx = mc.width / r.size[0], sy = mc.height / r.size[1], cnt = {};
      if (r.boxes.length) {
        snapshot();
        mctx.globalCompositeOperation = "source-over"; mctx.fillStyle = MASK_COLOR;
        for (const bx of r.boxes) {
          const [x0, y0, x1, y1] = bx.grown;
          // 타원은 서버가 준 것(검출 상자를 다 덮는 크기)을 그대로 칠한다. 그림 밖으로 나간 부분은 캔버스가 잘라 낸다
          if (bx.ell) { mctx.beginPath(); mctx.ellipse(bx.ell[0] * sx, bx.ell[1] * sy, bx.ell[2] * sx, bx.ell[3] * sy, 0, 0, Math.PI * 2); mctx.fill(); }
          else mctx.fillRect(x0 * sx, y0 * sy, (x1 - x0) * sx, (y1 - y0) * sy);
          cnt[bx.name] = (cnt[bx.name] || 0) + 1;
        }
      }
      const found = Object.entries(cnt).map(([k, n]) => `${k} ${n}곳`).join(", ");
      const miss = (r.missing || []).map((m) => m.label).join("·");
      msg.textContent = (found ? `칠한 곳: ${found}.` : "고른 부위를 찾지 못했습니다.")
        + (miss ? ` 프롬프트에는 있는데 못 찾은 부위: ${miss} — 붓으로 직접 칠하세요.` : "")
        + ((r.unsure || []).length ? ` 노출 낱말이 없는 프롬프트라 잘못 잡았을 수 있습니다(${r.unsure.map((m) => m.label).join("·")}) — 엉뚱한 곳이면 되돌리기(Ctrl+Z).` : "")
        + " 빠진 곳이 없는지 보고 저장하세요.";
    } catch (e) { msg.textContent = e.message; }
    finally { b.disabled = false; b.textContent = "자동으로 찾아 칠하기"; }
  }

  function open(it, opts) {
    item = it;
    if (el("ipAutoMsg")) el("ipAutoMsg").textContent = "";
    setMode(opts && opts.censor ? "censor" : "inpaint");
    const F = CFG.families[it.family]; if (!F) return toast("모델 정보를 찾을 수 없습니다");
    el("inpaintModal").hidden = false; el("ipErr").textContent = "";
    el("ipInfo").textContent = `${F.label} · ${(F.variants[it.variant] || {}).label || it.variant} · ${(it.size || []).join("×")} · 원본 시드 ${it.seed ?? "-"}${it.scene ? " · 씬 " + it.scene : ""}`;
    const vs = el("ipVariant"); vs.innerHTML = "";
    for (const [k, v] of Object.entries(F.variants)) vs.add(new Option(v.label + (k === it.variant ? " (원본)" : ""), k));
    vs.value = F.variants[it.variant] ? it.variant : Object.keys(F.variants)[0];
    el("ipPrompt").value = it.prompt || ""; el("ipNeg").value = it.negative || "";
    el("ipRandom").checked = true; el("ipSeed").disabled = true; el("ipSeed").value = it.seed ?? "";
    updateNeg();
    const img = el("ipImg");
    img.onload = () => {
      mc = el("ipMask"); mc.width = img.naturalWidth; mc.height = img.naturalHeight;
      mctx = mc.getContext("2d", { willReadFrequently: true }); mctx.clearRect(0, 0, mc.width, mc.height); undo = [];
      fit();
    };
    img.src = "/outputs/" + encodeURI(it.path || it.rel) + "?t=" + Date.now();
    setTool("brush");
  }
  function close() { el("inpaintModal").hidden = true; }
  function updateNeg() {
    const F = CFG.families[item.family], v = F.variants[el("ipVariant").value] || {};
    const same = el("ipVariant").value === item.variant, cfg = same && item.cfg != null ? item.cfg : v.cfg;
    const on = cfg > 1;
    el("ipNeg").disabled = !on; el("ipNegLabel").textContent = on ? "네거티브" : "네거티브 (이 변형은 CFG 1 이라 쓰지 않음)";
  }
  async function go() {
    if (!item || !mc) return;
    el("ipErr").textContent = "";
    const area = painted();
    if (area < 0.0005) { el("ipErr").textContent = "다시 그릴 부분을 먼저 칠하세요."; return; }
    const F = CFG.families[item.family], vk = el("ipVariant").value, v = F.variants[vk], same = vk === item.variant;
    el("ipGo").disabled = true; el("ipGo").textContent = "올리는 중…";
    try {
      const up = await api("/api/upload_from_output", { rel: item.rel });
      const blob = await maskBlob();
      const mr = await fetch("/api/upload", { method: "POST", headers: { "X-LIS-Token": TOKEN, "X-Filename": encodeURIComponent("inpaint_mask.png") }, body: blob });
      const mj = await mr.json(); if (!mr.ok) throw new Error(mj.error || "마스크 업로드 실패");
      const body = {
        family: item.family, variant: vk, mode: "inpaint", prompt: el("ipPrompt").value, negative: el("ipNeg").value,
        steps: same && item.steps ? item.steps : v.steps, cfg: same && item.cfg != null ? item.cfg : v.cfg,
        sampler: same && item.sampler ? item.sampler : v.sampler, scheduler: same && item.scheduler ? item.scheduler : v.scheduler,
        width: up.width, height: up.height, denoise: Number(el("ipDenoise").value),
        random_seed: el("ipRandom").checked, seed: el("ipRandom").checked ? null : el("ipSeed").value,
        count: Number(el("ipCount").value) || 1, refs: [up.id], refs_info: [up], mask: mj.id,
        quality_prefix: false, prompt_assist: "none", inpaint_of: { rel: item.rel, job: item.job },
      };
      const r = await api("/api/generate", body);
      r.jobs.forEach((j) => watching.add(j.id));
      toast(`인페인트 ${r.jobs.length}장을 대기열에 넣었습니다(칠한 면적 ${(area * 100).toFixed(1)}%). 끝나면 선별 갤러리와 히스토리 맨 앞에 나옵니다.`, 5000);
    } catch (e) { el("ipErr").textContent = e.message; }
    finally { el("ipGo").disabled = false; el("ipGo").textContent = "인페인트 생성"; }
  }

  function bind() {
    const wrap = el("ipWrap"), cur = el("ipCursor");
    wrap.addEventListener("contextmenu", (e) => e.preventDefault());
    wrap.addEventListener("pointerdown", (e) => {
      if (!mc || (e.button !== 0 && e.button !== 2)) return;
      e.preventDefault(); wrap.setPointerCapture(e.pointerId);
      erasing = e.button === 2 || tool === "eraser"; drawing = true; snapshot();
      last = pos(e); sm = { x: last.x, y: last.y, t: e.timeStamp || performance.now(), raw: last }; stroke(last, last);
    });
    wrap.addEventListener("pointermove", (e) => {
      const r = wrap.getBoundingClientRect();
      cur.style.left = (e.clientX - r.left) + "px"; cur.style.top = (e.clientY - r.top) + "px"; cur.hidden = false;
      cur.classList.toggle("erase", tool === "eraser" || (drawing && erasing));
      if (!drawing) return;
      feed(e);
    });
    // 손을 떼면 늦게 따라오던 붓 끝을 실제로 멈춘 자리까지 이어 준다(선이 짧게 끊기지 않게)
    const end = () => { if (drawing && last && sm && sm.raw) stroke(last, sm.raw); drawing = false; last = null; sm = null; };
    wrap.addEventListener("pointerup", end); wrap.addEventListener("pointercancel", end);
    wrap.addEventListener("pointerleave", () => { cur.hidden = true; });
    wrap.addEventListener("wheel", (e) => {
      e.preventDefault(); const s = el("ipSize");
      s.value = Math.max(Number(s.min), Math.min(Number(s.max), size() * (e.deltaY < 0 ? 1.15 : 0.87)));
      el("ipSizeVal").textContent = Math.round(size()); cursorSize();
    }, { passive: false });
    el("ipSize").oninput = () => { el("ipSizeVal").textContent = size(); cursorSize(); };
    try { const v = localStorage.getItem("lis_ip_stab"); if (v !== null) el("ipStab").value = v; } catch (e) {}
    stabLabel();
    el("ipStab").oninput = () => { stabLabel(); try { localStorage.setItem("lis_ip_stab", el("ipStab").value); } catch (e) {} };
    el("ipFeather").oninput = () => { el("ipFeatherVal").textContent = el("ipFeather").value; };
    el("ipDenoise").oninput = () => { el("ipDenoiseVal").textContent = Number(el("ipDenoise").value).toFixed(2); };
    el("ipBrush").onclick = () => setTool("brush"); el("ipEraser").onclick = () => setTool("eraser");
    el("ipUndo").onclick = () => { const d = undo.pop(); if (d) mctx.putImageData(d, 0, 0); };
    el("ipClear").onclick = () => { if (!mc) return; snapshot(); mctx.clearRect(0, 0, mc.width, mc.height); };
    el("ipInvert").onclick = () => {
      if (!mc) return; snapshot();
      const t = document.createElement("canvas"); t.width = mc.width; t.height = mc.height; const tc = t.getContext("2d");
      tc.fillStyle = MASK_COLOR; tc.fillRect(0, 0, t.width, t.height); tc.globalCompositeOperation = "destination-out"; tc.drawImage(mc, 0, 0);
      mctx.globalCompositeOperation = "source-over"; mctx.clearRect(0, 0, mc.width, mc.height); mctx.drawImage(t, 0, 0);
    };
    el("ipShowMask").onchange = () => { el("ipMask").style.opacity = el("ipShowMask").checked ? "" : "0"; };
    el("ipVariant").onchange = updateNeg;
    el("ipRandom").onchange = () => { el("ipSeed").disabled = el("ipRandom").checked; };
    const cnt = el("ipCount"), clamp = (x) => Math.max(1, Math.min(8, Number(x) || 1));
    el("ipCountMinus").onclick = () => { cnt.value = clamp(Number(cnt.value) - 1); };
    el("ipCountPlus").onclick = () => { cnt.value = clamp(Number(cnt.value) + 1); };
    el("ipGo").onclick = go; el("ipClose").onclick = close;
    el("ipCensorGo").onclick = censorGo;
    if (el("ipAutoFind")) el("ipAutoFind").onclick = autoFind;
    el("ipModeInpaint").onclick = () => setMode("inpaint"); el("ipModeCensor").onclick = () => setMode("censor");
    window.addEventListener("resize", () => { if (!el("inpaintModal").hidden) fit(); });
    document.addEventListener("keydown", (e) => {
      if (el("inpaintModal").hidden) return;
      const lh = el("llmHelpModal"); if (lh && !lh.hidden) return;   // 위에 LLM 도우미가 열려 있으면 그 창의 키다
      const ae = document.activeElement;
      const tag = (ae && ae.tagName) || "";
      // 체크칸·슬라이더에 초점이 있을 때의 Ctrl+Z 는 글 되돌리기가 아니다 → 붓질 되돌리기
      const typing = tag === "TEXTAREA" || (tag === "INPUT" && !/^(checkbox|radio|range|button)$/.test(ae.type || ""));
      if ((e.ctrlKey || e.metaKey) && e.code === "KeyZ" && !typing) { e.preventDefault(); el("ipUndo").click(); }
      else if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); mode === "censor" ? censorGo() : go(); }
      else if (tag !== "TEXTAREA" && tag !== "INPUT" && (e.key === "[" || e.key === "]")) {
        const s = el("ipSize"); s.value = Math.max(4, Math.min(300, size() + (e.key === "]" ? 8 : -8))); el("ipSizeVal").textContent = size(); cursorSize();
      } else if (tag !== "TEXTAREA" && tag !== "INPUT" && e.code === "KeyE") setTool(tool === "eraser" ? "brush" : "eraser");
    });
  }
  return { open, close, go, censorGo, setMode, init: bind };
})();
