"use strict";
// 단부루 태그 자동완성: 프롬프트 입력 칸에서 쓰는 중인 태그를 단부루 목록(약 14만 개, 사용 수 순)에서 찾아 보여 준다.
// ↑↓ 고르기 · Enter/Tab 넣기 · Esc 닫기. Anima 에서 작가 태그는 '@작가' 로 넣는다. 밑줄은 공백으로, 괄호는 \( \) 로 넣는다.
window.TAGAC = (() => {
  const IDS = ["prompt", "negative", "fixedFront", "fixedBack", "fixedNeg", "charPrompt", "charNeg", "scenePrompt", "sceneNeg",
    "optPrompt", "optNeg", "ipPrompt", "ipNeg"];
  const CAT = { 0: ["일반", "c0"], 1: ["작가", "c1"], 3: ["작품", "c3"], 4: ["캐릭터", "c4"], 5: ["메타", "c5"] };
  let tags = null, loading = null, box = null, ta = null, items = [], idx = 0, range = null, timer = null;

  const norm = (t) => t.toLowerCase().replace(/_/g, " ").replace(/\\([()])/g, "$1").trim();
  function parse(text) {
    const out = [];
    for (const line of text.split(/\r?\n/)) {
      if (!line) continue;
      const a = line.indexOf(","), b = line.indexOf(",", a + 1), c = line.indexOf(",", b + 1);
      if (a < 0 || b < 0) continue;
      const name = line.slice(0, a), cat = Number(line.slice(a + 1, b)), cnt = Number(c < 0 ? line.slice(b + 1) : line.slice(b + 1, c));
      let al = c < 0 ? "" : line.slice(c + 1); if (al.startsWith('"')) al = al.slice(1, -1);
      out.push({ name, n: norm(name), cat, cnt, al: al ? al.split(",").map(norm).filter(Boolean) : [] });
    }
    return out;
  }
  function load() {
    if (tags || loading) return loading;
    loading = fetch("/api/tags").then((r) => { if (!r.ok) throw new Error("태그 목록 없음"); return r.text(); })
      .then((t) => { tags = parse(t); }).catch(() => { tags = []; });
    return loading;
  }
  const fmt = (n) => (n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(n >= 1e4 ? 0 : 1) + "k" : String(n));
  const escH = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  // 커서 앞에서 쓰는 중인 태그 한 조각(쉼표·줄바꿈·여는 괄호 뒤부터). 가중치 ':1.2' 를 쓰는 중이면 찾지 않는다
  function current(t) {
    const pos = t.selectionStart; if (pos !== t.selectionEnd) return null;
    const before = t.value.slice(0, pos);
    let start = Math.max(before.lastIndexOf(","), before.lastIndexOf("\n"));
    for (let i = before.length - 1; i > start; i--) { if (before[i] === "(" && before[i - 1] !== "\\") { start = i; break; } }
    let s = start + 1; while (s < pos && before[s] === " ") s++;
    const word = before.slice(s);
    if (!word || /:[\d.\-]*$/.test(word) || /\)$/.test(word)) return null;
    const after = t.value.slice(pos), m = after.match(/^[^,\n():]*/);
    return { start: s, end: pos + (m ? m[0].length : 0), word };
  }
  function search(word) {
    const artist = word.startsWith("@"), q = norm(artist ? word.slice(1) : word);
    if (q.length < (artist ? 1 : 2)) return [];
    const pre = [], sub = [];
    for (const t of tags) {
      if (artist && t.cat !== 1) continue;
      if (t.n.startsWith(q)) pre.push(t);
      else if (t.al.length && t.al.some((a) => a.startsWith(q))) pre.push({ ...t, via: t.al.find((a) => a.startsWith(q)) });
      else if (q.length >= 3 && t.n.includes(q)) sub.push(t);
      if (pre.length > 400) break;
    }
    pre.sort((a, b) => b.cnt - a.cnt); sub.sort((a, b) => b.cnt - a.cnt);
    return pre.concat(sub).slice(0, 12);
  }
  function insertText(t) {
    const anima = typeof S !== "undefined" && S.family === "anima";
    let s = t.name.replace(/_/g, " ").replace(/([()])/g, "\\$1");
    if (t.cat === 1 && anima) s = "@" + s;
    return s;
  }
  function caretXY(t, pos) {
    // 숨긴 거울 div 로 textarea 안 커서 위치를 잰다
    const cs = getComputedStyle(t), m = document.createElement("div");
    for (const p of ["fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing", "paddingTop", "paddingLeft", "paddingRight",
      "paddingBottom", "borderTopWidth", "borderLeftWidth", "boxSizing", "whiteSpace", "wordBreak", "overflowWrap", "tabSize"]) m.style[p] = cs[p];
    m.style.position = "absolute"; m.style.visibility = "hidden"; m.style.whiteSpace = "pre-wrap"; m.style.width = t.clientWidth + "px";
    m.textContent = t.value.slice(0, pos); const sp = document.createElement("span"); sp.textContent = "​"; m.appendChild(sp);
    document.body.appendChild(m);
    const x = sp.offsetLeft, y = sp.offsetTop + sp.offsetHeight; m.remove();
    return { x, y: y - t.scrollTop };
  }
  function close() { if (box) box.hidden = true; items = []; range = null; }
  function render() {
    if (!items.length) return close();
    box.innerHTML = items.map((t, i) => {
      const [lab, cls] = CAT[t.cat] || ["기타", "c0"];
      return `<div class="acit${i === idx ? " on" : ""}" data-i="${i}"><span class="acn ${cls}">${escH(insertText(t))}</span>`
        + (t.via ? `<span class="acvia">← ${escH(t.via)}</span>` : "") + `<span class="accat">${lab}</span><span class="accnt">${fmt(t.cnt)}</span></div>`;
    }).join("");
    const r = ta.getBoundingClientRect(), c = caretXY(ta, range.start);
    box.hidden = false;
    const left = Math.min(r.left + c.x, window.innerWidth - box.offsetWidth - 8);
    let top = r.top + c.y + 4;
    if (top + box.offsetHeight > window.innerHeight - 8) top = r.top + c.y - box.offsetHeight - 22;
    box.style.left = Math.max(8, left) + "px"; box.style.top = Math.max(8, top) + "px";
  }
  async function update(t) {
    ta = t; const cur = current(t); if (!cur) return close();
    await load(); if (!tags.length) return close();
    if (document.activeElement !== t) return close();
    range = cur; items = search(cur.word); idx = 0; render();
  }
  function accept(i) {
    const t = items[i]; if (!t || !ta || !range) return;
    const v = ta.value, after = v.slice(range.end);
    const ins = insertText(t) + (/^\s*[,)]/.test(after) || /^\s*:/.test(after) ? "" : ", ");
    ta.value = v.slice(0, range.start) + ins + after;
    const p = range.start + ins.length; ta.setSelectionRange(p, p);
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    close(); ta.focus();
  }
  function attach(t) {
    if (!t || t._ac) return; t._ac = true;
    t.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => update(t), 60); });
    t.addEventListener("focus", () => load());
    t.addEventListener("blur", () => setTimeout(close, 150));
    t.addEventListener("click", () => close());
    t.addEventListener("keydown", (e) => {
      if (!box || box.hidden || !items.length || ta !== t) return;
      if (e.key === "ArrowDown") { e.preventDefault(); idx = (idx + 1) % items.length; render(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); idx = (idx - 1 + items.length) % items.length; render(); }
      else if ((e.key === "Enter" || e.key === "Tab") && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.isComposing) { e.preventDefault(); e.stopPropagation(); accept(idx); }
      else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
    });
    t.addEventListener("scroll", () => close());
  }
  function init() {
    box = document.createElement("div"); box.className = "acbox"; box.hidden = true; document.body.appendChild(box);
    box.addEventListener("mousedown", (e) => { const it = e.target.closest(".acit"); if (it) { e.preventDefault(); accept(Number(it.dataset.i)); } });
    for (const id of IDS) attach(document.getElementById(id));
    window.addEventListener("resize", close);
  }
  // 단부루 목록에 있는 태그(별칭 포함)인지. 목록을 아직 못 읽었으면 null
  let nameSet = null;
  function has(w) {
    if (!tags || !tags.length) return null;
    if (!nameSet) { nameSet = new Set(); for (const t of tags) { nameSet.add(t.n); for (const a of t.al) nameSet.add(a); } }
    return nameSet.has(norm(w));
  }
  // 다른 기능이 글을 넣은 직후 자동완성 창이 뜨지 않게(LLM 도우미)
  function hush() { clearTimeout(timer); close(); }
  return { init, load, has, hush, search: (w) => (tags ? search(w) : []) };
})();
