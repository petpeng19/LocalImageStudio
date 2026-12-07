"use strict";
// NAI(NovelAI·NAIS3) 프롬프트를 프롬프트 칸에 붙여 넣으면 로컬(ComfyUI·Anima) 문법으로 바로 바꾼다.
// 규칙은 library.py 의 nai_convert(NAIS3 가져오기)와 같고, 글자 그대로의 괄호를 \( \) 로 감싸는 것만 더했다.
// 원문 그대로 붙여 넣기: Ctrl+Shift+V · 바꾼 뒤 Ctrl+Z 하면 붙여 넣기 전으로 돌아간다 · ☰ 메뉴에서 끄고 켠다.
window.NAI = (() => {
  const q = (id) => document.getElementById(id);
  const FIELDS = new Set(["prompt", "negative", "fixedFront", "fixedBack", "fixedNeg", "charPrompt", "charNeg",
    "scenePrompt", "sceneNeg", "optPrompt", "optNeg", "ipPrompt", "ipNeg"]);
  let S = { on: true };
  try { Object.assign(S, JSON.parse(localStorage.getItem("lis_nai") || "{}")); } catch (e) {}
  const save = () => { try { localStorage.setItem("lis_nai", JSON.stringify(S)); } catch (e) {} };

  const NUM = String.raw`-?(?:\d+(?:\.\d*)?|\.\d+)`;                // 1  1.2  1.  .5  -1
  const LEFT = /[\s,({\[]/;                                           // 가중치 숫자 앞에 올 수 있는 글자(없으면 줄 처음)
  const MAXW = 10;                                                    // 이보다 큰 수는 가중치로 보지 않는다(year 2024:: 등)
  const KEEP = /\{\{\s*(?:user|char)\s*\}\}/gi;                       // 챗봇식 {{user}} 자리 표시는 건드리지 않는다
  const COMFY_W = /\((?:[^()\\:\s]|\\.)(?:[^()\\]|\\.)*:\s*-?\d+(?:\.\d+)?\s*\)/;  // 이미 로컬 문법 (태그:1.2) 이 있으면 괄호를 감싸지 않는다
  const fmt3 = (w) => String(parseFloat(w.toPrecision(3)));          // {} [] 거듭제곱 값만 3자리로 줄인다

  // NAI 문법이 보이는지: 1.2::  {태그}  [태그]  artist:
  function looksNai(t) {
    const s = String(t || "").replace(KEEP, "");
    for (const m of s.matchAll(new RegExp(`(${NUM})::`, "g")))
      if ((m.index === 0 || LEFT.test(s[m.index - 1])) && Math.abs(parseFloat(m[1])) <= MAXW) return true;
    return /\{[^{}\n]*\}|\[[^[\]\n]*\]|\bartist:/i.test(s);
  }

  // n::글::  /  n::글(다음 n:: 또는 끝까지)  →  (글:n). 앞에서부터 차례로 읽는다
  function weightBlocks(s, st) {
    const re = new RegExp(`(${NUM})::|::`, "g");
    let out = "", buf = "", cur = null, last = 0, m;
    const put = (t) => { if (cur === null) out += t; else buf += t; };
    const close = () => {
      const lead = buf.match(/^[\s,]*/)[0], body = buf.slice(lead.length).replace(/[\s,]+$/, ""), tail = buf.slice(lead.length + body.length);
      out += lead + (body ? `(${body}:${cur})` : "") + tail;
      if (body) st.weights++;
      cur = null; buf = "";
    };
    while ((m = re.exec(s))) {
      if (m[1] !== undefined) {
        const w = parseFloat(m[1]);
        const ok = (m.index === 0 || LEFT.test(s[m.index - 1])) && Number.isFinite(w) && Math.abs(w) <= MAXW;
        if (!ok) continue;                         // tag-1::  year 2024:: 같은 것은 글자 그대로 둔다
        put(s.slice(last, m.index));
        if (cur !== null) close();                 // 새 가중치가 나오면 앞 묶음은 끝
        cur = String(w);
      } else {
        put(s.slice(last, m.index));
        if (cur !== null) close();                 // 닫는 :: (짝 없는 :: 는 지운다)
      }
      last = re.lastIndex;
    }
    put(s.slice(last));
    if (cur !== null) close();
    return out;
  }

  function convert(text) {
    const st = { weights: 0, artists: 0, parens: 0 };
    if (!text) return { text, st };
    const keep = [];
    let s = String(text).replace(KEEP, (m) => `\u0000${keep.push(m) - 1}\u0000`);
    s = s.replace(/\r/g, "").replace(/\s*\n+\s*/g, ", ");                                   // 줄바꿈 → 쉼표
    if (!COMFY_W.test(s)) s = s.replace(/(?<!\\)([()])/g, (m) => (st.parens++, "\\" + m));  // 이름 속 괄호: hatsune miku (cosplay) → \( \)
    s = weightBlocks(s, st);                                                                   // 1.2::태그:: → (태그:1.2)
    // {태그} → ×1.05 / [태그] → ×0.95 (겹친 만큼 거듭제곱), 안쪽부터
    for (let i = 0; i < 12; i++) {
      const s2 = s
        .replace(/(\{+)([^{}]*?)(\}+)/g, (m, a, body, b) => { const n = Math.min(a.length, b.length); st.weights++; return "{".repeat(a.length - n) + `(${body}:${fmt3(1.05 ** n)})` + "}".repeat(b.length - n); })
        .replace(/(\[+)([^[\]]*?)(\]+)/g, (m, a, body, b) => { const n = Math.min(a.length, b.length); st.weights++; return "[".repeat(a.length - n) + `(${body}:${fmt3(0.95 ** n)})` + "]".repeat(b.length - n); });
      if (s2 === s) break;
      s = s2;
    }
    s = s.replace(/[{}[\]]/g, "");                                                             // 짝 없이 남은 { } [ ] 는 지운다(py 와 같음)
    s = s.replace(/\bartist:\s*/gi, () => (st.artists++, "@"));                                // artist:이름 → @이름
    s = s.replace(/\s*,\s*(,\s*)+/g, ", ").replace(/^[\s,]+|[\s,]+$/g, "");
    s = s.replace(/\u0000(\d+)\u0000/g, (m, i) => keep[Number(i)]);
    return { text: s, st };
  }

  function insert(ta, t) {
    ta.focus();
    // execCommand 로 넣어야 Ctrl+Z 가 붙여 넣기 전으로 돌아간다
    if (!document.execCommand || !document.execCommand("insertText", false, t)) {
      ta.setRangeText(t, ta.selectionStart, ta.selectionEnd, "end");
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    }
  }

  let raw = false;   // Ctrl+Shift+V 로 누른 붙여 넣기는 바꾸지 않는다
  document.addEventListener("keydown", (e) => {
    raw = (e.ctrlKey || e.metaKey) && e.shiftKey && e.code === "KeyV";
  }, true);
  document.addEventListener("paste", (e) => {
    const ta = e.target;
    const wasRaw = raw; raw = false;
    if (!S.on || wasRaw || !ta || ta.tagName !== "TEXTAREA" || !FIELDS.has(ta.id) || ta.readOnly || ta.disabled) return;
    const t = e.clipboardData && e.clipboardData.getData("text/plain");
    if (!t || !looksNai(t)) return;
    const { text, st } = convert(t);
    if (text === t) return;
    e.preventDefault();
    insert(ta, text);
    const parts = [st.weights && `가중치 ${st.weights}`, st.artists && `작가 ${st.artists}`, st.parens && `괄호 ${st.parens}개`].filter(Boolean).join(" · ");
    if (typeof toast === "function") toast(`NAI 문법을 바꿔 붙여 넣었습니다${parts ? ` (${parts})` : ""}. 원문 그대로: Ctrl+Z 후 Ctrl+Shift+V`, 4200);
  }, true);

  function renderBtn() {
    const b = q("btnNaiAuto"); if (!b) return;
    b.setAttribute("aria-pressed", String(S.on));
    b.querySelector(".naist").textContent = S.on ? "켜짐" : "꺼짐";
  }
  if (q("btnNaiAuto")) {
    q("btnNaiAuto").onclick = () => { S.on = !S.on; save(); renderBtn(); if (typeof toast === "function") toast(S.on ? "NAI 프롬프트 자동 변환을 켰습니다" : "NAI 프롬프트 자동 변환을 껐습니다"); };
    renderBtn();
  }
  return { convert, looksNai, get on() { return S.on; } };
})();
