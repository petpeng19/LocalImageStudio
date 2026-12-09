"use strict";
// 로컬 LLM 추가 다운로드 — 고르기 + 받기.
// 목록은 llm_catalog.json(서버 llm.py 와 같이 씀), 받기·진행·취소·지우기는 /api/llm/* (서버가 models/llm 에 받는다).
// 이 PC 의 VRAM·RAM 을 읽어 모델마다 '생성과 같이 쓸 수 있는지'를 색과 막대로 보여 준다.
window.LLM = (() => {
  const q = (id) => document.getElementById(id);
  const escH = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const GB = 1024 ** 3;
  const gbs = (b) => (b / GB).toFixed(1);

  const KIND = { abl: { label: "무검열", tip: "abliterated·Heretic 이라고 부르는 판. 원본 모델에서 '거부하는 방향'만 지운 판. 원래 실력을 거의 그대로 유지합니다." },
                 ft: { label: "무검열 파인튜닝", tip: "무검열 데이터로 다시 학습한 판. 말투·글쓰기 성향이 원본과 달라집니다." } };
  const FIT = {
    ok:    { cls: "ok",   icon: "✓", label: (rsv) => rsv > 0 ? "생성 중에도 사용" : "VRAM 에 다 들어감" },
    alone: { cls: "warn", icon: "◐", label: () => "생성 안 할 때만" },
    ram:   { cls: "slow", icon: "⇅", label: (rsv, m) => m.moe ? "RAM 나눠 쓰기 · 쓸 만함" : "RAM 나눠 쓰기 · 느림" },
    no:    { cls: "no",   icon: "✕", label: () => "이 PC 에는 너무 큼" },
  };
  const ORDER = { ok: 0, alone: 1, ram: 2, no: 3 };
  const QORDER = ["IQ3_M", "IQ4_XS", "Q4_K_M", "Q5_K_M", "Q6_K", "Q8_0"];

  let MODELS = [], QNOTE = {};
  let S = { sel: [], quant: {}, vram: "auto", ram: "auto", reserve: 9, view: "all", kind: "all" };
  try { Object.assign(S, JSON.parse(localStorage.getItem("lis_llm") || "{}")); } catch (e) {}
  const save = () => { try { localStorage.setItem("lis_llm", JSON.stringify(S)); } catch (e) {} };
  let det = { vram: null, ram: null };   // 자동 감지 값(GB)
  let D = null;                          // 서버 받기 상태(/api/llm/status). null = 서버가 아직 받기를 모름(재시작 전)

  const vramGB = () => S.vram === "auto" ? (det.vram ?? 8) : Number(S.vram);
  const ramGB = () => S.ram === "auto" ? (det.ram ?? 16) : Number(S.ram);
  const quantsOf = (m) => QORDER.filter((k) => m.files[k]);
  const sizeAt = (m, qn) => m.files[qn].size / GB;                     // 실제 파일 크기(GB)
  const needAt = (m, qn) => sizeAt(m, qn) + 0.5 + m.params * 0.035;     // 파일 + 문맥(약 8k 토큰) 여유
  // 양자화를 직접 고르지 않았으면: VRAM 에 혼자 들어가는 것 중 가장 좋은 것(Q4_K_M → IQ4_XS → IQ3_M), 다 안 들어가면 있는 것 중 Q4_K_M 쪽
  const autoQuant = (m) => ["Q4_K_M", "IQ4_XS", "IQ3_M"].find((qn) => m.files[qn] && needAt(m, qn) <= vramGB() - 0.8)
    || ["Q4_K_M", "IQ4_XS", "IQ3_M", ...QORDER].find((qn) => m.files[qn]);
  const quantOf = (m) => (m.files[S.quant[m.id]] ? S.quant[m.id] : autoQuant(m));
  const sizeOf = (m) => sizeAt(m, quantOf(m));
  const needOf = (m) => needAt(m, quantOf(m));
  const ramFree = () => Math.max(0, ramGB() - 10) * 0.8;   // 윈도·앱·엔진 몫을 빼고 LLM 에 내줄 수 있는 RAM
  function fitOf(m) {
    const T = vramGB(), rsv = Number(S.reserve), need = needOf(m);
    if (rsv > 0 && need <= T - rsv - 0.5) return "ok";
    if (need <= T - 0.8) return rsv > 0 ? "alone" : "ok";
    if (need <= (T - 0.8) + ramFree()) return "ram";
    return "no";
  }
  const speedOf = (m) => m.active <= 5 ? "아주 빠름" : m.active <= 9 ? "빠름" : m.active <= 15 ? "보통" : "느린 편";
  // 추천: 가장 좋은 적합도 안에서 가장 큰 모델 1개
  function recommended() {
    let best = null;
    for (const m of MODELS) {
      const f = ORDER[fitOf(m)];
      if (f > 1) continue;
      if (!best || f < best.f || (f === best.f && m.params > best.m.params)) best = { m, f };
    }
    return best && best.m.id;
  }

  // ------------------------------------------------------------ 받기 상태
  const fileOf = (id, qn) => D && D.files.find((f) => f.id === id && f.quant === qn);
  const isInstalled = (id, qn) => !!(fileOf(id, qn) || {}).installed;
  const installedQuants = (id) => (D ? D.files.filter((f) => f.id === id && f.installed).map((f) => f.quant) : []);
  const isCur = (id, qn) => D && D.current && D.current.id === id && (qn == null || D.current.quant === qn);
  const isQueued = (id, qn) => D && D.queue.some((k) => k.id === id && (qn == null || k.quant === qn));
  const busy = () => !!(D && (D.current || D.queue.length));
  const partOf = (id, qn) => ((fileOf(id, qn) || {}).installed ? 0 : (fileOf(id, qn) || {}).part || 0);   // 받아 둔 .part 크기(바이트)
  const curText = (c) => {
    const pct = c.total ? Math.min(100, c.done / c.total * 100) : 0;
    return { pct, text: c.state === "verifying" ? `${c.quant} 확인 중(sha256) ${pct.toFixed(0)}%`
      : `받는 중 ${c.quant} · ${pct.toFixed(1)}% · ${gbs(c.done)}/${gbs(c.total || 0)} GB${c.speed ? ` · ${(c.speed / 1024 ** 2).toFixed(1)} MB/s` : ""}` };
  };
  // 줄 아래에 보여 줄 받기 상태. key 가 같으면 1초 갱신 때 글자·막대만 바꾸고 버튼은 그대로 둔다
  function dlLine(m) {
    if (!D) return { key: "", html: "" };
    const btn = (act, qn, txt, tip) => `<button type="button" class="ghost small llmact" data-act="${act}" data-q="${qn || ""}" title="${escH(tip)}">${txt}</button>`;
    if (isCur(m.id)) {
      const c = D.current, t = curText(c);
      return { key: `run:${c.quant}`, html: `<div class="llmdl run" data-k="run:${c.quant}"><div class="llmprog"><i style="width:${t.pct}%"></i></div><span class="llmdltxt">${t.text}</span>${btn("cancel", c.quant, "취소", "받기를 멈춥니다. 받던 부분은 남겨 두어 다음에 이어받습니다")}</div>` };
    }
    const bits = [], keys = [];
    const qd = D.queue.filter((k) => k.id === m.id).map((k) => k.quant);
    if (qd.length) { bits.push(`<span>차례 기다리는 중 (${qd.join(", ")})</span>`, btn("cancel", "", "빼기", "대기열에서 뺍니다")); keys.push("q" + qd.join()); }
    const got = installedQuants(m.id);
    // 받은 것: 양자화마다 휴지통 버튼
    for (const qn of got) { bits.push(`<span class="llmgot">✓ ${qn} 받음</span>`, btn("remove", qn, "휴지통으로", `${qn} 파일을 Windows 휴지통으로 보냅니다(되살릴 수 있음)`)); keys.push("g" + qn); }
    // 받다 멈춘 것: 지금 고른 양자화가 아니어도 보여 준다
    for (const f of (D.files || []).filter((x) => x.id === m.id && !x.installed && x.part && !qd.includes(x.quant))) {
      bits.push(`<span>${f.quant} ${(f.part / f.size * 100).toFixed(0)}% 받다 멈춤 · ${f.quant} 로 두고 받기를 누르면 이어받음</span>`,
        btn("remove", f.quant, "부분 파일 지우기", `받아 둔 ${gbs(f.part)} GB 를 휴지통으로 보냅니다. 다시 받으면 처음부터 받습니다`));
      keys.push("p" + f.quant + Math.floor(f.part / f.size * 100));
    }
    for (const [k, r] of Object.entries(D.results || {})) {
      const [id, qn] = k.split("/");
      if (id !== m.id || qd.includes(qn)) continue;
      if (r.state === "error") { bits.push(`<span class="llmerr">${qn} 받기 실패: ${escH(r.error)}</span>`); keys.push("e" + k + r.at); }
      else if (r.state === "cancelled" && !partOf(id, qn)) { bits.push(`<span>${qn} 받기를 취소했습니다</span>`); keys.push("c" + k); }
    }
    const key = keys.join("|");
    return { key, html: bits.length ? `<div class="llmdl" data-k="${escH(key)}">${bits.join("")}</div>` : "" };
  }

  function renderPc() {
    const v = (x) => x == null ? "감지 못 함" : `${x.toFixed(0)} GB`;
    const opts = (cur, list, autoTxt) => [`<option value="auto"${cur === "auto" ? " selected" : ""}>${autoTxt}</option>`]
      .concat(list.map((n) => `<option value="${n}"${String(cur) === String(n) ? " selected" : ""}>${n} GB</option>`)).join("");
    q("llmPc").innerHTML = `
      <label class="pf">GPU VRAM <select id="llmVram">${opts(S.vram, [4, 6, 8, 10, 12, 16, 20, 24, 32, 48], "자동 · " + v(det.vram))}</select></label>
      <label class="pf">시스템 RAM <select id="llmRam">${opts(S.ram, [8, 16, 32, 64, 128], "자동 · " + v(det.ram))}</select></label>
      <label class="pf" title="이미지 생성 모델이 쓰는 VRAM 을 빼고 남는 자리에 LLM 이 들어가는지 봅니다">이미지 생성과 같이 쓰기
        <select id="llmReserve">${[[0, "같이 안 씀"], [6, "생성용 6 GB"], [9, "생성용 9 GB · Anima"], [12, "생성용 12 GB · 큰 모델"]]
          .map(([n, t]) => `<option value="${n}"${Number(S.reserve) === n ? " selected" : ""}>${t}</option>`).join("")}</select></label>
      ${Number(S.reserve) >= vramGB() - 0.5 ? `<p class="llmwarn">생성용으로 남길 VRAM(${S.reserve} GB)이 GPU 전체(${vramGB().toFixed(0)} GB)와 같거나 커서, 생성과 같이 쓸 수 있는 모델이 없습니다. '같이 안 씀'으로 바꾸면 생성하지 않을 때 쓸 모델을 볼 수 있습니다.</p>` : ""}`;
    q("llmVram").onchange = (e) => { S.vram = e.target.value; save(); render(); };
    q("llmRam").onchange = (e) => { S.ram = e.target.value; save(); render(); };
    q("llmReserve").onchange = (e) => { S.reserve = Number(e.target.value); save(); render(); };
  }

  function renderList() {
    if (!MODELS.length) { q("llmList").innerHTML = `<p class="hint emptygrid">모델 목록(llm_catalog.json)을 읽지 못했습니다. 새로고침(F5) 해 보세요.</p>`; return; }
    const T = vramGB(), rsv = Number(S.reserve), rec = recommended();
    const rows = MODELS.filter((m) => (S.kind === "all" || m.kind === S.kind) && (S.view === "all" || fitOf(m) !== "no"));
    q("llmList").innerHTML = rows.length ? rows.map((m) => {
      const fit = fitOf(m), F = FIT[fit], sel = S.sel.includes(m.id), qn = quantOf(m);
      // 막대 눈금: VRAM 전체, 넘치면 (생성용 + LLM) 전체. 넘친 경우 VRAM 끝을 세로 금으로 표시
      const scale = Math.max(T, rsv + needOf(m)), over = rsv + needOf(m) > T;
      const rsvPct = rsv / scale * 100, needPct = needOf(m) / scale * 100, limPct = T / scale * 100;
      const got = installedQuants(m.id);
      return `<div class="llmrow fit-${F.cls}${sel ? " sel" : ""}${m.id === rec ? " rec" : ""}${got.length ? " got" : ""}" data-id="${m.id}">
        <input type="checkbox" class="llmck"${sel ? " checked" : ""} aria-label="${escH(m.name)} 고르기">
        <div class="llmmain">
          <div class="llmname"><b>${escH(m.name)}</b>${m.id === rec ? '<span class="llmbadge rec">이 PC 추천</span>' : ""}
            <span class="llmbadge k-${m.kind}" title="${escH(KIND[m.kind].tip)}">${KIND[m.kind].label}</span>${m.moe ? '<span class="llmbadge moe" title="여러 전문가 중 일부만 골라 쓰는 구조. 크기에 비해 빠릅니다">MoE</span>' : ""}</div>
          <div class="llmdesc">${escH(m.desc)}</div>
          <div class="llmmeta"><span>${m.params}B${m.moe ? ` (한 번에 ${m.active}B)` : ""}</span><span>${speedOf(m)}</span><span class="llmsrc" title="${escH(m.repo)} · 라이선스 ${escH(m.license)}">${escH(m.by)}</span>${m.use.map((u) => `<span class="llmuse">${escH(u)}</span>`).join("")}</div>
        </div>
        <div class="llmq"><select class="llmquant" aria-label="양자화" title="${escH(QNOTE[qn] || "")}${S.quant[m.id] ? "" : " (자동으로 고름)"}">${quantsOf(m).map((k) => `<option${k === qn ? " selected" : ""}>${k}${isInstalled(m.id, k) ? " ✓" : ""}</option>`).join("")}</select>
          <span class="llmsize">${sizeOf(m).toFixed(1)} GB</span></div>
        <div class="llmfit">
          <span class="llmpill"><span class="fi" aria-hidden="true">${F.icon}</span> ${F.label(rsv, m)}</span>
          <div class="llmvbar${over ? " over" : ""}" title="VRAM ${T} GB 중 ${rsv ? `생성용 ${rsv} GB + ` : ""}이 모델 약 ${needOf(m).toFixed(1)} GB${over ? " (VRAM 을 넘음)" : ""}"><i class="rsv" style="width:${rsvPct}%"></i><i class="need" style="width:${needPct}%"></i>${over ? `<b class="lim" style="left:${limPct}%"></b>` : ""}</div>
          <span class="llmneed">필요 VRAM 약 ${needOf(m).toFixed(1)} GB</span>
        </div>
        ${dlLine(m).html}
      </div>`;
    }).join("") : `<p class="hint emptygrid">조건에 맞는 모델이 없습니다. '전체'로 바꾸거나 위의 VRAM·같이 쓰기 설정을 바꿔 보세요.</p>`;
    for (const r of q("llmList").querySelectorAll(".llmrow")) {
      const id = r.dataset.id, ck = r.querySelector(".llmck");
      // 고르기는 목록을 다시 그리지 않고 그 줄만 바꾼다(초점이 체크박스에 그대로 남게)
      r.addEventListener("click", (e) => {
        if (e.target.closest("select, button")) return;
        const on = e.target === ck ? ck.checked : !S.sel.includes(id);
        S.sel = S.sel.filter((x) => x !== id); if (on) S.sel.push(id);
        ck.checked = on; r.classList.toggle("sel", on);
        if (e.target !== ck) ck.focus();
        save(); renderFoot();
      });
      r.querySelector(".llmquant").onchange = (e) => { S.quant[id] = e.target.value.replace(/ ✓$/, ""); save(); render(); };
    }
  }

  const leftOf = (m) => sizeOf(m) - partOf(m.id, quantOf(m)) / GB;   // 새로 받을 양(GB) = 파일 - 받아 둔 부분
  // 받을 것: 고른 모델 중 지금 양자화가 아직 없고 대기·받는 중도 아닌 것
  const toGet = () => MODELS.filter((m) => S.sel.includes(m.id) && !isInstalled(m.id, quantOf(m)) && !isCur(m.id, quantOf(m)) && !isQueued(m.id, quantOf(m)));

  function renderFoot() {
    const sel = MODELS.filter((m) => S.sel.includes(m.id)), get = toGet();
    const tot = get.reduce((a, m) => a + leftOf(m), 0);
    const hid = sel.filter((m) => !q("llmList").querySelector(`.llmrow[data-id="${m.id}"]`)).length;
    let msg = sel.length ? `${sel.length}개 선택${hid ? ` (${hid}개는 지금 필터에 가려짐)` : ""}` : "받을 모델을 고르세요 (여러 개 가능)";
    if (sel.length && D) msg += get.length ? ` · 새로 받을 크기 약 ${tot.toFixed(1)} GB` : " · 고른 것은 모두 받았거나 받는 중";
    if (D && D.free != null) msg += ` · 디스크 여유 ${gbs(D.free)} GB`;
    q("llmSum").textContent = msg;
    q("llmClear").disabled = !sel.length;
    const go = q("llmGo");
    if (!D) { go.disabled = true; go.textContent = "받기 (앱 재시작 필요)"; go.title = "받기 기능은 앱을 다시 켜면 켜집니다(생성 대기열이 끝난 뒤 ☰ → 앱 종료 → 실행.bat)"; }
    else { go.disabled = !get.length; go.textContent = get.length ? `받기 (${get.length}개)` : "받기"; go.title = "고른 모델을 Hugging Face 에서 models\\llm 폴더로 받습니다"; }
    q("llmCancelAll").hidden = !busy();
    q("llmNote").hidden = !!D;
    for (const b of q("llmView").querySelectorAll("button")) b.classList.toggle("on", b.dataset.v === S.view);
    for (const b of q("llmKind").querySelectorAll("button")) b.classList.toggle("on", b.dataset.v === S.kind);
  }

  // 다시 그려도 초점을 같은 칸(id 가 있는 칸, 또는 같은 줄의 같은 종류 칸)에 돌려놓는다
  function render() {
    const a = document.activeElement, box = q("llmModal");
    let key = null;
    if (a && box.contains(a)) key = a.id ? { id: a.id } : { row: a.closest(".llmrow")?.dataset.id, cls: a.className, act: a.dataset && a.dataset.act };
    renderPc(); renderList(); renderFoot();
    fullSig = sigOf();
    q("llmStale").hidden = !stale;
    if (!key) return;
    let t = key.id ? q(key.id) : null;
    if (!t && key.row) {
      const row = box.querySelector(`.llmrow[data-id="${key.row}"]`);
      t = row && (key.act ? row.querySelector(`.llmact[data-act="${key.act}"]`) : row.querySelector(`.${String(key.cls).split(" ").find((c) => c.startsWith("llm")) || "llmck"}`));
      if (!t && row) t = row.querySelector(".llmck");
    }
    if (t) t.focus();
  }

  // ------------------------------------------------------------ 서버와 주고받기
  async function act(what, id, qn) {
    try {
      if (what === "cancel") await api("/api/llm/cancel", qn ? { id, quant: qn } : { id });
      else if (what === "remove") {
        const m = MODELS.find((x) => x.id === id);
        const pb = partOf(id, qn);
        if (!(await askConfirm(pb ? `${m.name} ${qn} 를 받다 만 파일(${gbs(pb)} GB)을 휴지통으로 보낼까요?\n다시 받으면 처음부터 받습니다.`
          : `${m.name} ${qn} 파일을 Windows 휴지통으로 보낼까요?\n휴지통에서 되살릴 수 있습니다.`))) return refocus();
        await api("/api/llm/remove", { id, quant: qn });
        toast("휴지통으로 보냈습니다");
      }
    } catch (e) { toast(e.message); }
    await refresh();
    refocus();
  }
  // 확인 창이 닫힌 뒤 초점을 창 안으로 돌려놓는다
  function refocus() {
    const box = q("llmModal");
    if (!box.hidden && !box.contains(document.activeElement)) (q("llmGo").disabled ? q("llmClear") : q("llmGo")).focus();
  }

  async function go() {
    const get = toGet(); if (!get.length) return;
    const tot = get.reduce((a, m) => a + leftOf(m), 0);
    const lines = get.map((m) => { const pb = partOf(m.id, quantOf(m));
      return `· ${m.name} ${quantOf(m)} — ${sizeOf(m).toFixed(1)} GB${pb ? ` (받아 둔 ${gbs(pb)} GB 에서 이어받기)` : ""}\n   ${m.repo}`; }).join("\n");
    const free = D && D.free != null ? `\n디스크 여유: ${gbs(D.free)} GB` : "";
    if (!(await askConfirm(`다음 모델을 Hugging Face 에서 받습니다(새로 받을 양 약 ${tot.toFixed(1)} GB).\n${lines}${free}\n\n받는 동안에도 이미지 생성은 계속됩니다. 창을 닫아도 뒤에서 받습니다.`))) return refocus();
    try {
      const r = await api("/api/llm/download", { items: get.map((m) => ({ id: m.id, quant: quantOf(m) })) });
      toast(r.added.length ? `${r.added.length}개 받기를 시작했습니다` : "새로 받을 것이 없습니다");
    } catch (e) { toast(e.message); }
    await refresh();
    refocus();
  }

  let pollT = null;
  let stale = 0;      // 상태 읽기가 연달아 실패한 횟수(서버가 잠깐 바쁠 때 등)
  let fullSig = null; // 받은 파일 목록이 바뀌면(✓ 표시·양자화 칸) 목록 전체를 다시 그린다
  const sigOf = () => (D ? D.files.filter((f) => f.installed).map((f) => f.id + "/" + f.quant).join() : "none");
  async function refresh() {
    try {
      const r = await fetch("/api/llm/status", { cache: "no-store" });
      if (r.status === 404) { D = null; stale = 0; }          // 재시작 전 서버: 받기 기능이 아직 없음
      else if (!r.ok) throw new Error(String(r.status));
      else { D = await r.json(); stale = 0; }
    } catch (e) { stale++; }                                   // 잠깐 실패: 마지막 상태를 그대로 두고 다시 시도
    const open = !q("llmModal").hidden;
    if (open) { if (sigOf() !== fullSig) render(); else live(); }
    clearTimeout(pollT);
    // 창이 열려 있으면 받는 중 1초, 아니면 5초마다. 창이 닫혀도 받는 중이면 10초마다(메뉴 표시용). 실패하면 3초 뒤 다시
    if (stale) pollT = setTimeout(refresh, 3000);
    else if (D && (open || busy())) pollT = setTimeout(refresh, open ? (busy() ? 1000 : 5000) : 10000);
    markMenu();
  }
  // 1초 갱신: 줄 전체를 다시 만들지 않고 받기 상태 줄과 아래 요약만 바꾼다(열어 둔 select·누르는 버튼이 끊기지 않게)
  function live() {
    for (const r of q("llmList").querySelectorAll(".llmrow")) {
      const m = MODELS.find((x) => x.id === r.dataset.id); if (!m) continue;
      const nw = dlLine(m), old = r.querySelector(".llmdl");
      if (old && nw.html && old.dataset.k === nw.key) {
        if (D.current && nw.key.startsWith("run:")) {
          const t = curText(D.current);
          old.querySelector(".llmprog i").style.width = t.pct + "%";
          old.querySelector(".llmdltxt").textContent = t.text;
        }
        continue;
      }
      const hadFocus = old && old.contains(document.activeElement) ? document.activeElement.dataset.act : null;
      if (old) old.remove();
      if (nw.html) r.insertAdjacentHTML("beforeend", nw.html);
      if (hadFocus) (r.querySelector(`.llmact[data-act="${hadFocus}"]`) || r.querySelector(".llmck")).focus();
    }
    renderFoot();
    q("llmStale").hidden = !stale;
  }
  function markMenu() {
    const b = q("btnLlm"); if (!b) return;
    const c = D && D.current;
    b.textContent = !c ? "로컬 LLM 추가 다운로드"
      : c.id === "_runtime" ? `LLM 실행 프로그램 ${c.state === "extracting" ? "푸는 중" : c.state === "verifying" ? "확인 중" : "받는 중"} ${c.total ? Math.floor(c.done / c.total * 100) : 0}%`
      : `로컬 LLM ${c.state === "verifying" ? "확인 중" : "받는 중"} ${c.total ? Math.floor(c.done / c.total * 100) : 0}%${D.queue.length ? ` (+${D.queue.length})` : ""}`;
  }

  let detTried = false;
  async function detect() {
    try {
      const s = await Promise.race([api("/api/status"), new Promise((_, no) => setTimeout(() => no(new Error("timeout")), 2000))]);
      const m = s.memory || {};
      det.vram = m.vram_total ? m.vram_total / GB : null;
      det.ram = m.ram_total ? m.ram_total / GB : null;
    } catch (e) {}
    detTried = true;
  }

  let catP = null;
  function loadCatalog() {
    if (!catP) catP = fetch("/static/llm_catalog.json", { cache: "no-store" }).then((r) => r.json()).then((c) => {
      MODELS = c.models || []; QNOTE = c.quants || {};
    }).catch(() => { catP = null; });
    return catP;
  }

  async function open() {
    q("appMenu").hidden = true;
    // 처음 열 때만 목록·사양·받기 상태를 읽고 나서 그린다(기본값으로 잠깐 그렸다 바뀌지 않게)
    await Promise.all([loadCatalog(), detTried ? null : detect(), refresh()]);
    q("llmModal").hidden = false;
    render();
    (q("llmList").querySelector(".llmrow.rec .llmck") || q("llmVram")).focus();
    refresh();
  }

  function init() {
    if (!q("llmModal")) return;
    q("btnLlm").onclick = open;
    for (const b of q("llmView").querySelectorAll("button")) b.onclick = () => { S.view = b.dataset.v; save(); render(); };
    for (const b of q("llmKind").querySelectorAll("button")) b.onclick = () => { S.kind = b.dataset.v; save(); render(); };
    q("llmClear").onclick = () => { S.sel = []; save(); render(); };
    q("llmGo").onclick = go;
    // 받기 상태 줄의 버튼(취소·빼기·휴지통): 줄이 1초마다 바뀌어도 되도록 목록에 한 번만 건다
    q("llmList").addEventListener("click", (e) => {
      const b = e.target.closest(".llmact"); if (!b) return;
      act(b.dataset.act, b.closest(".llmrow").dataset.id, b.dataset.q || null);
    });
    q("llmCancelAll").onclick = async () => {
      if (!(await askConfirm("받는 중인 것과 기다리는 것을 모두 멈출까요?\n받던 부분은 남겨 두어 다음에 이어받습니다."))) return;
      try { await api("/api/llm/cancel", {}); } catch (e) { toast(e.message); }
      refresh();
    };
    // 앱을 열 때 이미 받는 중이면(다른 창에서 시작 등) 메뉴에 진행을 보여 준다
    setTimeout(refresh, 1500);
  }
  init();
  return { open, refresh, selected: () => S.sel.slice(), get models() { return MODELS; } };
})();
