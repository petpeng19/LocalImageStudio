"use strict";
// 자동 검열: 가릴 자리(성기·유두)를 이 PC 의 검출 모델로 찾아 가린 사본('원본이름_검열.png')을 만든다. 원본은 그대로 둔다.
//  - 여러 장: 선별 갤러리 → 더보기 ▾ → '자동 검열…' (고른 이미지에 적용)
//  - 한 장: 크게 보기 → 흰색 검열 창의 '자동으로 찾아 칠하기' (찾은 자리를 칠해 주고, 빠진 곳은 붓으로 마무리)
// 검출 모델은 놓치는 그림이 있다. 프롬프트에 있는 부위를 못 찾은 그림은 저장하지 않고 '확인 필요'로 남긴다.
window.CENSORAUTO = (() => {
  const el = (id) => document.getElementById(id);
  const KEY = "lis_censor";
  const PARTS = ["pussy", "penis", "nipple_f"], NAME = { pussy: "여성 성기", penis: "남성 성기", nipple_f: "유두" };
  const METHODS = ["white", "black", "mosaic", "blur"], SHAPES = ["rect", "ellipse"];
  const CHUNK = 5000;   // 서버가 요청 한 번에 받는 장수. 그보다 많이 골랐으면 나눠 보낸다(한 번의 실행으로 이어진다)
  const P = { parts: ["pussy", "penis"], method: "white", shape: "rect", pad: 15, move: true, strict: true };
  try { const j = JSON.parse(localStorage.getItem(KEY) || "{}"); if (j && typeof j === "object") Object.assign(P, j); } catch (e) {}
  function clean() {
    P.parts = Array.isArray(P.parts) ? PARTS.filter((p) => P.parts.includes(p)) : ["pussy", "penis"];
    if (!METHODS.includes(P.method)) P.method = "white";
    if (!SHAPES.includes(P.shape)) P.shape = "rect";
    const n = Number(P.pad); P.pad = Number.isFinite(n) ? Math.max(0, Math.min(60, Math.round(n / 5) * 5)) : 15;
    P.move = P.move !== false; P.strict = P.strict !== false;
  }
  clean();
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(P)); } catch (e) {} };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const opts = () => ({ parts: P.parts.slice(), method: P.method, shape: P.shape, pad: P.pad / 100, move_status: P.move, strict: P.strict });
  const num = (n) => Number(n || 0).toLocaleString();
  const shown = () => !el("acModal").hidden;
  let rels = [], timer = null, watching = false, starting = false, lastCheck = [], lastToast = 0;
  const say = (t) => { el("acResult").textContent = t; };

  // 부위 체크칸은 두 곳(자동 검열 창·검열 창)에 있고 같은 설정을 쓴다
  const boxes = () => [...document.querySelectorAll("input[data-acpart]")];
  function paint() {
    for (const b of boxes()) b.checked = P.parts.includes(b.dataset.acpart);
    el("acMethod").value = P.method; el("acShape").value = P.shape;
    el("acPad").value = P.pad; el("acPadVal").textContent = P.pad + "%";
    el("acMove").checked = P.move; el("acStrict").checked = P.strict;
  }
  function buttons() {
    el("acStop").hidden = !watching;
    el("acGo").disabled = watching || starting || !rels.length;
    const pk = el("acPick");
    pk.hidden = watching || !lastCheck.length;
    pk.textContent = `확인 필요 ${num(lastCheck.length)}장 고르기`;
  }

  async function status() {
    try { return await api("/api/censor/auto/status"); }
    catch (e) { throw new Error("자동 검열은 앱을 한 번 다시 시작한 뒤에 쓸 수 있습니다 (지금 켜진 앱은 이전 버전으로 돌고 있어요)"); }
  }
  // 검출 모델이 없으면 물어보고 받는다(☰ → 이미지 모델 받기·지우기 와 같은 받기). 준비되면 상태를, 안 받으면 null 을 돌려준다.
  // note(글) 은 받는 동안의 진행을 보여 줄 곳(없으면 토스트)
  async function ready(note) {
    const tell = note || ((t) => toast(t, 1500));
    let st = await status();
    if (!st.runtime_ready) throw new Error("자동 검열 실행 패키지(onnxruntime)를 쓸 수 없습니다. 설치.bat 을 다시 실행해 주세요" + (st.runtime_error ? ` (${st.runtime_error})` : ""));
    if (st.model_ready) return st;
    if (!(await askConfirm("자동 검열은 가릴 자리를 찾는 검출 모델을 처음 한 번 이 PC 로 받아야 합니다. 받는 곳: Hugging Face 'deepghs/anime_censor_detection'(MIT 라이선스, 약 45MB), 저장 위치: models\\censor_detect. 이미지는 이 PC 안에서만 처리하고 밖으로 보내지 않습니다. 지금 받을까요?"))) return null;
    await api("/api/imgmodels/download", { items: [{ family: "censor", variant: "" }] });
    for (let i = 0; i < 900; i++) {
      await sleep(1000);
      st = await status();
      if (st.model_ready) { tell("자동 검열 모델 준비 완료."); return st; }
      const im = await api("/api/imgmodels/status").catch(() => null);
      const res = im && im.results && im.results["censor/"];
      const cur = im && im.current && im.current.family === "censor" ? im.current : null;
      const going = !!cur || !!(im && (im.queue || []).some((q) => q.family === "censor"));
      if (res && res.state !== "done" && !going) throw new Error("자동 검열 모델을 받지 못했습니다: " + (res.error || res.state));
      const pct = cur && cur.total ? ` ${Math.floor(100 * (cur.done || 0) / cur.total)}%` : "";
      tell(`자동 검열 모델 받는 중…${pct} (약 45MB)`);
    }
    throw new Error("자동 검열 모델 받기가 너무 오래 걸립니다. ☰ → 이미지 모델 받기·지우기 에서 확인하세요");
  }

  // ------------------------------------------------------------ 한 장: 검열 창이 부른다
  async function detect(rel) {
    if (!P.parts.length) throw new Error("가릴 부위를 하나 이상 고르세요");
    if (!(await ready())) return null;
    return api("/api/censor/detect", { rel, opts: opts() });
  }

  // ------------------------------------------------------------ 여러 장
  function open(list) {
    rels = (list || []).filter(Boolean);
    if (!rels.length && !watching && !lastCheck.length) return toast("자동 검열할 이미지를 먼저 고르세요 (전체는 Ctrl+A)");
    clean(); paint();
    el("acRedo").checked = false;
    el("acTarget").textContent = rels.length ? `고른 이미지 ${num(rels.length)}장에 적용합니다.` : "고른 이미지가 없습니다.";
    if (!watching && !starting) say("");
    buttons();
    el("acModal").hidden = false;
    if (!watching) resume();
  }
  function close() { el("acModal").hidden = true; }
  // 새로고침한 뒤에도 서버에서는 계속 돌고 있을 수 있다: 돌고 있으면 진행을 다시 보여 주고 멈출 수 있게 한다
  async function resume() {
    let st; try { st = await status(); } catch (e) { return; }
    if (st.run && st.run.busy && !watching) { watching = true; buttons(); poll(); }
  }
  async function go() {
    if (!P.parts.length) return say("가릴 부위를 하나 이상 고르세요.");
    if (watching || starting || !rels.length) return;
    const list = rels.slice(), o = opts(); o.redo = el("acRedo").checked;
    starting = true; buttons(); say("");
    try {
      if (!(await ready(say))) return;
      // 모델을 받는 동안 창을 닫았으면 알아서 시작하지 않는다(무엇을 돌리는지 안 보이는 채로 사본이 생기지 않게)
      if (!shown()) return toast("자동 검열 모델이 준비됐습니다 — '자동 검열…' 창에서 다시 시작하세요", 6000);
      let queued = 0, skipped = 0;
      for (let i = 0; i < list.length; i += CHUNK) {
        const r = await api("/api/censor/auto", { rels: list.slice(i, i + CHUNK), opts: o });
        queued += r.queued; skipped += r.skipped || 0;
        watching = true;
      }
      lastCheck = [];
      say(`${num(queued)}장을 넣었습니다…` + (skipped ? ` (이미 검열본이 있거나 검열본인 ${num(skipped)}장은 건너뜀)` : ""));
      poll();
    } catch (e) { say(e.message); if (watching) poll(); }
    finally { starting = false; buttons(); }
  }
  const line = (r) => `가림 ${num(r.done)}장 · 확인 필요 ${num(r.check)}장 · 검출 없음 ${num(r.none)}장`
    + (r.skip ? ` · 건너뜀 ${num(r.skip)}장` : "") + (r.failed ? ` · 실패 ${num(r.failed)}장` : "");
  function pick() {
    if (!window.GALLERY || !GALLERY.select || !lastCheck.length) return 0;
    const n = GALLERY.select(lastCheck);
    say(n ? `확인 필요 가운데 지금 목록에 보이는 ${num(n)}장을 골라 두었습니다. 크게 보기 → 흰색 검열 → '자동으로 찾아 칠하기' 뒤 붓으로 마무리하세요.`
      : "확인 필요 그림이 지금 목록에 없습니다 — 그 그림이 있는 씬(또는 '전체')을 연 뒤 다시 누르세요.");
    return n;
  }
  function poll() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      let st;
      try { st = await status(); } catch (e) { return poll(); }
      const r = st.run, n = r.done + r.check + r.none + r.failed;
      if (r.busy) {
        const t = `자동 검열 중 ${num(n)} / ${num(r.total)} — ${line(r)}`;
        say(t);
        // 창을 닫고 돌릴 때는 알림을 10초에 한 번만(0.7초마다 뜨면 화면을 계속 가린다)
        if (!shown() && Date.now() - lastToast > 10000) { lastToast = Date.now(); toast(t + " (더보기 → 자동 검열… 에서 멈출 수 있음)", 3000); }
        return poll();
      }
      watching = false;
      lastCheck = (r.check_rels || []).map((x) => x.rel);
      let t = (r.cancelled ? "멈췄습니다. " : "끝났습니다. ") + line(r) + ".";
      if (r.failed && r.errors.length) t += ` 실패 이유: ${r.errors[r.errors.length - 1].error}.`;
      if ((r.warns || []).length) t += ` 주의 ${num(r.warns.length)}건: ${r.warns[r.warns.length - 1].warn}.`;
      if (window.GALLERY) { try { await GALLERY.refresh(); } catch (e) {} }
      // 창을 보고 있을 때만 '확인 필요'를 바로 고른다. 창을 닫고 다른 일을 하는 중이면 고르던 선택을 바꾸지 않는다
      // (끝나는 순간 선택이 바뀌면 이어서 누른 S·X 가 엉뚱한 그림에 걸린다) — 창의 '확인 필요 N장 고르기' 로 고른다
      const picked = r.check && shown() && window.GALLERY && GALLERY.select ? GALLERY.select(lastCheck) : 0;
      if (r.check) {
        t += ` 확인 필요 ${num(r.check)}장은 프롬프트에 있는 부위를 못 찾았거나 검출이 애매해서 저장하지 않았습니다`
          + (picked ? ` — 지금 목록에 보이는 ${num(picked)}장을 골라 두었습니다.` : shown() ? "." : " — 더보기 → 자동 검열… 창의 '확인 필요 고르기' 로 고를 수 있습니다.")
          + " 크게 보기 → 흰색 검열 → '자동으로 찾아 칠하기' 뒤 붓으로 마무리하세요.";
      }
      if (r.none_nsfw) t += ` 검출 없음 가운데 ${num(r.none_nsfw)}장은 프롬프트에 노출 낱말이 있습니다(고른 부위가 안 보였거나 놓친 것) — 사본이 없으니 올리기 전에 직접 보세요.`;
      if (r.done) t += " 가린 사본도 빠진 곳이 없는지 훑어보세요.";
      say(t); buttons();
      if (!shown()) toast(t, 9000);
    }, 700);
  }
  async function stop() {
    try { await api("/api/censor/auto/cancel", {}); say("멈추는 중… (하던 한 장은 끝냅니다)"); }
    catch (e) { say(e.message); }
  }

  function bind() {
    for (const b of boxes()) b.onchange = () => {
      const p = b.dataset.acpart, on = b.checked;
      P.parts = PARTS.filter((x) => (x === p ? on : P.parts.includes(x)));
      save(); paint();
    };
    el("acMethod").onchange = () => { P.method = el("acMethod").value; clean(); save(); };
    el("acShape").onchange = () => { P.shape = el("acShape").value; clean(); save(); };
    el("acPad").oninput = () => { P.pad = Number(el("acPad").value); clean(); el("acPadVal").textContent = P.pad + "%"; save(); };
    el("acMove").onchange = () => { P.move = el("acMove").checked; save(); };
    el("acStrict").onchange = () => { P.strict = el("acStrict").checked; save(); };
    el("acGo").onclick = go; el("acStop").onclick = stop; el("acClose").onclick = close; el("acPick").onclick = pick;
    const m = el("galAutoCensor");
    if (m) m.onclick = () => { const mm = el("galMoreMenu"); if (mm) mm.hidden = true; open(window.GALLERY ? GALLERY.targets() : []); };
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || el("acModal").hidden) return;
      const ask = el("askModal"); if (ask && !ask.hidden) return;   // 위에 확인창이 떠 있으면 그 창의 키다
      e.preventDefault(); e.stopImmediatePropagation(); close();
    }, true);
    paint();
    setTimeout(resume, 1500);   // 새로고침 전에 돌리던 것이 있으면 이어서 지켜본다(이전 버전 서버면 조용히 넘어감)
  }
  bind();
  return { open, close, detect, opts, parts: () => P.parts.slice(), shape: () => P.shape, names: NAME };
})();
