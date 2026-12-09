"use strict";
// LLM 채팅 탭(생성·씬·선별 갤러리 옆): 받은 로컬 LLM 과 대화한다. 이 PC 밖으로 나가지 않는다.
// - 앱 상황(켠 캐릭터·씬 그룹·프롬프트 칸·대기열)과 라이브러리 이름을 LLM 에게 알려 준다(머리줄 체크로 끔).
// - 답에 [[실행: …]] 이 있으면 '계획 만들기' 버튼 → LLM 명령줄 계획 카드(실행은 사람이 누름).
// - ```prompt 블록에는 '추가 프롬프트에 붙이기/바꿔 넣기' 버튼.
// - 대화는 data/llm_chats.json, 장기 기억·나에 대한 지시는 data/llm_memory.json (서버: llm_chat.py).
// - 자동 기억: 3번 주고받을 때마다, 그리고 다른 대화로 옮길 때 새로 기억할 것을 뽑아 겹치지 않는 것만 적는다.
// - 롤플레이 대화(chat.mode "rp", 설정은 chat.rp — 창은 llmrp.js): 캐릭터 설정만 보내고 계획 카드·태그 맞추기·자동 기억은 하지 않는다.
// - 대화가 길어지면 앞부분을 요약해 chat.sum = {n, text} 에 두고, 그 뒤로는 요약 + 뒤쪽 대화만 보낸다(앞 내용을 잊지 않게).
// - 추론(P.think: off·minimal·medium·high·max·custom, 커스텀 토큰은 P.thinkN): 답 앞에 생각 단계를 거친다. 생각 글은 화면에서만 보이고 저장하지 않는다.
// - 답 길이(P.reply: short·mid·long·max·custom, 커스텀 토큰은 P.replyN). 둘 다 보통 대화에만 쓴다(롤플레이는 🎭 설정의 답 분량).
window.LLMCHAT = (() => {
  const q = (id) => document.getElementById(id);
  const escH = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const PKEY = "lis_chat";
  const MEM_EVERY = 6;          // 6개 말(3번 주고받기)마다 자동 기억
  let P = { memOpen: true, useCtx: true, last: "" };
  try { P = { ...P, ...JSON.parse(localStorage.getItem(PKEY) || "{}") }; } catch (e) {}
  const saveP = () => { try { localStorage.setItem(PKEY, JSON.stringify(P)); } catch (e) {} };
  const THINKS = ["off", "minimal", "medium", "high", "max", "custom"], REPLIES = ["short", "mid", "long", "max", "custom"];
  // 숫자칸 값: 범위 밖은 잘라 넣고, 비었거나 숫자가 아니면 dflt
  const numIn = (v, lo, hi, dflt) => { const n = v === "" || v == null || typeof v === "boolean" ? NaN : Math.round(Number(v)); return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : dflt; };
  if (P.think === true) P.think = "high";            // 예전 '깊이 생각' 체크를 켜 둔 경우
  if (!THINKS.includes(P.think)) P.think = "off";
  if (!REPLIES.includes(P.reply)) P.reply = "mid";
  P.thinkN = numIn(P.thinkN, 32, 8192, 1024); P.replyN = numIn(P.replyN, 64, 32768, 2048);

  let list = [], chat = null, mem = { items: [], auto: true, use: true, custom: "" };
  let fixP = null;   // 답의 prompt 블록을 단부루 목록에 맞추는 중(LLM 을 한 번 쓴다 — 끝난 뒤에 다음 말을 보낸다)
  let streaming = false, ctrl = null, memP = null, loaded = false, pollT = null, runSt = null, rafId = 0;
  let sumP = null;   // 앞 대화를 요약하는 중(LLM 을 한 번 쓴다 — 끝난 뒤에 다음 말을 보낸다)
  const isRp = (c = chat) => !!(c && c.mode === "rp" && c.rp);
  const RP_PH = "대사나 행동을 쓰세요 (Enter 보내기 · Shift+Enter 줄바꿈 · Esc 멈추기)\n*별표* 안은 행동 묘사, (괄호) 안은 상황극 밖의 연출 지시입니다";
  let PH0 = "";
  let need = "";   // "rt" 실행 프로그램 없음 · "model" 받은 모델 없음 · "" 준비됨

  const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(6)), (b) => b.toString(16).padStart(2, "0")).join("");
  const now = () => Date.now() / 1000;
  const visible = () => !q("side-chat").hidden;
  const titleOf = (t) => { const s = t.replace(/\s+/g, " ").trim(); return s.length > 28 ? s.slice(0, 28) + "…" : s || "새 대화"; };
  function when(t) {
    if (!t) return "";
    const d = new Date(t * 1000), n = new Date();
    return d.toDateString() === n.toDateString() ? d.toTimeString().slice(0, 5) : `${d.getMonth() + 1}/${d.getDate()}`;
  }
  function status(t, cls, html) {
    const s = q("chatSt");
    delete s.dataset.need;
    s.className = "chatst" + (cls ? " " + cls : "");
    s.innerHTML = escH(t || "") + (html || "");
  }

  // ------------------------------------------------------------ 앱 상황
  function appCtx() {
    const o = {};
    try { o.model = `${fam().label} · ${variantCfg().label}`; } catch (e) {}
    try { const f = q("fixedSel"); if (f && f.value) o.fixed = f.selectedOptions[0].textContent; } catch (e) {}
    try {
      const s = LIBUI.sel(), L = LIBUI.lib();
      o.characters = (s.character_ids || []).map((id) => (L.characters.find((c) => c.id === id) || {}).name).filter(Boolean);
      const g = (L.scene_groups || []).find((x) => x.id === S.libGroup);
      if (g) o.group = g.name;
      if (s.scene_ids.length) o.selected = s.scene_ids.length;
    } catch (e) {}
    for (const id of ["prompt", "negative"]) { const el = q(id); if (el && el.value.trim()) o[id] = el.value.trim().slice(0, 400); }
    // 선별 갤러리: 보는 씬·장수·고른 장수(LLM 이 '고른 이미지', '미분류 몇 장' 같은 말을 알아듣게)
    try { const sc = GALLERY.scene(), n = GALLERY.count(); o.gallery = (sc ? `씬 '${GALLERY.label(sc)}' ` : "모든 씬 ") + (q("galCounts").textContent || "").trim(); if (n) o.gal_selected = n; } catch (e) {}
    return o;
  }

  // ------------------------------------------------------------ 글 그리기(간단한 마크다운)
  const isTags = (s) => /,/.test(s) && !/[{};=<>]|\b(function|def|const|import|return)\b/.test(s) && s.length < 4000;
  function inline(s, rp) {
    s = escH(s)
      .replace(/`([^`\n]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
      .replace(/^#{1,4}\s+(.+)$/gm, "<b class=\"ch\">$1</b>");
    return rp ? s.replace(/\*([^*\n]+)\*/g, "<i>$1</i>") : s;   // 롤플레이: *행동 묘사*
  }
  // 사용자가 이번에 앱에 일을 시켰을 때만 실행 줄을 버튼으로 보여 준다(작은 모델이 질문에도 실행 줄을 붙이는 일이 있어서)
  const RUNLINE = /(?:\*\*|`)?\[\[\s*실행\s*[:：](?:[\s\S]{0,300}?\]\]|[^\n]*)(?:\*\*|`)?/g;   // 모델이 쓴 실행 줄(여러 줄, 닫는 괄호 없음, 굵게·백틱 포함)
  const ACT = /(뽑아|생성\s*(좀\s*)?해|생성\s*(해\s*)?줘|그려\s*(줘|봐|주)|돌려\s*(줘|봐|주)|선별\s*(좀\s*)?해|골라\s*(줘|봐|주)|씬으로|(씬|그룹)\s*(을|를|하나|으로)?\s*(만들|추가)|대기열에|\d+\s*장\s*씩?\s*(만들|생성|뽑|그려)|(그림|이미지)\s*\d*\s*장?\s*(만들|생성|뽑)|(삭제|정리|취소|중단|종료|적용|표시|제외|보류|숨김|압축|다운로드|선택|해제)\s*(좀\s*)?(해|시켜)|(지워|없애|치워|멈춰|숨겨|비워|바꿔|고쳐|넣어|붙여|빼|켜|꺼|열어|보여|받아|내려|옮겨|묶어|내보내)\s*(줘|봐|줄래|주세요|주라|라)|누끼\s*(따|해)|(으로|로)\s*(가|이동해)\s*(줘|주세요))/;
  const ACT2 = /(전체\s*취소|싹\s*(날려|지워|비워|정리)|테마|\d+\s*장\s*더|(취소|중단|종료|정리|삭제)\s*[.!~]*$|\S\s+(켜|꺼)\s*[.!~]*$)/;   // 반말·명사로 끝나는 지시('전체 취소', '암실 테마로', '10장 더')
  const NOTACT = /(어디|몇\s*(개|장|번)|얼마나|(해|봐|어|아)도\s*(돼|되)|라는\s*말|라고\s*(하|말)|었어\s*[.!~]*$|했어\s*[.!~]*$|줬던|겠다\s*[.!~]*$|고마워|감사)/;   // 버튼 위치를 묻거나, 지난 일·걱정을 말하는 것
  const deneg = (t) => String(t || "").replace(/\S*지\s*(?:는|도|좀)?\s*(?:말고|말아\S*|말자|마라|마세요|마요|마(?![가-힣]))/g, " ").replace(/\S+\s*말고(?![가-힣])/g, " ");
  const ORDER = /(줘|줘요|주세요|주라|해라|해봐|하자)\s*[.!~]*$/;
  function isAct(t) {
    t = String(t || "").trim();
    const d = deneg(t);
    if (!(ACT.test(d) || ACT2.test(d)) || NOTACT.test(t)) return false;
    return !ASK.test(t) || (ORDER.test(t) && !/[?？]\s*$/.test(t));
  }
  const ASK = /(어떻게|뭐야|뭔가요|뭐예요|무엇|왜\s|방법|기준|설명해|알려\s*줘|(?<!(줄래|주라|줘|주세요|할래|볼래|될까|줄까|주겠어|줄\s*수\s*있어|줄\s*수\s*있을까)\s*)\?\s*$)/;   // 묻는 말은 일 시키기가 아니다('~해줄래?' 같은 부탁은 묻는 말이 아님)
  function md(text, live, rp) {
    let t = String(text || "").replace(/<think>[\s\S]*?<\/think>/g, "").replace(/^[\s\S]*?<\/think>/, "");
    if (rp) return t.trim() ? `<div class="ctext">${inline(t.replace(/^\s*\n+|\n+\s*$/g, ""), true)}</div>` : "";
    const out = [];
    const re = /```([\w+-]*)[^\n]*\n([\s\S]*?)(```|$)/g;
    let last = 0, m;
    while ((m = re.exec(t))) {
      out.push(textPart(t.slice(last, m.index), live));
      const lang = (m[1] || "").toLowerCase(), code = m[2].replace(/\n$/, "");
      const putable = lang === "prompt" || lang === "tags" || (!lang && isTags(code));
      out.push(`<div class="ccode"><div class="cchead"><span>${escH(lang || (putable ? "prompt" : "코드"))}</span>
        <button type="button" class="ghost tiny" data-a="copy">복사</button>
        ${putable ? `<button type="button" class="ghost tiny" data-a="put" data-mode="append" title="왼쪽 '추가 프롬프트' 칸 뒤에 붙입니다 (Ctrl+Z 로 되돌림)">추가 프롬프트에 붙이기</button><button type="button" class="ghost tiny" data-a="put" data-mode="replace" title="'추가 프롬프트' 칸 내용을 이것으로 바꿉니다 (Ctrl+Z 로 되돌림)">바꿔 넣기</button>` : ""}
        </div><pre><code>${escH(code)}</code></pre></div>`);
      last = re.lastIndex;
      if (!m[3]) break;
    }
    out.push(textPart(t.slice(last), live));
    return out.join("");
  }
  // 답의 prompt 블록을 단부루 태그 목록에 맞춘다: 서버가 별칭·어순을 고치고, 목록에 없는 말은 실제 태그 후보에서 LLM 이 고른다.
  // 블록 안의 글만 바뀌고(고친 것은 답 아래에 적는다) 나머지 글은 그대로다. 실패하면 아무것도 안 바꾼다.
  const BLOCK = /(```([\w+-]*)[^\n]*\n)([\s\S]*?)(```)/g;
  const putable = (lang, code) => { lang = (lang || "").toLowerCase(); return lang === "prompt" || lang === "tags" || (!lang && isTags(code)); };
  const fixLine = (s) => s.trim() && !/^\s*(\d+[.)]|[-*•#])\s/.test(s);   // 번호·글머리표가 붙은 줄은 건드리지 않는다
  async function tagFix(c, a) {
    const lines = [];
    a.content.replace(BLOCK, (all, head, lang, code) => { if (putable(lang, code)) for (const s of code.split("\n")) if (fixLine(s)) lines.push(s.trim()); return all; });
    if (!lines.length || lines.length > 24) return;
    let u = "";
    for (let k = c.msgs.indexOf(a) - 1; k >= 0 && !u; k--) if (c.msgs[k].role === "user") u = c.msgs[k].content;
    const mine = "프롬프트의 태그를 단부루 목록과 맞추는 중…", st = q("chatSt");
    if (c === chat && !st.textContent) status(mine);
    let r = null;
    try { r = await api("/api/llm/tags", { prompts: lines, instruction: u }); } catch (e) {}
    if (c === chat && st.textContent === mine) status("");
    if (!r || !Array.isArray(r.prompts) || r.prompts.length !== lines.length || !c.msgs.includes(a)) return;
    const pairs = [];
    let n = 0;
    const next = a.content.replace(BLOCK, (all, head, lang, code, tail) => {
      if (!putable(lang, code)) return all;
      const out = code.split("\n").map((s) => {
        if (!fixLine(s)) return s;
        const f = r.prompts[n++];
        if (!f || !Array.isArray(f.changed) || !f.changed.length || typeof f.prompt !== "string" || !f.prompt.trim()) return s;
        pairs.push(...f.changed);
        return f.prompt + (s.endsWith("\r") ? "\r" : "");
      });
      return head + out.join("\n") + (/\n$/.test(out.join("\n")) ? "" : "\n") + tail;
    });
    if (!pairs.length) return;
    a.content = next;
    const t = pairs.slice(0, 12).map((x) => `${x[0]} → ${x[1]}`).join(" · ");
    a.fix = `단부루 태그로 맞춤 ${pairs.length}개: ${t.length > 500 ? t.slice(0, 500) + " …" : t + (pairs.length > 12 ? " …" : "")}`;
    if (c === chat) render();
    await save(c);
  }

  function textPart(s, live) {
    if (!s) return "";
    // 모델이 쓴 실행 줄은 보이지 않는다(자주 틀리거나 '했습니다' 라고 쓴다) — 계획은 사용자가 한 말로 만든다(planText)
    s = s.replace(RUNLINE, "");
    if (live) s = s.replace(/[*`]*\[\[?\s*실?행?\s*$/, "");   // 쓰는 중: '[[실' 까지만 온 것
    return s.trim() ? `<div class="ctext">${inline(s.replace(/^\s*\n+|\n+\s*$/g, ""))}</div>` : "";
  }

  // 이 답(i) 앞에서 사용자가 '시킨 일' 을 한 줄로. 일을 시킨 말 + (모델이 되물어서) 덧붙인 짧은 말('모든 씬에서', '미분류')까지 잇는다.
  // 시킨 일이 없으면 "" — 모델이 쓴 실행 줄이 아니라 사용자 말 그대로를 계획에 쓴다.
  const ASKED = /[?？]|알려|골라|선택|어떤|무엇|어느|말씀|정해|할까요|인가요|^\s*$/;   // 되묻거나 더 알려 달라는 답(실행 줄만 쓴 빈 답도)
  const NOMORE = /^(아니|아냐|아뇨|괜찮|됐어|됐다|됐습니다|고마|감사|ㄱㅅ|취소|그만|나중|잠깐|음+|흠+|ㅎ+|ㅋ+)/i;   // 거절·인사는 앞 지시에 잇지 않는다('응', '그래' 같은 긍정은 되물음의 답이라 잇는다)
  function planText(i) {
    const us = [];
    for (let k = i - 1; k >= 0 && us.length < 4; k--) if (chat.msgs[k].role === "user") us.unshift(k);
    const word = (t) => /[0-9A-Za-z가-힣]/.test(t);
    for (let j = us.length - 1; j >= 0; j--) {
      const t = String(chat.msgs[us[j]].content || "").trim();
      if (isAct(t)) return us.slice(j).map((k) => String(chat.msgs[k].content || "").trim()).filter(word).join(", ").slice(0, 500);
      const before = us[j] > 0 ? chat.msgs[us[j] - 1] : null;   // 바로 앞 답이 되물은 것이어야 이어진 말로 본다
      if (t.length > 20 || NOMORE.test(t) || (word(t) && (ASK.test(t) || NOTACT.test(t))) || !before || before.role !== "assistant" || !ASKED.test(String(before.content || "").replace(RUNLINE, ""))) return "";
    }
    return "";
  }
  function planHist(i) {   // 계획에 같이 보내는 앞 대화 몇 마디('그거', '아까 그 씬' 을 알아듣게)
    return chat.msgs.slice(Math.max(0, i - 5), i + 1).filter((x) => !x.pending && x.content).map((x) => ({ role: x.role, content: String(x.content).slice(0, 1500) }));
  }
  function bubble(m, i) {
    const last = chat && i === chat.msgs.length - 1, rp = isRp();
    if (m.role === "user") {
      return `<div class="cmsg user" data-i="${i}"><div class="cbody"><div class="ctext">${rp ? inline(m.content, true) : escH(m.content)}</div></div>
        <div class="cmeta">${when(m.t)}${last && !streaming ? ` · <button type="button" class="linkbtn" data-a="edit">고쳐 보내기</button>` : ""}
        · <button type="button" class="linkbtn" data-a="copymsg">복사</button></div></div>`;
    }
    const meta = [];
    if (m.pending) meta.push(m.content ? "쓰는 중…" : m.think ? "추론하는 중…" : "답 기다리는 중…");
    else {
      if (m.sec != null) meta.push(`${m.sec}초${m.tokens ? ` · ${m.tokens}토큰` : ""}`);
      if (m.stopped) meta.push("멈춤");
      if (m.cut) meta.push("길이 한도에서 끊김");
    }
    let u = null;
    for (let k = i - 1; k >= 0 && !u; k--) if (chat.msgs[k].role === "user") u = chat.msgs[k];
    const pt = m.pending || rp ? "" : planText(i);
    const acts = m.pending ? "" : ` · <button type="button" class="linkbtn" data-a="copymsg">복사</button>${last && !streaming ? ` · <button type="button" class="linkbtn" data-a="regen" title="이 답을 버리고 다시 받습니다">다시 쓰기</button>${rp ? ` · <button type="button" class="linkbtn" data-a="goon" title="내 차례를 건너뛰고 캐릭터가 이어서 쓰게 합니다">이어 쓰기</button>` : ""}` : ""}`;
    // 생각 글: 쓰는 동안에는 끝부분만 흐리게, 끝난 뒤에는 접어 둔다(저장하지 않는다)
    const th = !m.think ? "" : m.pending && !m.content ? `<div class="cthink live">${escH(m.think.slice(-360))}</div>`
      : `<details class="cthink"><summary>생각 과정 보기</summary><div>${escH(m.think)}</div></details>`;
    // 일을 시킨 말이면 계획 버튼을 붙인다(보낸 말 그대로 계획을 만든다. 실행은 카드에서 확인한 뒤 직접 누른다)
    const fallback = pt
      ? `<div class="cact"><button type="button" class="primary tiny" data-a="plan" data-t="${escH(pt)}" title="보낸 말 그대로 계획 카드를 만듭니다. 카드에서 확인하고 '실행' 을 눌러야 실제로 됩니다">계획 만들기</button><span>${escH(pt)}</span></div>` : "";
    return `<div class="cmsg bot${m.pending ? " pending" : ""}" data-i="${i}">${rp ? `<div class="cname">${escH(chat.rp.name)}</div>` : ""}<div class="cbody">${th + (md(m.content, m.pending, rp) || (m.pending ? '<div class="ctext dots"><i></i><i></i><i></i></div>' : fallback ? '<div class="ctext muted">아래 계획 카드에서 확인하고 실행하세요.</div>' : '<div class="ctext">…</div>')) + fallback}</div>
      ${m.fix && !m.pending ? `<p class="hint cfix" title="LLM 이 쓴 말 가운데 단부루 태그 목록에 없는 것을 실제 태그로 바꿨습니다">${escH(m.fix)}</p>` : ""}<div class="cmeta">${meta.join(" · ")}${acts}</div></div>`;
  }
  function render() {
    const log = q("chatLog");
    const near = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    const rp = isRp();
    q("chatTitle").textContent = chat ? chat.title : "새 대화";
    q("chatRpEdit").hidden = !rp;
    document.querySelector("#side-chat .chatmain").classList.toggle("rp", rp);
    q("chatIn").placeholder = rp ? RP_PH : PH0;
    const sb = q("chatSum");
    sb.hidden = !(chat && chat.sum);
    if (chat && chat.sum) { sb.textContent = `앞 ${chat.sum.n}개 요약됨`; sb.title = `대화가 길어져 앞부분을 간추려 기억하고 있습니다(누르면 복사):\n\n${chat.sum.text}`; }
    if (rp && !chat.msgs.length) {
      log.innerHTML = `<div class="cempty"><b>🎭 ${escH(chat.rp.name)}</b><p>먼저 말을 걸거나, 캐릭터에게 시작을 맡기세요. *별표* 안은 행동 묘사, (괄호) 안은 연출 지시입니다.</p>
        <div class="csugg"><button type="button" class="ghost small" data-a="goon">${escH(chat.rp.name)} 이(가) 먼저 시작하기</button></div></div>`;
    } else if (!chat || !chat.msgs.length) {
      log.innerHTML = `<div class="cempty"><b>무엇이든 물어보세요</b><p>이 PC 의 로컬 LLM 이 답합니다. 앱 상황과 라이브러리 이름을 알고 있고, 생성·선별·씬 만들기는 계획 카드로 넘겨 확인 후 실행합니다.</p>
        <div class="csugg">${["지금 앱 상황 요약해줘", "비 오는 밤 골목 장면 프롬프트 만들어줘", "켠 캐릭터로 어울리는 씬 아이디어 5개 줘", "기본 그룹 각 씬별로 3장씩 뽑아줘"].map((s) => `<button type="button" class="ghost small" data-a="sugg">${escH(s)}</button>`).join("")}</div></div>`;
    } else {
      log.innerHTML = chat.msgs.map(bubble).join("") +
        (!streaming && chat.msgs[chat.msgs.length - 1].role === "user" ? `<div class="cretry"><button type="button" class="ghost small" data-a="retry">답 받기</button></div>` : "");
    }
    if (near || streaming) log.scrollTop = log.scrollHeight;
    renderList();
  }
  function paintLive(m) {   // 답이 흘러오는 동안은 마지막 말풍선만 다시 그린다
    if (rafId) return;
    rafId = requestAnimationFrame(() => {
      rafId = 0;
      const log = q("chatLog"), el = log.querySelector(".cmsg.pending");
      if (!el) return render();
      const near = log.scrollHeight - log.scrollTop - log.clientHeight < 120;
      el.outerHTML = bubble(m, chat.msgs.indexOf(m));
      if (near) log.scrollTop = log.scrollHeight;
    });
  }

  // ------------------------------------------------------------ 대화 목록
  function renderList() {
    const f = (q("chatFind").value || "").trim().toLowerCase();
    const items = list.filter((c) => !f || c.title.toLowerCase().includes(f));
    q("chatList").innerHTML = items.map((c) => `<div class="citem${chat && c.id === chat.id ? " on" : ""}" data-id="${escH(c.id)}" tabindex="0" role="button">
      <span class="ct">${c.pin ? "📌 " : ""}${c.mode === "rp" ? "🎭 " : ""}${escH(c.title)}</span><span class="cd">${when(c.updated)}</span>
      <span class="cbtns"><button type="button" class="iconbtn" data-a="rename" title="이름 바꾸기">✎</button><button type="button" class="iconbtn" data-a="pin" title="${c.pin ? "고정 풀기" : "위에 고정"}">📌</button><button type="button" class="iconbtn" data-a="del" title="대화 지우기">🗑</button></span></div>`).join("")
      || `<p class="hint">${f ? "찾는 대화가 없습니다" : "아직 대화가 없습니다"}</p>`;
  }
  async function loadList() {
    try {
      const r = await api("/api/llm/chats");
      list = r.chats || [];
      if (r.notice) status(r.notice, "err");
    } catch (e) { list = []; status("대화 목록을 읽지 못했습니다: " + e.message, "err"); }
    renderList();
  }
  async function openChat(id) {
    if (streaming) return toast("답을 받는 중입니다. 멈춘 뒤 옮기세요");
    if (chat && chat.id === id) return;
    autoMemorize(2);
    try {
      const c = await api("/api/llm/chats?id=" + encodeURIComponent(id));
      const rp = c.mode === "rp" && c.rp && c.rp.name ? c.rp : null;
      chat = { id: c.id, title: c.title, pin: !!c.pin, mem_at: c.mem_at || 0, msgs: c.msgs || [], saved: true,
        mode: rp ? "rp" : "", rp, sum: c.sum && c.sum.n > 0 && c.sum.text ? { n: c.sum.n, text: c.sum.text } : null };
      P.last = id; saveP(); status(""); render();
      q("chatLog").scrollTop = q("chatLog").scrollHeight;
    } catch (e) { toast(e.message); P.last = ""; saveP(); }
  }
  function newChat() {
    if (streaming) return toast("답을 받는 중입니다. 멈춘 뒤 새 대화를 여세요");
    autoMemorize(2);
    chat = null; P.last = ""; saveP(); status(""); render(); q("chatIn").focus();
  }
  const gone = new Set();           // 이 화면에서 지운 대화 — 뒤늦게 끝난 요약·기억·태그 맞추기가 다시 저장하지 않게
  async function save(c = chat) {   // 저장하는 동안 다른 대화로 옮겨도 그 대화(c)를 저장한다
    if (!c || gone.has(c.id)) return;
    const msgs = c.msgs.filter((m) => !m.pending).map(({ role, content, t, sec, tokens, stopped, fix }) => ({ role, content, t, sec, tokens, stopped, fix }));
    try {
      if (c.sum && c.sum.n >= msgs.length) c.sum = null;   // 요약한 자리까지 말을 지웠으면 요약도 버린다
      const item = { id: c.id, title: c.title, pin: c.pin, mem_at: Math.min(c.mem_at || 0, msgs.length), msgs, mode: isRp(c) ? "rp" : "", sum: c.sum || null };
      if (isRp(c)) item.rp = c.rp;
      await api("/api/llm/chat_save", { chat: item });
      const it = list.find((x) => x.id === c.id);
      if (it) { it.title = c.title; it.updated = now(); it.n = msgs.length; it.mode = item.mode; }
      else list.unshift({ id: c.id, title: c.title, updated: now(), n: msgs.length, pin: !!c.pin, mode: item.mode });
      list.sort((a, b) => (b.pin - a.pin) || (b.updated - a.updated));
      if (c === chat) { P.last = c.id; saveP(); }
      renderList();
    } catch (e) { status("대화를 저장하지 못했습니다: " + e.message, "err"); }
  }

  // ------------------------------------------------------------ 보내기·받기
  async function talk(c, msgs, onState, onDelta, onThink) {
    const m = await LLMCMD.pick();
    ctrl = new AbortController();
    const body = isRp(c) ? { msgs, mode: "rp", rp: c.rp }
      : { msgs, ctx: P.useCtx ? appCtx() : {}, use_ctx: P.useCtx, think: P.think === "off" ? false : P.think, reply: P.reply,
          ...(P.think === "custom" ? { think_tokens: P.thinkN } : {}), ...(P.reply === "custom" ? { reply_tokens: P.replyN } : {}) };
    if (c.sum) body.sum = c.sum;
    const r = await fetch("/api/llm/talk", {
      method: "POST", signal: ctrl.signal,
      headers: { "Content-Type": "application/json", "X-LIS-Token": TOKEN },
      body: JSON.stringify({ ...body, ...m }),
    });
    if (!r.ok) { let j = {}; try { j = await r.json(); } catch (e) {} throw new Error(j.error || `요청 실패 (${r.status})`); }
    const rd = r.body.getReader(), dec = new TextDecoder();
    let buf = "", done = null;
    for (;;) {
      const { value, done: end } = await rd.read();
      if (end) break;
      buf += dec.decode(value, { stream: true });
      let k;
      while ((k = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, k); buf = buf.slice(k + 1);
        if (!line.trim()) continue;
        let o; try { o = JSON.parse(line); } catch (e) { continue; }
        if (o.error) throw new Error(o.error);
        if (o.state) onState(o);
        if (o.t && onThink) onThink(o.t);
        if (o.d) onDelta(o.d);
        if (o.done) done = o;
      }
    }
    if (!done) throw new Error("답이 중간에 끊겼습니다");
    return done;
  }
  function setBusy(b) {
    q("chatSend").hidden = b; q("chatStop").hidden = !b;
    for (const x of document.querySelectorAll("#side-chat [data-a=plan]")) x.disabled = b;
  }
  async function send(textArg) {
    const ta = q("chatIn");
    const text = String(textArg ?? ta.value).trim();
    if (!text || streaming) return;
    if (need) { await poll(); if (need) { needNote(); return; } }   // 받을 것이 남았으면 보내지 않는다(쓴 말은 칸에 그대로)
    if (streaming) return;
    streaming = true; setBusy(true);          // 기다리는 동안 다시 누르거나 대화를 옮기지 못하게 먼저 잠근다
    if (textArg == null) ta.value = "";
    if (!chat) chat = { id: newId(), title: titleOf(text), pin: false, mem_at: 0, msgs: [] };
    chat.msgs.push({ role: "user", content: text, t: now() });
    render();
    await reply();
  }
  // prev: '다시 쓰기' 로 뺀 이전 답. 새 답을 못 받으면 되돌려 놓는다
  async function reply(prev) {
    if (!streaming) { streaming = true; setBusy(true); }
    if (!(await waitIdle())) {   // 기다리다 '멈추기' 를 눌렀다: 보내지 않고 쓴 말은 그대로 둔다
      streaming = false; setBusy(false);
      if (prev && chat) chat.msgs.push(prev);
      render(); if (chat) save(chat);
      status(prev ? "다시 쓰지 않았습니다. 앞의 답은 그대로 두었습니다" : "보내지 않았습니다. '답 받기' 를 누르면 보냅니다");
      return;
    }
    const c = chat;
    let info = null, note = "";
    const a = { role: "assistant", content: "", t: now(), pending: true };
    c.msgs.push(a);
    status(""); render();
    save(c);   // 보낸 말은 먼저 저장(답을 받다 앱이 꺼져도 남게)
    const t0 = Date.now();
    const tick = setInterval(() => { if (!a.content) status(`${Math.round((Date.now() - t0) / 1000)}초…`); }, 1000);
    try {
      const done = await talk(c, c.msgs.filter((m) => m !== a).map(({ role, content }) => ({ role, content })),
        (o) => {
          if (o.state === "starting") status("모델을 그래픽카드에 올리는 중… (처음 한 번만, 수십 초)");
          else if (o.state === "ready") {
            info = o;
            const ns = [];
            if (o.dropped) ns.push(`대화가 길어 앞의 ${o.dropped}개는 빼고 보냈습니다`);
            if (o.reply_asked) ns.push(`문맥이 모자라 답 길이를 ${Number(o.reply).toLocaleString()}토큰으로 줄였습니다` + (runSt && runSt.ctx_choices && o.ctx < Math.max(...runSt.ctx_choices) ? "(LLM 도우미 → 기억 길이를 늘리면 더 길게 됩니다)" : ""));
            if (o.think_asked) ns.push(`추론은 ${Number(o.think).toLocaleString()}토큰까지만 씁니다`);
            status(note = ns.join(" · "));
          }
        },
        (d) => { a.content += d; paintLive(a); },
        (d) => { a.think = (a.think || "") + d; paintLive(a); });
      a.sec = done.sec; a.tokens = done.tokens;
      if (done.finish === "length") a.cut = true;
    } catch (e) {
      if (e.name === "AbortError") a.stopped = true;
      else if (e.name === "TypeError") a.err = "앱 서버와 연결이 끊겼습니다(앱이 꺼졌거나 다시 켜지는 중). 잠시 뒤 '답 받기' 를 누르세요";
      else a.err = e.message;
    } finally {
      clearInterval(tick);
      delete a.pending; streaming = false; ctrl = null; setBusy(false);
      const empty = !a.content.trim(), thought = !!a.think;
      if (empty) {
        c.msgs.splice(c.msgs.indexOf(a), 1);
        if (prev) { c.msgs.push(prev); if (a.err) a.err += " (이전 답은 그대로 두었습니다)"; }
      }
      render();
      await save(c);
      if (a.err) status(a.err, "err", /실행 프로그램|받은 LLM/.test(a.err) ? ` <button type="button" class="ghost small" data-a="help">LLM 도우미 열기</button>` : "");
      else if (a.stopped) status("멈췄습니다");
      else if (empty && thought) status("추론에 자리를 다 써서 답을 쓰지 못했습니다. 위의 '추론' 을 낮추거나 '답 길이' 를 늘린 뒤 '답 받기' 를 누르세요", "err");
      else if (empty) status("LLM 이 빈 답을 보냈습니다. '답 받기' 를 누르면 다시 받습니다", "err");
      else if (a.cut) status(isRp(c) ? "답이 분량 한도에서 끊겼습니다. '이어 쓰기' 를 누르면 이어 씁니다(더 길게 받으려면 🎭 설정 → 답 분량)"
        : `답이 길이 한도(약 ${Number((info && info.reply) || 1536).toLocaleString()}토큰)에서 끊겼습니다. '이어서 써줘' 라고 보내면 이어 씁니다`
          + (info && info.reply_asked ? "(문맥이 모자라 답 길이를 더 늘릴 수 없습니다)" : " — 위의 '답 길이' 를 늘리면 한 번에 더 길게 씁니다"));
      else status(note);
      if (!isRp(c) && !a.err && !a.stopped && !a.cut && a.content.trim() && P.tagFix !== false) {
        const p = fixP = tagFix(c, a).catch(() => {});
        await p;
        if (fixP === p) fixP = null;
      }
      // 일을 시킨 말이었으면 계획 카드를 바로 띄운다(실행은 카드에서 사람이 누름). 끄려면 위의 '계획 카드 바로' 체크를 푼다
      if (!isRp(c) && !a.err && !a.stopped && P.autoPlan !== false && c === chat && a.content.trim()) {
        const i = c.msgs.indexOf(a), pt = i >= 0 ? planText(i) : "";
        if (pt && !(LLMCMD.current && LLMCMD.current() === pt)) { try { await LLMCMD.ask(pt, planHist(i)); } catch (e) {} }
      }
      // 대화가 길어졌으면 앞부분을 요약해 두고(다음 말부터 요약 + 뒤쪽 대화를 보낸다), 그 뒤에 자동 기억
      const sp = !a.err ? maybeSum(c, info) : null;
      if (!a.err && !a.stopped && !isRp(c)) (sp || Promise.resolve()).then(() => autoMemorize(MEM_EVERY));
    }
  }
  let waitStop = null;
  function stop() { if (ctrl) ctrl.abort(); else if (waitStop) waitStop(); }
  // 앞의 기억 정리·요약·태그 맞추기가 끝나길 기다린다(LLM 은 한 번에 하나만 처리한다). '멈추기' 를 누르면 false
  async function waitIdle() {
    const jobs = [[() => memP, "기억을 정리하는 중… 끝나면 바로 보냅니다"], [() => sumP, "앞 대화를 간추리는 중… 끝나면 바로 보냅니다 (멈추기로 취소)"], [() => fixP, ""]];
    for (const [get, msg] of jobs) {
      const p = get(); if (!p) continue;
      if (msg) status(msg);
      let stopped = false;
      await Promise.race([p, new Promise((r) => { waitStop = () => { stopped = true; r(); }; })]);
      waitStop = null;
      if (stopped) return false;
    }
    return true;
  }

  // ------------------------------------------------------------ 앞 대화 요약
  // 서버가 알려 준 '대화 자리를 채운 정도'가 높거나 이미 빠진 말이 있으면, 아직 요약 안 한 말의 앞쪽 절반을 요약한다.
  function maybeSum(c, info) {
    if (!info || sumP || !c || streaming || gone.has(c.id)) return null;   // 그새 다음 말을 보냈으면 그 답 뒤에 한다(LLM 은 한 번에 하나)
    if (!(info.dropped > 0 || info.fill >= 0.75)) return null;
    if (c._sumWait > 0) { c._sumWait--; return null; }                      // 방금 요약이 실패했으면 답 몇 번은 쉰다
    const all = c.msgs.filter((m) => !m.pending);
    const from = c.sum ? c.sum.n : 0;
    // 방금 간추렸는데도 아직 찬 것(설정·줄거리가 긴 경우)이면 말이 좀 쌓일 때까지 기다린다 — 답마다 요약이 돌지 않게
    if (!(info.dropped > 0) && all.length - from < 8) return null;
    let upto = from + Math.max(info.dropped || 0, Math.floor((all.length - from) / 2));
    while (upto < all.length - 2 && all[upto].role !== "user") upto++;   // 남는 쪽이 사용자 말로 시작하게
    if (upto - from < 2 || upto > all.length - 2) return null;
    const mine = "대화가 길어져 앞부분을 간추려 기억하는 중…";
    if (c === chat && !q("chatSt").textContent) status(mine);
    const p = sumP = (async () => {
      try {
        const m = await LLMCMD.pick();
        const r = await api("/api/llm/summarize", { msgs: all.slice(from, upto).map(({ role, content }) => ({ role, content })),
          prev: c.sum ? c.sum.text : "", mode: isRp(c) ? "rp" : "", rp: isRp(c) ? c.rp : undefined, ...m });
        if (r && r.text && r.n > 0 && c.msgs.length >= from + r.n) {
          let n = from + r.n;
          while (n > from + 1 && all[n] && all[n].role !== "user") n--;
          c.sum = { n, text: r.text };
          await save(c);
        } else c._sumWait = 3;
      } catch (e) { c._sumWait = 3; }
      finally {
        if (sumP === p) sumP = null;
        if (q("chatSt").textContent === mine) status("");
        if (c === chat) render();
      }
    })();
    return p;
  }

  // ------------------------------------------------------------ 롤플레이
  function startRp(rp) {
    if (streaming) { toast("답을 받는 중입니다. 멈춘 뒤 시작하세요"); return false; }
    autoMemorize(2);
    chat = { id: newId(), title: titleOf(rp.name), pin: false, mem_at: 0, mode: "rp", rp, sum: null,
      msgs: rp.first ? [{ role: "assistant", content: rp.first, t: now() }] : [] };
    P.last = chat.id; saveP(); status(""); render(); save(chat);
    setTimeout(() => q("chatIn").focus(), 30);
  }
  function applyRp(rp) {
    if (!isRp()) return false;
    if (streaming) { toast("답을 받는 중입니다. 멈춘 뒤 바꾸세요"); return false; }
    if (chat.title === titleOf(chat.rp.name)) chat.title = titleOf(rp.name);
    chat.rp = rp; render(); save(chat);
    toast("설정을 바꿨습니다. 다음 답부터 적용됩니다");
  }
  // 서버 코드가 아직 옛것(앱을 다시 켜기 전)이면 롤플레이·깊이 생각을 모른다 — 모르는 채 보내면 보통 대화로 처리돼 버린다
  const oldSrv = () => !!runSt && !runSt.ctx_choices;
  const OLD_MSG = "앱을 한 번 다시 켠 뒤에 쓸 수 있습니다(생성 대기열이 끝난 뒤 ☰ → 앱 종료 → 실행)";
  // 추론·답 길이 고르기: 서버가 아는 한도를 풍선말에 보이고, 서버가 아직 옛것이면 잠근다
  function paintOpts() {
    const tb = q("chatThinkBox"), lb = q("chatLenBox");
    if (!tb || !lb) return;
    const old = !!runSt && !runSt.think_levels;
    const lv = (runSt && runSt.think_levels) || null, rl = (runSt && runSt.reply_levels) || null;
    const n = (v) => Number(v).toLocaleString();
    if (!tb.dataset.t) { tb.dataset.t = tb.title; lb.dataset.t = lb.title; }
    for (const id of ["chatThink", "chatThinkN", "chatLen", "chatLenN"]) q(id).disabled = old;
    tb.classList.toggle("off", old); lb.classList.toggle("off", old);
    q("chatThinkN").hidden = P.think !== "custom"; q("chatLenN").hidden = P.reply !== "custom";
    if (lv) {
      q("chatThinkN").max = lv.max;
      if (P.thinkN > lv.max && document.activeElement !== q("chatThinkN")) q("chatThinkN").value = P.thinkN = lv.max;
    }
    if (runSt && runSt.reply_max) {   // 답 커스텀은 문맥에 들어가는 만큼만
      q("chatLenN").max = runSt.reply_max;
      if (P.replyN > runSt.reply_max && document.activeElement !== q("chatLenN")) q("chatLenN").value = P.replyN = runSt.reply_max;
    }
    const ef = runSt && runSt.efforts && runSt.efforts.length ? `\n이 모델이 따로 아는 단계: ${runSt.efforts.join(" · ")}(가까운 것으로 맞춰 보냅니다)` : "";
    tb.title = old ? "추론 단계는 " + OLD_MSG
      : tb.dataset.t + (lv ? `\n\n지금 기준 생각 글 한도 — 최소 ${n(lv.minimal)} · 중간 ${n(lv.medium)} · 높음 ${n(lv.high)} · 최대 ${n(lv.max)}토큰${ef}` : "");
    lb.title = old ? "답 길이는 " + OLD_MSG
      : lb.dataset.t + (rl ? `\n\n지금 기준 답 자리 — 짧게 ${n(rl.short)} · 보통 ${n(rl.mid)} · 길게 ${n(rl.long)} · 최대 ${n(rl.max)}토큰` : "");
  }
  function openRp(edit) {
    if (!window.LLMRP) return toast("롤플레이 창을 불러오지 못했습니다. 새로고침(F5) 하세요");
    if (oldSrv()) return toast("롤플레이는 " + OLD_MSG);
    LLMRP.open(edit && isRp() ? { rp: chat.rp, key: chat.id, onStart: startRp, onApply: applyRp } : { onStart: startRp });
  }

  // ------------------------------------------------------------ 장기 기억
  async function loadMem() {
    try {
      mem = await api("/api/llm/memory");
      if (mem.notice) status(mem.notice, "err");
    } catch (e) { status("장기 기억을 읽지 못했습니다: " + e.message, "err"); }
    renderMem();
  }
  function renderMem() {
    q("memUse").checked = !!mem.use; q("memAuto").checked = !!mem.auto;
    if (document.activeElement !== q("memCustom")) q("memCustom").value = mem.custom || "";
    const on = mem.items.filter((i) => i.on !== false).length;
    q("chatMemN").textContent = mem.items.length ? `${on}/${mem.items.length}` : "";
    const items = [...mem.items].sort((a, b) => (!!b.pin - !!a.pin) || ((b.t || 0) - (a.t || 0)));
    q("memList").innerHTML = items.map((i) => `<div class="mitem${i.on === false ? " off" : ""}" data-id="${escH(i.id)}">
      <input type="checkbox" data-a="mon"${i.on !== false ? " checked" : ""} title="대화에 쓰기 켜기/끄기">
      <span class="mt" title="${i.src === "auto" ? "대화에서 자동으로 적은 기억" : "직접 적은 기억"} · ${new Date((i.t || 0) * 1000).toLocaleString()}">${i.pin ? "📌 " : ""}${escH(i.text)}${i.src === "auto" ? ' <em>자동</em>' : ""}</span>
      <span class="mbtns"><button type="button" class="iconbtn" data-a="medit" title="고치기">✎</button><button type="button" class="iconbtn" data-a="mpin" title="${i.pin ? "고정 풀기" : "항상 맨 앞에(길이가 모자라도 먼저 들어감)"}">📌</button><button type="button" class="iconbtn" data-a="mdel" title="지우기">🗑</button></span></div>`).join("")
      || `<p class="hint">아직 기억이 없습니다. 위 칸에 직접 적거나, 대화하면 자동으로 쌓입니다.</p>`;
  }
  async function memOp(body) {
    try { mem = await api("/api/llm/memory", body); renderMem(); return true; } catch (e) { toast(e.message, 5000); return false; }
  }
  // 자동 기억: 마지막으로 뽑은 뒤 말이 minNew 개 이상 쌓였으면 뽑는다(한 번에 하나씩)
  function autoMemorize(minNew, force) {
    if (isRp()) return force && toast("롤플레이 대화에서는 기억을 뽑지 않습니다(이야기 속 일을 실제 기억으로 적지 않게)");
    if (!chat || memP || (!mem.auto && !force)) return;
    const upto = chat.msgs.filter((m) => !m.pending).length;
    if (!force && upto - (chat.mem_at || 0) < minNew) return;
    if (!chat.msgs.some((m) => m.role === "user")) return force && toast("기억을 뽑을 대화가 없습니다");
    const target = chat;
    const msgs = target.msgs.slice(Math.max(0, (target.mem_at || 0) - 2), upto).map(({ role, content }) => ({ role, content }));
    q("chatMemBusy").hidden = false;
    memP = (async () => {
      try {
        const m = await LLMCMD.pick();
        const r = await api("/api/llm/memorize", { msgs, chat: target.id, ...m });
        target.mem_at = upto;
        api("/api/llm/chat_meta", { id: target.id, mem_at: upto }).catch(() => {});
        if (r.added.length) { toast(`장기 기억 ${r.added.length}개를 새로 적었습니다 (기억 칸에서 고치거나 끌 수 있음)`, 4000); await loadMem(); }
        else if (force) toast("새로 기억할 것이 없었습니다");
      } catch (e) {
        if (force) toast(e.message, 5000);
      } finally { memP = null; q("chatMemBusy").hidden = true; }
    })();
    return memP;
  }
  function applyMemOpen() { q("chatMem").hidden = !P.memOpen; q("chatMemBtn").classList.toggle("on", !!P.memOpen); q("side-chat").classList.toggle("memopen", !!P.memOpen); }

  // ------------------------------------------------------------ 모델 상태
  async function poll() {
    clearTimeout(pollT);
    if (!visible()) return;
    try {
      const D = await (await fetch("/api/llm/status", { cache: "no-store" })).json();
      runSt = D.run || null;
      paintOpts();
      const st = runSt ? runSt.state : "stopped";
      // 실행 프로그램·모델을 아직 안 받았으면 보내기 전에 미리 알린다
      const rtOk = Object.values((D.runtime || {}).builds || {}).some((b) => b.installed);
      const mdOk = (D.files || []).some((f) => f.installed && f.id !== "_runtime");
      const was = need;
      need = !D.run || st === "ready" || st === "starting" ? "" : !rtOk ? "rt" : !mdOk ? "model" : "";
      const pw = q("chatPower");
      if (need) {
        q("chatModel").innerHTML = `<span class="dot error"></span>LLM 없음 · <small>${need === "rt" ? "실행 프로그램을 받아야 함" : "모델을 받아야 함"}</small>`;
        q("chatModel").title = "";
        pw.textContent = "받으러 가기"; pw.classList.add("primary"); pw.classList.remove("ghost");
        pw.title = need === "rt" ? "LLM 도우미 창에서 llama.cpp 실행 프로그램을 받습니다" : "☰ → '로컬 LLM 추가 다운로드' 창에서 모델을 고르고 받습니다";
        const s = q("chatSt");
        if (!streaming && (!s.textContent.trim() || s.dataset.need)) { needNote(); }
      } else {
        const name = runSt && runSt.model ? runSt.model.name : "";
        const lbl = { ready: "켜짐", starting: "올리는 중", stopped: "꺼짐", error: "오류" }[st] || st;
        q("chatModel").innerHTML = `<span class="dot ${st}"></span>${escH(name || "LLM")} · ${lbl}${st === "stopped" ? " <small>(보내면 켜집니다)</small>" : ""}`;
        q("chatModel").title = (runSt && runSt.detail) || "";
        pw.textContent = st === "ready" || st === "starting" ? "끄기" : "켜기"; pw.classList.remove("primary"); pw.classList.add("ghost");
        pw.title = "LLM 을 켜거나 끕니다(끄면 VRAM 을 생성에 돌려줌). 모델은 'LLM 도우미' 에서 고른 것";
        if (was && q("chatSt").dataset.need) status("");
      }
    } catch (e) {}
    pollT = setTimeout(poll, 3000);
  }
  // 받을 것이 남았을 때: 상태줄 안내 + 받으러 가기
  const NEED = { rt: "LLM 실행 프로그램(llama.cpp)을 먼저 받아야 합니다", model: "받은 LLM 모델이 없습니다. 먼저 모델을 받아야 합니다" };
  function needNote() {
    status(NEED[need] + (need === "rt" ? " (LLM 도우미 창 → '실행 프로그램 받기')" : " (☰ → '로컬 LLM 추가 다운로드')"), "err",
      ` <button type="button" class="ghost small" data-a="help">받으러 가기</button>`);
    q("chatSt").dataset.need = "1";
  }
  function goGet(kind) {
    if ((kind || need) === "model" && window.LLM) return LLM.open();
    if (window.LLMHELP) return LLMHELP.open();
  }
  async function power() {
    if (need) return goGet();
    try {
      if (runSt && (runSt.state === "ready" || runSt.state === "starting")) {
        if (streaming || memP || sumP) return toast("답을 받는 중에는 끌 수 없습니다");
        await api("/api/llm/run", { action: "stop" });
      } else await api("/api/llm/run", { action: "start", ...(await LLMCMD.pick()) });
    } catch (e) { toast(e.message, 5000); }
    poll();
  }

  // ------------------------------------------------------------ 프롬프트 칸에 넣기 · 복사
  function putPrompt(t, mode) {
    const el = q("prompt");
    if (!el || !el.offsetParent) return toast("왼쪽 '추가 프롬프트' 칸이 지금 화면에 없습니다");
    el.focus();
    if (mode === "replace") el.select(); else el.setSelectionRange(el.value.length, el.value.length);
    const pre = mode === "append" && el.value.trim() && !/[,\n]\s*$/.test(el.value) ? ", " : "";
    let ok = false;
    try { ok = document.execCommand("insertText", false, pre + t); } catch (e) {}
    if (!ok) { el.value = mode === "replace" ? t : el.value + pre + t; el.dispatchEvent(new Event("input", { bubbles: true })); }
    if (window.TAGAC && TAGAC.hush) TAGAC.hush();
    toast(`'추가 프롬프트' 칸에 ${mode === "replace" ? "바꿔 넣었습니다" : "붙였습니다"} (Ctrl+Z 로 되돌림)`);
  }
  async function copy(t) {
    try { await navigator.clipboard.writeText(t); toast("복사했습니다"); }
    catch (e) {
      const ta = document.createElement("textarea"); ta.value = t; document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); toast("복사했습니다"); } catch (e2) { toast("복사하지 못했습니다"); }
      ta.remove();
    }
  }

  // ------------------------------------------------------------ 시작
  // ?chat=<id> 로 열면 그 대화를 연다(로컬 스튜디오 덱의 '앱에서 이어 하기'). 주소의 ?chat= 은 바로 지운다.
  let WANT = (() => {
    const qp = new URLSearchParams(location.search), id = qp.get("chat") || "";
    if (id) { qp.delete("chat"); history.replaceState(null, "", location.pathname + (qp.toString() ? "?" + qp : "") + location.hash); }
    return /^[A-Za-z0-9_-]{1,40}$/.test(id) ? id : "";
  })();
  async function open() {
    if (!loaded) {
      loaded = true;
      await Promise.all([loadList(), loadMem()]);
      const want = WANT && list.some((c) => c.id === WANT) ? WANT : P.last; WANT = "";
      if (want && list.some((c) => c.id === want)) await openChat(want); else render();
    }
    poll();
    setTimeout(() => q("chatIn").focus(), 30);
  }
  function init() {
    if (!q("side-chat")) return;
    const tab = document.querySelector('#sideTabs .tab[data-tab="chat"]');
    tab.addEventListener("click", () => setTimeout(open, 0));
    // 앱이 이 스크립트보다 먼저 채팅 탭을 열었으면(새로고침·?tab=chat) 여기서 연다
    if (tab.classList.contains("on")) setTimeout(open, 0);
    q("chatUseCtx").checked = P.useCtx !== false;
    q("chatUseCtx").onchange = () => { P.useCtx = q("chatUseCtx").checked; saveP(); };
    if (q("chatAutoPlan")) { q("chatAutoPlan").checked = P.autoPlan !== false; q("chatAutoPlan").onchange = () => { P.autoPlan = q("chatAutoPlan").checked; saveP(); }; }
    q("chatThink").value = P.think; q("chatThinkN").value = P.thinkN;
    q("chatLen").value = P.reply; q("chatLenN").value = P.replyN;
    q("chatThink").onchange = () => { P.think = THINKS.includes(q("chatThink").value) ? q("chatThink").value : "off"; saveP(); paintOpts(); if (P.think === "custom") q("chatThinkN").focus(); };
    q("chatLen").onchange = () => { P.reply = REPLIES.includes(q("chatLen").value) ? q("chatLen").value : "mid"; saveP(); paintOpts(); if (P.reply === "custom") q("chatLenN").focus(); };
    q("chatThinkN").onchange = () => {
      const lv = runSt && runSt.think_levels;
      q("chatThinkN").value = P.thinkN = numIn(q("chatThinkN").value, (runSt && runSt.think_min) || 32, lv ? lv.max : 8192, P.thinkN); saveP();
    };
    q("chatLenN").onchange = () => { q("chatLenN").value = P.replyN = numIn(q("chatLenN").value, (runSt && runSt.reply_min) || 64, (runSt && runSt.reply_max) || 32768, P.replyN); saveP(); };
    for (const id of ["chatThinkN", "chatLenN"]) q(id).addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); e.target.blur(); q("chatIn").focus(); } });
    paintOpts();
    for (const id of ["chatUseCtx", "chatAutoPlan"]) { const l = q(id) && q(id).closest("label"); if (l) l.classList.add("norp"); }   // 롤플레이 대화에서는 숨긴다
    PH0 = q("chatIn").placeholder;
    q("chatRp").onclick = () => openRp(false);
    q("chatRpEdit").onclick = () => openRp(true);
    q("chatSum").onclick = () => { if (chat && chat.sum) copy(chat.sum.text); };
    applyMemOpen();
    q("chatMemBtn").onclick = () => { P.memOpen = !P.memOpen; saveP(); applyMemOpen(); };
    q("chatMemClose").onclick = () => { P.memOpen = false; saveP(); applyMemOpen(); };
    q("chatNew").onclick = newChat;
    q("chatSend").onclick = () => send();
    q("chatStop").onclick = stop;
    q("chatPower").onclick = power;
    q("chatFind").addEventListener("input", renderList);
    const ta = q("chatIn");
    ta.addEventListener("keydown", (e) => {
      // Ctrl(+Shift)+Enter 는 앱 전체에서 '그림 생성/우선 예약' 이므로 여기서는 보내기로만 쓰고 생성으로 새지 않게 막는다(한글 조합 중에도)
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); e.stopPropagation(); if (!e.isComposing) send(); }
      else if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); e.stopPropagation(); send(); }
      else if (e.key === "Escape" && streaming) { e.preventDefault(); stop(); }
    });
    q("side-chat").addEventListener("keydown", (e) => {
      if (e.key === "Escape" && streaming) { e.preventDefault(); stop(); }
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) e.preventDefault();   // 기억 칸·찾기 칸에서도 그림 생성이 되지 않게
    });
    // 대화 목록
    q("chatList").addEventListener("click", async (e) => {
      const it = e.target.closest(".citem"); if (!it) return;
      const id = it.dataset.id, c = list.find((x) => x.id === id), b = e.target.closest("[data-a]");
      if (!b) return openChat(id);
      if (b.dataset.a === "rename") {
        const t = await askText("대화 이름", c.title); if (t == null || !t.trim()) return;
        try { await api("/api/llm/chat_meta", { id, title: t }); c.title = t.trim().slice(0, 80); if (chat && chat.id === id) chat.title = c.title; render(); } catch (er) { toast(er.message); }
      } else if (b.dataset.a === "pin") {
        try { await api("/api/llm/chat_meta", { id, pin: !c.pin }); c.pin = !c.pin; if (chat && chat.id === id) chat.pin = c.pin; list.sort((a, b2) => (b2.pin - a.pin) || (b2.updated - a.updated)); renderList(); } catch (er) { toast(er.message); }
      } else if (b.dataset.a === "del") {
        if (streaming && chat && chat.id === id) return toast("답을 받는 중입니다. 멈춘 뒤 지우세요");
        if (!(await askConfirm(`'${c.title}' 대화를 지울까요? 되돌릴 수 없습니다. (장기 기억은 그대로 남습니다)`))) return;
        try { gone.add(id); await api("/api/llm/chat_delete", { id }); list = list.filter((x) => x.id !== id); if (chat && chat.id === id) { chat = null; P.last = ""; saveP(); status(""); } render(); } catch (er) { gone.delete(id); toast(er.message); }
      }
    });
    q("chatList").addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.classList.contains("citem")) openChat(e.target.dataset.id); });
    // 대화 안 버튼
    q("chatLog").addEventListener("click", (e) => {
      const b = e.target.closest("[data-a]"); if (!b) return;
      const msgEl = b.closest(".cmsg"), m = msgEl && chat ? chat.msgs[Number(msgEl.dataset.i)] : null;
      const a = b.dataset.a;
      if (a === "sugg") { ta.value = b.textContent; ta.focus(); }
      else if (a === "copy") copy(b.closest(".ccode").querySelector("code").textContent);
      else if (a === "put") putPrompt(b.closest(".ccode").querySelector("code").textContent.trim(), b.dataset.mode);
      else if (a === "copymsg" && m) copy(m.content);
      else if (a === "plan") {
        if (streaming || memP || sumP) return toast("LLM 이 다른 일을 하는 중입니다. 끝난 뒤 누르세요");
        LLMCMD.ask(b.dataset.t, planHist(msgEl ? Number(msgEl.dataset.i) : chat.msgs.length - 1));
      } else if (a === "retry" && !streaming) reply();
      else if (a === "goon" && !streaming && isRp()) reply();   // 롤플레이: 캐릭터가 먼저 시작 / 이어 쓰기
      else if (a === "regen" && !streaming && m && m.role === "assistant") { const prev = chat.msgs.pop(); chat.mem_at = Math.min(chat.mem_at || 0, chat.msgs.length); reply(prev); }
      else if (a === "edit" && !streaming && m && m.role === "user") {
        const i = chat.msgs.indexOf(m);
        ta.value = m.content; chat.msgs.splice(i); chat.mem_at = Math.min(chat.mem_at || 0, i); render(); save(); ta.focus();
      }
    });
    q("chatSt").addEventListener("click", (e) => { if (e.target.dataset.a === "help") goGet(need || (/받은 LLM 모델/.test(q("chatSt").textContent) ? "model" : "rt")); });
    // 기억 칸
    q("memUse").onchange = () => memOp({ op: "settings", use: q("memUse").checked });
    q("memAuto").onchange = () => memOp({ op: "settings", auto: q("memAuto").checked });
    const addMem = () => { const t = q("memNew").value.trim(); if (!t) return; q("memNew").value = ""; memOp({ op: "add", text: t }); };
    q("memAddBtn").onclick = addMem;
    q("memNew").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); e.stopPropagation(); addMem(); } });
    q("memNow").onclick = () => { if (streaming) return toast("답을 받는 중입니다"); autoMemorize(1, true); };
    q("memCustomSave").onclick = async () => { if (await memOp({ op: "settings", custom: q("memCustom").value })) toast("나에 대한 지시를 저장했습니다"); };
    q("memList").addEventListener("click", async (e) => {
      const b = e.target.closest("[data-a]"), it = e.target.closest(".mitem"); if (!b || !it) return;
      const id = it.dataset.id, m = mem.items.find((x) => x.id === id); if (!m) return;
      if (b.dataset.a === "mon") memOp({ op: "update", id, on: b.checked });
      else if (b.dataset.a === "mpin") memOp({ op: "update", id, pin: !m.pin });
      else if (b.dataset.a === "medit") { const t = await askText("기억 고치기", m.text); if (t != null && t.trim()) memOp({ op: "update", id, text: t }); }
      else if (b.dataset.a === "mdel") { if (await askConfirm(`이 기억을 지울까요?\n${m.text}`)) memOp({ op: "delete", id }); }
    });
    // 기억 칸·목록 안에서 누른 키가 다른 단축키로 새지 않게
    for (const id of ["chatMem", "chatList", "chatFind"]) q(id).addEventListener("keydown", (e) => e.stopPropagation());
  }
  init();
  return { open, send, think: () => P.think !== "off", get busy() { return streaming || !!memP || !!sumP; } };
})();
