"use strict";
// 롤플레이 설정 창(LLM 채팅 탭의 '🎭 롤플레이'): 상대 캐릭터·내 설정·상황·첫 대사를 적고 시작한다.
// - 설정은 대화마다 따로 저장된다(data/llm_chats.json 의 rp). 자주 쓰는 캐릭터는 '캐릭터로 저장'(data/llm_rp.json).
// - 쓰던 내용은 localStorage 'lis_rp_draft' 에 남겨, 창을 닫아도 사라지지 않는다.
// - 실제 대화는 llmchat.js 가 한다. 여기서는 설정만 모아 넘긴다.
window.LLMRP = (() => {
  const q = (id) => document.getElementById(id);
  const escH = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const DKEY = "lis_rp_draft";
  const F = { name: "rpName", desc: "rpDesc", user: "rpUser", user_desc: "rpUserDesc", scene: "rpScene", first: "rpFirst", extra: "rpExtra" };
  const EMPTY = { name: "", desc: "", user: "", user_desc: "", scene: "", first: "", extra: "", len: "mid" };
  const SAMPLE = {
    name: "서연", user: "", len: "mid",
    desc: "27살, 동네 골목의 작은 카페 사장. 무뚝뚝하고 말수가 적지만 단골은 은근히 챙긴다. 반말을 쓰고 말끝을 흐린다(\"…그래.\", \"…알아서 해.\"). 칭찬을 들으면 대꾸 없이 귀만 빨개진다. 긴 검은 머리를 하나로 묶고 남색 앞치마를 두른다. 상대와는 반년째 얼굴만 아는 단골 사이지만, 올 때마다 주문을 기억해 둔다.",
    user_desc: "근처 회사에 다니는 직장인. 퇴근길에 거의 매일 들러 같은 커피를 마신다.",
    scene: "비 오는 금요일 밤, 문 닫기 10분 전. 손님은 한 명뿐이고 밖은 빗소리로 조용하다.",
    first: "*마감 정리를 하다 문소리에 고개를 든다. 젖은 어깨를 한 번 보고는 말없이 수건을 카운터에 올려 둔다.* \"…아직 돼. 늘 마시던 걸로?\"",
    extra: "",
  };
  let cards = [], len = "mid", cardId = "", cb = {}, saveT = 0;
  const isOpen = () => !q("rpModal").hidden;
  const info = (t, err) => { const el = q("rpInfo"); el.textContent = t || ""; el.classList.toggle("err", !!err); };

  function read() {
    const o = { len };
    for (const k in F) o[k] = q(F[k]).value.trim();
    return o;
  }
  function fill(rp) {
    const o = { ...EMPTY, ...(rp || {}) };
    for (const k in F) q(F[k]).value = o[k] || "";
    len = ["short", "mid", "long"].includes(o.len) ? o.len : "mid";
    for (const b of q("rpLen").querySelectorAll("button")) b.classList.toggle("on", b.dataset.v === len);
  }
  const hasText = (o) => Object.keys(F).some((k) => (o[k] || "").trim());
  // 열린 대화의 설정을 고치다 창을 닫아도(Esc 등) 고치던 글이 남게, 적용 전 내용을 기억해 둔다(이 화면을 새로 고치기 전까지)
  let editDraft = null;
  const baseKey = () => JSON.stringify([cb.key || "", cb.rp || null]);   // 대화마다 따로(같은 설정으로 시작한 다른 대화에 새지 않게)
  const dirty = () => !!cb.rp && Object.keys(EMPTY).some((k) => (read()[k] || "") !== ((k === "len" ? cb.rp.len || "mid" : cb.rp[k]) || ""));
  function draft() {   // 새로 시작할 때 쓰던 내용은 localStorage 에, 열린 대화의 설정을 고치던 내용은 editDraft 에
    if (cb.rp) { editDraft = dirty() ? { base: baseKey(), val: read() } : null; return; }
    clearTimeout(saveT);
    saveT = setTimeout(() => { try { localStorage.setItem(DKEY, JSON.stringify(read())); } catch (e) {} }, 300);
  }

  function renderCards() {
    const sel = q("rpCards");
    sel.innerHTML = `<option value="">${cards.length ? "— 고르기 —" : "아직 없음"}</option>` +
      cards.map((c) => `<option value="${escH(c.id)}">${escH(c.name)}</option>`).join("");
    sel.value = cards.some((c) => c.id === cardId) ? cardId : "";
    sel.disabled = !cards.length;
    q("rpCardDel").disabled = !sel.value;
  }
  async function loadCards() {
    try { cards = (await api("/api/llm/rp_cards")).cards || []; }
    catch (e) { cards = []; info(/404|Not Found/i.test(e.message) ? "롤플레이는 앱을 한 번 다시 켜야 쓸 수 있습니다" : "저장한 캐릭터를 읽지 못했습니다: " + e.message, true); }
    renderCards();
  }
  function renderLib() {
    const sel = q("rpLib");
    let opts = "";
    try {
      const L = LIBUI.lib(), fo = {};
      for (const f of L.char_folders || []) fo[f.id] = f.name;
      const cs = [...(L.characters || [])].sort((a, b) => String(fo[a.folder_id] || "").localeCompare(String(fo[b.folder_id] || ""), "ko") || String(a.name).localeCompare(String(b.name), "ko"));
      opts = cs.map((c) => `<option value="${escH(c.id)}">${escH(c.name)}${fo[c.folder_id] ? ` · ${escH(fo[c.folder_id])}` : ""}</option>`).join("");
    } catch (e) {}
    sel.innerHTML = `<option value="">— 고르기 —</option>` + opts;
    sel.disabled = !opts;
  }
  function fromLib(id) {
    let c = null;
    try { c = LIBUI.lib().characters.find((x) => x.id === id); } catch (e) {}
    if (!c) return;
    const look = String(c.prompt || "").replace(/\s+/g, " ").trim().slice(0, 1500);
    const line = look ? `외모(그림 태그): ${look}` : "";
    const d = q("rpDesc"), max = d.maxLength > 0 ? d.maxLength : 4000;
    q("rpName").value = String(c.name || "").slice(0, 60);
    let cutNote = "";
    if (line && !d.value.includes(line)) {
      const v = (d.value.trim() ? d.value.trim() + "\n" : "") + line;
      if (v.length > max) cutNote = " (설정 칸이 꽉 차 뒷부분은 잘렸습니다)";
      d.value = v.slice(0, max);
    }
    info(`'${c.name}' 의 이름과 외모 태그를 가져왔습니다. 성격·말투·관계는 직접 적어 주세요${cutNote}`);
    draft();
    d.focus();
  }

  function check() {
    const rp = read();
    if (!rp.name) { info("상대 캐릭터의 이름을 적으세요", true); q("rpName").focus(); return null; }
    return rp;
  }
  async function saveCard() {
    const rp = check(); if (!rp) return;
    // 불러온 카드를 이름 그대로 고쳤으면 그 카드에, 이름을 바꿨으면 새 카드로(원래 카드는 남는다). 같은 이름이 이미 있으면 덮을지 묻는다
    const loaded = cards.find((x) => x.id === cardId), same = cards.find((x) => x.name === rp.name);
    let id = "";
    if (loaded && loaded.name === rp.name) id = loaded.id;
    else if (same) {
      if (!(await askConfirm(`저장한 캐릭터에 '${rp.name}' 이(가) 이미 있습니다. 지금 내용으로 덮어쓸까요?`))) return;
      id = same.id;
    }
    try {
      const r = await api("/api/llm/rp_card", { op: "save", card: { ...rp, id } });
      cards = r.cards || []; cardId = r.id || ""; renderCards();
      info(`'${rp.name}' 을(를) 저장했습니다`);
    } catch (e) { info(e.message, true); }
  }
  async function delCard() {
    const c = cards.find((x) => x.id === q("rpCards").value); if (!c) return;
    if (!(await askConfirm(`저장한 캐릭터 '${c.name}' 을(를) 지울까요? (이미 시작한 대화의 설정은 그대로 남습니다)`))) return;
    try {
      const r = await api("/api/llm/rp_card", { op: "delete", id: c.id });
      cards = r.cards || []; if (cardId === c.id) cardId = ""; renderCards();
      info(`'${c.name}' 을(를) 지웠습니다`);
    } catch (e) { info(e.message, true); }
  }

  // o: { rp: 지금 열린 롤플레이 대화의 설정(없으면 새로), onStart(rp), onApply(rp) }
  function open(o) {
    cb = o || {};
    cardId = "";
    info("");
    q("rpTitle").textContent = cb.rp ? `롤플레이 설정 — ${cb.rp.name}` : "롤플레이 설정";
    q("rpApply").hidden = !cb.rp;
    q("rpStart").classList.toggle("primary", !cb.rp); q("rpStart").classList.toggle("ghost", !!cb.rp);
    q("rpApply").classList.toggle("primary", !!cb.rp); q("rpApply").classList.toggle("ghost", !cb.rp);
    let d = null;
    if (!cb.rp) { try { d = JSON.parse(localStorage.getItem(DKEY) || "null"); } catch (e) {} }
    fill(cb.rp || d);
    if (cb.rp && editDraft && editDraft.base === baseKey()) { fill(editDraft.val); info("고치던 내용을 다시 불러왔습니다(아직 적용 전)"); }
    else if (cb.rp) editDraft = null;
    renderLib(); renderCards(); loadCards();
    q("rpModal").hidden = false;
    setTimeout(() => q(q("rpName").value ? "rpDesc" : "rpName").focus(), 30);
  }
  function close() { q("rpModal").hidden = true; }

  function init() {
    if (!q("rpModal")) return;
    for (const b of q("rpLen").querySelectorAll("button")) b.onclick = () => { len = b.dataset.v; for (const x of q("rpLen").querySelectorAll("button")) x.classList.toggle("on", x === b); draft(); };
    for (const k in F) q(F[k]).addEventListener("input", () => { draft(); if (q("rpInfo").classList.contains("err")) info(""); });
    q("rpCards").onchange = async (e) => {
      const c = cards.find((x) => x.id === e.target.value);
      q("rpCardDel").disabled = !c;
      if (!c) { cardId = ""; return; }
      const cur = read();
      if (hasText(cur) && cardId !== c.id && !cards.some((x) => Object.keys(F).every((k) => (x[k] || "") === cur[k]))) {
        if (!(await askConfirm(`지금 적은 내용을 '${c.name}' 설정으로 바꿀까요?`))) { e.target.value = cardId; q("rpCardDel").disabled = !cardId; return; }
      }
      cardId = c.id; fill(c); draft(); info(`'${c.name}' 을(를) 불러왔습니다`);
    };
    q("rpCardDel").onclick = delCard;
    q("rpLib").onchange = (e) => { const id = e.target.value; e.target.value = ""; if (id) fromLib(id); };
    q("rpSample").onclick = async () => {
      if (hasText(read()) && !(await askConfirm("지금 적은 내용을 예시로 바꿀까요?"))) return;
      cardId = ""; renderCards(); fill(SAMPLE); draft(); info("예시를 채웠습니다. 마음대로 고쳐 쓰세요");
    };
    q("rpSave").onclick = saveCard;
    q("rpStart").onclick = () => { const rp = check(); if (!rp || !cb.onStart) return; if (cb.onStart(rp) !== false) { editDraft = null; close(); } };
    q("rpApply").onclick = () => { const rp = check(); if (!rp || !cb.onApply) return; if (cb.onApply(rp) !== false) { editDraft = null; close(); } };
    q("rpModal").addEventListener("mousedown", (e) => {   // 바깥을 눌러 닫기 — 고치던 내용이 있으면 실수로 닫히지 않게 둔다
      if (e.target !== q("rpModal")) return;
      if (dirty()) return info("고친 내용이 있습니다. '이 대화에 적용' 을 누르거나 ✕ 로 닫으세요(닫아도 고치던 내용은 남습니다)");
      close();
    });
    q("rpModal").addEventListener("keydown", (e) => {
      if (e.key === "Escape") return;                       // 닫기는 ui.js 가 한다
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {  // Ctrl+Enter: 시작(그림 생성으로 새지 않게)
        e.preventDefault(); e.stopPropagation();
        if (!e.isComposing) (cb.rp ? q("rpApply") : q("rpStart")).click();
        return;
      }
      e.stopPropagation();   // 창 안에서 누른 키가 갤러리·생성 단축키로 새지 않게
    });
  }
  init();
  return { open, close, isOpen };
})();
