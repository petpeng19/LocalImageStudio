"use strict";
// 프롬프트 라이브러리: 고정 프롬프트 · 캐릭터(폴더) · 씬 그룹/씬 · 조합 미리보기 · NAIS3 가져오기
window.LIBUI = (() => {
  let LIB = { fixed: [], char_folders: [], characters: [], scene_groups: [], scenes: [] };
  let editingChar = null, editingScene = null, previewTimer = null, lastCompose = null;
  let sceneStats = {}, sceneStatsAt = 0; // 씬 이름 → { n: 생성된 장수, path: 최근 썸네일 }
  const el = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const bySort = (a, b) => (a.sort ?? 0) - (b.sort ?? 0);

  function sel() {
    const c = cur();
    if (!c.sel) c.sel = { fixed_id: null, character_ids: [], scene_id: null };
    // 씬은 여러 개 고를 수 있다(scene_ids). scene_id 는 첫 번째 씬(조합 미리보기용)으로 맞춰 둔다
    if (!Array.isArray(c.sel.scene_ids)) c.sel.scene_ids = c.sel.scene_id ? [c.sel.scene_id] : [];
    c.sel.scene_id = c.sel.scene_ids[0] || null;
    return c.sel;
  }
  function setScenes(ids) { const s = sel(); s.scene_ids = [...new Set(ids)]; s.scene_id = s.scene_ids[0] || null; saveLocal(); renderScenes(); schedulePreview(); }
  async function load() { LIB = await api("/api/library"); }
  async function upsert(kind, item) { const r = await api("/api/library/upsert", { kind, item }); await load(); return r; }
  async function del(kind, id) { await api("/api/library/delete", { kind, id }); await load(); }

  // ---------------------------------------------------------------- 고정
  function renderFixed() {
    const s = sel(), fs = el("fixedSel"); fs.innerHTML = "";
    fs.add(new Option("고정 프롬프트 사용 안 함", ""));
    for (const f of [...LIB.fixed].sort(bySort)) fs.add(new Option(f.name + (f.source ? " · NAIS3" : ""), f.id));
    if (s.fixed_id && !LIB.fixed.find((f) => f.id === s.fixed_id)) s.fixed_id = null;
    fs.value = s.fixed_id || "";
    const f = LIB.fixed.find((x) => x.id === s.fixed_id);
    el("fixedEditor").hidden = !f;
    if (f) {
      el("fixedName").value = f.name || ""; el("fixedFront").value = f.front || ""; el("fixedBack").value = f.back || "";
      el("fixedNeg").value = f.negative || ""; el("fixedNote").textContent = f.note || "";
    }
    el("fixedDup").disabled = el("fixedDel").disabled = !f;
    el("fixedEmpty").hidden = !!f;
    const sm = el("fixedSummary");
    sm.hidden = !f;
    if (f) {
      const cut = (t) => (t || "").trim().replace(/\s+/g, " ");
      sm.innerHTML = (f.front ? `<div><span class="k">앞</span><span class="v">${esc(cut(f.front))}</span></div>` : "")
        + (f.back ? `<div><span class="k">뒤</span><span class="v">${esc(cut(f.back))}</span></div>` : "")
        + (f.negative ? `<div><span class="k neg">네거</span><span class="v">${esc(cut(f.negative))}</span></div>` : "")
        || '<div class="hint">내용이 비어 있습니다 — ✎ 로 편집</div>';
      sm.title = "클릭하면 편집";
    }
  }
  // ---------------------------------------------------------------- 캐릭터 (폴더 안 폴더)
  function folderKids() {
    const ids = new Set(LIB.char_folders.map((f) => f.id)), kids = {};
    for (const f of [...LIB.char_folders].sort(bySort)) {
      const p = f.parent_id && ids.has(f.parent_id) && f.parent_id !== f.id ? f.parent_id : "root";
      (kids[p] = kids[p] || []).push(f);
    }
    return kids;
  }
  function folderOptions(sel, current, excludeId) {
    // 폴더 선택 목록(들여쓰기 트리). excludeId 와 그 하위 폴더는 뺀다(자기 안으로 옮기기 방지)
    const kids = folderKids(), out = [];
    const walk = (pid, depth) => { for (const f of kids[pid] || []) { if (f.id === excludeId) continue; out.push([f, depth]); walk(f.id, depth + 1); } };
    walk("root", 0);
    for (const [f, d] of out) sel.add(new Option((d ? "　".repeat(d) + "└ " : "") + f.name, f.id));
    sel.value = current || "";
  }
  // 배경·의상: 공유 목록(LIB.backgrounds / LIB.outfits) + 캐릭터 전용 목록(c.backgrounds / c.outfits)
  const POOL = { bg: "backgrounds", outfit: "outfits" }, POOL_KIND = { bg: "background", outfit: "outfit" };
  const sharedOpts = (kind) => [...(LIB[POOL[kind]] || [])].sort(bySort);
  const charOpts = (c, kind) => [...sharedOpts(kind), ...((kind === "bg" ? c.backgrounds : c.outfits) || [])];
  const optUsers = (kind, oid, exceptId) => LIB.characters.filter((c) => c.id !== exceptId &&
    (kind === "bg" ? c.bg_id === oid : (c.outfit_ids || []).includes(oid))).map((c) => c.name);
  function charTags(c) {
    const b = charOpts(c, "bg").find((o) => o.id === c.bg_id);
    const os = charOpts(c, "outfit").filter((o) => (c.outfit_ids || []).includes(o.id));
    return [b && b.name, ...os.map((o) => o.name)].filter(Boolean).join(" · ");
  }
  function renderChars() {
    const s = sel(), q = el("charSearch").value.trim().toLowerCase(), box = el("charList"); box.innerHTML = "";
    s.character_ids = s.character_ids.filter((id) => LIB.characters.find((c) => c.id === id));
    const kids = folderKids(), fids = new Set(LIB.char_folders.map((f) => f.id)), by = {};
    for (const c of [...LIB.characters].sort(bySort)) {
      if (q && !(c.name || "").toLowerCase().includes(q) && !(c.prompt || "").toLowerCase().includes(q)) continue;
      const k = c.folder_id && fids.has(c.folder_id) ? c.folder_id : "none"; (by[k] = by[k] || []).push(c);
    }
    const stat = (fid) => { let n = (by[fid] || []).length, on = (by[fid] || []).filter((c) => s.character_ids.includes(c.id)).length;
      for (const k of kids[fid] || []) { const x = stat(k.id); n += x.n; on += x.on; } return { n, on }; };
    const charRow = (c, color) => {
      const on = s.character_ids.includes(c.id), tags = charTags(c);
      const row = document.createElement("div"); row.className = "item" + (on ? " on" : "");
      const hasRef = c.ref && c.ref.id;
      const av = hasRef ? `<span class="av img${c.ref_on === false ? " off" : ""}" title="${c.ref_on === false ? "참조 이미지(사용 안 함)" : "참조 이미지 사용"}"><img src="${esc(c.ref.thumb || "")}" alt=""></span>`
        : `<span class="av" style="background:${esc(color || "#666")}">${esc((c.name || "?").trim().slice(0, 1))}</span>`;
      row.innerHTML = `<label class="tsw" title="이번 생성에 포함"><input type="checkbox" ${on ? "checked" : ""}><i></i></label>${av}<span class="nm" title="${esc(c.prompt)}">${esc(c.name)}${tags ? `<small>${esc(tags)}</small>` : ""}</span><button class="ed" title="편집">✎</button>`;
      row.querySelector("input").onchange = (e) => toggleChar(c.id, e.target.checked);
      row.querySelector(".nm").onclick = () => toggleChar(c.id, !s.character_ids.includes(c.id));
      row.querySelector(".ed").onclick = () => openChar(c);
      return row;
    };
    const folderNode = (f, depth) => {
      const st = stat(f.id || "none");
      if (q && !st.n) return null;
      if (!f.id && !st.n) return null;
      const key = f.id || "none", collapsed = !q && S.libCollapsed && S.libCollapsed[key];
      const fd = document.createElement("div"); fd.className = "folder" + (depth ? " sub" : "");
      fd.innerHTML = `<div class="fhead"><span class="tw">${collapsed ? "▸" : "▾"}</span><span class="fdot" style="background:${esc(f.color || "#666")}"></span><span class="fname">${esc(f.name)}</span><span class="fcount${st.on ? " has" : ""}">${st.on}/${st.n}</span>`
        + (f.id ? `<button class="ed" data-fsub title="이 폴더 안에 하위 폴더 만들기">＋</button><button class="ed" data-fedit title="폴더 이름·위치·색 바꾸기">✎</button>` : "") + `</div>`;
      fd.querySelector(".fhead").onclick = (e) => {
        if (e.target.closest("[data-fsub],[data-fedit]")) return;
        S.libCollapsed = S.libCollapsed || {}; S.libCollapsed[key] = !collapsed; saveLocal(); renderChars();
      };
      if (f.id) {
        fd.querySelector("[data-fsub]").onclick = () => openFolder({ id: null, name: "", parent_id: f.id, color: f.color });
        fd.querySelector("[data-fedit]").onclick = () => openFolder(f);
      }
      if (!collapsed) {
        const body = document.createElement("div"); body.className = "fbody";
        for (const k of kids[f.id] || []) { const n = folderNode(k, depth + 1); if (n) body.appendChild(n); }
        for (const c of by[key] || []) body.appendChild(charRow(c, f.color));
        fd.appendChild(body);
      }
      return fd;
    };
    for (const f of kids.root || []) { const n = folderNode(f, 0); if (n) box.appendChild(n); }
    const nf = folderNode({ id: null, name: "폴더 없음", color: "#666" }, 0); if (nf) box.appendChild(nf);
    const chips = el("charChips"); chips.innerHTML = "";
    s.character_ids.forEach((id, i) => {
      const c = LIB.characters.find((x) => x.id === id); if (!c) return;
      const b = document.createElement("span"); b.className = "chip character"; b.textContent = `${i + 1}. ${c.name} ✕`; b.title = "클릭하면 빠짐";
      b.style.cursor = "pointer"; b.onclick = () => toggleChar(id, false); chips.appendChild(b);
    });
    el("charBadge").textContent = s.character_ids.length || "";
  }
  function toggleChar(id, on) {
    const s = sel(); s.character_ids = s.character_ids.filter((x) => x !== id); if (on) s.character_ids.push(id);
    saveLocal(); renderChars(); schedulePreview();
  }
  // ---------------------------------------------------------------- 폴더 창
  let editingFolder = null;
  function openFolder(f) {
    editingFolder = f;
    el("folderTitle").textContent = f.id ? "캐릭터 폴더" : (f.parent_id ? "하위 폴더 만들기" : "새 캐릭터 폴더");
    el("folderName").value = f.name || ""; el("folderColor").value = /^#[0-9a-f]{6}$/i.test(f.color || "") ? f.color : "#6fd0b0";
    const ps = el("folderParent"); ps.innerHTML = ""; ps.add(new Option("(맨 위)", ""));
    folderOptions(ps, f.parent_id || "", f.id);
    el("folderDel").hidden = !f.id; el("folderModal").hidden = false; el("folderName").focus();
  }
  // ---------------------------------------------------------------- 캐릭터 편집: 배경(하나) · 의상(여러 개)
  let optEdit = null;
  function optList(kind) { return kind === "bg" ? (editingChar.backgrounds = editingChar.backgrounds || []) : (editingChar.outfits = editingChar.outfits || []); }
  function renderCharOpts() {
    if (!editingChar) return;
    if (el("optEditor").closest(".optlist")) closeOpt(); // 목록을 다시 그리기 전에 편집 칸을 빼 둔다
    editingChar.outfit_ids = editingChar.outfit_ids || [];
    S.charOptFold = S.charOptFold || {};
    for (const kind of ["bg", "outfit"]) {
      const shared = sharedOpts(kind), own = optList(kind), box = el(kind === "bg" ? "charBgList" : "charOutfitList"); box.innerHTML = "";
      const list = [...shared.map((o) => ({ ...o, shared: true })), ...own.map((o) => ({ ...o, shared: false }))];
      for (const o of list) {
        const on = kind === "bg" ? editingChar.bg_id === o.id : editingChar.outfit_ids.includes(o.id);
        const row = document.createElement("div"); row.className = "opt" + (on ? " on" : "") + (o.shared ? " shared" : "");
        const others = o.shared ? optUsers(kind, o.id, editingChar.id).length : 0;
        const badge = o.shared ? `<span class="oshare" title="모든 캐릭터가 함께 쓰는 항목${others ? ` — 다른 캐릭터 ${others}명이 고름` : ""}">공유${others ? ` · ${others}명` : ""}</span>` : "";
        row.innerHTML = `<label><input type="${kind === "bg" ? "radio" : "checkbox"}" name="opt_${kind}" ${on ? "checked" : ""}><span title="${esc(o.prompt)}">${esc(o.name)}</span></label>${badge}<button type="button" class="ghost small">수정</button>`;
        const inp = row.querySelector("input");
        if (kind === "bg") inp.onclick = () => { editingChar.bg_id = editingChar.bg_id === o.id ? null : o.id; saveOpts(); };
        else inp.onchange = () => { const ids = editingChar.outfit_ids.filter((x) => x !== o.id); if (inp.checked) ids.push(o.id); editingChar.outfit_ids = ids; saveOpts(); };
        row.querySelector("button").onclick = () => openOpt(kind, o, row);
        box.appendChild(row);
      }
      if (!list.length) box.innerHTML = `<p class="hint">아직 없습니다. '+ 추가' 로 만드세요. '모든 캐릭터와 공유' 를 켜면 다른 캐릭터도 같이 씁니다.</p>`;
      const closed = !!S.charOptFold[kind];
      el(kind === "bg" ? "charBgBody" : "charOutfitBody").hidden = closed;
      document.querySelector(`.opthead[data-opt="${kind}"]`).classList.toggle("closed", closed);
    }
    const b = charOpts(editingChar, "bg").find((o) => o.id === editingChar.bg_id);
    el("charBgCnt").textContent = b ? b.name : "";
    const n = charOpts(editingChar, "outfit").filter((o) => editingChar.outfit_ids.includes(o.id)).length;
    el("charOutfitCnt").textContent = n ? `${n}개 선택` : "";
  }
  async function saveOpts() {
    if (editingChar.id) {
      const r = await upsert("character", { id: editingChar.id, backgrounds: editingChar.backgrounds || [], bg_id: editingChar.bg_id || null,
        outfits: editingChar.outfits || [], outfit_ids: editingChar.outfit_ids || [] });
      Object.assign(editingChar, { backgrounds: r.backgrounds, bg_id: r.bg_id, outfits: r.outfits, outfit_ids: r.outfit_ids });
      renderChars(); schedulePreview();
    }
    renderCharOpts();
  }
  function openOpt(kind, o, afterEl) {
    optEdit = { kind, id: o ? o.id : null, shared: !!(o && o.shared) };
    const ed = el("optEditor");
    (afterEl || el(kind === "bg" ? "charBgList" : "charOutfitList")).insertAdjacentElement(afterEl ? "afterend" : "beforeend", ed);
    ed.hidden = false; el("optName").value = o ? o.name : ""; el("optPrompt").value = o ? o.prompt || "" : ""; el("optNeg").value = o ? o.negative || "" : "";
    el("optShared").checked = !!(o && o.shared);
    const others = o && o.shared ? optUsers(kind, o.id, editingChar.id) : [];
    el("optSharedNote").hidden = !others.length;
    el("optSharedNote").textContent = others.length ? `공유 항목입니다. 고치면 이 항목을 고른 다른 캐릭터 ${others.length}명(${others.slice(0, 5).join(", ")}${others.length > 5 ? " 등" : ""})에게도 똑같이 적용됩니다.` : "";
    el("optDel").hidden = !o; el("optName").focus();
  }
  async function syncOwnLists() {
    // 공유 ↔ 전용 이동은 서버에서 캐릭터 목록을 바꾸므로, 저장된 캐릭터면 서버 값으로 맞춘다
    await load();
    const sc = editingChar.id && LIB.characters.find((x) => x.id === editingChar.id);
    if (sc) { editingChar.backgrounds = sc.backgrounds || []; editingChar.outfits = sc.outfits || []; }
  }
  function closeOpt() { const ed = el("optEditor"); ed.hidden = true; el("charEditor").querySelector(".modalbox").appendChild(ed); optEdit = null; }
  function openChar(c) {
    editingChar = c ? JSON.parse(JSON.stringify(c)) : { id: null, name: "", folder_id: null, prompt: "", negative: "", backgrounds: [], bg_id: null, outfits: [], outfit_ids: [] };
    el("charEditor").hidden = false; el("charName").value = editingChar.name || ""; el("charPrompt").value = editingChar.prompt || "";
    el("charNeg").value = editingChar.negative || "";
    fillCharLora();
    const fs = el("charFolder"); fs.innerHTML = ""; fs.add(new Option("폴더 없음", ""));
    folderOptions(fs, editingChar.folder_id || "", null);
    el("charDel").disabled = !editingChar.id;
    closeOpt(); renderCharOpts(); renderCharRef(); el("charName").focus();
    charSnap = charFields();
  }
  // 저장 버튼을 눌러야 반영되는 칸(이름·폴더·프롬프트·네거티브). 배경·의상·참조 이미지·참조 켜기는 바로 저장된다
  let charSnap = "";
  function charFields() { return JSON.stringify(["charName", "charFolder", "charPrompt", "charNeg", "charLora", "charLoraW", "charLoraTrg"].map((id) => el(id).value)); }
  // 캐릭터 전용 LoRA: 목록은 /api/loras 에서
  let LORA_FILES = null;
  async function loraFiles() {
    if (!LORA_FILES) {
      try {
        const r = await fetch("/api/loras", { headers: { "X-LIS-Token": TOKEN } }).then((x) => x.json());
        LORA_FILES = (r.items || r.loras || r || []).map((x) => (typeof x === "string" ? x : x.file)).filter(Boolean);
      } catch (e) { LORA_FILES = []; }
    }
    return LORA_FILES;
  }
  async function fillCharLora() {
    const lo = editingChar.lora || {}, s = el("charLora");
    await loraFiles();
    s.innerHTML = ""; s.add(new Option("없음", ""));
    const files = LORA_FILES.slice(); if (lo.file && !files.includes(lo.file)) files.unshift(lo.file);
    files.forEach((f) => s.add(new Option(f.replace(/\.safetensors$/, ""), f)));
    s.value = lo.file || ""; el("charLoraW").value = lo.weight ?? 0.8; el("charLoraTrg").value = lo.trigger || "";
    charSnap = charFields();
  }
  function charLoraVal() { const f = el("charLora").value; return f ? { file: f, weight: parseFloat(el("charLoraW").value) || 0.8, trigger: el("charLoraTrg").value.trim() } : null; }
  function charDirty() { return !el("charEditor").hidden && charFields() !== charSnap; }
  async function closeChar(ask) {
    if (el("charEditor").hidden) return;
    if (ask && charDirty() && !(await askConfirm("저장하지 않은 변경(이름·폴더·프롬프트·네거티브·전용 LoRA)이 있습니다. 저장하지 않고 닫을까요?"))) return;
    closeOpt(); el("charEditor").hidden = true; editingChar = null;
  }
  // ---------------------------------------------------------------- 캐릭터 참조 이미지
  function renderCharRef() {
    const r = editingChar && editingChar.ref, t = el("charRefThumb");
    t.innerHTML = r && r.id ? `<img src="${esc(r.thumb || "")}" alt=""><span class="crsize">${r.width || "?"}×${r.height || "?"}</span>` : '<span class="noimg">이미지 없음<br>클릭·끌어다 놓기</span>';
    el("charRefDel").hidden = !(r && r.id);
    el("charRefOn").checked = editingChar.ref_on !== false;
    el("charRefOn").disabled = !(r && r.id);
  }
  async function saveCharRef() {
    if (editingChar.id) {
      const r = await upsert("character", { id: editingChar.id, ref: editingChar.ref || null, ref_on: editingChar.ref_on !== false });
      editingChar.ref = r.ref; editingChar.ref_on = r.ref_on; renderChars(); schedulePreview();
    }
    renderCharRef();
  }
  async function uploadCharRef(file) {
    if (!file || !/^image\//.test(file.type)) return toast("이미지 파일을 골라 주세요");
    try {
      const resp = await fetch("/api/upload", { method: "POST", headers: { "X-LIS-Token": TOKEN, "X-Filename": encodeURIComponent(file.name) }, body: file });
      const r = await resp.json(); if (!resp.ok) throw new Error(r.error || "올리기 실패");
      editingChar.ref = { id: r.id, thumb: r.thumb, width: r.width, height: r.height, name: r.orig_name };
      if (editingChar.ref_on === undefined) editingChar.ref_on = true;
      await saveCharRef(); toast(editingChar.id ? "참조 이미지를 저장했습니다" : "참조 이미지를 넣었습니다('저장' 을 누르면 기록됩니다)");
    } catch (e) { toast(e.message, 5000); }
  }
  // ---------------------------------------------------------------- 씬
  function curGroup() {
    if (!S.libGroup || !LIB.scene_groups.find((g) => g.id === S.libGroup)) S.libGroup = ([...LIB.scene_groups].sort(bySort)[0] || {}).id || null;
    return LIB.scene_groups.find((g) => g.id === S.libGroup) || null;
  }
  let sceneAnchor = null, sceneShift = false; // Shift+클릭 범위 선택의 기준 카드(씬 id)
  function renderScenes() {
    fillSceneBg();
    const s = sel(), g = curGroup(), gs = el("groupSel"); gs.innerHTML = "";
    if (!LIB.scene_groups.length) gs.add(new Option("씬 그룹 없음 — '+ 그룹'으로 만드세요", ""));
    for (const x of [...LIB.scene_groups].sort(bySort)) gs.add(new Option(`${x.name} (${LIB.scenes.filter((sc) => sc.group_id === x.id).length})${x.bg_id && bgName(x.bg_id) ? ` · 배경: ${bgName(x.bg_id)}` : ""}`, x.id));
    gs.value = g ? g.id : "";
    s.scene_ids = s.scene_ids.filter((id) => LIB.scenes.find((x) => x.id === id)); s.scene_id = s.scene_ids[0] || null;
    el("sceneNone").checked = !s.scene_ids.length;
    const box = el("sceneList"); box.innerHTML = "";
    const all = g ? LIB.scenes.filter((x) => x.group_id === g.id).sort(bySort) : [];
    const st = (sc) => sceneStats[sc.name] || { n: 0, path: null };
    const empty = all.filter((sc) => !st(sc).n);
    const filter = S.sceneFilter === "empty" ? "empty" : "all";
    for (const b of document.querySelectorAll("[data-sf]")) b.classList.toggle("on", b.dataset.sf === filter);
    el("sfAll").textContent = all.length; el("sfEmpty").textContent = empty.length;
    const list = filter === "empty" ? empty : all;
    for (const sc of list) {
      const on = s.scene_ids.includes(sc.id), info = st(sc);
      const card = document.createElement("div"); card.className = "scard" + (on ? " on" : "");
      const sz = sc.width && sc.height ? `${sc.width}×${sc.height}` : (g.width && g.height ? `${g.width}×${g.height}` : "");
      card.innerHTML = `<div class="sthumb">${info.path ? `<img loading="lazy" src="/thumbs/${encodeURI(info.path)}" alt="">` : '<span class="noimg">이미지 없음</span>'}</div>`
        + `<div class="sbody"><label class="sradio"><input type="checkbox" ${on ? "checked" : ""} title="여러 씬을 함께 고를 수 있습니다"><span class="nm" title="${esc(sc.prompt)}">${esc(sc.alias || sc.name)}${sc.alias ? `<small class="real">${esc(sc.name)}</small>` : ""}</span></label>`
        + `<div class="smeta"><button class="simgs" title="선별 갤러리에서 이 씬 이미지 보기" ${info.n ? "" : "disabled"}>이미지 ${info.n}장</button>${sz ? `<span class="sz">${sz}</span>` : ""}${sc.regions ? `<span class="rgtag" title="캐릭터 영역 ${sc.regions.length}칸 지정">영역</span>` : ""}${sc.char_ids && sc.char_ids.length ? `<span class="cctag" title="씬 추가 캐릭터: ${esc(sc.char_ids.map((id) => (LIB.characters.find((c) => c.id === id) || {}).name || "?").join(", "))}">+${sc.char_ids.length}명</span>` : ""}${(sc.loras && sc.loras.some((x) => x.on !== false)) || sc.char_lora ? `<span class="lrtag" title="이 씬 전용 LoRA 설정 있음">LoRA</span>` : ""}</div>`
        + `<div class="sfoot"><div class="stepper sm" title="'이 그룹 전체 생성' 때 이 씬에서 만들 매수"><button type="button" data-d="-1">−</button><input type="number" min="1" max="50" value="${sc.count || 1}"><button type="button" data-d="1">+</button></div><button class="ed" title="편집">✎</button></div></div>`;
      // Shift+클릭: 마지막으로 누른 카드부터 이 카드까지 한꺼번에 고른다(보이는 순서 기준). 그냥 클릭은 하나씩 고르기/빼기
      const pick = (e) => {
        const a = list.findIndex((x) => x.id === sceneAnchor), b = list.indexOf(sc);
        if (((e && e.shiftKey) || sceneShift) && a >= 0 && a !== b) { sceneShift = false; return setScenes([...s.scene_ids, ...list.slice(Math.min(a, b), Math.max(a, b) + 1).map((x) => x.id)]); }
        sceneShift = false; sceneAnchor = sc.id;
        setScenes(s.scene_ids.includes(sc.id) ? s.scene_ids.filter((x) => x !== sc.id) : [...s.scene_ids, sc.id]);
      };
      const cb = card.querySelector("input[type=checkbox]");
      cb.onclick = (e) => { sceneShift = e.shiftKey; }; cb.onchange = pick;
      card.querySelector(".sthumb").onclick = pick;
      const num = card.querySelector("input[type=number]");
      const saveCount = async () => { const v = Math.max(1, Math.min(50, Number(num.value) || 1)); num.value = v; if (v !== (sc.count || 1)) { await upsert("scene", { id: sc.id, count: v }); renderScenes(); } };
      num.onchange = saveCount;
      for (const b of card.querySelectorAll("[data-d]")) b.onclick = () => { num.value = Math.max(1, Math.min(50, (Number(num.value) || 1) + Number(b.dataset.d))); clearTimeout(num._t); num._t = setTimeout(saveCount, 450); };
      card.querySelector(".ed").onclick = () => openScene(sc);
      card.querySelector(".simgs").onclick = () => window.UI && UI.showSceneInGallery(sc.name);
      box.appendChild(card);
    }
    if (!list.length) box.innerHTML = `<p class="hint emptygrid">${g ? (filter === "empty" && all.length ? "이미지가 없는 씬이 없습니다." : "이 그룹에 씬이 없습니다. '+ 씬' 으로 추가하세요.") : "씬 그룹이 없습니다. '+ 그룹' 으로 만들거나 메뉴의 'NAIS3 백업 가져오기' 를 쓰세요."}</p>`;
    const total = all.reduce((a, x) => a + Math.max(1, x.count || 1), 0);
    const imgs = all.reduce((a, x) => a + st(x).n, 0);
    el("sceneStats").innerHTML = g ? `<b>${esc(g.name)}</b> · 씬 ${all.length}개 · 이미지 있는 씬 ${all.length - empty.length}개 · 생성된 이미지 ${imgs.toLocaleString()}장 · 일괄 생성 예약 합계 ${total.toLocaleString()}장`
      + `<div class="sbar"><i style="width:${all.length ? ((all.length - empty.length) / all.length * 100).toFixed(1) : 0}%"></i></div>` : "";
    el("btnSceneBatch").disabled = !all.length;
    el("btnSceneBatch").textContent = all.length ? `그룹 전체 생성 (${total}장)` : "그룹 전체 생성";
    const chosen = s.scene_ids.map((id) => LIB.scenes.find((x) => x.id === id)).filter(Boolean);
    const selTotal = chosen.reduce((a, x) => a + Math.max(1, x.count || 1), 0);
    el("btnSceneSel").disabled = !chosen.length;
    el("btnSceneSel").textContent = chosen.length ? `고른 씬 생성 (${chosen.length}개 · ${selTotal}장)` : "고른 씬 생성";
    const inGroup = all.filter((x) => s.scene_ids.includes(x.id)).length;
    el("sceneSelAll").textContent = all.length && inGroup === all.length ? "모두 해제" : "모두 선택";
    // 다른 그룹에서 고른 씬도 '고른 씬 생성' 에 들어가므로, 지금 화면에 안 보이는 선택이 있으면 알려 준다
    const so = el("sceneSelOther"), other = chosen.length - inGroup;
    so.hidden = !other; so.textContent = other ? `다른 그룹 ${other}개 포함` : "";
    so.title = other ? "다른 씬 그룹에서 고른 씬: " + chosen.filter((x) => !g || x.group_id !== g.id).map((x) => x.alias || x.name).join(", ") : "";
    el("sceneBatchNote").textContent = all.length ? "카드를 눌러 씬을 여러 개 고를 수 있습니다(Shift+클릭: 범위 선택). 고른 씬은 왼쪽 '생성' 에도 쓰입니다(씬마다 개수만큼). '고른 씬 생성'·'전체 생성' 은 카드의 매수만큼 만들며 시드는 장마다 무작위입니다." : "";
    // 왼쪽 패널에 고른 씬 표시
    const line = el("sceneSelLine");
    line.hidden = !chosen.length;
    line.innerHTML = chosen.map((x) => `<span class="chip scene" data-id="${esc(x.id)}">씬: ${esc(x.alias || x.name)} <button title="이 씬 빼기">✕</button></span>`).join(" ")
      + (chosen.length > 1 ? ` <button class="ghost small" data-clear title="씬 사용 안 함">모두 빼기</button>` : "");
    for (const b of line.querySelectorAll(".chip button")) b.onclick = () => setScenes(s.scene_ids.filter((x) => x !== b.parentElement.dataset.id));
    const cl = line.querySelector("[data-clear]"); if (cl) cl.onclick = () => setScenes([]);
    el("sceneBadge").textContent = chosen.length || "";
  }
  async function loadSceneStats(force) {
    if (!force && Date.now() - sceneStatsAt < 3000) return;
    sceneStatsAt = Date.now();
    try {
      // 씬마다 장수·대표 썸네일만 받는다(예전엔 갤러리 전체 목록을 받아 세느라 이미지가 많으면 느렸다)
      const r = await api("/api/gallery/scene_stats");
      sceneStats = r.scenes || {}; renderScenes();
    } catch (e) {}
  }
  // 씬 편집창 해상도 프리셋: 지금 가로·세로 값과 같은 버튼을 표시
  function markScenePre() {
    const v = `${el("sceneW").value || ""}x${el("sceneH").value || ""}`;
    for (const b of document.querySelectorAll("#sceneSizePre [data-wh]")) b.classList.toggle("on", (b.dataset.wh || "x") === v);
  }
  // ---------------------------------------------------------------- 씬 캐릭터 영역(비율 0~1 사각형, 번호 = 켠 캐릭터 순서)
  const RGN_COLORS = ["#5fd0ad", "#f2b45a", "#ff7aa8", "#6fa8ff"];
  const RGN_PRESETS = {
    tb: [{ x: 0, y: 0, w: 1, h: 0.56 }, { x: 0, y: 0.44, w: 1, h: 0.56 }],
    bt: [{ x: 0, y: 0.44, w: 1, h: 0.56 }, { x: 0, y: 0, w: 1, h: 0.56 }],
    lr: [{ x: 0, y: 0, w: 0.53, h: 1 }, { x: 0.47, y: 0, w: 0.53, h: 1 }],
    lr3: [{ x: 0, y: 0, w: 0.36, h: 1 }, { x: 0.32, y: 0, w: 0.36, h: 1 }, { x: 0.64, y: 0, w: 0.36, h: 1 }],
  };
  let rgn = null, rgnSlot = 0;
  const r4 = (v) => Math.round(Math.max(0, Math.min(1, v)) * 1000) / 1000;
  function rgnAspect() {
    const g = curGroup() || {};
    const w = Number(el("sceneW").value) || g.width || 1024, h = Number(el("sceneH").value) || g.height || 1024;
    return w / h;
  }
  function renderRgn() {
    const box = el("sceneRgnBox"), a = rgnAspect();
    box.style.aspectRatio = String(a); box.style.maxWidth = a < 1 ? `${Math.round(260 * a)}px` : "260px";
    box.innerHTML = ""; box.classList.toggle("empty", !rgn);
    (rgn || []).forEach((b, i) => {
      const d = document.createElement("div"); d.className = "rg"; d.dataset.i = i; d.style.setProperty("--c", RGN_COLORS[i]);
      Object.assign(d.style, { left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%`, zIndex: i === rgnSlot ? 5 : 1 });
      d.innerHTML = `<b>${i + 1}</b><i></i>`; box.appendChild(d);
    });
    const n = rgn ? rgn.length : 0, slots = el("sceneRgnSlots"); slots.innerHTML = "";
    for (let i = 0; i < Math.max(n, 2); i++) {
      const s = document.createElement("button"); s.type = "button"; s.className = "slot" + (i === rgnSlot ? " on" : ""); s.textContent = i + 1;
      s.style.setProperty("--c", RGN_COLORS[i]); s.onclick = () => { rgnSlot = i; renderRgn(); }; slots.appendChild(s);
    }
    el("sceneRgnDel").disabled = !rgn; el("sceneRgnAdd").disabled = !!rgn && rgn.length >= 4;
    el("sceneRgnInfo").textContent = rgn ? rgn.map((b, i) => `${i + 1}번 ${Math.round(b.w * 100)}×${Math.round(b.h * 100)}%`).join(" · ") : "";
    const key = rgn ? Object.keys(RGN_PRESETS).find((k) => JSON.stringify(RGN_PRESETS[k]) === JSON.stringify(rgn)) : "";
    for (const b of document.querySelectorAll("#sceneRgnPre [data-rp]")) b.classList.toggle("on", b.dataset.rp === (key ?? "-"));
  }
  function rgnBind() {
    const box = el("sceneRgnBox"); let drag = null;
    const pt = (e) => { const r = box.getBoundingClientRect(); return { x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height }; };
    box.onpointerdown = (e) => {
      e.preventDefault(); const p = pt(e), t = e.target, rg = t.closest(".rg");
      if (rg) {
        const i = Number(rg.dataset.i); rgnSlot = i;
        drag = { mode: t.tagName === "I" ? "size" : "move", i, p0: p, b0: { ...rgn[i] } };
      } else {
        if (!rgn) rgn = [{ x: 0, y: 0, w: 0.53, h: 1 }, { x: 0.47, y: 0, w: 0.53, h: 1 }];
        while (rgn.length <= rgnSlot) rgn.push({ x: 0, y: 0, w: 0.5, h: 1 });
        drag = { mode: "draw", i: rgnSlot, p0: p };
      }
      box.setPointerCapture(e.pointerId); renderRgn();
    };
    box.onpointermove = (e) => {
      if (!drag) return; const p = pt(e), b = rgn[drag.i];
      if (drag.mode === "draw") {
        const x0 = Math.min(drag.p0.x, p.x), y0 = Math.min(drag.p0.y, p.y);
        Object.assign(b, { x: r4(x0), y: r4(y0), w: r4(Math.abs(p.x - drag.p0.x)), h: r4(Math.abs(p.y - drag.p0.y)) });
      } else if (drag.mode === "move") {
        const o = drag.b0; b.x = r4(Math.min(1 - o.w, Math.max(0, o.x + p.x - drag.p0.x))); b.y = r4(Math.min(1 - o.h, Math.max(0, o.y + p.y - drag.p0.y)));
      } else {
        const o = drag.b0; b.w = r4(Math.max(0.05, Math.min(1 - o.x, o.w + p.x - drag.p0.x))); b.h = r4(Math.max(0.05, Math.min(1 - o.y, o.h + p.y - drag.p0.y)));
      }
      renderRgn();
    };
    box.onpointerup = box.onpointercancel = () => {
      if (drag && drag.mode === "draw") { const b = rgn[drag.i]; if (b.w < 0.05 || b.h < 0.05) Object.assign(b, { w: Math.max(b.w, 0.3), h: Math.max(b.h, 0.3) }); }
      drag = null; renderRgn();
    };
    for (const b of document.querySelectorAll("#sceneRgnPre [data-rp]")) b.onclick = () => {
      rgn = b.dataset.rp ? JSON.parse(JSON.stringify(RGN_PRESETS[b.dataset.rp])) : null; rgnSlot = 0; renderRgn();
    };
    el("sceneRgnAdd").onclick = () => {
      if (!rgn) rgn = JSON.parse(JSON.stringify(RGN_PRESETS.lr));
      else if (rgn.length < 4) rgn.push({ x: 0.25, y: 0.25, w: 0.5, h: 0.5 });
      rgnSlot = rgn.length - 1; renderRgn();
    };
    el("sceneRgnDel").onclick = () => { if (!rgn) return; rgn.pop(); if (rgn.length < 2) rgn = null; rgnSlot = 0; renderRgn(); };
  }
  // ---------------------------------------------------------------- 씬 LoRA
  let sLoras = [];
  function renderSceneLoras() {
    const box = el("sceneLoraList"); box.innerHTML = "";
    const files = (LORA_FILES || []).slice();
    sLoras.forEach((x, i) => {
      const r = document.createElement("div"); r.className = "slr" + (x.on === false ? " off" : "");
      const fl = files.includes(x.file) || !x.file ? files : [x.file, ...files];
      r.innerHTML = `<input type="checkbox" ${x.on === false ? "" : "checked"} title="켜기/끄기">`
        + `<select>${fl.map((f) => `<option value="${esc(f)}" ${f === x.file ? "selected" : ""}>${esc(f.replace(/\.safetensors$/, ""))}</option>`).join("")}</select>`
        + `<input type="number" min="-2" max="2" step="0.05" value="${x.weight ?? 1}" title="가중치">`
        + `<select title="적용 대상">${["그림 전체", "1번 영역", "2번 영역", "3번 영역", "4번 영역"].map((t, k) => `<option value="${k}" ${k === (x.target || 0) ? "selected" : ""}>${t}</option>`).join("")}</select>`
        + `<button type="button" class="ghost small" title="빼기">✕</button>`;
      const q = r.querySelectorAll("select"), n = r.querySelector("input[type=number]");
      r.querySelector("input[type=checkbox]").onchange = (e) => { x.on = e.target.checked; renderSceneLoras(); };
      q[0].onchange = () => { x.file = q[0].value; };
      n.onchange = () => { x.weight = Math.max(-2, Math.min(2, parseFloat(n.value) || 0)); n.value = x.weight; };
      q[1].onchange = () => { x.target = Number(q[1].value); };
      r.querySelector("button").onclick = () => { sLoras.splice(i, 1); renderSceneLoras(); };
      box.appendChild(r);
    });
  }
  async function openSceneLoras() {
    sLoras = JSON.parse(JSON.stringify(editingScene.loras || []));
    const cl = editingScene.char_lora || {};
    el("sceneCharLora").value = cl.mode || ""; el("sceneCharLoraW").value = cl.weight ?? 0.6; el("sceneCharLoraW").hidden = cl.mode !== "weight";
    renderSceneLoras(); await loraFiles(); renderSceneLoras();
  }
  function sceneCharLoraVal() {
    const m = el("sceneCharLora").value;
    return m === "off" ? { mode: "off" } : m === "weight" ? { mode: "weight", weight: parseFloat(el("sceneCharLoraW").value) || 0.6 } : null;
  }
  // ---------------------------------------------------------------- 씬 추가 캐릭터
  let sChars = [];
  function renderSceneChars() {
    const box = el("sceneCharChips"); box.innerHTML = "";
    sChars.forEach((id, i) => {
      const c = LIB.characters.find((x) => x.id === id);
      const s = document.createElement("span"); s.className = "chip";
      s.innerHTML = `${esc(c ? c.name : "(지워진 캐릭터)")} <button type="button" title="빼기">✕</button>`;
      s.querySelector("button").onclick = () => { sChars.splice(i, 1); renderSceneChars(); };
      box.appendChild(s);
    });
    if (!sChars.length) box.innerHTML = '<span class="hint">없음</span>';
    const sel = el("sceneCharPick"); sel.innerHTML = '<option value="">캐릭터 고르기…</option>';
    const fname = (fid) => (LIB.char_folders.find((f) => f.id === fid) || {}).name || "";
    for (const c of [...LIB.characters].sort((a, b) => (fname(a.folder_id) + a.name).localeCompare(fname(b.folder_id) + b.name, "ko"))) {
      if (sChars.includes(c.id)) continue;
      sel.add(new Option((fname(c.folder_id) ? fname(c.folder_id) + " / " : "") + c.name, c.id));
    }
    el("sceneCharAdd").disabled = sChars.length >= 4;
  }
  function rgnVal() { return rgn && rgn.length >= 2 ? rgn.map((b) => ({ x: b.x, y: b.y, w: b.w, h: b.h })) : null; }
  function openScene(sc) {
    const g = curGroup(); if (!g) return toast("먼저 씬 그룹을 만드세요");
    editingScene = sc || { id: null, group_id: g.id, name: "", prompt: "", negative: "", width: null, height: null, count: 1 };
    el("sceneEditor").hidden = false; el("sceneName").value = editingScene.name || ""; el("scenePrompt").value = editingScene.prompt || "";
    el("sceneNeg").value = editingScene.negative || ""; el("sceneW").value = editingScene.width || ""; el("sceneH").value = editingScene.height || "";
    el("sceneCount").value = editingScene.count || 1; el("sceneDel").disabled = !editingScene.id; el("sceneName").focus(); markScenePre();
    rgn = editingScene.regions ? JSON.parse(JSON.stringify(editingScene.regions)) : null; rgnSlot = 0; renderRgn();
    el("sceneAlias").value = editingScene.alias || ""; openSceneLoras();
    sChars = (editingScene.char_ids || []).slice(); renderSceneChars();
  }

  // ---------------------------------------------------------------- 조합 미리보기
  // 씬 목록 줄의 배경 선택(공유 배경 + 캐릭터 전용 배경)
  function bgOptions(s, first) {
    s.innerHTML = ""; s.add(new Option(first, "")); s.add(new Option("배경 없음", "none"));
    for (const b of LIB.backgrounds || []) s.add(new Option(b.name, b.id));
    for (const c of LIB.characters || []) for (const b of c.backgrounds || []) s.add(new Option(`${c.name}: ${b.name}`, b.id));
  }
  function bgName(id) {
    if (id === "none") return "배경 없음";
    const b = (LIB.backgrounds || []).find((x) => x.id === id) || (LIB.characters || []).flatMap((c) => c.backgrounds || []).find((x) => x.id === id);
    return b ? b.name : "";
  }
  function fillSceneBg() {
    const s = el("sceneBg"); if (!s || !LIB) return;
    const g = curGroup(), gb = g && g.bg_id ? bgName(g.bg_id) : "";
    bgOptions(s, gb ? `그룹 설정대로 (${gb})` : "그룹·캐릭터 설정대로");
    const ok = [...s.options].some((o) => o.value === (S.sceneBg || ""));
    if (!ok) S.sceneBg = "";
    s.value = S.sceneBg || "";
    s.classList.toggle("on", !!S.sceneBg);
  }
  function composeRequest() {
    const s = sel(), c = cur();
    return { family: S.family, scene_ids: s.scene_ids.slice(), compose: { fixed_id: s.fixed_id, character_ids: s.character_ids, scene_id: s.scene_id,
      extra: el("prompt").value, extra_negative: el("negative").value, region_split: S.regionSplit !== false, bg_override: S.sceneBg || "" }, escape_parens: !!c.escapeParens };
  }
  function schedulePreview() { clearTimeout(previewTimer); previewTimer = setTimeout(preview, 200); }
  async function preview() {
    try {
      const r = await api("/api/compose", composeRequest()); lastCompose = r;
      if (window.updateKoWarn) window.updateKoWarn();
      const F = fam(), parts = el("composeParts"); parts.innerHTML = "";
      const label = { fixed_front: "앞 고정", character: "캐릭터", outfit: "의상", fixed_back: "뒤 고정", background: "배경", scene: "씬", extra: "추가" };
      for (const p of r.parts) { const b = document.createElement("span"); b.className = "chip " + p.kind; b.textContent = `${label[p.kind]}: ${p.name}`; b.title = p.text; parts.appendChild(b); }
      const vq = (F.variants || {})[cur().variant] || {}, qpx = vq.quality_prefix ?? F.quality_prefix;
      const qp = cur().qualityPrefix && qpx ? qpx : "";
      el("composeFinal").textContent = r.prompt ? qp + r.prompt : "(비어 있음 — 고정·캐릭터·씬을 고르거나 추가 프롬프트를 입력하세요)";
      const v = variantCfg(), cfgNow = Number(el("cfg").value || cur().cfg);
      el("composeNegHead").textContent = "네거티브 조합" + (v.cfg_max <= 1 ? " — 이 변형은 네거티브를 지원하지 않아 무시됩니다" : cfgNow > 1 ? " — 적용됨" : " — CFG 1 이라 지금은 적용되지 않음");
      el("composeNeg").textContent = r.negative || "-";
      el("composeNeg").style.opacity = v.cfg_max <= 1 || cfgNow <= 1 ? 0.5 : 1;
      const nb = el("composeNotes"); nb.innerHTML = "";
      for (const n of r.notes || []) { const d = document.createElement("p"); d.className = "hint " + (n.level === "warn" ? "kowarn" : ""); d.textContent = (n.level === "warn" ? "⚠ " : "ℹ ") + n.text; nb.appendChild(d); }
      nb.hidden = !(r.notes || []).length;
      const sz = r.scene_size;
      if (sz && el("useSceneSize").checked) el("dimsText").title = `선택한 씬의 지정 크기 ${sz[0]}×${sz[1]} 는 '이 그룹 전체 생성' 때 적용됩니다`;
    } catch (e) { el("composeFinal").textContent = "조합 미리보기 오류: " + e.message; }
  }

  // ---------------------------------------------------------------- 이벤트
  function bindTabs(tabsId, prefix) {
    for (const t of document.querySelectorAll(`#${tabsId} .tab`)) {
      t.onclick = () => {
        for (const x of document.querySelectorAll(`#${tabsId} .tab`)) x.classList.toggle("on", x === t);
        for (const x of document.querySelectorAll(`[id^=${prefix}]`)) x.hidden = x.id !== prefix + t.dataset.tab;
        if (tabsId === "sideTabs" && t.dataset.tab === "gallery") window.GALLERY && GALLERY.refresh();
      };
    }
  }
  function bind() {
    bindTabs("libTabs", "pane-"); bindTabs("sideTabs", "side-");
    el("fixedSel").onchange = () => { sel().fixed_id = el("fixedSel").value || null; saveLocal(); renderFixed(); schedulePreview(); };
    el("fixedNew").onclick = async () => { const r = await upsert("fixed", { name: "새 고정 프롬프트", front: "", back: "", negative: "" }); sel().fixed_id = r.id; saveLocal(); renderFixed(); schedulePreview(); };
    el("fixedDup").onclick = async () => { const f = LIB.fixed.find((x) => x.id === sel().fixed_id); if (!f) return; const r = await upsert("fixed", { ...f, id: null, name: f.name + " 사본" }); sel().fixed_id = r.id; saveLocal(); renderFixed(); };
    el("fixedDel").onclick = async () => { const f = LIB.fixed.find((x) => x.id === sel().fixed_id); if (!f || !(await askConfirm(`'${f.name}' 을(를) 삭제할까요?`))) return; await del("fixed", f.id); sel().fixed_id = null; saveLocal(); renderFixed(); schedulePreview(); };
    el("fixedSave").onclick = async () => { const id = sel().fixed_id; if (!id) return; await upsert("fixed", { id, name: el("fixedName").value, front: el("fixedFront").value, back: el("fixedBack").value, negative: el("fixedNeg").value }); renderFixed(); schedulePreview(); toast("고정 프롬프트를 저장했습니다"); };
    el("charSearch").oninput = renderChars;
    el("charClear").onclick = () => { sel().character_ids = []; saveLocal(); renderChars(); schedulePreview(); };
    el("regionSplit").checked = S.regionSplit !== false;
    el("sceneBg").onchange = () => { S.sceneBg = el("sceneBg").value; saveLocal(); fillSceneBg(); schedulePreview(); };
    el("regionSplit").onchange = () => { S.regionSplit = el("regionSplit").checked; saveLocal(); schedulePreview(); };
    el("charNew").onclick = () => openChar(null);
    el("folderNew").onclick = () => openFolder({ id: null, name: "", parent_id: null, color: "#6fd0b0" });
    el("folderClose").onclick = () => { el("folderModal").hidden = true; };
    el("folderSave").onclick = async () => {
      const f = editingFolder; if (!f) return;
      const name = el("folderName").value.trim(); if (!name) return toast("폴더 이름을 입력하세요");
      try {
        await upsert("char_folder", { id: f.id, name, parent_id: el("folderParent").value || null, color: el("folderColor").value });
        if (f.parent_id && S.libCollapsed) S.libCollapsed[f.parent_id] = false;
        el("folderModal").hidden = true; saveLocal(); renderChars(); toast(f.id ? "폴더를 저장했습니다" : "폴더를 만들었습니다");
      } catch (e) { toast(e.message, 5000); }
    };
    el("folderDel").onclick = async () => {
      const f = editingFolder; if (!f || !f.id) return;
      if (!(await askConfirm(`'${f.name}' 폴더를 삭제할까요? 안의 캐릭터와 하위 폴더는 지우지 않고 한 단계 위로 옮깁니다.`))) return;
      await del("char_folder", f.id); el("folderModal").hidden = true; renderChars();
    };
    for (const h of document.querySelectorAll(".opthead")) h.onclick = () => { S.charOptFold = S.charOptFold || {}; S.charOptFold[h.dataset.opt] = !S.charOptFold[h.dataset.opt]; saveLocal(); renderCharOpts(); };
    el("charBgAdd").onclick = () => openOpt("bg", null, null);
    el("charOutfitAdd").onclick = () => openOpt("outfit", null, null);
    el("optCancel").onclick = closeOpt;
    el("optSave").onclick = async () => {
      if (!optEdit) return;
      const { kind, id, shared: was } = optEdit, want = el("optShared").checked, list = optList(kind);
      const data = { name: el("optName").value.trim() || "이름 없음", prompt: el("optPrompt").value, negative: el("optNeg").value };
      try {
        if (!id) {
          if (want) await upsert(POOL_KIND[kind], data);
          else list.push({ id: Math.random().toString(16).slice(2, 12), ...data });
        } else if (was && want) {
          await upsert(POOL_KIND[kind], { id, ...data });
        } else if (!was && !want) {
          Object.assign(list.find((o) => o.id === id) || {}, data);
        } else if (!was && want) { // 이 캐릭터 전용 → 공유
          await api("/api/library/share_option", { kind, item: { id, ...data }, shared: true, char_id: editingChar.id });
          const i = list.findIndex((o) => o.id === id); if (i >= 0) list.splice(i, 1);
          await syncOwnLists(); toast(`'${data.name}' 을(를) 모든 캐릭터와 공유합니다`);
        } else { // 공유 → 이 캐릭터 전용
          const others = optUsers(kind, id, editingChar.id);
          if (others.length && !(await askConfirm(`공유를 끄면 이 항목은 이 캐릭터 전용이 됩니다. 이미 고른 다른 캐릭터 ${others.length}명(${others.slice(0, 5).join(", ")}${others.length > 5 ? " 등" : ""})에게는 각자 전용 사본을 남겨 선택이 유지됩니다. 계속할까요?`))) return;
          await api("/api/library/share_option", { kind, item: { id, ...data }, shared: false, char_id: editingChar.id });
          await syncOwnLists();
          if (!editingChar.id && !list.find((o) => o.id === id)) list.push({ id, ...data });
          toast(`'${data.name}' 을(를) 이 캐릭터 전용으로 바꿨습니다`);
        }
      } catch (e) { return toast(e.message, 5000); }
      closeOpt(); saveOpts();
    };
    el("optDel").onclick = async () => {
      if (!optEdit || !optEdit.id) return;
      const { kind, id, shared } = optEdit;
      if (shared) {
        const o = sharedOpts(kind).find((x) => x.id === id), others = optUsers(kind, id, editingChar.id);
        if (!(await askConfirm(`공유 항목 '${o ? o.name : ""}' 을(를) 지울까요?${others.length ? ` 이 항목을 고른 다른 캐릭터 ${others.length}명에게서도 빠집니다.` : ""}`))) return;
        await del(POOL_KIND[kind], id);
      } else {
        const list = optList(kind), o = list.find((x) => x.id === id);
        if (!(await askConfirm(`'${o ? o.name : ""}' 을(를) 지울까요?`))) return;
        list.splice(list.indexOf(o), 1);
      }
      if (kind === "bg" && editingChar.bg_id === id) editingChar.bg_id = null;
      editingChar.outfit_ids = (editingChar.outfit_ids || []).filter((x) => x !== id);
      closeOpt(); saveOpts();
    };
    el("charClose").onclick = () => closeChar(false);
    // 창 바깥(어두운 배경)을 누르면 닫는다. 창 안에서 끌다가 바깥에서 놓은 경우는 닫지 않는다
    let downOut = false;
    el("charEditor").addEventListener("mousedown", (e) => { downOut = e.target === el("charEditor"); });
    el("charEditor").addEventListener("click", (e) => { if (downOut && e.target === el("charEditor")) closeChar(true); downOut = false; });
    el("charRefPick").onclick = () => el("charRefFile").click();
    el("charRefThumb").onclick = () => el("charRefFile").click();
    el("charRefFile").onchange = (e) => { uploadCharRef(e.target.files[0]); e.target.value = ""; };
    el("charRefThumb").ondragover = (e) => { e.preventDefault(); el("charRefThumb").classList.add("over"); };
    el("charRefThumb").ondragleave = () => el("charRefThumb").classList.remove("over");
    el("charRefThumb").ondrop = (e) => { e.preventDefault(); el("charRefThumb").classList.remove("over"); uploadCharRef(e.dataTransfer.files[0]); };
    el("charRefDel").onclick = async () => { editingChar.ref = null; await saveCharRef(); };
    el("charRefOn").onchange = async () => { editingChar.ref_on = el("charRefOn").checked; await saveCharRef(); };
    el("charSave").onclick = async () => {
      const r = await upsert("character", { id: editingChar.id, name: el("charName").value, folder_id: el("charFolder").value || null, prompt: el("charPrompt").value, negative: el("charNeg").value,
        backgrounds: editingChar.backgrounds || [], bg_id: editingChar.bg_id || null, outfits: editingChar.outfits || [], outfit_ids: editingChar.outfit_ids || [],
        ref: editingChar.ref || null, ref_on: editingChar.ref_on !== false, lora: charLoraVal() });
      editingChar = JSON.parse(JSON.stringify(r)); el("charDel").disabled = false; renderChars(); renderCharOpts(); schedulePreview(); charSnap = charFields(); toast("캐릭터를 저장했습니다");
    };
    el("charDel").onclick = async () => { if (!editingChar?.id || !(await askConfirm(`'${editingChar.name}' 캐릭터를 삭제할까요?`))) return; await del("character", editingChar.id); el("charEditor").hidden = true; renderChars(); schedulePreview(); };
    el("groupSel").onchange = () => { S.libGroup = el("groupSel").value || null; saveLocal(); renderScenes(); };
    el("groupNew").onclick = async () => { const name = await askText("새 씬 그룹 이름", ""); if (!name || !name.trim()) return; const r = await upsert("scene_group", { name: name.trim() }); S.libGroup = r.id; saveLocal(); renderScenes(); };
    el("groupEdit").onclick = () => { const g = curGroup(); if (!g) return; el("groupEditor").hidden = false; el("groupName").value = g.name; el("groupW").value = g.width || ""; el("groupH").value = g.height || "";
      bgOptions(el("groupBg"), "캐릭터 설정대로"); el("groupBg").value = g.bg_id && [...el("groupBg").options].some((o) => o.value === g.bg_id) ? g.bg_id : ""; };
    el("groupClose").onclick = () => { el("groupEditor").hidden = true; };
    el("groupSave").onclick = async () => { const g = curGroup(); if (!g) return; await upsert("scene_group", { id: g.id, name: el("groupName").value, width: el("groupW").value, height: el("groupH").value, bg_id: el("groupBg").value }); el("groupEditor").hidden = true; renderScenes(); schedulePreview(); };
    el("groupDel").onclick = async () => { const g = curGroup(); if (!g || !(await askConfirm(`'${g.name}' 그룹과 안의 씬을 모두 삭제할까요?`))) return; await del("scene_group", g.id); S.libGroup = null; el("groupEditor").hidden = true; renderScenes(); schedulePreview(); };
    el("sceneNone").onchange = () => setScenes([]);
    el("sceneSelAll").onclick = () => {
      const g = curGroup(); if (!g) return;
      const ids = LIB.scenes.filter((x) => x.group_id === g.id).sort(bySort).map((x) => x.id), s = sel();
      const allOn = ids.every((id) => s.scene_ids.includes(id));
      setScenes(allOn ? s.scene_ids.filter((x) => !ids.includes(x)) : [...s.scene_ids, ...ids]);
    };
    el("btnSceneSel").onclick = () => window.generateScenes && generateScenes(null, sel().scene_ids.slice());
    el("sceneNew").onclick = () => openScene(null);
    el("sceneClose").onclick = () => { el("sceneEditor").hidden = true; editingScene = null; };
    el("sceneSave").onclick = async () => {
      const r = await upsert("scene", { id: editingScene.id, group_id: editingScene.group_id, name: el("sceneName").value, prompt: el("scenePrompt").value, negative: el("sceneNeg").value, width: el("sceneW").value, height: el("sceneH").value, count: el("sceneCount").value, regions: rgnVal(),
        alias: el("sceneAlias").value.trim(), loras: sLoras.filter((x) => x.file), char_lora: sceneCharLoraVal(), char_ids: sChars.slice() });
      editingScene = r; el("sceneDel").disabled = false; renderScenes(); schedulePreview(); toast("씬을 저장했습니다");
    };
    el("sceneDel").onclick = async () => { if (!editingScene?.id || !(await askConfirm(`'${editingScene.name}' 씬을 삭제할까요?`))) return; await del("scene", editingScene.id); el("sceneEditor").hidden = true; renderScenes(); schedulePreview(); };
    el("btnSceneBatch").onclick = () => window.generateScenes && generateScenes(curGroup());
    for (const b of document.querySelectorAll("#sceneSizePre [data-wh]")) b.onclick = () => {
      const [w, h] = (b.dataset.wh || "").split("x"); el("sceneW").value = w || ""; el("sceneH").value = h || ""; markScenePre(); renderRgn();
    };
    el("sceneW").oninput = el("sceneH").oninput = () => { markScenePre(); renderRgn(); };
    rgnBind();
    el("sceneCharAdd").onclick = () => {
      const id = el("sceneCharPick").value; if (!id) return toast("추가할 캐릭터를 고르세요");
      if (sChars.length >= 4) return toast("씬 추가 캐릭터는 4명까지입니다");
      if (!sChars.includes(id)) sChars.push(id); renderSceneChars();
    };
    el("sceneCharPick").ondblclick = () => el("sceneCharAdd").click();
    el("sceneCharLora").onchange = () => { el("sceneCharLoraW").hidden = el("sceneCharLora").value !== "weight"; };
    el("sceneLoraAdd").onclick = async () => {
      if (sLoras.length >= 6) return toast("씬 LoRA 는 6개까지입니다");
      const f = await loraFiles(); sLoras.push({ file: f[0] || "", weight: 0.8, target: 0, on: true }); renderSceneLoras();
    };
    el("sceneBulkSizeSet").onclick = async () => {
      const g = curGroup(); if (!g) return;
      const v = el("sceneBulkSize").value, label = el("sceneBulkSize").selectedOptions[0].textContent;
      const [w, h] = v ? v.split("x").map(Number) : [null, null];
      const inGroup = LIB.scenes.filter((x) => x.group_id === g.id), s = sel();
      const picked = inGroup.filter((x) => s.scene_ids.includes(x.id));
      const list = picked.length ? picked : inGroup;
      if (!list.length) return toast("바꿀 씬이 없습니다");
      const target = picked.length ? `고른 씬 ${list.length}개` : `'${g.name}' 의 씬 ${list.length}개 전체`;
      if (!(await askConfirm(`${target}의 해상도를 ${label}(으)로 바꿀까요?`))) return;
      let n = 0;
      for (const sc of list) {
        if ((sc.width || null) === w && (sc.height || null) === h) continue;
        await api("/api/library/upsert", { kind: "scene", item: { id: sc.id, width: w ?? "", height: h ?? "" } }); n++;
      }
      await load(); renderScenes(); schedulePreview(); toast(`${target} 중 ${n}개의 해상도를 바꿨습니다`);
    };
    for (const b of document.querySelectorAll("[data-sf]")) b.onclick = () => { S.sceneFilter = b.dataset.sf; saveLocal(); renderScenes(); };
    el("sceneBulkSet").onclick = async () => {
      const g = curGroup(); if (!g) return;
      const n = Math.max(1, Math.min(50, Number(el("sceneBulkCount").value) || 1));
      const list = LIB.scenes.filter((x) => x.group_id === g.id);
      if (!list.length || !(await askConfirm(`'${g.name}' 의 씬 ${list.length}개 매수를 모두 ${n}장으로 바꿀까요? (총 ${n * list.length}장)`))) return;
      for (const sc of list) if ((sc.count || 1) !== n) await api("/api/library/upsert", { kind: "scene", item: { id: sc.id, count: n } });
      await load(); renderScenes(); toast(`씬 ${list.length}개를 ${n}장으로 지정했습니다`);
    };
    el("escapeParens").onchange = () => { cur().escapeParens = el("escapeParens").checked; saveLocal(); schedulePreview(); };
    for (const id of ["prompt", "negative", "cfg"]) el(id).addEventListener("input", schedulePreview);
    el("qualityPrefix").addEventListener("change", schedulePreview);
    // NAIS3 가져오기
    el("btnImport").onclick = async () => {
      el("importModal").hidden = false; el("importResult").innerHTML = ""; el("importGo").disabled = true;
      try { const r = await api("/api/nais3/find"); if (!el("importPath").value && r.candidates.length) el("importPath").value = r.candidates[0]; } catch (e) {}
    };
    el("importClose").onclick = () => { el("importModal").hidden = true; };
    const doImport = async (dry) => {
      const body = { path: el("importPath").value, dry_run: dry, options: { weights: el("optWeights").checked, artist_at: el("optArtist").checked, newlines: el("optNewlines").checked, underscores: el("optUnderscore").checked } };
      try {
        const r = await api("/api/nais3/import", body), s = r.summary;
        el("importResult").innerHTML = `<p><b>${dry ? "미리보기" : "가져오기 완료"}</b> — 고정 프롬프트 ${s.fixed} · 캐릭터 폴더 ${s.char_folders} · 캐릭터 ${s.characters} · 씬 그룹 ${s.scene_groups} · 씬 ${s.scenes}<br>가져오지 않음: 캐릭터 참조 이미지 ${s.character_refs_skipped} · 바이브 ${s.vibes_skipped} · 조각 ${s.fragments_skipped}</p>`
          + (r.samples.length ? "<table>" + r.samples.map((x) => `<tr><td>${x.kind} · ${esc(x.name)}</td><td>변환 전: ${esc(x.before)}<br>변환 후: ${esc(x.after)}</td></tr>`).join("") + "</table>" : "")
          + `<p class="hint">${r.notes.map(esc).join("<br>")}</p>`;
        el("importGo").disabled = !dry;
        if (!dry) { await load(); renderAll(); toast("NAIS3 백업을 가져왔습니다"); }
      } catch (e) { el("importResult").innerHTML = `<p class="formerr">${esc(e.message)}</p>`; }
    };
    el("importPreview").onclick = () => doImport(true);
    el("importGo").onclick = async () => { if (await askConfirm("라이브러리에 추가할까요? (기존 항목은 그대로 둡니다)")) doImport(false); };
  }
  function renderAll() {
    renderFixed(); renderChars(); renderScenes();
    const c = cur(); if (c.escapeParens === undefined) c.escapeParens = S.family === "anima";
    el("escapeParens").checked = !!c.escapeParens;
    schedulePreview();
  }
  async function init() { await load(); bind(); renderAll(); }
  return { init, renderAll, schedulePreview, composeRequest, lib: () => LIB, sel, last: () => lastCompose, loadSceneStats, renderScenes, renderFixed,
    reload: async () => { await load(); renderAll(); } };
})();
