"use strict";
// 화면 배치(☰ → 설정: 화면 배치). '기존' 은 원래 화면 그대로이고, A·B·C 는 같은 버튼·칸을 다른 자리로 옮겨 보여 준다.
// 버튼을 새로 만들지 않고 원래 요소를 옮기기만 하므로 기능·단축키는 app.js / gallery.js / llm*.js 가 그대로 맡는다.
// 옮길 때마다 원래 자리에 표식(주석 노드)을 남기고, 배치를 바꾸거나 '기존' 으로 돌아가면 표식 자리로 모두 되돌린다.
window.LAYOUT = (() => {
  const q = (id) => document.getElementById(id), one = (s) => document.querySelector(s);
  const KEY = "lis_layout", NAMES = ["now", "A", "B", "C"];
  // left: A 에서 선별 갤러리·채팅의 왼쪽 패널을 펼쳐 둘지(기본 접힘) · insp: C 의 입력 패널 · loupe: C 의 큰 그림
  let P = { name: "now", left: { gallery: false, chat: false }, insp: true, loupe: true };
  try {
    const s = JSON.parse(localStorage.getItem(KEY) || "{}");
    if (NAMES.includes(s.name)) P.name = s.name;
    if (s.left && typeof s.left === "object") P.left = { gallery: !!s.left.gallery, chat: !!s.left.chat };
    if (s.insp === false) P.insp = false;
    if (s.loupe === false) P.loupe = false;
  } catch (e) {}
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(P)); } catch (e) {} };
  let cur = "now", cmdPh = "", moved = [], made = [], obs = [];
  const body = document.body, view = () => body.dataset.view || "gen";
  const work = () => view() === "gallery" || view() === "chat"; // 입력 패널이 늘 필요하지는 않은 탭

  // ------------------------------------------------------------ 옮기기 · 되돌리기
  function mv(node, dest, before) {
    if (typeof node === "string") node = q(node);
    if (!node || !dest) return node;
    if (!node._nxHome) { const c = document.createComment("nx"); node.parentNode.insertBefore(c, node); node._nxHome = c; moved.push(node); }
    dest.insertBefore(node, before || null); return node;
  }
  const home = (node) => { if (node && node._nxHome) node._nxHome.after(node); };
  function mk(html, dest, before) {
    const t = document.createElement("template"); t.innerHTML = html.trim();
    const n = t.content.firstElementChild; dest.insertBefore(n, before || null); made.push(n); return n;
  }
  function wrap(node, cls) { const w = mk(`<div class="${cls}"></div>`, node.parentNode, node); mv(node, w); return w; }
  function watch(node, fn, opt) { if (!node) return; const o = new MutationObserver(fn); o.observe(node, opt || { childList: true, subtree: true, characterData: true }); obs.push(o); fn(); }
  function reset() {
    hidePop();
    for (const o of obs) o.disconnect(); obs = [];
    for (const n of moved) { n._nxHome.replaceWith(n); n._nxHome = null; } moved = [];
    if (cmdPh) { q("cmdIn").placeholder = cmdPh; cmdPh = ""; }
    for (const n of made) n.remove(); made = [];
    body.classList.remove("nx", "nxnoleft", "nxfly", "nxcmd", "nxnoinsp", "nxnoloupe");
    delete body.dataset.lay; delete body.dataset.insp;
    for (const b of curBtns()) b.classList.remove("on");
  }

  // ------------------------------------------------------------ 펼침 메뉴 (버튼 바로 옆에 뜨고, 화면 밖으로 나가지 않는다)
  let openP = null;
  const ic = (n) => `<svg class="ic"><use href="#i-${n}"/></svg>`;
  // items: 옮겨 넣을 요소(id·노드), "-" 는 구분선. o: { cls, title, wide, before, list }
  function pop(dest, label, items, o) {
    o = o || {};
    const w = mk(`<span class="menuwrap nxpw ${o.wcls || ""}"><button type="button" class="${o.cls || "ghost small"}" aria-haspopup="true" aria-expanded="false" title="${o.title || ""}"${o.title && label.startsWith("<svg") ? ` aria-label="${o.title}"` : ""}>${label}</button><div class="${o.plain ? "" : "menu "}nxpop ${o.pcls || ""}" hidden></div></span>`, dest, o.before);
    const m = w.lastElementChild;
    for (const it of items) { if (it === "-") m.appendChild(document.createElement("hr")); else mv(it, m); }
    w.firstElementChild.addEventListener("click", () => (openP === w ? hidePop() : showPop(w)));
    return w;
  }
  function placePop() {
    if (!openP) return;
    const b = openP.firstElementChild.getBoundingClientRect(), m = openP.lastElementChild, W = m.offsetWidth, H = m.offsetHeight;
    if (!b.width) return hidePop();
    let x, y;
    if (openP.closest(".nxrail")) { x = b.right + 6; y = b.top; }
    else { x = b.left + W > innerWidth - 8 ? b.right - W : b.left; y = b.bottom + 4; if (y + H > innerHeight - 8 && b.top - H - 4 >= 8) y = b.top - H - 4; }
    m.style.left = Math.max(8, Math.min(x, innerWidth - W - 8)) + "px";
    m.style.top = Math.max(8, Math.min(y, innerHeight - H - 8)) + "px";
  }
  const popRO = new ResizeObserver(placePop);
  function showPop(w) { hidePop(); openP = w; w.lastElementChild.hidden = false; w.firstElementChild.setAttribute("aria-expanded", "true"); placePop(); popRO.observe(w.lastElementChild); }
  function hidePop() { if (!openP) return; const w = openP; openP = null; popRO.disconnect(); w.lastElementChild.hidden = true; w.firstElementChild.setAttribute("aria-expanded", "false"); }
  document.addEventListener("click", (e) => {
    if (openP) {
      const m = openP.lastElementChild;
      // 메뉴의 버튼을 누르면 닫는다. 체크 칸·고르기 칸, 대기열·LoRA 학습처럼 안에서 계속 만지는 것은 열어 둔다
      if (m.contains(e.target)) { if (e.target.closest("button, a") && !e.target.closest(".queue, .lorasum, .nxkeep")) setTimeout(hidePop, 0); }
      else if (!openP.contains(e.target) && !e.target.closest(".modal, .lhfloat")) hidePop();
    }
    const inf = q("infoBox"); if (cur !== "now" && inf && inf.open && !inf.contains(e.target)) inf.open = false;
  }, true);
  addEventListener("resize", () => hidePop());
  document.addEventListener("scroll", (e) => { if (openP && e.target.contains && e.target.contains(openP.firstElementChild)) hidePop(); }, true);

  // ------------------------------------------------------------ 배치마다 같이 쓰는 조각
  const side = () => q("side-gallery"), curBtns = () => side().querySelectorAll("[data-cur]");
  // 한 줄 열 수: 숫자 버튼 여러 개 대신 − 5열 +
  function stepper(id, unit) {
    const c = q(id), bs = [...c.querySelectorAll("[data-c]")];
    const s = mk(`<span class="nxst" title="${c.title}"><button type="button" data-d="-1" aria-label="한 줄에 하나 적게">−</button><b></b><button type="button" data-d="1" aria-label="한 줄에 하나 많이">+</button></span>`, c.parentNode, c);
    const at = () => bs.findIndex((b) => b.classList.contains("on"));
    s.addEventListener("click", (e) => { const b = e.target.closest("[data-d]"); if (!b) return; const n = bs[Math.max(0, at() < 0 ? 2 : at() + Number(b.dataset.d))]; if (n) n.click(); });
    watch(c, () => { const i = at(); s.querySelector("b").textContent = (i < 0 ? "-" : bs[i].dataset.c) + unit; s.firstElementChild.disabled = i === 0; s.lastElementChild.disabled = i === bs.length - 1; }, { subtree: true, attributes: true, attributeFilter: ["class"] });
    return s;
  }
  // 대기열: 진행 줄의 '다음: … 외 N개 ▾' 를 누르면 순서 바꾸기·빼기 목록
  function queuePop(dest, before, short, extra) {
    const w = pop(dest, "", ["queueList", ...(extra || [])], { cls: "ghost small nxt3 nxqb", title: "대기열 보기 — 순서 바꾸기·빼기", before, plain: true, pcls: "nxqpop" });
    const b = w.firstElementChild, ql = q("queueList");
    watch(ql, () => {
      const n = ql.children.length ? Number(ql.dataset.n) || ql.children.length : 0;
      w.hidden = !n; if (!n) { if (openP === w) hidePop(); return; }
      const t = ql.querySelector(".qt"), parts = ((t && t.title) || "").split(" · "), what = parts.slice(2, -1).join(" · ") || parts[0] || "";
      b.innerHTML = "<span></span><i>▾</i>";
      b.firstChild.textContent = short ? `대기열 ${n.toLocaleString()}` : `다음: ${what}${n > 1 ? ` 외 ${(n - 1).toLocaleString()}개` : ""}`;
    }, { childList: true });
    return w;
  }
  // 분류 단추(B·C): 장수가 적힌 단추 6개. 실제로 거르는 것은 원래 있던 고르기 칸(#galStatus)
  function chips(dest, before) {
    const L = [["all", "전체"], ["pick", "★ 선별"], ["hold", "보류"], ["reject", "✕ 제외"], ["none", "미분류"], ["lora", "LoRA"]];
    const box = mk(`<span class="nxchips" role="group" aria-label="분류로 거르기">${L.map(([v, t]) => `<button type="button" data-v="${v}">${t} <b></b></button>`).join("")}</span>`, dest, before);
    const s = q("galStatus");
    const sync = () => {
      const t = q("galCounts").textContent, n = {};
      for (const [k, w] of [["pick", "선별"], ["hold", "보류"], ["reject", "제외"], ["none", "미분류"]]) { const m = t.match(new RegExp(w + " (\\d+)")); n[k] = m ? Number(m[1]) : null; }
      if (n.pick != null) n.all = n.pick + n.hold + n.reject + n.none;
      for (const b of box.children) { const v = b.dataset.v; b.classList.toggle("on", s.value === v); b.setAttribute("aria-pressed", s.value === v ? "true" : "false"); b.lastElementChild.textContent = n[v] == null ? "" : n[v].toLocaleString(); }
    };
    box.addEventListener("click", (e) => { const b = e.target.closest("[data-v]"); if (!b || s.value === b.dataset.v) return; s.value = b.dataset.v; s.dispatchEvent(new Event("change", { bubbles: true })); sync(); });
    watch(q("galCounts"), sync);
  }
  // 왼쪽 입력 패널: 안내 글과 체크 하나를 관련 버튼 옆으로 넣고, B·C 는 모델 묶음을 한 줄로 접는다
  function leftPanel(foldModel) {
    const blk = q("modelCards").closest(".blk"), vrow = q("variant").closest(".row"), prow = q("presetSel").closest(".row");
    pop(vrow, `<b>i</b>`, ["licenseNote", "modeNote"], { cls: "iconbtn nxinfo", title: "라이선스와 이 모델에서 못 쓰는 기능", plain: true, pcls: "nxnote" });
    pop(prow, ic("chev"), [q("presetWithPrompt").closest("label")], { cls: "iconbtn nxcaret", title: "프리셋 저장 옵션", before: q("presetOver"), plain: true, pcls: "nxnote" });
    if (foldModel) {
      const b = mk(`<button class="blkhead fold" data-fold="nxModelBody" type="button"><span>모델</span><span class="cnt" id="nxModelSum"></span>${ic("chev")}</button>`, blk, blk.firstElementChild);
      const d = mk(`<div id="nxModelBody"></div>`, blk, b.nextSibling);
      for (const n of [q("modelCards"), vrow, prow]) mv(n, d);
      b.onclick = () => window.UI && UI.toggleFold(b);
      mv(q("fixedSel").closest(".blk"), blk.parentNode, q("negBlock"));
    }
  }
  function genView() {
    mv("infoBox", q("resultBtns"));
  }
  function sceneView() {
    const head = one("#side-scene > .panehead"), bar = one("#side-scene > .panehead.sub"), opts = bar.querySelector(".opts");
    mv("sceneStats", head, head.querySelector(".sep")); mv("sceneSelOther", head, head.querySelector(".sep")); mv("sceneSelAll", head, head.querySelector(".sep"));
    const w = pop(bar.querySelector(".acts"), "옵션 ▾", [opts, "sceneBatchNote"], { title: "씬 크기 · 씬마다 몇 장 · 해상도 · 배경", before: q("btnSceneBatch"), plain: true, pcls: "nxopt nxkeep" });
    mv(q("sceneNone").closest("label"), opts, opts.firstElementChild);
    watch(q("sceneStats"), () => { q("sceneStats").title = q("sceneStats").textContent; });
    // 배경을 따로 고른 채로 메뉴를 닫아도 보이게
    const bg = q("sceneBg"), lab = () => { const on = !!bg.value; w.firstElementChild.textContent = on ? `배경: ${(bg.options[bg.selectedIndex] || {}).text || ""} ▾` : "옵션 ▾"; w.firstElementChild.classList.toggle("on", on); w.firstElementChild.title = on ? w.firstElementChild.textContent : "씬 크기 · 씬마다 몇 장 · 해상도 · 배경"; };
    watch(bg, lab, { childList: true, attributes: true, attributeFilter: ["class"] });
    w.addEventListener("change", lab);
    stepper("sceneCols", "열");
    wrap(q("sceneList"), "nxgv");
  }
  function galleryBase() {
    stepper("galCols", "열");
    wrap(q("galGrid"), "nxgv"); wrap(q("galSceneList"), "nxlst");
  }
  const seldo = () => one("#side-gallery .galactions");
  // LoRA 학습이 도는 동안에는 접힌 메뉴 버튼에 표시를 남긴다
  function loraMark(w) { watch(q("galLoraSum"), () => { const r = q("galLoraSum").querySelector(".lsrun, #trainStop"), t = w.firstElementChild; t.dataset.t = t.dataset.t || t.title; w.classList.toggle("busy", !!r); t.title = (r ? "LoRA 학습 중 — " : "") + t.dataset.t; }); }
  // 숨긴 이미지를 보는 중이면 돌아가는 버튼을 늘 내놓는다
  function backChip(dest, before) { mk(`<button type="button" class="ghost small on nxback" title="숨긴 이미지 보기를 끝내고 갤러리로 돌아갑니다">← 돌아가기</button>`, dest, before).addEventListener("click", () => q("galHiddenView").click()); }
  const memHead = () => one("#chatMem .chatmemhead");

  // ------------------------------------------------------------ A: 버튼 자리·순서를 지키고 줄만 줄인다
  function buildA() {
    leftPanel(false); genView(); sceneView(); galleryBase();
    queuePop(one("#statusBox .stline"), q("qStat"));
    pop(q("galHide").parentNode, ic("chev"), ["galHideAll", "galHiddenView"], { cls: "iconbtn nxcaret", title: "전체 숨기기 · 숨긴 이미지", before: q("galHide").nextSibling });
    loraMark(pop(q("galLoraAdd").parentNode, ic("chev"), ["galLoraDel", "galLoraSum"], { cls: "iconbtn nxcaret", title: "LoRA 데이터셋·학습", before: q("galLoraAdd").nextSibling, pcls: "nxlora" }));
    backChip(seldo(), q("galSelInfo"));
    const h = one("#side-chat .chathead");
    mk(`<button type="button" class="iconbtn nxlt" title="왼쪽 입력 패널 접기/펴기" aria-label="왼쪽 입력 패널 접기/펴기"><svg class="ic flipx"><use href="#i-panel"/></svg></button>`, h, h.firstChild).addEventListener("click", toggleLeft);
    pop(h, "옵션 ▾", [q("chatUseCtx").closest("label"), q("chatAutoPlan").closest("label")], { title: "앱 상황 알려 주기 · 계획 카드 바로", before: q("chatThinkBox"), wcls: "norp", plain: true, pcls: "nxnote" });
  }

  // ------------------------------------------------------------ B: 탭마다 맞는 작업대
  function rail(cls) { return mk(`<nav class="nxrail ${cls || ""}"></nav>`, q("appRoot"), q("leftPanel")); }
  function buildB() {
    leftPanel(true); genView(); sceneView(); galleryBase();
    queuePop(one("#statusBox .stline"), q("qStat"));
    const r = rail();
    mk(`<button type="button" class="nxrb" id="nxFlyBtn" title="입력 패널 펴기/접기 — 모델·프롬프트·LoRA·파라미터" aria-expanded="false"><svg class="ic flipx"><use href="#i-panel"/></svg>입력</button>`, r).addEventListener("click", toggleLeft);
    mk(`<span class="nxsp"></span>`, r); mk(`<div class="nxgen" id="nxGen"></div>`, r);
    // 맨 위 한 줄: 장수가 적힌 분류 단추 · 거르기 · 열 수 · 전체 선택 · 작업 ▾ · ?
    const bar = one("#side-gallery .galbar");
    chips(bar, q("galFamily"));
    mv("galSelAll", bar);
    loraMark(pop(bar, "작업 ▾", ["galAuto", "galZip", "-", "galExport", "galMoveRej", "-", "galLoraSum"], { title: "자동 선별 · 내보내기 · 정리 · LoRA 학습", pcls: "nxlora" }));
    mv(q("galKeys").closest(".menuwrap"), bar);
    mv("galCleanScene", mk(`<div class="nxft"></div>`, one("#side-gallery .galside")));
    // 그림 아래 선별 막대
    mv("galSelInfo", seldo(), seldo().firstElementChild);
    pop(seldo(), "⋯", ["galLoraDel", "galAutoCensor", "galDetail", "-", "galHideAll", "galHiddenView"], { cls: "ghost small nxdots", title: "그 밖의 작업 — LoRA에서 빼기 · 자동 검열 · 얼굴·손 보정 · 숨기기" });
    backChip(seldo(), q("galHide").parentNode);
    mk(`<button type="button" class="ghost" id="nxPill" title="LLM 에게 지시하는 칸 열기/닫기"><span aria-hidden="true">✨</span> LLM 지시</button>`, q("cmdBar")).addEventListener("click", () => toggleCmd());
    // 채팅: 추론·답 길이·체크는 말 쓰는 칸 바로 아래
    const inn = one("#side-chat .chatin"), comp = mk(`<div class="nxcomp"></div>`, inn.parentNode, inn), row = document.createElement("div"); row.className = "nxopts";
    mv(inn, comp); comp.appendChild(row);
    for (const n of ["chatThinkBox", "chatLenBox", q("chatUseCtx").closest("label"), q("chatAutoPlan").closest("label"), "chatStop", "chatSend"]) mv(n, row);
  }

  // ------------------------------------------------------------ C: 라이트테이블
  function buildC() {
    leftPanel(true); genView(); sceneView(); galleryBase();
    const app = q("appRoot"), r = rail("nxtabs"), foot = mk(`<footer class="nxfoot"></footer>`, body, app.nextSibling);
    mv("sideTabs", r); mk(`<span class="nxsp"></span>`, r);
    mk(`<button type="button" class="nxrb" id="nxCmdBtn" title="LLM 에게 지시하는 칸 열기/닫기"><span aria-hidden="true">✨</span>LLM 지시</button>`, r).addEventListener("click", () => toggleCmd());
    mk(`<button type="button" class="nxrb" id="nxFlyBtn" title="입력 패널 펴기/접기 — 모델·프롬프트·캐릭터·파라미터" aria-expanded="false">${ic("sliders")}입력</button>`, r).addEventListener("click", toggleLeft);
    mv(q("btnTheme").closest(".menuwrap"), r); mv(q("btnMenu").closest(".menuwrap"), r);
    // 맨 아래 상태 줄
    mv("topJob", foot); mv("jobTitle", foot); mv("jobMsg", foot); mv("qStat", foot);
    queuePop(foot, null, true, ["btnCancelAll"]);
    // LLM 칸을 닫아 둔 동안의 진행·결과·오류는 여기에 보인다(누르면 칸이 다시 열림)
    const st = mk(`<button type="button" class="nxcst" id="nxCmdSt" title="LLM 지시 칸 열기" hidden></button>`, foot); st.addEventListener("click", () => toggleCmd(true));
    watch(q("cmdSt"), () => { st.textContent = q("cmdSt").textContent.replace(/\s*LLM 도우미 열기\s*$/, ""); st.hidden = !st.textContent; st.classList.toggle("err", q("cmdSt").classList.contains("err")); }, { childList: true, characterData: true, subtree: true, attributes: true });
    mk(`<span class="nxsp"></span>`, foot);
    for (const n of ["engineBox", one(".meters"), "netState"]) mv(n, foot);
    // 입력 패널(오른쪽): 입력 · 캐릭터 · 참조 · 조합. 히스토리는 그림 옆 세로 띠
    const tabs = mk(`<div class="nxinsp"><button type="button" class="nxin" id="nxInBtn">입력</button></div>`, q("leftPanel"), q("leftPanel").firstElementChild);
    mv("libTabs", tabs);
    q("nxInBtn").addEventListener("click", () => insp("in"));
    mv("pane-hist", mk(`<aside class="nxfilm" aria-label="최근 생성"></aside>`, app, q("leftPanel")));
    insp("in");
    // 선별: 위 두 줄 + 격자 + 큰 그림
    const main = one("#side-gallery .galmain"), bar = one("#side-gallery .galbar"), row = mk(`<div class="nxln"></div>`, main, bar);
    chips(row); mk(`<span class="nxsp"></span>`, row); mv("galSelAll", row);
    loraMark(pop(row, "작업 ▾", ["galAuto", "galZip", "-", "galExport", "galMoveRej", "-", "galHideAll", "galHiddenView", "-", "galLoraSum"], { title: "자동 선별 · 내보내기 · 정리 · 숨기기 · LoRA 학습", pcls: "nxlora" }));
    mk(`<button type="button" class="iconbtn" id="nxLoupeBtn" title="큰 그림 접기/펴기" aria-label="큰 그림 접기/펴기">${ic("panel")}</button>`, bar).addEventListener("click", () => { P.loupe = !P.loupe; save(); applyLeft(); lrel = null; if (window.GALLERY) focus(last); });
    mv(q("galKeys").closest(".menuwrap"), bar);
    mv("galCleanScene", mk(`<div class="nxft"></div>`, one("#side-gallery .galside")));
    const lo = mk(`<section class="nxloupe" aria-label="고른 이미지"><button type="button" class="nxbig" title="누르면 크게 보기 (Enter)"><img id="nxBig" alt="" hidden><span class="nxbe">이미지를 고르면 여기에 크게 보입니다</span></button><p class="nxcap" id="nxCap"></p></section>`, one("#side-gallery .galwrap"));
    lo.firstElementChild.addEventListener("mousedown", (e) => e.preventDefault()); // 초점을 가져가지 않게(←→·S·Space 흐름 유지)
    lo.firstElementChild.addEventListener("click", () => { if (document.activeElement !== body) document.activeElement.blur(); GALLERY.view(); }); // 검색 칸에 초점이 남으면 크게 보기의 키가 막힌다
    mv(seldo(), lo);
    mv("galSelInfo", seldo(), q("galHide").parentNode);
    pop(seldo(), "⋯", ["galLoraDel", "galAutoCensor", "galDetail"], { cls: "ghost small nxdots", title: "그 밖의 작업 — LoRA에서 빼기 · 자동 검열 · 얼굴·손 보정" });
    backChip(row, q("galSelAll"));
    // 채팅: 추론·답 길이·체크는 오른쪽 '대화 설정·기억' 칸
    const mem = q("chatMem"), set = mk(`<div class="nxset"></div>`, mem, memHead().nextSibling);
    mk(`<b class="nxsett">대화 설정 ·</b>`, memHead(), memHead().firstChild);
    for (const n of ["chatThinkBox", "chatLenBox", q("chatUseCtx").closest("label"), q("chatAutoPlan").closest("label")]) mv(n, set);
    lrel = null;
  }
  // C 의 입력 패널: '입력' 과 캐릭터·참조·조합 가운데 하나만 보인다
  let hush = false;
  function insp(v) { body.dataset.insp = v; const b = q("nxInBtn"); if (b) b.classList.toggle("on", v === "in"); if (v === "in" && window.UI && UI.ready) setTimeout(() => UI.refreshAllHL(true), 0); }
  const lib = () => { if (cur === "C") insp("lib"); };
  function quiet(fn) { hush = true; try { fn(); } finally { hush = false; } }

  // ------------------------------------------------------------ 큰 그림(C) · 분류 버튼 표시
  let last = null, lrel = null, lt = null;
  function focus(it) {
    last = it || null;
    if (cur === "now") return;
    const st = it ? it.status || "none" : "";
    for (const b of curBtns()) b.classList.toggle("on", b.dataset.cur === st);
    if (cur !== "C" || !P.loupe || view() !== "gallery") return;
    const im = q("nxBig"); if (!im) return;
    if (!it) { clearTimeout(lt); lrel = null; im.hidden = true; im.removeAttribute("src"); q("nxCap").textContent = ""; return; }
    if (it.rel === lrel) return;
    lrel = it.rel; im.hidden = false; clearTimeout(lt);
    q("nxCap").textContent = [(it.characters || []).join(", "), it.scene ? GALLERY.sceneLabel(it.scene) : ""].filter(Boolean).join(" · ");
    const u = GALLERY.bigReady(it);
    if (u) { im.src = u; return; }
    im.src = "/thumbs/" + encodeURI(it.path); // 받아 둔 썸네일을 먼저, 원본은 넘기기를 멈추면(키를 누르고 있어도 요청이 쌓이지 않게)
    lt = setTimeout(() => { const c = GALLERY.big(it), put = (x) => { if (lrel === it.rel) im.src = x || "/outputs/" + encodeURI(it.path); }; if (c.url) put(c.url); else c.ready.then(put); }, 160);
  }

  // ------------------------------------------------------------ 입력 패널 · LLM 칸 여닫기
  let fly = false;
  function placeGen() { // B: 입력 패널이 접혀 있으면 취소·우선 예약·생성은 왼쪽 띠에
    if (cur !== "B") return;
    const out = work() && !fly;
    for (const id of ["btnCancel", "btnPriority", "btnGenerate"]) { if (out) mv(id, q("nxGen")); else home(q(id)); }
  }
  function applyLeft() {
    if (cur === "now") return;
    if (!work()) fly = false;
    const hidden = cur === "A" ? work() && !P.left[view()] : work();
    body.classList.toggle("nxnoleft", hidden);
    body.classList.toggle("nxfly", hidden && fly && cur !== "A");
    body.classList.toggle("nxnoinsp", cur === "C" && !P.insp && !work());
    body.classList.toggle("nxnoloupe", cur === "C" && !P.loupe);
    const shown = !hidden && !(cur === "C" && !P.insp) || (fly && cur !== "A");
    for (const b of [q("galLeftToggle"), one(".nxlt"), q("nxFlyBtn")]) if (b) { b.classList.toggle("on", shown); if (b.id === "nxFlyBtn") b.setAttribute("aria-expanded", shown ? "true" : "false"); }
    const lb = q("nxLoupeBtn"); if (lb) lb.classList.toggle("on", P.loupe);
    placeGen();
  }
  function toggleLeft() {
    if (cur === "A") { P.left[view()] = !P.left[view()]; save(); syncBox(); }
    else if (work()) fly = !fly;
    else if (cur === "C") { P.insp = !P.insp; save(); }
    applyLeft(); if (window.UI) setTimeout(() => UI.refreshAllHL(true), 50);
  }
  function toggleCmd(on) {
    const o = on === undefined ? !body.classList.contains("nxcmd") : on;
    body.classList.toggle("nxcmd", o);
    for (const id of ["nxPill", "nxCmdBtn"]) if (q(id)) q(id).classList.toggle("on", o);
    if (o) q("cmdIn").focus(); else if (document.activeElement === q("cmdIn")) q("cmdIn").blur();
  }
  function onView() {
    hidePop(); if (cur === "now") return;
    fly = false; toggleCmd(false); applyLeft();
    if (view() === "gallery") { lrel = null; focus(last); }
  }
  // Esc: 펼침 메뉴 → LLM 칸 → 펼쳐 둔 입력 패널 순서로 하나씩 닫는다(그 밖의 Esc 는 원래대로)
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || cur === "now" || e.isComposing) return;
    if ([...document.querySelectorAll(".modal")].some((m) => !m.hidden) || !q("viewer").hidden) return;
    const stop = () => { e.preventDefault(); e.stopImmediatePropagation(); };
    if (openP) { const b = openP.firstElementChild; stop(); hidePop(); return b.focus(); }
    if (["themeSw", "appMenu", "galMoreMenu", "galKeysMenu"].some((id) => q(id) && !q(id).hidden)) return; // 원래 있던 메뉴는 ui.js·gallery.js 가 닫는다
    const inf = q("infoBox"); if (inf.open) { stop(); inf.open = false; return; }
    if (body.classList.contains("nxcmd") && q("cmdPlan").hidden) { stop(); return toggleCmd(false); }
    if (fly && cur !== "A" && q("cmdPlan").hidden && ![...document.querySelectorAll(".acbox")].some((x) => !x.hidden)) { stop(); fly = false; applyLeft(); }
  }, true);

  // ------------------------------------------------------------ 고르기 · 적용
  // 좁은 창에서는 B·C 의 칸이 다 들어가지 않으므로 A 로, 더 좁으면 기존 배치로 잠시 바꿔 보여 준다(고른 값은 그대로)
  const W1 = window.matchMedia("(max-width: 1279px)"), W2 = window.matchMedia("(max-width: 860px)");
  const fit = () => (P.name === "now" || W2.matches ? "now" : W1.matches ? "A" : P.name);
  // 칸을 옮기면 스크롤과 글 커서가 풀리므로, 옮기기 전에 적어 두고 옮긴 뒤 제자리로 돌린다
  function seat(id) {
    const g = q(id), sc = g && g.offsetParent && g.closest(".nxgv, .center"); if (!sc) return null;
    const box = sc.getBoundingClientRect(), hit = (n) => { const r = n.getBoundingClientRect(); return r.bottom > box.top + 1 && r.top < box.bottom; };
    if (sc.scrollTop < 1) return null;
    const f = g.querySelector(".focus"), n = f && hit(f) ? f : [...g.children].find(hit);
    return n ? () => n.isConnected && n.scrollIntoView({ block: n === f ? "center" : "start" }) : null;
  }
  function caret() {
    const a = document.activeElement; if (!a || !a.matches("input, textarea, select")) return null;
    let s = null; try { s = [a.selectionStart, a.selectionEnd]; } catch (e) {}
    return () => { if (document.activeElement === a || !a.offsetParent) return; a.focus({ preventScroll: true }); if (s && s[0] != null) try { a.setSelectionRange(s[0], s[1]); } catch (e) {} };
  }
  function apply() {
    const to = fit(); syncBox();
    if (to === cur) return;
    const keep = [seat("galGrid"), seat("sceneList"), caret()];
    reset(); cur = to;
    if (to !== "now") {
      body.classList.add("nx"); body.dataset.lay = to;
      if (to !== "C") { cmdPh = q("cmdIn").placeholder; q("cmdIn").placeholder = cmdPh.split("\n")[0]; } // 한 줄짜리 칸에 맞게 예시는 뺀다
      if (!body.dataset.view) body.dataset.view = "gen";
      ({ A: buildA, B: buildB, C: buildC })[to]();
      applyLeft();
    }
    if (window.UI && UI.ready) { quiet(() => UI.relayout()); sync(); if (view() === "gallery") focus(last); }
    for (const f of keep) f && f();
  }
  function set(name) { if (!NAMES.includes(name)) return; P.name = name; save(); apply(); }
  function sync() {
    const s = q("nxModelSum"); if (!s || typeof CFG === "undefined" || !CFG) return;
    let t = ""; try { t = `${fam().label} ${fam().variants[S.per[S.family].variant].label.split(" — ")[0]}`; } catch (e) {}
    const ps = q("presetSel"), o = ps.options[ps.selectedIndex]; if (o && ps.value) t += " · " + o.text;
    if (s.textContent !== t) s.textContent = t;
  }
  // 설정 창
  function syncBox() {
    for (const r of document.querySelectorAll('#layModal [name="layName"]')) { r.checked = r.value === P.name; r.closest(".laycard").classList.toggle("on", r.checked); }
    const f = q("layFold"); if (f) { f.checked = !P.left.gallery && !P.left.chat; f.disabled = P.name !== "A"; f.closest("label").classList.toggle("off", f.disabled); }
    const n = q("layNote"); if (n) { const to = fit(); n.hidden = to === P.name; n.textContent = to === P.name ? "" : `창 폭이 좁아서 지금은 '${to === "A" ? "A 제자리 정돈" : "기존"}' 으로 보여 줍니다. 창을 넓히면 고른 배치로 바뀝니다.`; }
  }
  function init() {
    for (const r of document.querySelectorAll('#layModal [name="layName"]')) r.addEventListener("change", () => { if (r.checked) set(r.value); });
    q("layFold").addEventListener("change", (e) => { P.left = { gallery: !e.target.checked, chat: !e.target.checked }; save(); applyLeft(); });
    q("btnLayout").onclick = () => { syncBox(); q("layModal").hidden = false; const r = q("layModal").querySelector(":checked"); if (r) r.focus(); };
    q("layModal").addEventListener("mousedown", (e) => { if (e.target === q("layModal")) q("layModal").hidden = true; });
    q("sideTabs").addEventListener("click", (e) => { if (e.target.closest(".tab")) onView(); });
    q("libTabs").addEventListener("click", (e) => {
      const t = e.target.closest(".tab"); if (!t || cur !== "C") return;
      if (t.dataset.tab === "hist") return quiet(() => q("libTabs").querySelector('[data-tab="chars"]').click()); // 히스토리는 그림 옆에 늘 보인다
      if (!hush) insp("lib");
    });
    W1.addEventListener("change", apply); W2.addEventListener("change", apply);
    syncBox();
  }
  apply(); // 화면이 그려지기 전에 자리를 먼저 잡는다(배치가 바뀌며 번쩍이지 않게)
  return { init, set, sync, focus, quiet, lib, toggleLeft, applyLeft, on: () => cur !== "now", noRight: () => cur === "C", popOpen: () => !!openP, get name() { return cur; } };
})();
