"use strict";
// 화면 배치·편의 기능(NAIS3 식 구성): 상단 탭 기억, 테마, 히스토리 패널, 접기, 프롬프트 색 표시,
// 생성 파라미터 요약·창, 개수 스테퍼, 슬라이더, 단축키. 생성 로직은 app.js / lib.js / gallery.js 그대로 쓴다.
window.UI = (() => {
  const q = (id) => document.getElementById(id);
  const escH = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  let U = { theme: "dark", hist: true, folds: {}, galCols: 4, sceneCols: 4, top: "gen", sub: "chars" };
  try { Object.assign(U, JSON.parse(localStorage.getItem("lis_ui") || "{}")); } catch (e) {}
  const save = () => { try { localStorage.setItem("lis_ui", JSON.stringify(U)); } catch (e) {} };
  // 뒤에 있을수록 위에 뜨는 창(Esc 는 위에서부터 닫는다)
  const MODALS = ["paramModal", "fixedModal", "charEditor", "folderModal", "sceneEditor", "groupEditor", "importModal", "zipModal", "llmModal", "imModal", "inpaintModal", "llmHelpModal", "rpModal", "autoModal", "acModal", "layModal"];
  const HL_IDS = ["prompt", "negative", "fixedFront", "fixedBack", "fixedNeg", "charPrompt", "charNeg", "scenePrompt", "sceneNeg",
    "optPrompt", "optNeg", "ipPrompt", "ipNeg"];

  // ------------------------------------------------------------ 프롬프트 색 표시
  // (태그:가중치) 묶음 · @작가 · \( 괄호 글자 · 쉼표를 색으로 구분한다. 글자 폭이 바뀌지 않게 색만 바꾼다.
  const RX = /(\((?:[^()\\]|\\.)*:\s*-?\d+(?:\.\d+)?\s*\))|(@[^,()\n]+)|(\\[()[\]])|(,)/g;
  function weightClass(w) { return w <= 0 ? "wneg" : w < 1 ? "wlow" : w > 2 ? "whi2" : w > 1 ? "whi" : "wone"; }
  function hlHTML(text) {
    let out = "", last = 0;
    text.replace(RX, (m, grp, art, esc, comma, off) => {
      out += escH(text.slice(last, off));
      if (grp) {
        const w = parseFloat((grp.match(/:\s*(-?\d+(?:\.\d+)?)\s*\)$/) || [0, 1])[1]);
        const inner = escH(grp).replace(/@[^,()\n<]+/g, (a) => `<span class="art">${a}</span>`);
        out += `<span class="${weightClass(w)}" >${inner}</span>`;
      } else if (art) out += `<span class="art">${escH(art)}</span>`;
      else if (esc) out += `<span class="escp">${escH(esc)}</span>`;
      else out += '<span class="cm">,</span>';
      last = off + m.length; return m;
    });
    out += escH(text.slice(last));
    return out + (text.endsWith("\n") || !text ? " " : "");
  }
  function ensureWrap(ta) {
    if (!ta) return null;
    if (ta.parentElement && ta.parentElement.classList.contains("hlwrap")) return ta.parentElement;
    const w = document.createElement("div"); w.className = "hlwrap";
    const pre = document.createElement("pre"); pre.className = "hl"; pre.setAttribute("aria-hidden", "true");
    ta.parentNode.insertBefore(w, ta); w.appendChild(pre); w.appendChild(ta);
    return w;
  }
  function tagCount(t) { return t.split(",").map((x) => x.trim()).filter(Boolean).length; }
  function grow(ta) {
    if (!ta.offsetParent) return; // 접혀 있거나 숨은 창
    ta.style.height = "auto"; ta.style.flexGrow = 0; // 새 배치에서는 남는 높이를 채우므로, 글 높이를 잴 때만 멈춘다
    const max = Math.round(window.innerHeight * (ta.id === "prompt" ? 0.42 : 0.32));
    ta.style.height = Math.max(ta.id === "negative" ? 56 : 84, Math.min(ta.scrollHeight + 2, max)) + "px"; ta.style.flexGrow = "";
  }
  function refreshHL(ta, force) {
    if (!ta) return;
    const pre = ta.parentElement && ta.parentElement.querySelector("pre.hl"); if (!pre) return;
    if (!force && ta._hlv === ta.value && ta._hlw === ta.offsetWidth) return;
    ta._hlv = ta.value; ta._hlw = ta.offsetWidth;
    pre.innerHTML = hlHTML(ta.value);
    grow(ta); pre.scrollTop = ta.scrollTop;
    if (ta.id === "prompt") { const n = tagCount(ta.value); q("promptCount").textContent = n ? `태그 ${n} · ${ta.value.length}자` : ""; }
    if (ta.id === "negative") { const n = tagCount(ta.value); q("negCount").textContent = n ? `태그 ${n}` : ""; }
  }
  function refreshAllHL(force) { for (const id of HL_IDS) refreshHL(q(id), force); }

  // ------------------------------------------------------------ 생성 파라미터 요약
  function updateSummary() {
    if (typeof CFG === "undefined" || !CFG) return;
    const w = q("width").value, h = q("height").value, st = q("steps").value, cf = q("cfg").value;
    const smp = q("sampler").value, sch = q("scheduler").value, rnd = q("randomSeed").checked, sd = q("seed").value;
    const ex = q("exportPreset"), exl = ex.value && ex.value !== "none" ? (ex.options[ex.selectedIndex] || {}).text : "";
    const parts = [`${w} × ${h}`, `${st}스텝`, `CFG ${cf}`, sch && sch !== "manual_turbo" ? `${smp} · ${sch}` : smp, rnd ? "시드 무작위" : `시드 ${sd || "?"}`];
    if (exl) parts.push("출력 " + exl.split(" ")[0]);
    if (q("qualityPrefix").checked && !q("qualityPrefixRow").hidden) parts.push("품질 태그");
    if ((q("assist").value || "none") !== "none") parts.push("도우미");
    try { const dl = window.DETAILUI && DETAILUI.label(); if (dl) parts.push(dl); } catch (e) {}
    q("paramText").textContent = parts.join(" · ");
    let badge = "";
    try { badge = fam().variants[cur().variant].label.split(" — ")[0]; } catch (e) {}
    q("paramBadge").textContent = badge;
    if (window.LAYOUT) LAYOUT.sync();
  }
  function syncRange(rid, nid) {
    const r = q(rid), n = q(nid);
    r.min = n.min || 0; r.max = n.max || 100; r.step = n.step || 1; r.value = n.value; r.disabled = n.disabled;
  }
  function bindRange(rid, nid) {
    const r = q(rid), n = q(nid);
    r.addEventListener("input", () => { n.value = r.value; n.dispatchEvent(new Event("input", { bubbles: true })); n.dispatchEvent(new Event("change", { bubbles: true })); updateSummary(); });
    n.addEventListener("input", () => { r.value = n.value; });
  }

  // ------------------------------------------------------------ 탭 · 테마 · 패널
  function applyTheme() {
    // 고를 수 있는 이름은 index.html 의 #themeSw 목록이 기준("system" 포함). 모르는 저장값은 dark 로 돌린다
    const items = [...document.querySelectorAll("#themeSw [data-theme]")];
    if (!items.some((b) => b.dataset.theme === U.theme)) U.theme = "dark";
    if (U.theme === "system") document.documentElement.removeAttribute("data-theme");
    else document.documentElement.setAttribute("data-theme", U.theme);
    let name = "";
    for (const b of items) {
      const on = b.dataset.theme === U.theme;
      b.classList.toggle("on", on); b.setAttribute("aria-checked", on ? "true" : "false");
      if (on) name = (b.querySelector(".thnm") || b).textContent.trim();
    }
    const tb = q("btnTheme"); if (tb) tb.title = "화면 테마" + (name ? " — " + name : "");
  }
  // 테마 목록 열고 닫기. 열면 지금 테마 항목에 초점을 둔다(↑↓ Home End 이동 · Enter/Space 적용 · Esc 닫기)
  function themeMenu(open) {
    const tb = q("btnTheme"), tm = q("themeSw"); if (!tb || !tm) return;
    tm.hidden = !open; tb.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) { q("appMenu").hidden = true; const cur = tm.querySelector("[data-theme].on") || tm.querySelector("[data-theme]"); if (cur) cur.focus(); }
  }
  function applyHist() { document.body.classList.toggle("nohist", !U.hist); q("btnHistToggle").classList.toggle("on", !!U.hist); placeLib(); }
  // 선별 갤러리에서만: 왼쪽 입력 패널을 접어 그림 영역을 넓힌다(기본은 펼침, 브라우저에 기억)
  function applyGalLeft() {
    if (nx()) { document.body.classList.remove("galnoleft"); LAYOUT.applyLeft(); return; } // 새 배치는 layout.js 가 접는다
    document.body.classList.toggle("galnoleft", U.galLeft === false); const b = q("galLeftToggle"); if (b) b.classList.toggle("on", U.galLeft !== false);
  }
  const nx = () => !!(window.LAYOUT && LAYOUT.on()); // 새 배치(A·B·C)를 쓰는 중인가
  // 캐릭터·참조·조합·히스토리 묶음은 오른쪽 패널에 둔다. 오른쪽 패널이 안 보일 때(숨김·선별 갤러리·좁은 창)는 왼쪽 아래로 옮긴다
  const WIDE = window.matchMedia("(min-width: 1121px)");
  function placeLib() {
    const lib = q("libBlock"); if (!lib) return;
    const right = WIDE.matches && !!U.hist && document.body.dataset.view !== "gallery" && document.body.dataset.view !== "chat" && !(nx() && LAYOUT.noRight());
    if (right && lib.parentElement !== q("libSlotRight")) q("libSlotRight").appendChild(lib);
    if (!right && lib.previousElementSibling !== q("libSlotLeft")) q("libSlotLeft").after(lib);
    document.body.classList.toggle("libright", right);
    q("histTab").hidden = !right;
    if (!right && q("histTab").classList.contains("on")) { const t = document.querySelector('#libTabs .tab[data-tab="chars"]'); if (t) t.click(); }
  }
  function applyCols() {
    q("galGrid").style.setProperty("--cols", U.galCols); q("sceneList").style.setProperty("--cols", U.sceneCols);
    for (const b of document.querySelectorAll("#galCols [data-c]")) b.classList.toggle("on", Number(b.dataset.c) === Number(U.galCols));
    for (const b of document.querySelectorAll("#sceneCols [data-c]")) b.classList.toggle("on", Number(b.dataset.c) === Number(U.sceneCols));
  }
  function topTab(name) { const t = document.querySelector(`#sideTabs .tab[data-tab="${name}"]`); if (t && !t.classList.contains("on")) t.click(); }
  function subTab(name) { const t = document.querySelector(`#libTabs .tab[data-tab="${name}"]`); if (t && !t.classList.contains("on")) t.click(); }
  function openModal(id) { const m = q(id); if (!m) return; m.hidden = false; setTimeout(() => refreshAllHL(true), 0); }
  function closeModal(id) { const m = q(id); if (m) m.hidden = true; if (id === "paramModal") updateSummary(); }
  // 접힘 기억: 기존 배치와 새 배치를 따로 둔다(새 배치는 네거티브·LoRA·모델이 처음에 접혀 있음)
  function folds() { return nx() ? (U.foldsN = U.foldsN || { negBody: true, loraBody: true, nxModelBody: true }) : U.folds; }
  function toggleFold(b) { const F = folds(); F[b.dataset.fold] = !F[b.dataset.fold]; save(); applyFolds(); refreshAllHL(true); }
  function applyFolds() {
    const F = folds();
    for (const b of document.querySelectorAll(".blkhead.fold")) {
      const body = q(b.dataset.fold), closed = !!F[b.dataset.fold]; if (!body) continue;
      body.hidden = closed; b.classList.toggle("closed", closed);
    }
  }

  // 화면 배치를 바꾼 뒤(layout.js): 패널·접기·열 수를 다시 맞춘다
  function relayout() { applyHist(); applyGalLeft(); applyCols(); applyFolds(); setTimeout(() => refreshAllHL(true), 50); }

  function init() {
    if (window.LAYOUT) LAYOUT.init();
    applyTheme(); applyHist(); applyGalLeft(); applyCols(); applyFolds();
    if (window.INPAINT) INPAINT.init();
    if (window.TAGAC) TAGAC.init();
    // 긴 안내문은 한 줄만 보이고, 누르면 펼친다
    for (const id of ["licenseNote", "modeNote", "promptHint", "negNote", "sceneBatchNote"]) {
      const n = q(id); if (!n) continue;
      n.classList.add("clamp", "c1");
      n.title = "누르면 전체 보기 / 접기";
      n.addEventListener("click", () => n.classList.toggle("open"));
    }
    // 툴바의 작은 펼침 메뉴(더보기·단축키): 버튼으로 열고, 바깥을 누르거나 항목을 누르면 닫는다
    for (const [btn, box] of [["galMore", "galMoreMenu"], ["galKeys", "galKeysMenu"]]) {
      const b = q(btn), m = q(box); if (!b || !m) continue;
      b.addEventListener("click", (e) => { e.stopPropagation(); const open = m.hidden; for (const x of document.querySelectorAll(".dropmenu")) x.hidden = true; m.hidden = !open; });
      m.addEventListener("click", (e) => { if (e.target.closest("button")) setTimeout(() => { m.hidden = true; }, 0); });
      document.addEventListener("click", (e) => { if (!m.hidden && !m.contains(e.target) && e.target !== b) m.hidden = true; });
    }
    for (const id of HL_IDS) ensureWrap(q(id));
    // 테마
    for (const b of document.querySelectorAll("#themeSw [data-theme]")) b.onclick = () => { U.theme = b.dataset.theme; save(); applyTheme(); };
    const tb = q("btnTheme"), tm = q("themeSw");
    tb.onclick = () => themeMenu(tm.hidden);
    // 바깥을 누르면 닫는다(다른 버튼이 전파를 막아도 닫히도록 캡처 단계에서 본다)
    document.addEventListener("click", (e) => { if (!tm.hidden && !tm.contains(e.target) && !tb.contains(e.target)) themeMenu(false); }, true);
    tm.addEventListener("keydown", (e) => {
      const items = [...tm.querySelectorAll("[data-theme]")], i = items.indexOf(document.activeElement);
      let to = -1;
      if (e.key === "ArrowDown") to = (i + 1) % items.length;
      else if (e.key === "ArrowUp") to = (i - 1 + items.length) % items.length;
      else if (e.key === "Home") to = 0;
      else if (e.key === "End") to = items.length - 1;
      else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); themeMenu(false); tb.focus(); return; }
      else if (e.key === "Tab") { themeMenu(false); return; }
      else { e.stopPropagation(); return; } // 목록 안에서 누른 글자 키가 갤러리 단축키로 새지 않게
      e.preventDefault(); e.stopPropagation(); items[to].focus();
    });
    q("galLeftToggle").onclick = () => { if (nx()) return LAYOUT.toggleLeft(); U.galLeft = U.galLeft === false; save(); applyGalLeft(); setTimeout(() => refreshAllHL(true), 50); };
    // 이름만 적는 창: Enter = 그 창의 주 버튼(한글 조합 중의 Enter 는 글자 확정이므로 넘긴다) · 열릴 때 이름 칸에 초점
    for (const [inp, btn] of [["zipName", "zipGo"], ["folderName", "folderSave"], ["groupName", "groupSave"]]) {
      q(inp).addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) { e.preventDefault(); e.stopPropagation(); q(btn).click(); } });
    }
    const focusOnOpen = { groupEditor: "groupName", charEditor: "charName", sceneEditor: "sceneName" };
    const fo = new MutationObserver((ms) => {
      // 새로 만드는 캐릭터·씬(이름이 비어 있음)과 그룹 편집은 이름 칸에서 바로 시작. 기존 항목을 고칠 때는 초점을 옮기지 않는다
      for (const m of ms) { const t = m.target, f = q(focusOnOpen[t.id]); if (!t.hidden && f) setTimeout(() => { if (!t.hidden && (t.id === "groupEditor" || !f.value)) { f.focus(); f.select(); } }, 30); }
    });
    for (const id of Object.keys(focusOnOpen)) fo.observe(q(id), { attributes: true, attributeFilter: ["hidden"] });
    // 히스토리 패널
    q("btnHistToggle").onclick = () => { U.hist = !U.hist; save(); applyHist(); setTimeout(() => refreshAllHL(true), 50); };
    // 메뉴
    const menu = q("appMenu");
    q("btnMenu").onclick = (e) => { e.stopPropagation(); themeMenu(false); menu.hidden = !menu.hidden; };
    document.addEventListener("click", (e) => { if (!menu.hidden && !menu.contains(e.target) && e.target !== q("btnMenu")) menu.hidden = true; });
    menu.addEventListener("click", (e) => { if (e.target.closest("button, a")) setTimeout(() => { menu.hidden = true; }, 0); });
    // 창 열고 닫기
    q("paramSummary").onclick = () => openModal("paramModal");
    q("fixedOpen").onclick = () => openModal("fixedModal");
    q("fixedSummary").onclick = () => openModal("fixedModal");
    for (const b of document.querySelectorAll("[data-close]")) b.addEventListener("click", () => closeModal(b.dataset.close));
    q("paramModal").addEventListener("mousedown", (e) => { if (e.target === q("paramModal")) closeModal("paramModal"); });
    const pm = q("paramModal"); pm.addEventListener("input", updateSummary); pm.addEventListener("change", () => setTimeout(updateSummary, 0));
    // 모달이 열릴 때 색 표시를 새로 그린다(값을 코드로 넣은 경우)
    const mo = new MutationObserver(() => setTimeout(() => refreshAllHL(true), 0));
    for (const id of MODALS) mo.observe(q(id), { attributes: true, attributeFilter: ["hidden"] });
    // 접기
    for (const b of document.querySelectorAll(".blkhead.fold")) b.onclick = () => toggleFold(b);
    // 개수 스테퍼
    const cnt = q("count"), clamp = (v) => Math.max(1, Math.min(8, Number(v) || 1));
    q("countMinus").onclick = () => { cnt.value = clamp(Number(cnt.value) - 1); };
    q("countPlus").onclick = () => { cnt.value = clamp(Number(cnt.value) + 1); };
    cnt.addEventListener("change", () => { cnt.value = clamp(cnt.value); });
    // 슬라이더
    bindRange("stepsRange", "steps"); bindRange("cfgRange", "cfg"); bindRange("refGuideRange", "refGuide"); bindRange("refStrRange", "refStr"); bindRange("refEndRange", "refEnd");
    // 프롬프트 색 표시
    for (const id of HL_IDS) {
      const ta = q(id); if (!ta) continue;
      ta.addEventListener("input", () => refreshHL(ta));
      ta.addEventListener("scroll", () => { const pre = ta.parentElement.querySelector("pre.hl"); if (pre) pre.scrollTop = ta.scrollTop; });
    }
    setInterval(() => { for (const id of HL_IDS) { const ta = q(id); if (ta && ta.offsetParent) refreshHL(ta); } }, 200);
    window.addEventListener("resize", () => refreshAllHL(true));
    WIDE.addEventListener("change", placeLib);
    // 상단 탭 · 하위 탭 기억
    for (const t of document.querySelectorAll("#sideTabs .tab")) t.addEventListener("click", () => {
      U.top = t.dataset.tab; save(); document.body.dataset.view = t.dataset.tab; placeLib();
      if (t.dataset.tab === "scene") LIBUI.loadSceneStats(true);
    });
    for (const t of document.querySelectorAll("#libTabs .tab")) t.addEventListener("click", () => { U.sub = t.dataset.tab; save(); setTimeout(() => refreshAllHL(true), 0); });
    document.body.dataset.view = "gen";
    // 열 수
    for (const b of document.querySelectorAll("#galCols [data-c]")) b.onclick = () => { U.galCols = Number(b.dataset.c); save(); applyCols(); };
    for (const b of document.querySelectorAll("#sceneCols [data-c]")) b.onclick = () => { U.sceneCols = Number(b.dataset.c); save(); applyCols(); };
    // 히스토리: 누르면 생성 화면에서 보기, 개수 표시, 씬 카드 장수 갱신
    q("histGrid").addEventListener("click", (e) => { if (e.target.closest(".hitem")) topTab("gen"); });
    let galT = null;
    new MutationObserver(() => {
      const n = q("histGrid").children.length; q("histCount").textContent = n ? n : "";
      if (document.body.dataset.view === "scene") LIBUI.loadSceneStats();
      if (document.body.dataset.view === "gallery") { clearTimeout(galT); galT = setTimeout(() => GALLERY.refresh(), 400); } // 인페인트 결과 등 새 이미지 반영
    }).observe(q("histGrid"), { childList: true });
    // 상단 진행 표시(다른 화면에 있어도 보이게)
    setInterval(() => {
      const busy = !q("btnCancel").disabled || q("queueList").children.length > 0;
      const tj = q("topJob"); tj.hidden = !busy;
      if (busy) {
        const w = q("progBar").style.width || "0%", ql = q("queueList"), qn = Number(ql.dataset.n) || ql.children.length;
        q("topProg").style.width = w;
        // 여러 장 묶음이면 어느 화면에서든 '완료/전체 · 남은 시간' 이 보이게(몇 시간짜리 대기열을 돌려 두고 선별할 때)
        let b = null; try { b = lastStatus && lastStatus.jobs.batch; } catch (e) {}
        const pct = Math.round(parseFloat(w) || 0);
        if (b && b.total > 1) {
          q("topJobText").textContent = `생성 ${(b.done + b.failed).toLocaleString()} / ${b.total.toLocaleString()}장` + (b.eta_sec != null ? ` · 남은 약 ${fmtDur(b.eta_sec)}` : "");
          document.title = `(${b.done + b.failed}/${b.total}) 로컬 스튜디오`;
        } else {
          q("topJobText").textContent = `생성 중 ${pct}%` + (qn ? ` · 대기 ${qn}` : "");
          document.title = `(${pct}%) 로컬 스튜디오`;
        }
        tj.title = q("jobTitle").textContent + (q("jobMsg").textContent ? " — " + q("jobMsg").textContent : "") + (qn ? ` · 대기 ${qn.toLocaleString()}개` : "");
      } else document.title = "로컬 스튜디오";
    }, 400);
    q("topJob").onclick = () => topTab("gen");
    // 단축키: Ctrl+Enter 생성, Esc 창 닫기
    document.addEventListener("keydown", (e) => {
      if (e.defaultPrevented) return;
      const ask = q("askModal");
      if (ask && !ask.hidden) return;
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        if (MODALS.some((id) => !q(id).hidden)) return; // 인페인트 창은 inpaint.js 가 처리
        e.preventDefault(); const gb = q(e.shiftKey ? "btnPriority" : "btnGenerate"); if (!gb.disabled) gb.click(); return;
      }
      if (e.key === "Escape") {
        if (!q("themeSw").hidden) { e.preventDefault(); themeMenu(false); q("btnTheme").focus(); return; }
        if (!q("appMenu").hidden) { q("appMenu").hidden = true; return; }
        // 인페인트·ZIP 창은 크게 보기 창 위에 뜨므로 먼저 닫는다
        for (const id of ["inpaintModal", "zipModal"]) if (!q(id).hidden) { e.preventDefault(); e.stopImmediatePropagation(); closeModal(id); return; }
        if (!q("viewer").hidden) return; // 크게 보기 창은 gallery.js 가 닫음
        for (const id of [...MODALS].reverse()) if (!q(id).hidden) { e.preventDefault(); if (id === "charEditor") q("charClose").click(); else closeModal(id); return; }
      }
    });
    // 기억한 화면으로 시작
    // ?tab=gallery 처럼 열면 그 탭으로(로컬 스튜디오 덱의 '선별 갤러리' 버튼). 주소의 ?tab= 은 지운다.
    const qp = new URLSearchParams(location.search), askTab = qp.get("tab");
    if (askTab) { qp.delete("tab"); history.replaceState(null, "", location.pathname + (qp.toString() ? "?" + qp : "") + location.hash); }
    topTab((askTab && document.querySelector(`#sideTabs .tab[data-tab="${CSS.escape(askTab)}"]`) ? askTab : "") || U.top || "gen"); if (window.LAYOUT) LAYOUT.quiet(() => subTab(U.sub || "chars")); else subTab(U.sub || "chars");
    UI.ready = true;
  }

  function afterRender() {
    syncRange("stepsRange", "steps"); syncRange("cfgRange", "cfg"); syncRange("refGuideRange", "refGuide"); syncRange("refStrRange", "refStr"); syncRange("refEndRange", "refEnd");
    updateSummary();
    try {
      const n = cur().mode !== "t2i" ? refs.length : 0;
      q("refBadge").textContent = n || "";
    } catch (e) {}
    setTimeout(() => refreshAllHL(true), 0);
  }
  function onModeChange(mode) {
    if (mode !== "t2i") { subTab("refs"); if (window.LAYOUT) LAYOUT.lib(); }
    else if (U.sub === "refs") { if (window.LAYOUT) LAYOUT.quiet(() => subTab("chars")); else subTab("chars"); }
  }
  function showSceneInGallery(name) {
    GALLERY.setScene(name); q("galStatus").value = "all";
    const t = document.querySelector('#sideTabs .tab[data-tab="gallery"]');
    if (t.classList.contains("on")) GALLERY.refresh(); else t.click();
  }
  return { init, afterRender, onModeChange, showSceneInGallery, updateSummary, refreshAllHL, relayout, toggleFold, ready: false };
})();
