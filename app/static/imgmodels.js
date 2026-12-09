"use strict";
// 이미지 모델 받기·지우기 — 쓸 모델(변형)만 골라 받고, 안 쓰는 것은 휴지통으로 보낸다.
// 목록·상태·받기·취소·지우기는 /api/imgmodels/* (서버 imgmodels.py, 목록은 setup/models_manifest.json).
window.IMGMODELS = (() => {
  const q = (id) => document.getElementById(id);
  const escH = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const GB = 1024 ** 3;
  const gbs = (b) => (b / GB).toFixed(b < GB / 10 ? 2 : 1);
  const KIND = { diffusion_models: "확산 모델", text_encoders: "텍스트 인코더", vae: "VAE", loras: "LoRA", background_removal: "누끼 모델" };

  let D = null;        // 서버 상태(/api/imgmodels/status). null = 서버가 아직 이 기능을 모름(재시작 전)
  let sel = [];        // 받으려고 고른 것: "family/variant"
  let stale = 0, pollT = null, fullSig = null, lastFiles = null;

  const pack = (fam) => D && D.packs.find((p) => p.id === fam);
  const vOf = (fam, v) => (pack(fam) || { variants: [] }).variants.find((x) => x.id === v);
  const isCur = (fam, v) => D && D.current && D.current.family === fam && (v == null || D.current.variant === v);
  const isQueued = (fam, v) => D && D.queue.some((k) => k.family === fam && (v == null || k.variant === v));
  const busy = () => !!(D && (D.current || D.queue.length));
  const vShort = (p, v) => (p.extra ? p.label : `${p.label} ${v.label.split(" — ")[0]}`);

  // 고른 것들을 받으려면 새로 받아야 하는 파일(공통 파일은 한 번만 센다)
  function filesFor(keys) {
    const out = new Map();
    for (const k of keys) {
      const [fam, v] = k.split("/"); const p = pack(fam), vv = vOf(fam, v); if (!p || !vv) continue;
      for (const f of [vv.file, ...p.shared]) if (!f.installed) out.set(f.key, f);
    }
    return [...out.values()];
  }
  const leftOf = (files) => files.reduce((a, f) => a + Math.max(0, f.size - (f.part || 0)), 0);
  const canPick = (fam, v) => { const vv = vOf(fam, v); return !!vv && !vv.ready && !isCur(fam, v) && !isQueued(fam, v); };
  const toGet = () => sel.filter((k) => canPick(...k.split("/")));

  function curText(c) {
    const pct = c.total ? Math.min(100, c.done / c.total * 100) : 0;
    const all = c.all ? Math.min(100, ((c.base || 0) + (c.state === "verifying" ? c.total || 0 : c.done)) / c.all * 100) : pct;
    const step = c.step && !c.step.endsWith("/1") ? ` ${c.step}` : "";
    if (c.stopping) return { pct: all, text: "멈추는 중…" };
    if (c.retry && c.state !== "verifying") return { pct: all, text: `연결이 끊겨 다시 시도하는 중(${c.retry}/${c.retry_max || 6})${step} · ${c.file}${c.retry_why ? ` · ${c.retry_why}` : ""}` };
    if (c.state === "verifying") return { pct: all, text: `확인 중(sha256)${step} · ${c.file} ${pct.toFixed(0)}%` };
    const eta = c.speed > 0 && c.all ? (c.all - (c.base || 0) - c.done) / c.speed : null;
    const etaTxt = eta == null ? "" : eta >= 3600 ? ` · 약 ${(eta / 3600).toFixed(1)}시간 남음` : eta >= 90 ? ` · 약 ${Math.round(eta / 60)}분 남음` : " · 곧 끝남";
    return { pct: all, text: `받는 중${step} · ${c.file} · ${gbs(c.done)}/${gbs(c.total || 0)} GB${c.speed ? ` · ${(c.speed / 1024 ** 2).toFixed(1)} MB/s` : ""}${etaTxt}` };
  }
  const pctOf = (f) => (f.size > 0 ? Math.min(100, f.part / f.size * 100).toFixed(0) + "%" : gbs(f.part) + " GB");
  const btn = (act, txt, tip, cls = "") => `<button type="button" class="ghost small llmact imact ${cls}" data-act="${act}" title="${escH(tip)}">${txt}</button>`;

  // 변형 줄 아래의 받기 상태. key 가 같으면 1초 갱신 때 글자·막대만 바꾼다
  function dlLine(p, v) {
    if (isCur(p.id, v.id)) {
      const t = curText(D.current);
      return { key: "run", html: `<div class="llmdl run" data-k="run"><div class="llmprog"><i style="width:${t.pct}%"></i></div><span class="llmdltxt">${escH(t.text)}</span>${btn("cancel", "취소", "받기를 멈춥니다. 받던 부분은 남겨 두어 다음에 이어받습니다")}</div>` };
    }
    const bits = [], keys = [];
    if (isQueued(p.id, v.id)) { bits.push("<span>차례 기다리는 중</span>", btn("cancel", "빼기", "받기 대기열에서 뺍니다")); keys.push("q"); }
    else if (!v.installed && v.file.part) {
      bits.push(`<span>${pctOf(v.file)} 받다 멈춤 · 고르고 받기를 누르면 이어받음</span>`,
        btn("remove", "부분 파일 지우기", `받아 둔 ${gbs(v.file.part)} GB 를 휴지통으로 보냅니다. 다시 받으면 처음부터 받습니다`));
      keys.push("p" + pctOf(v.file));
    }
    const r = (D.results || {})[`${p.id}/${v.id}`];
    if (r && !isQueued(p.id, v.id)) {
      if (r.state === "error") { bits.push(`<span class="llmerr">받기 실패: ${escH(r.error)}</span>`); keys.push("e" + r.at); }
      else if (r.state === "cancelled" && !v.file.part && !v.installed) { bits.push("<span>받기를 취소했습니다</span>"); keys.push("c"); }
    }
    const key = keys.join("|");
    return { key, html: bits.length ? `<div class="llmdl" data-k="${escH(key)}">${bits.join("")}</div>` : "" };
  }

  function stateOf(p, v) {
    if (v.ready) return { cls: "ok", text: "✓ 받음" + (v.jobs ? ` · 대기열 ${v.jobs}개가 씀` : "") };
    if (v.installed) return { cls: "warn", text: "공통 파일 없음 · 받기 필요" };
    return { cls: "", text: "받지 않음" };
  }

  function renderList() {
    const box = q("imList");
    if (!D) { box.innerHTML = '<p class="hint emptygrid">앱을 다시 켜면 여기에 모델 목록이 나옵니다.</p>'; return; }
    if (D.error) { box.innerHTML = `<p class="llmerr">${escH(D.error)}</p>`; return; }
    box.innerHTML = D.packs.map((p) => {
      const nGot = p.variants.filter((v) => v.installed).length;
      const rows = p.variants.map((v) => {
        const k = `${p.id}/${v.id}`, st = stateOf(p, v), pick = canPick(p.id, v.id), on = pick && sel.includes(k);
        return `<div class="imrow${v.ready ? " got" : ""}${on ? " sel" : ""}" data-var="${escH(v.id)}">
          ${v.ready ? '<span class="imok" aria-hidden="true">✓</span>' : `<input type="checkbox" class="llmck imck"${on ? " checked" : ""}${pick ? "" : " disabled"} aria-label="${escH(vShort(p, v))} 받기로 고르기">`}
          <span class="imname">${escH(p.extra ? "BiRefNet" : v.label)}</span>
          <span class="imsize" title="${escH(v.file.key)}">${gbs(v.file.size)} GB</span>
          <span class="imstate ${st.cls}">${st.text}</span>
          ${v.installed ? btn("remove", "휴지통으로", "이 변형의 모델 파일을 Windows 휴지통으로 보냅니다. 다시 받을 수 있습니다") : "<span></span>"}
          ${dlLine(p, v).html}
        </div>`;
      }).join("");
      const shared = p.shared.length ? `<div class="imshared"><span class="imshl" title="변형을 하나라도 받으면 같이 받고, 마지막 변형을 지우면 같이 지웁니다">공통 파일</span>${p.shared.map((s) =>
        `<span class="imsf${s.installed ? " ok" : ""}" title="${escH(s.key)}${s.role ? " — " + escH(s.role) : ""}">${s.installed ? "✓" : "·"} ${KIND[s.dir] || escH(s.dir)} ${gbs(s.size)} GB${s.also ? ` <i>(${escH(s.also.join(", "))} 와 같이 씀)</i>` : ""}${!s.installed && s.part ? ` <i>${pctOf(s)} 받다 멈춤</i>` : ""}</span>`).join("")}</div>` : "";
      return `<section class="impack${nGot ? "" : " none"}" data-fam="${escH(p.id)}">
        <div class="imhead"><b>${escH(p.label)}</b>${p.loaded ? '<span class="llmbadge" title="지금 엔진(GPU·RAM)에 올라가 있는 모델입니다. 지우면 먼저 내립니다">적재됨</span>' : ""}<span class="imsub">${escH(p.subtitle || "")}</span>
          <span class="imuse">${p.bytes ? `받은 용량 ${gbs(p.bytes)} GB` : `전부 받으면 ${gbs(p.total)} GB`}</span>
          ${p.removable && !p.extra ? btn("remove-all", "모두 지우기", `${p.label} 의 받은 파일(받다 만 부분 포함)을 모두 Windows 휴지통으로 보냅니다`, "imall") : ""}</div>
        ${rows}${shared}
      </section>`;
    }).join("");
  }

  function renderFoot() {
    const get = toGet(), files = filesFor(get), left = leftOf(files);
    let msg = !D ? "" : get.length ? `${get.length}개 선택 · 새로 받을 크기 약 ${gbs(left)} GB` : "받을 모델을 고르세요 (여러 개 가능)";
    if (D && D.free != null) msg += ` · 디스크 여유 ${gbs(D.free)} GB`;
    const short = D && D.free != null && get.length && D.free < left + 5 * GB;
    if (short) msg += " — 공간이 모자랍니다(받은 뒤에도 5 GB 는 남아야 함)";
    q("imSum").textContent = msg; q("imSum").classList.toggle("llmerr", !!short);
    q("imClear").disabled = !sel.length;
    const go = q("imGo");
    if (!D) { go.disabled = true; go.textContent = "받기 (앱 재시작 필요)"; }
    else { go.disabled = !get.length || !!D.error; go.textContent = get.length ? `받기 (${get.length}개)` : "받기"; go.title = "고른 모델을 Hugging Face 에서 models 폴더로 받습니다"; }
    q("imCancelAll").hidden = !busy();
    q("imNote").hidden = !!D; q("imStale").hidden = !stale;
  }

  const sigOf = () => (D ? JSON.stringify([D.packs.map((p) => [p.loaded, p.removable, p.bytes, p.variants.map((v) => [v.installed, v.ready, v.jobs]), p.shared.map((s) => [s.installed, s.part > 0 && !isCur(p.id)])]), D.error]) : "none");
  function render() {
    const a = document.activeElement, box = q("imModal");
    let key = null;
    if (a && box.contains(a)) key = a.id ? { id: a.id } : { fam: a.closest(".impack")?.dataset.fam, v: a.closest(".imrow")?.dataset.var, act: a.dataset && a.dataset.act };
    sel = sel.filter((k) => { const vv = vOf(...k.split("/")); return vv && !vv.ready; });
    renderList(); renderFoot();
    fullSig = sigOf();
    if (!key) return;
    let t = key.id ? q(key.id) : null;
    if (!t && key.fam) {
      const pk = box.querySelector(`.impack[data-fam="${key.fam}"]`), row = pk && key.v != null ? pk.querySelector(`.imrow[data-var="${key.v}"]`) : pk;
      t = row && ((key.act && row.querySelector(`.imact[data-act="${key.act}"]`)) || row.querySelector(".imck:not(:disabled), .imact"));
    }
    focusIn(t);
  }
  // 초점을 창 안의 쓸 수 있는 칸으로(받기 → 선택 지우기 → 닫기 순)
  function focusIn(t) {
    const box = q("imModal");
    const c = [t, q("imGo"), q("imClear"), box.querySelector("[data-close]")].find((x) => x && !x.disabled && x.isConnected);
    if (c) c.focus();
  }
  // 1초 갱신: 줄 전체를 다시 만들지 않고 받기 상태 줄과 아래 요약만 바꾼다
  function live() {
    for (const pk of q("imList").querySelectorAll(".impack")) {
      const p = pack(pk.dataset.fam); if (!p) continue;
      for (const r of pk.querySelectorAll(".imrow")) {
        const v = p.variants.find((x) => x.id === r.dataset.var); if (!v) continue;
        const nw = dlLine(p, v), old = r.querySelector(".llmdl");
        if (old && nw.html && old.dataset.k === nw.key) {
          if (nw.key === "run") { const t = curText(D.current); old.querySelector(".llmprog i").style.width = t.pct + "%"; old.querySelector(".llmdltxt").textContent = t.text; }
          continue;
        }
        if (!old && !nw.html) continue;
        const had = old && old.contains(document.activeElement) ? document.activeElement.dataset.act : null;
        if (old) old.remove();
        if (nw.html) r.insertAdjacentHTML("beforeend", nw.html);
        const ck = r.querySelector(".imck"), pick = canPick(p.id, v.id);
        if (ck) { ck.disabled = !pick; if (!pick) { ck.checked = false; r.classList.remove("sel"); } }
        if (had) focusIn(r.querySelector(`.imact[data-act="${had}"]`) || r.querySelector(".imck:not(:disabled), .imact"));
      }
    }
    renderFoot();
  }

  // 받은 파일이 바뀌면 왼쪽 모델 카드·변형 목록의 '받지 않음' 표시를 고친다
  function syncApp() {
    if (!D || !D.model_files) return;
    const s = JSON.stringify(D.model_files);
    if (s === lastFiles) return;
    lastFiles = s;
    if (typeof refreshModelFiles === "function") refreshModelFiles(D.model_files);
  }

  async function refresh() {
    try {
      const r = await fetch("/api/imgmodels/status", { cache: "no-store" });
      if (r.status === 404) { D = null; stale = 0; }          // 재시작 전 서버: 이 기능이 아직 없음
      else if (!r.ok) throw new Error(String(r.status));
      else { D = await r.json(); stale = 0; }
    } catch (e) { stale++; }                                   // 잠깐 실패: 마지막 상태를 그대로 두고 다시 시도
    const open = !q("imModal").hidden;
    if (open) { if (sigOf() !== fullSig) render(); else live(); }
    syncApp();
    clearTimeout(pollT);
    if (stale) pollT = setTimeout(refresh, 3000);
    else if (D && (open || busy())) pollT = setTimeout(refresh, open ? (busy() ? 1000 : 5000) : 10000);
    markMenu();
  }
  function markMenu() {
    const b = q("btnImgModels"); if (!b) return;
    const c = D && D.current;
    b.textContent = !c ? "이미지 모델 받기·지우기"
      : `이미지 모델 ${c.state === "verifying" ? "확인 중" : "받는 중"} ${Math.floor(curText(c).pct)}%${D.queue.length ? ` (+${D.queue.length})` : ""}`;
  }
  function refocus() {
    const box = q("imModal");
    if (!box.hidden && !box.contains(document.activeElement)) focusIn(null);
  }

  async function act(what, fam, v) {
    const p = pack(fam); if (!p) return;
    try {
      if (what === "cancel") await api("/api/imgmodels/cancel", { family: fam, variant: v });
      else {
        const body = what === "remove-all" ? { family: fam } : { family: fam, variant: v };
        const plan = await api("/api/imgmodels/delete", { ...body, dry: true });   // 지울 수 있는지·무엇이 지워지는지 먼저 묻는다
        if (!plan.files.length) { toast("지울 파일이 없습니다"); return refresh(); }
        const name = what === "remove-all" ? p.label : vShort(p, vOf(fam, v));
        const lines = plan.files.map((f) => `· ${f.key} (${gbs(f.size)} GB)`).join("\n");
        const kept = (plan.kept || []).length ? `\n\n남기는 파일:\n${plan.kept.map((k) => `· ${k.key} — ${k.why}`).join("\n")}` : "";
        if (!(await askConfirm(`${name} 을(를) 지울까요?\n${lines}${kept}\n\nWindows 휴지통으로 보냅니다. 디스크 공간 ${gbs(plan.bytes)} GB 는 휴지통을 비워야 돌아옵니다.\n(휴지통 한도보다 큰 파일은 Windows 가 바로 지울 수 있습니다.) 지운 뒤에도 이 창에서 언제든 다시 받을 수 있습니다.`))) return refocus();
        const r = await api("/api/imgmodels/delete", body);
        toast(r.removed ? `휴지통으로 보냈습니다 (${gbs(r.bytes)} GB)` : "지울 파일이 없습니다");
      }
    } catch (e) { toast(e.message, 6000); }
    await refresh();
    refocus();
  }

  async function go() {
    const get = toGet(); if (!get.length) return;
    const files = filesFor(get), left = leftOf(files);
    const lines = get.map((k) => { const [fam, v] = k.split("/"), p = pack(fam), vv = vOf(fam, v);
      const sh = p.shared.filter((s) => !s.installed);
      return `· ${vShort(p, vv)}${vv.installed ? "" : ` — ${gbs(vv.file.size)} GB`}${sh.length ? ` + 공통 파일 ${sh.length}개` : ""}`; }).join("\n");
    const part = files.some((f) => f.part) ? "\n받다 만 부분은 이어받습니다." : "";
    if (!(await askConfirm(`다음 모델을 Hugging Face 에서 받습니다(새로 받을 양 약 ${gbs(left)} GB, 파일 ${files.length}개).\n${lines}${part}\n디스크 여유: ${D.free != null ? gbs(D.free) + " GB" : "알 수 없음"}\n\n받는 동안에도 이미지 생성은 계속됩니다. 창을 닫아도 뒤에서 받습니다.`))) return refocus();
    try {
      const r = await api("/api/imgmodels/download", { items: get.map((k) => ({ family: k.split("/")[0], variant: k.split("/")[1] })) });
      toast(r.added.length ? `${r.added.length}개 받기를 시작했습니다` : "새로 받을 것이 없습니다");
      sel = sel.filter((k) => !get.includes(k));
    } catch (e) { toast(e.message, 6000); }
    await refresh();
    render();
    refocus();
  }

  async function open(focusFam) {
    q("appMenu").hidden = true;
    await refresh();
    q("imModal").hidden = false;
    render();
    const pk = focusFam && q("imList").querySelector(`.impack[data-fam="${focusFam}"]`);
    if (pk) pk.scrollIntoView({ block: "nearest" });
    focusIn((pk || q("imList")).querySelector(".imck:not(:disabled)"));
    refresh();
  }

  function init() {
    if (!q("imModal")) return;
    q("btnImgModels").onclick = () => open();
    q("imClear").onclick = () => { sel = []; render(); };
    q("imGo").onclick = go;
    q("imList").addEventListener("click", (e) => {
      const b = e.target.closest(".imact");
      const pk = e.target.closest(".impack"); if (!pk) return;
      const row = e.target.closest(".imrow");
      if (b) return act(b.dataset.act, pk.dataset.fam, row ? row.dataset.var : null);
      if (!row) return;
      const ck = row.querySelector(".imck"); if (!ck || ck.disabled) return;
      const k = `${pk.dataset.fam}/${row.dataset.var}`;
      const on = e.target === ck ? ck.checked : !sel.includes(k);
      sel = sel.filter((x) => x !== k); if (on) sel.push(k);
      ck.checked = on; row.classList.toggle("sel", on);
      if (e.target !== ck) ck.focus();
      renderFoot();
    });
    q("imCancelAll").onclick = async () => {
      if (!(await askConfirm("받는 중인 것과 기다리는 것을 모두 멈출까요?\n받던 부분은 남겨 두어 다음에 이어받습니다."))) return;
      try { await api("/api/imgmodels/cancel", {}); } catch (e) { toast(e.message); }
      refresh();
    };
    setTimeout(refresh, 1700);   // 앱을 열 때 이미 받는 중이면 메뉴에 진행을 보여 준다
  }
  init();
  return { open, refresh };
})();
