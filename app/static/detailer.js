"use strict";
// 얼굴·손 후보정(ADetailer·FaceDetailer 방식): 그림에서 얼굴(손)을 찾아 그 자리를 키워 같은 모델로 다시 그린 뒤 붙인다.
//  - 생성할 때: 생성 파라미터 → '후보정 (얼굴·손)' 을 켜면 한 장을 만든 뒤 바로 고친다(설정은 localStorage lis_detail)
//  - 이미 만든 그림: 선별 갤러리 → 더보기 ▾ → '얼굴·손 보정…' (그 그림을 만든 설정으로 '…_보정.png' 사본을 만든다)
// 찾기 모델(deepghs anime_face/hand_detection, 약 45MB 씩)은 처음 쓸 때 받는다. 찾기는 CPU, 다시 그리기는 생성 대기열(GPU).
window.DETAILUI = (() => {
  const el = (id) => document.getElementById(id);
  const KEY = "lis_detail";
  const P = { face: false, hand: false, denoise: 0.4, crop: 2.5, face_prompt: "", hand_prompt: "",
    gFace: true, gHand: false, move: true, prio: false };
  try { const j = JSON.parse(localStorage.getItem(KEY) || "{}"); if (j && typeof j === "object" && !Array.isArray(j)) Object.assign(P, j); } catch (e) {}
  const numIn = (v, lo, hi, d, step) => { const n = Number(v); if (!Number.isFinite(n)) return d; return Math.max(lo, Math.min(hi, Math.round(n / step) * step)); };
  function clean() {
    for (const k of ["face", "hand", "gHand", "prio"]) P[k] = P[k] === true;
    for (const k of ["gFace", "move"]) P[k] = P[k] !== false;
    P.denoise = Math.round(numIn(P.denoise, 0.1, 0.8, 0.4, 0.05) * 100) / 100;
    P.crop = numIn(P.crop, 1.5, 4, 2.5, 0.25);
    for (const k of ["face_prompt", "hand_prompt"]) P[k] = typeof P[k] === "string" ? P[k].slice(0, 600) : "";
  }
  clean();
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(P)); } catch (e) {} };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const num = (n) => Number(n || 0).toLocaleString();
  const summary = () => { try { if (window.UI && UI.updateSummary) UI.updateSummary(); } catch (e) {} };

  // ------------------------------------------------------------ 요청에 붙일 값
  function request() {
    if (!P.face && !P.hand) return null;
    return { face: P.face, hand: P.hand, denoise: P.denoise, crop: P.crop, face_prompt: P.face_prompt.trim(), hand_prompt: P.hand_prompt.trim() };
  }
  function label() {
    if (P.face && P.hand) return "얼굴·손 보정";
    return P.face ? "얼굴 보정" : P.hand ? "손 보정" : "";
  }

  // ------------------------------------------------------------ 모델 준비(없으면 물어보고 받는다)
  async function status() {
    try { return await api("/api/detail/status"); }
    catch (e) { throw new Error("얼굴·손 보정은 앱을 한 번 다시 시작한 뒤에 쓸 수 있습니다 (지금 켜진 앱은 이전 버전으로 돌고 있어요)"); }
  }
  let readying = null;
  function ready(tell) {
    if (!readying) readying = _ready(tell || ((t) => toast(t, 1500))).finally(() => { readying = null; });
    return readying;
  }
  async function _ready(tell) {
    let st = await status();
    if (st.runtime_error) throw new Error("얼굴·손 보정 실행 패키지(onnxruntime)를 쓸 수 없습니다. 설치.bat 을 다시 실행해 주세요 (" + st.runtime_error + ")");
    if (st.model_ready) return st;
    if (!(await askConfirm("얼굴·손 보정은 얼굴·손 자리를 찾는 검출 모델 2개를 처음 한 번 이 PC 로 받아야 합니다. 받는 곳: Hugging Face 'deepghs/anime_face_detection'(MIT)·'deepghs/anime_hand_detection'(OpenRAIL), 합쳐 약 90MB, 저장 위치: models\\detail_detect. 이미지는 이 PC 안에서만 처리하고 밖으로 보내지 않습니다. 지금 받을까요?"))) return null;
    await api("/api/imgmodels/download", { items: [{ family: "detailer", variant: "" }] });
    for (let i = 0; i < 900; i++) {
      await sleep(1000);
      st = await status();
      if (st.model_ready) { tell("얼굴·손 보정 모델 준비 완료."); return st; }
      const im = await api("/api/imgmodels/status").catch(() => null);
      const res = im && im.results && im.results["detailer/"];
      const cur = im && im.current && im.current.family === "detailer" ? im.current : null;
      const going = !!cur || !!(im && (im.queue || []).some((q) => q.family === "detailer"));
      if (res && res.state !== "done" && !going) throw new Error("얼굴·손 보정 모델을 받지 못했습니다: " + (res.error || res.state));
      const pct = cur && cur.total ? ` ${Math.floor(100 * (cur.done || 0) / cur.total)}%` : "";
      tell(`얼굴·손 보정 모델 받는 중…${pct} (약 90MB)`);
    }
    throw new Error("얼굴·손 보정 모델 받기가 너무 오래 걸립니다. ☰ → 이미지 모델 받기·지우기 에서 확인하세요");
  }

  // ------------------------------------------------------------ 생성 파라미터 칸
  function paint() {
    el("dtFace").checked = P.face; el("dtHand").checked = P.hand;
    el("dtDenoise").value = P.denoise; el("dtDenoiseVal").textContent = P.denoise.toFixed(2);
    el("dtCrop").value = P.crop; el("dtCropVal").textContent = P.crop + "배";
    el("dtFacePrompt").value = P.face_prompt; el("dtHandPrompt").value = P.hand_prompt;
    el("dtOpts").classList.toggle("dim", !P.face && !P.hand);
    el("dgFace").checked = P.gFace; el("dgHand").checked = P.gHand;
    el("dgDenoise").value = P.denoise; el("dgDenoiseVal").textContent = P.denoise.toFixed(2);
    el("dgMove").checked = P.move; el("dgPrio").checked = P.prio;
  }
  let note0 = null;
  async function toggle(kind, box) {
    P[kind] = box.checked; save(); paint(); summary();
    if (!box.checked) return;
    const n = el("dtNote"); if (note0 === null) note0 = n.textContent;
    try {
      const st = await ready((t) => { n.textContent = t; });
      if (!st) { P[kind] = false; save(); paint(); summary(); }
    } catch (e) { P[kind] = false; save(); paint(); summary(); toast(e.message, 6000); }
    finally { n.textContent = note0; }   // 받는 중… 같은 문구가 남지 않게 원래 안내로
  }

  // ------------------------------------------------------------ 선별 갤러리: 고른 그림 보정
  let rels = [], going = false;
  const say = (t) => { el("dtResult").textContent = t; };
  function open(list) {
    rels = (list || []).filter(Boolean);
    if (!rels.length) return toast("보정할 이미지를 먼저 고르세요 (전체는 Ctrl+A)");
    clean(); paint(); say("");
    el("dtTarget").textContent = `고른 이미지 ${num(rels.length)}장에 적용합니다.`;
    el("dtGo").disabled = false;
    el("dtModal").hidden = false;
  }
  function close() { el("dtModal").hidden = true; }
  async function go() {
    if (going || !rels.length) return;
    if (!P.gFace && !P.gHand) return say("얼굴과 손 가운데 하나 이상 고르세요.");
    going = true; el("dtGo").disabled = true; say("");
    try {
      if (!(await ready(say))) return;
      if (el("dtModal").hidden) return toast("얼굴·손 보정 모델이 준비됐습니다 — '얼굴·손 보정…' 창에서 다시 넣으세요", 6000);
      if (rels.length > 300 && !(await askConfirm(`${num(rels.length)}장을 보정 대기열에 넣습니다. 장마다 얼굴(손) 수만큼 다시 그려서 오래 걸립니다. 계속할까요?`))) return;
      const opts = { face: P.gFace, hand: P.gHand, denoise: P.denoise, crop: P.crop };   // 보정 프롬프트는 이 창에 없으니 그 그림의 프롬프트 그대로
      const r = await api("/api/detail", { rels, opts, move_status: P.move, priority: P.prio });
      let t = `${num(r.queued)}장을 생성 대기열에 넣었습니다. 끝나면 '…_보정.png' 가 원본과 같은 씬에 생깁니다.`;
      if (r.n_skipped) t += ` 건너뜀 ${num(r.n_skipped)}장(${[...new Set((r.skipped || []).map((x) => x.why))].join(", ")}).`;
      if (r.n_errors) t += ` 넣지 못함 ${num(r.n_errors)}장: ${(r.errors[0] || {}).error || ""}`;
      say(t);
      if (r.queued) toast(`얼굴·손 보정 ${num(r.queued)}장을 대기열에 넣었습니다`, 3000);
    } catch (e) { say(e.message); }
    finally { going = false; el("dtGo").disabled = false; }
  }

  function bind() {
    el("dtFace").onchange = () => toggle("face", el("dtFace"));
    el("dtHand").onchange = () => toggle("hand", el("dtHand"));
    el("dtDenoise").oninput = () => { P.denoise = Number(el("dtDenoise").value); clean(); save(); paint(); };
    el("dtCrop").oninput = () => { P.crop = Number(el("dtCrop").value); clean(); save(); paint(); };
    el("dtFacePrompt").oninput = () => { P.face_prompt = el("dtFacePrompt").value; clean(); save(); };
    el("dtHandPrompt").oninput = () => { P.hand_prompt = el("dtHandPrompt").value; clean(); save(); };
    el("dgFace").onchange = () => { P.gFace = el("dgFace").checked; save(); };
    el("dgHand").onchange = () => { P.gHand = el("dgHand").checked; save(); };
    el("dgDenoise").oninput = () => { P.denoise = Number(el("dgDenoise").value); clean(); save(); paint(); };
    el("dgMove").onchange = () => { P.move = el("dgMove").checked; save(); };
    el("dgPrio").onchange = () => { P.prio = el("dgPrio").checked; save(); };
    el("dtGo").onclick = go; el("dtClose").onclick = close;
    const m = el("galDetail");
    if (m) m.onclick = () => { const mm = el("galMoreMenu"); if (mm) mm.hidden = true; open(window.GALLERY ? GALLERY.targets() : []); };
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || el("dtModal").hidden) return;
      const ask = el("askModal"); if (ask && !ask.hidden) return;   // 위에 확인창이 떠 있으면 그 창의 키다
      e.preventDefault(); e.stopImmediatePropagation(); close();
    }, true);
    paint(); summary();
  }
  bind();
  return { request, label, open, ready };
})();
