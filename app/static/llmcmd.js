"use strict";
// LLM 명령줄(가운데 아래): "아리 기본 의상, 누끼 배경, 각 씬별로 10장 뽑아줘" 같은 지시를 로컬 LLM 이 계획(JSON)으로 바꾸고,
// 이 파일이 라이브러리 이름에 맞춰 카드로 보여 준다. 카드에서 고치고 '실행' 을 눌러야만 대기열·선별·씬 추가가 일어난다.
// 서버: POST /api/llm/plan (llm_plan.py). 모델은 LLM 도우미에서 고른 것(localStorage lis_llmhelp)을 쓴다.
window.LLMCMD = (() => {
  const q = (id) => document.getElementById(id);
  const escH = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const norm = (s) => String(s || "").replace(/\s+/g, "").toLowerCase();
  const HAND_TAGS = ["bad_hands", "fewer_digits", "bad_anatomy", "extra_arms"];
  const HKEY = "lis_llmcmd_hist";
  let hist = []; try { hist = JSON.parse(localStorage.getItem(HKEY) || "[]"); } catch (e) {}
  let hi = -1, busy = false, plan = null, lastText = "", curT = null;

  const L = () => LIBUI.lib();
  const groups = () => [...(L().scene_groups || [])].sort((a, b) => (a.sort ?? 0) - (b.sort ?? 0));
  const scenesOf = (gid) => L().scenes.filter((s) => s.group_id === gid);
  const allBgs = () => [...(L().backgrounds || []).map((b) => ({ id: b.id, name: b.name })),
    ...L().characters.flatMap((c) => (c.backgrounds || []).map((b) => ({ id: b.id, name: `${c.name}: ${b.name}` })))];
  const outfitsFor = (cid) => {
    const c = L().characters.find((x) => x.id === cid);
    return [...(L().outfits || []).map((o) => ({ id: o.id, name: o.name })), ...((c && c.outfits) || []).map((o) => ({ id: o.id, name: `${c.name}: ${o.name}` }))];
  };
  function status(t, cls) { const s = q("cmdSt"); s.textContent = t || ""; s.className = "cmdst" + (cls ? " " + cls : ""); }

  // ------------------------------------------------------------ 이름 맞추기 (LLM 이 쓴 이름 → 없으면 지시 원문에서 찾기)
  function match(list, name, text, key = "name") {
    const n = norm(name);
    if (n) {
      let hit = list.find((x) => x[key] === name) || list.find((x) => norm(x[key]) === n);
      if (hit) return hit;
      const tail = (x) => norm(String(x[key]).split(": ").pop());
      hit = list.find((x) => tail(x) === n) || list.find((x) => norm(x[key]).includes(n)) || list.find((x) => n.includes(norm(x[key])) && norm(x[key]).length >= 2);
      if (hit) return hit;
    }
    // 지시 원문에 들어 있는 가장 긴 이름
    const t = norm(text);
    let best = null;
    for (const x of list) { const k = norm(x[key]); if (k.length >= 2 && t.includes(k) && (!best || k.length > norm(best[key]).length)) best = x; }
    return best;
  }
  function charOf(a) {
    const cs = L().characters;
    let c = match(cs, a.character, lastText);
    // '옷 X' 같은 변형은 지시에 옷 얘기가 없으면 기본 캐릭터를 고른다
    if (c && /\(.*\)$/.test(c.name) && !/옷|벗|누드|naked|nude/i.test(lastText)) {
      const base = cs.find((x) => x.name === c.name.replace(/\s*\(.*\)$/, ""));
      if (base) c = base;
    }
    return c;
  }
  function bgOf(a) {
    if (/^(none|배경\s*없음)$/i.test(a.background || "") || /배경\s*없/.test(lastText)) return "none";
    const bgs = allBgs();
    let b = a.background ? match(bgs, a.background, "") : null;
    if (!b && /누끼/.test(lastText)) b = bgs.find((x) => /누끼/.test(x.name));
    if (!b && /흰\s*배경|하얀\s*배경|white background/i.test(lastText)) b = bgs.find((x) => /흰|white/i.test(x.name));
    if (!b) b = match(bgs, "", lastText);
    return b ? b.id : "";
  }
  function groupOf(a) {
    const g = a.group ? match(groups(), a.group, "") : match(groups(), "", lastText);
    return g || groups().find((x) => x.id === S.libGroup) || groups()[0] || null;
  }

  // 이름 속 괄호 'xxx (fate)' → 'xxx \(fate\)' (가중치 '(tag:1.2)' 나 이미 \( 인 것은 그대로)
  const escName = (s) => s.split(/\s*,\s*/).map((p) => (p.startsWith("(") ? p : p.replace(/(\S)\s*(?<!\\)\(([^():\\]+)(?<!\\)\)$/, "$1 \\($2\\)"))).join(", ");

  // ------------------------------------------------------------ 계획 → 카드 상태
  function resolve(acts) {
    const s = LIBUI.sel();
    return acts.map((a, i) => {
      const r = { ...a, on: a.type !== "none", i };
      if (a.type === "generate") {
        const c = charOf(a);
        r.cid = c ? c.id : (a.character ? null : "");          // ""=지금 켠 캐릭터 그대로, null=못 찾음
        r.cname = c ? c.name : a.character || "";
        const o = a.outfit ? match(outfitsFor(r.cid), a.outfit, "") : null;
        r.oid = o ? o.id : "";
        r.bg = bgOf(a);
        const g = groupOf(a);
        r.scope = a.scenes === "new" ? "new" : (a.scenes === "selected" && s.scene_ids.length) ? "selected" : "g:" + (g ? g.id : "");
        r.count = a.count || 1;
        r.extra = a.extra || "";
      } else if (a.type === "curate") {
        const g = a.scenes === "all" || (!a.group && /전체|모든\s*씬/.test(lastText)) ? null : groupOf(a);
        r.scope = g ? "g:" + g.id : "all";
        r.count = a.count || 5;
        r.hands = !!a.avoid_hands || /손|finger|hand/i.test(lastText);
        r.ban = (a.avoid_tags || []).join(" ");
        r.dry = false;
      } else if (a.type === "make_scene") {
        const g = groupOf(a);
        r.gid = g ? g.id : "";
        r.name = a.name || "새 씬";
        r.prompt = escName(a.prompt || ""); r.negative = escName(a.negative || "");
        r.count = a.count || 1;
      }
      return r;
    });
  }
  const newCount = () => plan.filter((x) => x.on && x.type === "make_scene").length;
  function sceneIds(r) {
    if (r.scope === "selected") return LIBUI.sel().scene_ids.slice();
    if (r.scope.startsWith("g:")) return scenesOf(r.scope.slice(2)).sort((a, b) => (a.sort ?? 0) - (b.sort ?? 0)).map((x) => x.id);
    return [];
  }
  function scopeOpts(r, withNew, withAll) {
    const s = LIBUI.sel(), o = [];
    if (withAll) o.push(`<option value="all"${r.scope === "all" ? " selected" : ""}>모든 씬</option>`);
    if (withNew) o.push(`<option value="new"${r.scope === "new" ? " selected" : ""}>이 계획에서 만들 씬 (${newCount()}개)</option>`);
    if (s.scene_ids.length && !withAll) o.push(`<option value="selected"${r.scope === "selected" ? " selected" : ""}>고른 씬 (${s.scene_ids.length}개)</option>`);
    for (const g of groups()) o.push(`<option value="g:${g.id}"${r.scope === "g:" + g.id ? " selected" : ""}>그룹: ${escH(g.name)} (${scenesOf(g.id).length}씬)</option>`);
    return o.join("");
  }

  // ------------------------------------------------------------ 카드 그리기
  function card(r) {
    const head = { generate: "생성", curate: "자동 선별", make_scene: "씬 만들기", none: "할 수 없음" }[r.type];
    const ck = r.type === "none" ? "" : `<input type="checkbox" data-f="on"${r.on ? " checked" : ""} aria-label="이 일 하기">`;
    let body = "";
    if (r.type === "generate") {
      const chars = [...L().characters].sort((a, b) => a.name.localeCompare(b.name, "ko"));
      const cur = (LIBUI.sel().character_ids || []).map((id) => (L().characters.find((c) => c.id === id) || {}).name).filter(Boolean).join(", ") || "없음";
      const n = r.scope === "new" ? newCount() : sceneIds(r).length;
      body = `<label>캐릭터 <select data-f="cid"><option value=""${r.cid === "" ? " selected" : ""}>지금 켠 캐릭터 그대로 (${escH(cur)})</option>${r.cid === null ? `<option value="__x" selected>⚠ '${escH(r.cname)}' 못 찾음 — 고르세요</option>` : ""}${chars.map((c) => `<option value="${c.id}"${c.id === r.cid ? " selected" : ""}>${escH(c.name)}</option>`).join("")}</select></label>
        <label>의상 <select data-f="oid"><option value="">캐릭터 기본</option>${outfitsFor(r.cid).map((o) => `<option value="${o.id}"${o.id === r.oid ? " selected" : ""}>${escH(o.name)}</option>`).join("")}</select></label>
        <label>배경 <select data-f="bg"><option value="">설정대로</option><option value="none"${r.bg === "none" ? " selected" : ""}>배경 없음</option>${allBgs().map((b) => `<option value="${b.id}"${b.id === r.bg ? " selected" : ""}>${escH(b.name)}</option>`).join("")}</select></label>
        <label>씬 <select data-f="scope">${scopeOpts(r, newCount() > 0, false)}</select></label>
        <label>씬마다 <input type="number" min="1" max="50" data-f="count" value="${r.count}"> 장</label>
        <label class="wide">추가 태그 <input type="text" data-f="extra" value="${escH(r.extra)}" placeholder="(없음)"></label>
        <p class="hint">= 씬 ${n}개 × ${r.count}장 = <b>${n * r.count}장</b>. 모델·고정 프롬프트·LoRA·추가 프롬프트는 왼쪽 패널 설정을 그대로 씁니다.</p>`;
    } else if (r.type === "curate") {
      body = `<label>씬 <select data-f="scope">${scopeOpts(r, false, true)}</select></label>
        <label>씬마다 <input type="number" min="1" max="50" data-f="count" value="${r.count}"> 장 ★선별</label>
        <label class="ck"><input type="checkbox" data-f="hands"${r.hands ? " checked" : ""}> 손 이상 빼기</label>
        <label class="ck"><input type="checkbox" data-f="dry"${r.dry ? " checked" : ""}> 미리보기만(표시 안 함)</label>
        <label class="wide">더 뺄 태그 <input type="text" data-f="ban" value="${escH(r.ban)}" placeholder="단부루 태그, 띄어 써서 여러 개"></label>
        <p class="hint">태거(자동선별)가 미분류 이미지에서 씬마다 고릅니다. 이미 ★ 있는 씬은 모자란 만큼만. '손 이상 빼기' 는 태거가 알아본 것(${HAND_TAGS.join(", ")})만 거르므로 손가락 오류를 모두 잡지는 못합니다. 규칙에 걸린 것은 자동선별 설정대로 ✕제외 표시됩니다.</p>`;
    } else if (r.type === "make_scene") {
      body = `<label>이름 <input type="text" data-f="name" value="${escH(r.name)}"></label>
        <label>그룹 <select data-f="gid">${groups().map((g) => `<option value="${g.id}"${g.id === r.gid ? " selected" : ""}>${escH(g.name)}</option>`).join("")}</select></label>
        <label>장수 <input type="number" min="1" max="50" data-f="count" value="${r.count}"></label>
        <label class="wide">프롬프트 <textarea data-f="prompt" rows="2" spellcheck="false">${escH(r.prompt)}</textarea></label>
        <label class="wide">네거티브 <input type="text" data-f="negative" value="${escH(r.negative)}"></label>`;
    } else body = `<p>${escH(r.message || "이 지시는 할 수 있는 일로 바꾸지 못했습니다. 더 구체적으로 적어 주세요.")}</p>`;
    const note = r.message && r.type !== "none" ? `<p class="hint">LLM: ${escH(r.message)}</p>` : "";
    return `<div class="cmdact ${r.type}${r.on ? "" : " off"}" data-i="${r.i}"><div class="cmdhead">${ck}<b>${head}</b></div><div class="cmdbody">${body}${note}</div></div>`;
  }
  function render() {
    const box = q("cmdPlan");
    if (!plan) { box.hidden = true; box.innerHTML = ""; return; }
    const can = plan.some((r) => r.on);
    const both = plan.some((r) => r.on && r.type === "generate") && plan.some((r) => r.on && r.type === "curate");
    box.innerHTML = `<div class="cmdtop"><span>계획 — 확인하고 고친 뒤 실행하세요</span><button type="button" class="iconbtn" data-a="close" title="닫기 (Esc)">✕</button></div>
      <div class="cmdacts">${plan.map(card).join("")}</div>
      ${both ? `<p class="hint cmdwarn">⚠ 자동 선별은 지금 있는 미분류 이미지에 바로 실행됩니다. 이번에 넣는 생성분까지 고르려면 생성이 끝난 뒤 선별만 다시 지시하세요.</p>` : ""}
      <div class="cmdfoot"><button type="button" class="primary small" data-a="run"${can ? "" : " disabled"}>실행</button><button type="button" class="ghost small" data-a="close">취소</button></div>`;
    box.hidden = false;
  }
  function readCard(el) {
    const r = plan[Number(el.closest(".cmdact").dataset.i)], f = el.dataset.f;
    if (el.type === "checkbox") r[f] = el.checked;
    else if (el.type === "number") r[f] = Math.max(1, Math.min(50, Number(el.value) || 1));
    else r[f] = el.value;
    if (f === "cid") { r.cid = el.value === "__x" ? null : el.value; r.oid = ""; }
    return f;
  }

  // ------------------------------------------------------------ 실행
  async function run() {
    const todo = plan.filter((r) => r.on);
    for (const r of todo) {
      if (r.type === "generate" && r.cid === null) return toast("캐릭터를 고르세요");
      if (r.type === "generate" && r.scope !== "new" && !sceneIds(r).length) return toast("생성할 씬이 없습니다. 씬을 고르세요");
    }
    const total = todo.filter((r) => r.type === "generate").reduce((a, r) => a + (r.scope === "new" ? newCount() : sceneIds(r).length) * r.count, 0);
    if (total > 5000) return toast(`한 번에 ${total}장은 너무 많습니다(최대 5000장)`);
    const p = plan; plan = null; render();
    const made = [], done = [];
    for (const r of todo) if (r.type === "generate" && r.scope !== "new") r.ids = sceneIds(r);   // 새 씬을 만들기 전 목록으로 고정
    try {
      for (const r of todo) {
        if (r.type === "make_scene") {
          const it = await api("/api/library/upsert", { kind: "scene", item: { name: r.name, group_id: r.gid || null, prompt: r.prompt, negative: r.negative, count: r.count } });
          made.push(it.id);
          done.push(`씬 '${r.name}' 추가`);
        }
      }
      if (made.length) await LIBUI.reload();
      for (const r of todo) {
        if (r.type === "generate") {
          const ids = r.scope === "new" ? made : r.ids;
          if (!ids.length) continue;
          const body = baseBody();
          const comp = { ...body.compose, scene_id: ids[0] };
          if (r.cid) comp.character_ids = [r.cid];
          if (r.bg) comp.bg_override = r.bg;
          if (r.oid) comp.outfit_override = [r.oid];
          if (r.extra.trim()) comp.extra = [comp.extra, r.extra.trim()].filter((x) => x && x.trim()).join(", ");
          body.compose = comp;
          body.scene_ids = ids; body.count_each = r.count; body.keep_seed = false; body.use_scene_size = q("useSceneSize") ? q("useSceneSize").checked : true;
          const res = await api("/api/generate_scenes", body);
          if (typeof watching !== "undefined") res.jobs.forEach((j) => watching.add(j.id));
          done.push(`씬 ${res.scenes}개 × ${r.count}장 = ${res.jobs.length}장 대기열에 넣음`);
        } else if (r.type === "curate") {
          const g = r.scope.startsWith("g:") ? groups().find((x) => x.id === r.scope.slice(2)) : null;
          const ban = [...(r.hands ? HAND_TAGS : []), ...String(r.ban || "").split(/[\s,]+/).filter(Boolean)];
          await api("/api/auto_curate", { count: r.count, dry_run: !!r.dry, scene: "", groups: g ? [g.name] : [], ban });
          done.push(`자동 선별 시작(${g ? g.name : "모든 씬"}, 씬마다 ${r.count}장${r.dry ? ", 미리보기" : ""})`);
          watchCurate();
        }
      }
      status(done.join(" · ") || "할 일이 없었습니다", "ok");
      toast(done.join(" · ") || "할 일이 없었습니다", 5000);
    } catch (e) {
      status(`멈춤: ${e.message}${done.length ? ` (먼저 한 것: ${done.join(", ")})` : ""}`, "err");
      toast(e.message, 6000);
      if (!done.length) { plan = p; render(); }
    }
  }
  let curateT = null;
  async function watchCurate() {
    clearTimeout(curateT);
    let s; try { s = await api("/api/auto_curate/status"); } catch (e) { return; }
    if (s.running) {
      const last = (s.log || []).filter((l) => l.trim()).slice(-1)[0] || "";
      status(`자동 선별 중… ${last.slice(0, 120)}`);
      curateT = setTimeout(watchCurate, 2000);
    } else {
      status(s.code === 0 ? `자동 선별을 마쳤습니다${s.dry ? "(미리보기 — 표시는 안 함)" : ""}` : `자동 선별이 멈췄습니다(코드 ${s.code}). 선별 갤러리의 자동 선별 창에서 기록을 보세요`, s.code === 0 ? "ok" : "err");
      if (s.code === 0 && !s.dry && window.GALLERY) GALLERY.refresh();
    }
  }

  // ------------------------------------------------------------ 보내기
  async function llmPick() {
    let P = {}; try { P = JSON.parse(localStorage.getItem("lis_llmhelp") || "{}"); } catch (e) {}
    const r = await fetch("/api/llm/status", { cache: "no-store" });
    if (!r.ok) throw new Error("앱을 다시 켜야 LLM 명령줄이 동작합니다");
    const D = await r.json();
    if (!D.run) throw new Error("앱을 다시 켜야 LLM 명령줄이 동작합니다");
    if (!Object.values((D.runtime || {}).builds || {}).some((b) => b.installed)) throw Object.assign(new Error("LLM 실행 프로그램을 아직 받지 않았습니다"), { help: true });
    const got = D.files.filter((f) => f.installed && f.id !== "_runtime");
    if (!got.length) throw Object.assign(new Error("받은 LLM 모델이 없습니다"), { help: true });
    const f = got.find((x) => x.id === P.id && x.quant === P.quant) || got[0];
    return { id: f.id, quant: f.quant, build: P.build || null };
  }
  async function send() {
    const text = q("cmdIn").value.trim();
    if (!text || busy) return;
    busy = true; q("cmdGo").disabled = true; lastText = text;
    hist = [text, ...hist.filter((h) => h !== text)].slice(0, 30); hi = -1;
    try { localStorage.setItem(HKEY, JSON.stringify(hist)); } catch (e) {}
    const t0 = Date.now();
    clearInterval(curT);
    curT = setInterval(async () => {
      const s = Math.round((Date.now() - t0) / 1000);
      let st = ""; try { st = (await (await fetch("/api/llm/status", { cache: "no-store" })).json()).run.state; } catch (e) {}
      status(st === "starting" ? `모델을 그래픽카드에 올리는 중… ${s}초 (처음 한 번만)` : `LLM 이 계획을 쓰는 중… ${s}초`);
    }, 1000);
    status("LLM 에게 보내는 중…");
    try {
      const m = await llmPick();
      const s = LIBUI.sel(), g = groups().find((x) => x.id === S.libGroup);
      const ctx = { group: g ? g.name : "", selected: s.scene_ids.length,
        characters: (s.character_ids || []).map((id) => (L().characters.find((c) => c.id === id) || {}).name).filter(Boolean) };
      const r = await api("/api/llm/plan", { text, ctx, ...m });
      plan = resolve(r.actions);
      render();
      status(`${r.sec}초 · 계획 ${plan.length}개 — 확인 후 실행`);
      q("cmdIn").value = "";
    } catch (e) {
      status(e.message, "err");
      if (e.help) q("cmdSt").insertAdjacentHTML("beforeend", ` <button type="button" class="ghost small" id="cmdHelp">LLM 도우미 열기</button>`);
    } finally {
      clearInterval(curT); busy = false; q("cmdGo").disabled = false;
    }
  }

  function init() {
    if (!q("cmdBar")) return;
    q("cmdGo").onclick = send;
    q("cmdIn").addEventListener("keydown", (e) => {
      const ta = q("cmdIn"), atTop = !ta.value.slice(0, ta.selectionStart).includes("\n"), atEnd = !ta.value.slice(ta.selectionEnd).includes("\n");
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
      else if (e.key === "Escape") { if (plan) { plan = null; render(); } else ta.blur(); e.stopPropagation(); }
      // 이전 지시: 첫 줄에서 ↑, 마지막 줄에서 ↓ (여러 줄 글 안에서는 커서 이동 그대로)
      else if (e.key === "ArrowUp" && atTop && hist.length && !e.isComposing) { e.preventDefault(); hi = Math.min(hist.length - 1, hi + 1); ta.value = hist[hi]; }
      else if (e.key === "ArrowDown" && atEnd && hi >= 0 && !e.isComposing) { e.preventDefault(); hi--; ta.value = hi >= 0 ? hist[hi] : ""; }
    });
    q("cmdSt").addEventListener("click", (e) => { if (e.target.id === "cmdHelp" && window.LLMHELP) LLMHELP.open(); });
    const box = q("cmdPlan");
    box.addEventListener("click", (e) => {
      const b = e.target.closest("[data-a]"); if (!b) return;
      if (b.dataset.a === "close") { plan = null; render(); q("cmdIn").focus(); }
      else if (b.dataset.a === "run") run();
    });
    box.addEventListener("change", (e) => {
      if (!e.target.dataset.f || !plan) return;
      const f = readCard(e.target);
      if (["on", "cid", "scope", "count"].includes(f)) render();   // 합계·의상 목록·새 씬 수가 바뀌는 것만 다시 그린다
    });
    box.addEventListener("input", (e) => { if (e.target.dataset.f && plan && e.target.type !== "number" && e.target.type !== "checkbox" && e.target.tagName !== "SELECT") readCard(e.target); });
    box.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { plan = null; render(); q("cmdIn").focus(); e.stopPropagation(); }
      else e.stopPropagation();   // 카드 안 입력이 갤러리 단축키로 새지 않게
    });
  }
  init();
  // LLM 채팅 탭의 '계획 만들기': 그 문장으로 계획 카드를 만든다(실행은 카드에서 사람이 누름)
  function ask(text) {
    if (!q("cmdBar") || busy) { if (busy) toast("앞의 지시를 처리하는 중입니다"); return; }
    const old = q("cmdIn").value.trim();   // 명령줄에 써 두던 글은 지우지 않고 ↑ 기록으로 남긴다
    if (old && old !== String(text || "").trim()) { hist = [old, ...hist.filter((h) => h !== old)].slice(0, 30); try { localStorage.setItem(HKEY, JSON.stringify(hist)); } catch (e) {} }
    q("cmdIn").value = String(text || "");
    send();
  }
  return { send, ask, pick: llmPick, get plan() { return plan; } };
})();
