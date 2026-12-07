"use strict";
// LLM 채팅 탭(생성·씬·선별 갤러리 옆): 받은 로컬 LLM 과 대화한다. 이 PC 밖으로 나가지 않는다.
// - 앱 상황(켠 캐릭터·씬 그룹·프롬프트 칸·대기열)과 라이브러리 이름을 LLM 에게 알려 준다(머리줄 체크로 끔).
// - 답에 [[실행: …]] 이 있으면 '계획 만들기' 버튼 → LLM 명령줄 계획 카드(실행은 사람이 누름).
// - ```prompt 블록에는 '추가 프롬프트에 붙이기/바꿔 넣기' 버튼.
// - 대화는 data/llm_chats.json, 장기 기억·나에 대한 지시는 data/llm_memory.json (서버: llm_chat.py).
// - 자동 기억: 3번 주고받을 때마다, 그리고 다른 대화로 옮길 때 새로 기억할 것을 뽑아 겹치지 않는 것만 적는다.
window.LLMCHAT = (() => {
  const q = (id) => document.getElementById(id);
  const escH = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const PKEY = "lis_chat";
  const MEM_EVERY = 6;          // 6개 말(3번 주고받기)마다 자동 기억
  let P = { memOpen: true, useCtx: true, last: "" };
  try { P = { ...P, ...JSON.parse(localStorage.getItem(PKEY) || "{}") }; } catch (e) {}
  const saveP = () => { try { localStorage.setItem(PKEY, JSON.stringify(P)); } catch (e) {} };

  let list = [], chat = null, mem = { items: [], auto: true, use: true, custom: "" };
  let streaming = false, ctrl = null, memP = null, loaded = false, pollT = null, runSt = null, rafId = 0;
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
    return o;
  }

  // ------------------------------------------------------------ 글 그리기(간단한 마크다운)
  const isTags = (s) => /,/.test(s) && !/[{};=<>]|\b(function|def|const|import|return)\b/.test(s) && s.length < 4000;
  function inline(s) {
    return escH(s)
      .replace(/`([^`\n]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
      .replace(/^#{1,4}\s+(.+)$/gm, "<b class=\"ch\">$1</b>");
  }
  // 사용자가 이번에 앱에 일을 시켰을 때만 실행 줄을 버튼으로 보여 준다(작은 모델이 질문에도 실행 줄을 붙이는 일이 있어서)
  const ACT = /(뽑아|생성\s*(좀\s*)?해|생성\s*(해\s*)?줘|그려\s*(줘|봐|주)|돌려\s*(줘|봐|주)|선별\s*(좀\s*)?해|골라\s*(줘|봐|주)|씬으로|씬\s*(을|하나|으로)?\s*(만들|추가)|대기열에|\d+\s*장\s*씩?\s*(만들|생성|뽑|그려)|(그림|이미지)\s*\d*\s*장?\s*(만들|생성|뽑))/;
  const ASK = /(어떻게|뭐야|뭔가요|뭐예요|무엇|왜\s|방법|기준|설명해|알려\s*줘|\?\s*$)/;   // 묻는 말은 일 시키기가 아니다
  let allowRun = true;
  function md(text, live) {
    let t = String(text || "").replace(/<think>[\s\S]*?<\/think>/g, "").replace(/^[\s\S]*?<\/think>/, "");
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
  function textPart(s, live) {
    if (!s) return "";
    return s.split(/(\[\[\s*실행\s*[:：][^\n]*?\]\])/).map((p) => {   // 안에 ']' 가 있어도 ']]' 까지 한 줄로 본다
      const a = p.match(/^\[\[\s*실행\s*[:：]\s*([^\n]*?)\s*\]\]$/);
      if (a && (!allowRun || !a[1].replace(/[\s()（）.…]/g, ""))) return "";   // 시킨 일이 없거나 빈 실행 줄은 버린다
      if (a) {
        return `<div class="cact"><button type="button" class="primary tiny" data-a="plan" data-t="${escH(a[1])}"${live ? " disabled" : ""} title="LLM 명령줄로 계획 카드를 만듭니다. 실행은 카드에서 확인한 뒤 직접 누릅니다">계획 만들기</button><span>${escH(a[1])}</span></div>`;
      }
      return p.trim() ? `<div class="ctext">${inline(p.replace(/^\n+|\n+$/g, ""))}</div>` : "";
    }).join("");
  }

  function bubble(m, i) {
    const last = chat && i === chat.msgs.length - 1;
    if (m.role === "user") {
      return `<div class="cmsg user" data-i="${i}"><div class="cbody"><div class="ctext">${escH(m.content)}</div></div>
        <div class="cmeta">${when(m.t)}${last && !streaming ? ` · <button type="button" class="linkbtn" data-a="edit">고쳐 보내기</button>` : ""}
        · <button type="button" class="linkbtn" data-a="copymsg">복사</button></div></div>`;
    }
    const meta = [];
    if (m.pending) meta.push(m.content ? "쓰는 중…" : "생각하는 중…");
    else {
      if (m.sec != null) meta.push(`${m.sec}초${m.tokens ? ` · ${m.tokens}토큰` : ""}`);
      if (m.stopped) meta.push("멈춤");
      if (m.cut) meta.push("길이 한도에서 끊김");
    }
    let u = null;
    for (let k = i - 1; k >= 0 && !u; k--) if (chat.msgs[k].role === "user") u = chat.msgs[k];
    allowRun = !!u && ACT.test(u.content) && !ASK.test(u.content.trim());
    const acts = m.pending ? "" : ` · <button type="button" class="linkbtn" data-a="copymsg">복사</button>${last && !streaming ? ` · <button type="button" class="linkbtn" data-a="regen">다시 쓰기</button>` : ""}`;
    // 일을 시켰는데 모델이 실행 줄을 빼먹었으면, 사용자 말 그대로 계획 버튼을 붙인다
    const fallback = allowRun && !m.pending && !/\[\[\s*실행\s*[:：]\s*[^\s\]][^\n]*?\]\]/.test(m.content)
      ? `<div class="cact"><button type="button" class="primary tiny" data-a="plan" data-t="${escH(u.content.slice(0, 500))}" title="보낸 말 그대로 LLM 명령줄 계획 카드를 만듭니다. 실행은 카드에서 확인한 뒤 직접 누릅니다">계획 만들기</button><span>보낸 말로 계획 카드 만들기</span></div>` : "";
    return `<div class="cmsg bot${m.pending ? " pending" : ""}" data-i="${i}"><div class="cbody">${(md(m.content, m.pending) || (m.pending ? '<div class="ctext dots"><i></i><i></i><i></i></div>' : "")) + fallback}</div>
      <div class="cmeta">${meta.join(" · ")}${acts}</div></div>`;
  }
  function render() {
    const log = q("chatLog");
    const near = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    q("chatTitle").textContent = chat ? chat.title : "새 대화";
    if (!chat || !chat.msgs.length) {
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
      <span class="ct">${c.pin ? "📌 " : ""}${escH(c.title)}</span><span class="cd">${when(c.updated)}</span>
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
      chat = { id: c.id, title: c.title, pin: !!c.pin, mem_at: c.mem_at || 0, msgs: c.msgs || [], saved: true };
      P.last = id; saveP(); status(""); render();
      q("chatLog").scrollTop = q("chatLog").scrollHeight;
    } catch (e) { toast(e.message); P.last = ""; saveP(); }
  }
  function newChat() {
    if (streaming) return toast("답을 받는 중입니다. 멈춘 뒤 새 대화를 여세요");
    autoMemorize(2);
    chat = null; P.last = ""; saveP(); status(""); render(); q("chatIn").focus();
  }
  async function save(c = chat) {   // 저장하는 동안 다른 대화로 옮겨도 그 대화(c)를 저장한다
    if (!c) return;
    const msgs = c.msgs.filter((m) => !m.pending).map(({ role, content, t, sec, tokens, stopped }) => ({ role, content, t, sec, tokens, stopped }));
    try {
      await api("/api/llm/chat_save", { chat: { id: c.id, title: c.title, pin: c.pin, mem_at: Math.min(c.mem_at || 0, msgs.length), msgs } });
      const it = list.find((x) => x.id === c.id);
      if (it) { it.title = c.title; it.updated = now(); it.n = msgs.length; }
      else list.unshift({ id: c.id, title: c.title, updated: now(), n: msgs.length, pin: !!c.pin });
      list.sort((a, b) => (b.pin - a.pin) || (b.updated - a.updated));
      if (c === chat) { P.last = c.id; saveP(); }
      renderList();
    } catch (e) { status("대화를 저장하지 못했습니다: " + e.message, "err"); }
  }

  // ------------------------------------------------------------ 보내기·받기
  async function talk(msgs, onState, onDelta) {
    const m = await LLMCMD.pick();
    ctrl = new AbortController();
    const r = await fetch("/api/llm/talk", {
      method: "POST", signal: ctrl.signal,
      headers: { "Content-Type": "application/json", "X-LIS-Token": TOKEN },
      body: JSON.stringify({ msgs, ctx: P.useCtx ? appCtx() : {}, use_ctx: P.useCtx, ...m }),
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
    if (memP) { status("기억을 정리하는 중… 끝나면 바로 보냅니다"); await memP; }
    const c = chat;
    const a = { role: "assistant", content: "", t: now(), pending: true };
    c.msgs.push(a);
    status(""); render();
    save(c);   // 보낸 말은 먼저 저장(답을 받다 앱이 꺼져도 남게)
    const t0 = Date.now();
    const tick = setInterval(() => { if (!a.content) status(`${Math.round((Date.now() - t0) / 1000)}초…`); }, 1000);
    try {
      const done = await talk(c.msgs.filter((m) => m !== a).map(({ role, content }) => ({ role, content })),
        (o) => {
          if (o.state === "starting") status("모델을 그래픽카드에 올리는 중… (처음 한 번만, 수십 초)");
          else if (o.state === "ready") status(o.dropped ? `대화가 길어 앞의 ${o.dropped}개는 빼고 보냈습니다` : "");
        },
        (d) => { a.content += d; paintLive(a); });
      a.sec = done.sec; a.tokens = done.tokens;
      if (done.finish === "length") a.cut = true;
    } catch (e) {
      if (e.name === "AbortError") a.stopped = true;
      else if (e.name === "TypeError") a.err = "앱 서버와 연결이 끊겼습니다(앱이 꺼졌거나 다시 켜지는 중). 잠시 뒤 '답 받기' 를 누르세요";
      else a.err = e.message;
    } finally {
      clearInterval(tick);
      delete a.pending; streaming = false; ctrl = null; setBusy(false);
      if (!a.content.trim()) {
        c.msgs.splice(c.msgs.indexOf(a), 1);
        if (prev) { c.msgs.push(prev); if (a.err) a.err += " (이전 답은 그대로 두었습니다)"; }
      }
      render();
      await save(c);
      if (a.err) status(a.err, "err", /실행 프로그램|받은 LLM/.test(a.err) ? ` <button type="button" class="ghost small" data-a="help">LLM 도우미 열기</button>` : "");
      else if (a.stopped) status("멈췄습니다");
      else if (a.cut) status("답이 길이 한도(약 1,500토큰)에서 끊겼습니다. '이어서 써줘' 라고 보내면 이어 씁니다");
      else if (!/대화가 길어/.test(q("chatSt").textContent)) status("");
      if (!a.err && !a.stopped) autoMemorize(MEM_EVERY);
    }
  }
  function stop() { if (ctrl) ctrl.abort(); }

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
        if (streaming || memP) return toast("답을 받는 중에는 끌 수 없습니다");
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
  async function open() {
    if (!loaded) {
      loaded = true;
      await Promise.all([loadList(), loadMem()]);
      if (P.last && list.some((c) => c.id === P.last)) await openChat(P.last); else render();
    }
    poll();
    setTimeout(() => q("chatIn").focus(), 30);
  }
  function init() {
    if (!q("side-chat")) return;
    const tab = document.querySelector('#sideTabs .tab[data-tab="chat"]');
    tab.addEventListener("click", () => setTimeout(open, 0));
    q("chatUseCtx").checked = P.useCtx !== false;
    q("chatUseCtx").onchange = () => { P.useCtx = q("chatUseCtx").checked; saveP(); };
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
        try { await api("/api/llm/chat_delete", { id }); list = list.filter((x) => x.id !== id); if (chat && chat.id === id) { chat = null; P.last = ""; saveP(); } render(); } catch (er) { toast(er.message); }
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
        if (streaming || memP) return toast("LLM 이 다른 일을 하는 중입니다. 끝난 뒤 누르세요");
        LLMCMD.ask(b.dataset.t);
      } else if (a === "retry" && !streaming) reply();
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
  return { open, send, get busy() { return streaming || !!memP; } };
})();
