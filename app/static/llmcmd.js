"use strict";
// LLM 명령줄(가운데 아래): "아리 기본 의상, 누끼 배경, 각 씬별로 10장 뽑아줘" 같은 지시를 로컬 LLM 이 계획(JSON)으로 바꾸고,
// 이 파일이 라이브러리 이름에 맞춰 카드로 보여 준다. 카드에서 고치고 '실행' 을 눌러야만 실제로 일어난다.
// 서버: POST /api/llm/plan (llm_plan.py). 모델은 LLM 도우미에서 고른 것(localStorage lis_llmhelp)을 쓴다.
// 할 일 종류(HEAD)는 llm_plan.py 의 TYPES 와 같아야 한다. 종류마다 resolve(이름 맞추기) · card(카드) · RUN(실행)이 한 벌이다.
window.LLMCMD = (() => {
  const q = (id) => document.getElementById(id);
  const escH = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const norm = (s) => String(s || "").replace(/\s+/g, "").toLowerCase();
  const HAND_TAGS = ["bad_hands", "fewer_digits", "bad_anatomy", "extra_arms"];
  const HKEY = "lis_llmcmd_hist";
  let hist = []; try { hist = JSON.parse(localStorage.getItem(HKEY) || "[]"); } catch (e) {}
  let hi = -1, busy = false, plan = null, lastText = "", curT = null, pseq = 0;
  let terms = [];            // 이번 계획에 쓴 낱말 풀이('림잡 = anilingus')
  let exNames = [];          // 참고로 보여 준 내 씬 이름(비슷한 장면)
  let M = null, QS = null;   // 이미지 모델 상태(/api/imgmodels/status), 대기열 상태(/api/status?lite=1) — 카드를 띄울 때 읽는다

  const HEAD = { generate: "생성", curate: "자동 선별", make_scene: "씬 만들기", edit_scene: "씬 고치기", make_group: "씬 그룹 만들기",
    cleanup: "씬 정리 (휴지통으로)", mark: "고른 이미지에 표시", hide: "갤러리에서 숨기기", nukki: "누끼 따기", lora_add: "LoRA 데이터셋에 넣기",
    export: "내보내기", cancel: "생성 취소", free: "모델 메모리 비우기", set_model: "그림 모델 바꾸기", set_params: "생성 설정 바꾸기",
    set_prompt: "프롬프트 칸에 넣기", select: "캐릭터·씬 고르기", preset: "프리셋 적용", open: "화면 열기", theme: "테마 바꾸기",
    model_get: "이미지 모델 받기", model_remove: "이미지 모델 지우기", quit: "앱 종료", none: "할 수 없음" };
  const DANGER = new Set(["cleanup", "model_remove", "quit", "cancel"]);
  const THEMES = { system: "시스템", dark: "어두운", oled: "암실", gray: "스튜디오 그레이", study: "서재", deep: "심해", chalk: "칠판", neon: "네온", light: "밝은", paper: "한지", pop: "팝", lilac: "라일락", print: "인화지" };
  const SCREENS = { gen: "생성 탭", scene: "씬 탭", gallery: "선별 갤러리", chat: "LLM 채팅", history: "기록", characters: "캐릭터",
    output_folder: "출력 폴더", image_models: "이미지 모델 받기·지우기", llm_models: "로컬 LLM 받기", llm_helper: "LLM 도우미",
    auto_curate: "자동 선별 창", hidden_images: "숨긴 이미지", nais_import: "NAIS3 백업 가져오기" };
  const ST = { pick: "★선별", hold: "보류", reject: "제외", none: "미분류" };
  const PARAMS = [["steps", "스텝", 1, 100, 1], ["cfg", "CFG", 0, 10, 0.1], ["width", "가로", 256, 4096, 16], ["height", "세로", 256, 4096, 16],
    ["seed", "시드", 0, 4294967295, 1], ["batch", "한 번에", 1, 8, 1]];

  const L = () => LIBUI.lib();
  const groups = () => [...(L().scene_groups || [])].sort((a, b) => (a.sort ?? 0) - (b.sort ?? 0));
  const scenesOf = (gid) => L().scenes.filter((s) => s.group_id === gid);
  const allBgs = () => [...(L().backgrounds || []).map((b) => ({ id: b.id, name: b.name })),
    ...L().characters.flatMap((c) => (c.backgrounds || []).map((b) => ({ id: b.id, name: `${c.name}: ${b.name}` })))];
  const outfitsFor = (cid) => {
    const c = L().characters.find((x) => x.id === cid);
    return [...(L().outfits || []).map((o) => ({ id: o.id, name: o.name })), ...((c && c.outfits) || []).map((o) => ({ id: o.id, name: `${c.name}: ${o.name}` }))];
  };
  const presets = () => L().presets || [];
  const galN = () => { try { return GALLERY.targets().length; } catch (e) { return 0; } };
  const galLabel = (k) => { try { return GALLERY.label(k); } catch (e) { return k; } };
  const galScene = () => { try { return GALLERY.scene() || ""; } catch (e) { return ""; } };
  const gbs = (n) => (Number(n || 0) / 1024 ** 3).toFixed(1);
  const opt = (v, label, on) => `<option value="${escH(v)}"${on ? " selected" : ""}>${escH(label)}</option>`;
  const cut = (s, n) => { s = String(s || "").replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n) + "…" : s; };
  function status(t, cls) { const s = q("cmdSt"); s.textContent = t || ""; s.className = "cmdst" + (cls ? " " + cls : ""); }
  function goTab(name) { const t = document.querySelector(`#sideTabs .tab[data-tab="${name}"]`); if (t && !t.classList.contains("on")) t.click(); }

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
  // '캐릭터' 처럼 흔한 낱말과 이름이 같은 캐릭터는 LLM 이 그 이름을 짚었을 때만(지시문의 '캐릭터들' 을 이름으로 읽지 않게)
  const GENERIC = new Set(["캐릭터", "캐릭", "인물", "전부", "모두"]);
  const reEsc = (s) => String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  function charOf(a) {
    const cs = L().characters.filter((x) => !GENERIC.has(norm(x.name)) || norm(x.name) === norm(a.character));
    // 지시문에서 이름을 주울 때는 'X 말고'·'X는 빼고' 로 뺀 이름은 보지 않는다
    let c = match(cs, a.character, deneg(lastText).replace(/\S+\s*(?:은|는|만|도)?\s*(?:빼(?!지|앗)|제외(?!\s*하지))/g, " "));
    // '옷 X' 같은 변형은 지시에 옷 얘기가 없으면 기본 캐릭터를 고른다
    if (c && /\(.*\)$/.test(c.name) && !/옷|벗|누드|naked|nude/i.test(lastText)) {
      const base = cs.find((x) => x.name === c.name.replace(/\s*\(.*\)$/, ""));
      if (base) c = base;
    }
    return c;
  }
  // 캐릭터 폴더: '부모 > 자식' 경로(서버 llm_plan.folder_paths 와 같은 꼴) → 그 안(아래 폴더 포함)의 캐릭터
  function folderPath(f) {
    const by = new Map((L().char_folders || []).map((x) => [x.id, x])), out = [], seen = new Set();
    while (f && !seen.has(f.id)) { seen.add(f.id); out.unshift(String(f.name || "").trim()); f = by.get(f.parent_id); }
    return out.join(" > ");
  }
  function folderChars(path) {
    const fs = L().char_folders || [], top = fs.find((f) => folderPath(f) === path) || fs.find((f) => norm(folderPath(f)) === norm(path));
    if (!top) return null;
    const ids = new Set([top.id]);
    for (let grew = true; grew;) { grew = false; for (const f of fs) if (f.parent_id && ids.has(f.parent_id) && !ids.has(f.id)) { ids.add(f.id); grew = true; } }
    return L().characters.filter((c) => ids.has(c.folder_id)).sort((a, b) => (a.sort ?? 0) - (b.sort ?? 0));
  }
  // 생성 대상이 여러 명일 때: LLM 이 쓴 이름들 + 폴더 안의 캐릭터. 'X 빼고' 라고 한 캐릭터는 꺼 둔다
  function multiChars(a) {
    const cs = L().characters, list = [], miss = [], seen = new Set(), off = {};
    const add = (c, from) => { if (!seen.has(c.id)) { seen.add(c.id); list.push({ id: c.id, name: c.name, from }); } };
    const fname = (c) => ((L().char_folders || []).find((f) => f.id === c.folder_id) || {}).name || "";
    // 한 명(character)과 여러 명·폴더가 같이 오면 한 목록으로. 같은 이름이 여럿이면 폴더 이름이 지시문에 나온 쪽
    const names = [...new Set([...(a.character && ((a.characters || []).length || (a.folders || []).length) ? [a.character] : []), ...(a.characters || [])])];
    for (const n of names) {
      let hit = cs.filter((x) => x.name === n); if (!hit.length) hit = cs.filter((x) => norm(x.name) === norm(n));
      const c = hit.find((x) => fname(x) && norm(lastText).includes(norm(fname(x)))) || hit[0];
      if (c) add(c, ""); else miss.push(n);
    }
    for (const p of a.folders || []) { const fc = folderChars(p); if (fc) fc.forEach((c) => add(c, p)); else miss.push(p); }
    const TAIL = "(?:\\s*(?:,|랑|이랑|와|과|하고|및)\\s*[^\\s,]{1,12}){0,5}?\\s*(?:은|는|만|도)?\\s*(?:빼(?!지|앗)|제외(?!\\s*하지))", NOT = "\\s*(?:은|는|만|도)?\\s*말고";
    const last = (n) => String(n).split(/\s*[·\-:(]\s*/).pop().replace(/\)$/, "").trim();
    for (const c of list) {
      const keys = [c.name], t = last(c.name);
      if (t.length >= 2 && t !== c.name && list.filter((x) => last(x.name) === t).length === 1 && !list.some((x) => x.name === t)) keys.push(t);
      if (keys.some((k) => new RegExp("(?<![가-힣A-Za-z0-9])" + reEsc(k) + "(?:" + TAIL + "|" + NOT + ")").test(lastText))) off[c.id] = true;
    }
    for (const p of a.nofolders || []) for (const c of folderChars(p) || []) if (seen.has(c.id)) off[c.id] = true;
    const m = /(\d+)\s*명(?!\s*씩)/.exec(lastText);
    return { multi: list.length >= 2 || (a.folders || []).length > 0 || (a.characters || []).length >= 2, list, miss, off, said: m ? Number(m[1]) : 0 };
  }
  const dupName = (c) => { const same = L().characters.filter((x) => x.name === c.name); if (same.length < 2) return ""; const me = same.find((x) => x.id === c.id); return ((L().char_folders || []).find((f) => me && f.id === me.folder_id) || {}).name || "폴더 없음"; };
  const charsOn = (r) => (r.clist || []).filter((c) => !r.coff[c.id]);
  // 의상: "__none" = 의상 없이, "__nobase" = 켜 둔 의상에서 '기본 의상' 만 빼고, 그 밖은 의상 id, "" = 캐릭터 설정대로
  const isBase = (name) => /기본\s*(?:의상|옷|복장)|default/i.test(String(name || ""));
  function noBase(c) {
    const all = [...(L().outfits || []), ...((c && c.outfits) || [])];
    return ((c && c.outfit_ids) || []).filter((id) => { const o = all.find((x) => x.id === id); return o && !isBase(o.name); });
  }
  function outfitOvr(r, cs) {
    if (r.oid === "__none") return Object.fromEntries(cs.map((c) => [c.id, []]));
    if (r.oid === "__nobase") return Object.fromEntries(cs.map((c) => [c.id, noBase(c)]));
    return r.oid ? [r.oid] : null;
  }
  // 한 번(캐릭터 한 명)에 넣는 장수와 합계
  function genTotal(r) {
    const sc = r.scope === "new" ? newCount() : sceneIds(r).length, each = r.multi && r.each !== "0";
    const n = r.multi ? charsOn(r).length : 1;
    return { sc, n, each, per: sc * r.count, total: sc * r.count * (each ? n : 1) };
  }
  function genText(r) {
    const g = genTotal(r), tail = "모델·고정 프롬프트·LoRA·추가 프롬프트는 왼쪽 패널 설정을 그대로 씁니다.";
    if (!r.multi) return `= 씬 ${g.sc}개 × ${r.count}장 = <b>${(g.total).toLocaleString()}장</b>. ${tail}`;
    if (g.each) return `= 캐릭터 ${g.n}명 × 씬 ${g.sc}개 × ${r.count}장 = <b>${g.total.toLocaleString()}장</b> (한 장에 한 명씩, 캐릭터마다 따로 넣습니다). ${tail}`;
    return `= 씬 ${g.sc}개 × ${r.count}장 = <b>${g.total.toLocaleString()}장</b> (캐릭터 ${g.n}명이 한 장에 같이 나옵니다). ${tail}`;
  }
  function genWarn(r) {
    const w = [], on = charsOn(r);
    if (r.multi) {
      if (r.cmiss.length) w.push(`⚠ 못 찾은 이름: ${r.cmiss.join(", ")}`);
      if (!on.length) w.push("⚠ 캐릭터를 한 명 이상 고르세요.");
      else if (r.csaid >= 2 && r.csaid !== on.length) w.push(`⚠ 지시문은 ${r.csaid}명인데 고른 캐릭터는 ${on.length}명입니다 — 뺄 캐릭터의 체크를 푸세요.`);
      if (r.each === "0" && on.length > 4) w.push(`⚠ 한 장에 ${on.length}명을 같이 넣습니다 — 한 명씩 뽑으려면 방식을 '캐릭터마다 따로' 로 바꾸세요.`);
    }
    if (r.oid === "__nobase") {
      const cs = r.multi ? on.map((c) => L().characters.find((x) => x.id === c.id)).filter(Boolean)
        : (r.cid ? [L().characters.find((x) => x.id === r.cid)] : (LIBUI.sel().character_ids || []).map((id) => L().characters.find((x) => x.id === id))).filter(Boolean);
      const left = cs.filter((c) => noBase(c).length).length;
      w.push(`기본 의상만 빼고: 켜 둔 의상 가운데 이름에 '기본 의상' 이 든 것을 뺍니다 — 다른 의상이 남는 캐릭터 ${left}명, 의상 없이 나가는 캐릭터 ${cs.length - left}명.`);
    }
    return w.join(" ");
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
  // 부정('~하지 말고', 'X 말고')을 뺀 지시문 — 낱말로 대상을 짐작할 때는 이것만 본다(서버 llm_plan.deneg 와 같은 규칙)
  const deneg = (t) => String(t || "").replace(/\S*지\s*(?:는|도|좀)?\s*(?:말고|말아\S*|말자|마라|마세요|마요|마(?![가-힣]))/g, " ").replace(/\S+\s*말고(?![가-힣])/g, " ");
  // 지시문에서 그룹·씬을 찾을 때는 'X 그룹', 'X 씬' 처럼 짚어 말한 이름만('기본 의상', '기타 들고', '1024' 가 그룹·씬으로 읽히지 않게)
  function textNamed(list, word) {
    const t = norm(lastText); let best = null;
    for (const x of list) { const k = norm(x.name); if (k.length >= 2 && t.includes(k + word) && (!best || k.length > norm(best.name).length)) best = x; }
    return best;
  }
  const textGroup = () => textNamed(groups(), "그룹");
  const textScene = () => textNamed(L().scenes, "씬");
  // 생성 대상으로 짚은 씬들: 서버가 맞춘 이름(a.names) → 없으면 지시문의 'X 씬', 'A랑 B 씬'
  function scenesNamed(a, scan, acts) {
    const out = [], add = (x) => { if (x && !out.includes(x)) out.push(x); };
    for (const n of a.names || []) {
      const hit = L().scenes.find((x) => x.name === n) || L().scenes.find((x) => norm(x.name) === norm(n));
      if (hit) { add(hit); continue; }
      // 이 계획에서 같은 이름으로 고치는 씬이 있으면 그 씬(고친 씬과 뽑는 씬이 어긋나지 않게), 아니면 이름에 그 말이 든 씬들('카페' → '카페에서 책보기')
      if ((acts || []).some((x) => x.type === "edit_scene" && x.name === n)) { add(match(L().scenes, n, "")); continue; }
      const k = norm(n), near = k.length >= 2 ? L().scenes.filter((x) => norm(x.name).includes(k)) : [];
      if (near.length <= 30) near.forEach(add);
    }
    if (out.length || !scan) return out;
    const t = norm(deneg(lastText));
    const all = L().scenes.map((x) => ({ x, k: norm(x.name) })).filter((o) => o.k.length >= 2).sort((p, q2) => q2.k.length - p.k.length);
    for (const o of all) {
      let from = 0, p;
      while ((p = t.indexOf(o.k + "씬", from)) >= 0) {
        from = p + 1;
        const upto = t.slice(0, p + o.k.length);
        if (all.some((z) => z.k.length > o.k.length && upto.endsWith(z.k))) continue;   // 더 긴 이름의 끝부분이면 그 이름 쪽에서 센다
        add(o.x);
        let head = t.slice(0, p);
        for (let n = 0; n < 8; n++) {   // 'A랑 B 씬' — 앞에 이어 말한 이름들
          const m = head.match(/(이랑|랑|와|과|하고|및|그리고|,|·|\/)$/); if (!m) break;
          head = head.slice(0, -m[0].length);
          const e = all.find((z) => head.endsWith(z.k)); if (!e) break;
          add(e.x); head = head.slice(0, -e.k.length);
        }
      }
    }
    return out;
  }
  function groupOf(a) {
    const g = (a.group ? match(groups(), a.group, "") : null) || textGroup();
    return g || groups().find((x) => x.id === S.libGroup) || groups()[0] || null;
  }
  const namedGroup = (a) => (a.group ? match(groups(), a.group, "") : null) || textGroup();   // 이름을 댔을 때만
  const galHidden = () => { try { return !!GALLERY.hidden(); } catch (e) { return false; } };
  const ALLW = /모든\s*(씬|그룹|이미지|것|거)|전체|모두|전부|싹|다\s*(지워|정리|삭제|날려|치워)/;
  // 모델 이름: '아니마 터보', 'Krea 2', '큐웬 베이스' …
  const KO = [[/아니마|애니마/g, "anima"], [/크레아/g, "krea"], [/큐웬|퀜|큐엔|쿠엔|큐원/g, "qwen"], [/모스/g, "moss"], [/터보/g, "turbo"],
    [/베이스/g, "base"], [/에스테틱|애스테틱|에스세틱|에스테딕/g, "aesthetic"]];
  const mnorm = (s) => KO.reduce((t, [a, b]) => t.replace(a, b), String(s || "").toLowerCase()).replace(/[\s\-_.·:]+/g, "");
  // packs: [{id,label,variants:[{id,label}]}] → {fam, vr}(vr 는 이름에 변형이 들어 있을 때만)
  function findModel(text, packs) {
    const t = mnorm(text);
    if (!t) return null;
    let best = null;
    for (const p of packs) {
      const keys = [mnorm(p.label), mnorm(p.id), mnorm(p.id).replace(/\d+$/, ""), mnorm(p.label).replace(/image|[\d.]+$/g, "")].filter((k) => k.length >= 2);
      const k = keys.filter((x) => t.includes(x)).sort((a, b) => b.length - a.length)[0];
      if (k && (!best || k.length > best.k.length)) best = { p, k };
    }
    if (!best) return null;
    const v = best.p.variants.find((x) => x.id && t.includes(mnorm(x.id)));
    return { fam: best.p.id, vr: v ? v.id : null };
  }
  const cfgPacks = () => Object.entries(CFG.families).map(([id, F]) => ({ id, label: F.label, variants: Object.entries(F.variants).map(([k, v]) => ({ id: k, label: v.label })) }));

  // 이름 속 괄호 'xxx (fate)' → 'xxx \(fate\)' (가중치 '(tag:1.2)' 나 이미 \( 인 것은 그대로)
  const escName = (s) => s.split(/\s*,\s*/).map((p) => (p.startsWith("(") ? p : p.replace(/(\S)\s*(?<!\\)\(([^():\\]+)(?<!\\)\)$/, "$1 \\($2\\)"))).join(", ");
  const tagList = (s) => String(s || "").split(/\s*,\s*|\n+/).map((x) => x.trim()).filter(Boolean);
  // 단부루 목록에 없는 태그(틀렸을 수 있는 것). 목록을 아직 못 읽었으면 빈 목록
  function unknown(prompt) {
    if (!window.TAGAC || !TAGAC.has) return [];
    const bad = [];
    for (let p of tagList(prompt)) {
      const h = TAGAC.has(p); if (h === null) return []; if (h) continue;
      p = p.replace(/^(?:[({[](?!\\))+/, "").replace(/(?<!\\)[)}\]]+$/, "").replace(/:\s*-?[\d.]+$/, "").trim();
      if (!p || TAGAC.has(p)) continue;
      if (p.startsWith("@") || p.split(/\s+/).length > 4 || /[가-힣]/.test(p)) continue;
      bad.push(p);
    }
    return bad;
  }
  // 서버가 단부루 목록에 맞춰 고친 태그(llm_tags): [[전, 후], …]
  const fixText = (r) => (Array.isArray(r.tagfix) && r.tagfix.length
    ? `단부루 태그로 맞춤 ${r.tagfix.length}개: ${r.tagfix.slice(0, 12).map((x) => `${(x || [])[0]} → ${(x || [])[1]}`).join(" · ")}${r.tagfix.length > 12 ? " …" : ""}` : "");
  const unkText = (p) => { const b = unknown(p); return b.length ? `단부루 목록에 없는 태그 ${b.length}개(틀렸을 수 있음): ${b.join(", ")}` : ""; };
  function editPrompt(old, tags, mode) {
    old = String(old || "");
    if (mode === "replace") return String(tags || "").trim();
    const have = new Set(tagList(old).map(norm));
    if (mode === "remove") { const rm = new Set(tagList(tags).map(norm)); return tagList(old).filter((t) => !rm.has(norm(t))).join(", "); }
    const add = tagList(tags).filter((t) => !have.has(norm(t)));
    return add.length ? old.replace(/[\s,]+$/, "") + (old.trim() ? ", " : "") + add.join(", ") : old;
  }

  // ------------------------------------------------------------ 계획 → 카드 상태
  function resolve(acts) {
    const s = LIBUI.sel(), T = deneg(lastText);
    const out = acts.map((a, i) => {
      const r = { ...a, on: a.type !== "none", i };
      if (a.type === "generate") {
        const mc = multiChars(a);
        r.multi = mc.multi; r.clist = mc.list; r.cmiss = mc.miss; r.coff = mc.off; r.csaid = mc.said;
        // 방식: '같이·함께·한 장에' 라고 했을 때만 한 장에 같이, 아니면 캐릭터마다 따로
        const TG = lastText.replace(/(?:아까|전|이전|지난\s*번|저번|위|앞|평소|그거|이거|전처럼)\s*(?:와|과|랑|하고|처럼)?\s*(?:똑)?같이/g, " ").replace(/(?:배경|소품|물건)\S*\s*(?:같이|함께)/g, " ")
          .replace(/(?:(?:한\s*장에|한\s*컷에|같이|함께|투\s*샷)\s*)+\S*지\s*(?:는|도)?\s*(?:말|마|않)\S*/g, " ");
        const strong = /한\s*장에|한\s*컷에|투\s*샷|(?:같이|함께)\s*(?:나오|나와|있|넣|등장|찍|그려|뽑|서|앉)/.test(TG);
        r.each = (strong || (a.together && /같이|함께/.test(TG))) && !/각각|따로|별로|한\s*명씩|1\s*명씩|명\s*마다|캐릭터\s*마다/.test(TG) ? "0" : "1";
        const one = !mc.multi && mc.list.length === 1 ? L().characters.find((x) => x.id === mc.list[0].id) : null;
        const c = mc.multi ? null : (one || charOf(a));
        r.cid = mc.multi ? "" : c ? c.id : (a.character ? null : "");          // ""=지금 켠 캐릭터 그대로, null=못 찾음
        r.cname = c ? c.name : a.character || "";
        const om = /^none$/i.test(a.outfit || "") ? "__none" : /^no default$/i.test(a.outfit || "") ? "__nobase" : "";
        const o = !om && a.outfit ? match(outfitsFor(r.cid), a.outfit, "") : null;
        r.oid = om || (o ? o.id : "");
        r.bg = bgOf(a);
        const g = groupOf(a);
        // 씬 이름을 짚었으면('001 씬만 10장', '001이랑 024 씬') 그 씬들만. 새 씬을 만드는 계획에서는 지시문을 훑지 않는다(만들 씬 이름과 헷갈리지 않게)
        const named = a.scenes === "new" ? [] : scenesNamed(a, !acts.some((x) => x.type === "make_scene") && !a.group && !textGroup(), acts);
        r.named = named.map((x) => x.id);
        r.scope = a.scenes === "new" ? "new" : named.length ? "ids" : (a.scenes === "selected" && s.scene_ids.length) ? "selected" : "g:" + (g ? g.id : "");
        // 씬 이름을 짚었는데 못 찾았으면 그룹 전체로 넓히지 않는다 — 카드에서 고르게 한다
        if (a.scenes !== "new" && !named.length && (a.names || []).length) {
          const many = a.names.some((n) => norm(n).length >= 2 && L().scenes.filter((x) => norm(x.name).includes(norm(n))).length > 30);
          r.scope = ""; r.miss = many ? `이름에 '${a.names.join(", ")}' 이(가) 든 씬이 30개를 넘습니다` : `씬 '${a.names.join(", ")}' 을(를) 찾지 못했습니다`;
        }
        r.count = a.count || 1;
        r.extra = a.extra || "";
        r.nosel = !named.length && a.scenes === "selected" && !s.scene_ids.length;
      } else if (a.type === "curate") {
        const one = a.name ? match(L().scenes, a.name, "") : textScene();
        const g = a.scenes === "all" || (!a.group && /전체|모든\s*씬/.test(T)) ? null : groupOf(a);
        r.scope = one ? "s:" + one.name : g ? "g:" + g.id : "all";
        r.count = a.count || 5;
        r.hands = !!a.avoid_hands || /손가락|손\s*(이상|찐빠|모양|망|깨|뭉개)|이상한\s*손/.test(T);
        r.ban = (a.avoid_tags || []).join(" ");
        r.dry = false;
      } else if (a.type === "make_scene") {
        const g = groupOf(a);
        r.gid = g ? g.id : "";
        r.name = a.name || "새 씬";
        r.prompt = escName(a.prompt || ""); r.negative = escName(a.negative || "");
        r.count = a.count || 1;
      } else if (a.type === "edit_scene") {
        const cur = galScene();   // 이름을 안 썼으면 'X 씬' 으로 짚은 씬 → 선별 갤러리에서 보고 있는 씬
        const sc = (a.name ? match(L().scenes, a.name, "") : null) || textScene() || (!a.name && cur ? L().scenes.find((x) => x.name === cur) : null);
        r.sid = sc ? sc.id : "";
        r.mode = a.mode || "add";
        r.add = escName(a.prompt || a.extra || "");
      } else if (a.type === "make_group") {
        r.name = a.name || a.group || "새 그룹";
      } else if (a.type === "cleanup") {
        const want = String(a.name || "").trim(), g = namedGroup(a), cur = galScene();
        const near = want ? L().scenes.filter((x) => norm(x.name).includes(norm(want))) : [];   // 이름 일부만 말했으면 그런 씬이 하나뿐일 때만
        const sc = want ? L().scenes.find((x) => x.name === want) || L().scenes.find((x) => norm(x.name) === norm(want)) || (near.length === 1 ? near[0] : null) : textScene();
        r.miss = ""; r.info = null;
        if (sc) r.scope = "s:" + sc.name;
        else if (want) { r.scope = ""; r.miss = `씬 '${want}' 을 찾지 못했습니다`; }
        else if (g) r.scope = "g:" + g.id;
        else if (a.group) { r.scope = ""; r.miss = `그룹 '${a.group}' 을 찾지 못했습니다`; }
        else if (a.scenes === "none" || /씬(이)?\s*없는/.test(T)) r.scope = "s:__none__";
        else if (a.scenes === "selected") { if (s.scene_ids.length) r.scope = "sel"; else { r.scope = ""; r.miss = "씬 탭에서 고른 씬이 없습니다"; } }
        else if (a.scenes === "group") { const cg = groups().find((x) => x.id === S.libGroup); r.scope = cg ? "g:" + cg.id : ""; }
        else if (a.scenes === "all" || ALLW.test(T)) r.scope = "all";
        else if (cur) r.scope = "s:" + cur;
        else { r.scope = ""; r.miss = "어디를 정리할지 지시에 없습니다"; }
      } else if (a.type === "mark") {
        r.status = a.status || (/(★|별|선별)\s*(을|를|은|표시)?\s*(빼|해제|취소|떼|지워|없애)|제외\s*(를|을)?\s*(해제|취소|풀)|미분류/.test(T) ? "none" : /보류/.test(T) ? "hold" : /제외|지워|삭제|빼/.test(T) ? "reject" : "pick");
        r.seln = galN();
      } else if (a.type === "hide") {
        const back = a.mode === "remove" || /다시\s*보이|풀어|되돌|복구|해제/.test(T);
        r.mode = !back ? "add" : /모두|전부|전체|싹|다\s/.test(T) ? "all" : (galHidden() && galN()) || /고른|선택/.test(T) ? "sel" : "all";
        r.seln = galN();
      } else if (a.type === "nukki" || a.type === "lora_add") {
        r.seln = galN();
      } else if (a.type === "export") {
        const t = (a.target || "") + " " + T;
        r.kind = /rejected|제외/.test(t) ? "rejected" : /folder|폴더|복사/.test(t) && !/zip|압축/i.test(t) ? "folder" : "zip";
      } else if (a.type === "cancel") {
        r.kind = a.target === "all" ? "all" : "current";
      } else if (a.type === "set_model") {
        const m = findModel(a.target || "", cfgPacks()) || findModel(T, cfgPacks());   // 이 카드의 이름이 먼저(지시문에 모델이 둘이면 뒤바뀐다)
        r.fam = m ? m.fam : S.family; r.miss = !m;
        r.vr = (m && m.vr) || (S.per[r.fam] || {}).variant || Object.keys(CFG.families[r.fam].variants)[0];
      } else if (a.type === "set_params") {
        for (const [k] of PARAMS) r[k] = a[k] ?? null;
      } else if (a.type === "set_prompt") {
        r.field = a.field || (/네거|negative/i.test(T) ? "negative" : "prompt");
        r.mode = a.mode === "replace" || (a.mode !== "add" && /바꿔|교체|대신|덮어/.test(T)) ? "replace" : "add";
        r.text = escName(a.prompt || a.extra || "");
      } else if (a.type === "select") {
        const names = (a.characters && a.characters.length ? a.characters : a.character ? [a.character] : []);
        r.cnames = names.map((n) => (match(L().characters, n, "") || { name: n }).name).join(", ");
        r.mode = a.mode || (/꺼|빼|해제/.test(T) ? "remove" : /추가|더\s*켜|같이|도\s*켜/.test(T) ? "add" : "replace");
        if (!names.length && r.mode === "remove" && /(다|모두|전부|전체)\s*(꺼|끄|해제|빼)/.test(T)) r.cnames = (s.character_ids || []).map((id) => (L().characters.find((c) => c.id === id) || {}).name).filter(Boolean).join(", ");
        const g = a.group ? match(groups(), a.group, "") : null;
        r.gid = g ? g.id : "";
        r.sc = a.scenes === "none" ? "none" : (a.scenes === "group" || a.scenes === "all") ? "all" : "";
      } else if (a.type === "preset") {
        const p = match(presets(), a.target || a.name, T);
        r.pid = p ? p.id : "";
      } else if (a.type === "open") {
        r.screen = a.screen || (/숨긴|숨김/.test(T) ? "hidden_images" : /기록/.test(T) ? "history" : /캐릭터/.test(T) ? "characters" : /폴더/.test(T) ? "output_folder" : /채팅/.test(T) ? "chat"
          : /씬\s*탭/.test(T) ? "scene" : /생성\s*(탭|화면)/.test(T) ? "gen" : /자동\s*선별/.test(T) ? "auto_curate" : "gallery");
        const sc = a.name ? match(L().scenes, a.name, "") : null;
        r.name = sc ? sc.name : "";
        r.status = a.status || (r.screen !== "gallery" ? "" : /(★|선별)\s*(만|된\s*것|한\s*것)/.test(T) ? "pick" : /보류\s*만/.test(T) ? "hold" : /제외\s*만/.test(T) ? "reject" : /미분류\s*만/.test(T) ? "none" : "");
      } else if (a.type === "theme") {
        const t = norm((a.target || "") + " " + T);
        const hit = Object.entries(THEMES).filter(([k, l]) => t.includes(norm(l)) || t.includes(k)).sort((x, y) => y[1].length - x[1].length)[0];
        r.theme = hit ? hit[0] : /light|라이트|하얀|흰|하얗|밝게|밝은/.test(t) ? "light" : /dark|다크|검은|까만|까맣|어둡|어두/.test(t) ? "dark" : "";
      } else if (a.type === "model_get" || a.type === "model_remove") {
        r.key = null;   // 이미지 모델 목록을 읽은 뒤(prepare) 맞춘다
      }
      return r;
    });
    // 이 계획에서 만들 그룹에 씬을 넣는 경우
    for (const r of out) {
      if (r.type !== "make_scene" || !r.group) continue;
      const ng = out.find((x) => x.type === "make_group" && norm(x.name) === norm(r.group));
      if (ng && !match(groups(), r.group, "")) r.gid = "new:" + ng.i;
    }
    return out;
  }
  const newCount = () => plan.filter((x) => x.on && x.type === "make_scene").length;
  function sceneIds(r) {
    if (r.scope === "selected") return LIBUI.sel().scene_ids.slice();
    if (r.scope === "ids") { const ok = new Set(L().scenes.map((x) => x.id)); return (r.named || []).filter((id) => ok.has(id)); }
    if (r.scope.startsWith("g:")) return scenesOf(r.scope.slice(2)).sort((a, b) => (a.sort ?? 0) - (b.sort ?? 0)).map((x) => x.id);
    return [];
  }
  function scopeOpts(r, withNew, withAll) {
    const s = LIBUI.sel(), o = [];
    if (withAll) o.push(`<option value="all"${r.scope === "all" ? " selected" : ""}>모든 씬</option>`);
    if (withNew) o.push(`<option value="new"${r.scope === "new" ? " selected" : ""}>이 계획에서 만들 씬 (${newCount()}개)</option>`);
    if (!withAll && (r.named || []).length) {   // 지시문에서 짚은 씬들
      const nm = r.named.map((id) => (L().scenes.find((x) => x.id === id) || {}).name).filter(Boolean);
      o.push(`<option value="ids"${r.scope === "ids" ? " selected" : ""}>짚은 씬: ${escH(cut(nm.join(", "), 40))} (${nm.length}개)</option>`);
    }
    if (s.scene_ids.length && !withAll) o.push(`<option value="selected"${r.scope === "selected" ? " selected" : ""}>고른 씬 (${s.scene_ids.length}개)</option>`);
    for (const g of groups()) o.push(`<option value="g:${g.id}"${r.scope === "g:" + g.id ? " selected" : ""}>그룹: ${escH(g.name)} (${scenesOf(g.id).length}씬)</option>`);
    return o.join("");
  }
  function sceneOpts(sid) {
    const by = (gid) => L().scenes.filter((s) => (s.group_id || "") === gid).sort((a, b) => (a.sort ?? 0) - (b.sort ?? 0)).map((s) => opt(s.id, s.name, s.id === sid)).join("");
    return groups().map((g) => `<optgroup label="${escH(g.name)}">${by(g.id)}</optgroup>`).join("") + by("");
  }
  // 씬 정리: 서버에 보낼 대상
  function cleanBody(r) {
    if (!r.scope) throw new Error("정리할 대상을 고르세요");
    if (r.scope === "all") return { scene: "__all__" };
    if (r.scope.startsWith("s:")) return { scene: r.scope.slice(2) };
    if (r.scope === "sel") { const ids = new Set(LIBUI.sel().scene_ids); return { scenes: L().scenes.filter((x) => ids.has(x.id)).map((x) => x.name) }; }
    return { scenes: scenesOf(r.scope.slice(2)).map((s) => s.name) };
  }
  function cleanWhere(r) {
    if (r.scope === "all") return "모든 씬(씬 없음 포함)";
    if (r.scope === "sel") return `씬 탭에서 고른 씬 ${LIBUI.sel().scene_ids.length}개`;
    if (r.scope.startsWith("s:")) return `씬 '${galLabel(r.scope.slice(2))}'`;
    const g = groups().find((x) => x.id === r.scope.slice(2));
    return `그룹 '${g ? g.name : "?"}' 의 씬 ${g ? scenesOf(g.id).length : 0}개`;
  }
  const cleanInfo = (r) => (!r.scope ? `⚠ ${r.miss || "대상이 정해지지 않았습니다"} — 위에서 대상을 고르세요.` : !r.info ? "장수를 세는 중…" : r.info.err ? `세지 못했습니다: ${r.info.err}` : r.info.count
    ? `지울 것: 미분류·제외 ${r.info.count.toLocaleString()}장 → 휴지통 · 남길 것: ★선별·보류 ${r.info.keep.toLocaleString()}장`
    : `지울 이미지가 없습니다(★선별·보류 ${r.info.keep.toLocaleString()}장만 있음)`);
  async function countClean(r) {
    const my = (r.tick = (r.tick || 0) + 1);
    r.info = null; hints(r);
    if (!r.scope) return;
    try {
      const b = cleanBody(r);
      const d = b.scenes && !b.scenes.length ? { count: 0, keep: 0 } : await api("/api/curate/scene_cleanup", { ...b, dry_run: true });
      if (r.tick === my) r.info = d;
    } catch (e) { if (r.tick === my) r.info = { err: e.message }; }
    hints(r);
  }
  const queueInfo = () => (!QS ? "대기열을 읽는 중…" : `지금: ${QS.current ? "1장 만드는 중" : "만드는 그림 없음"} · 대기 ${Number(QS.queue_count ?? (QS.queue || []).length).toLocaleString()}개`);
  // 이미지 모델 받기·지우기 선택지
  function modelKeys(type) {
    const o = [];
    for (const p of (M && M.packs) || []) for (const v of p.variants) {
      if (type === "model_get" ? v.ready : !v.installed) continue;
      const size = (v.file || {}).size;
      o.push({ key: `${p.id}/${v.id}`, label: `${p.label}${v.id ? " · " + v.label : ""}${size ? ` — ${gbs(size)} GB${type === "model_get" ? " + 공통 파일" : ""}` : ""}` });
    }
    return o;
  }
  function pickModelKey(r) {
    const packs = (M.packs || []).map((p) => ({ id: p.id, label: p.label, variants: p.variants }));
    const own = r.target || "", text = deneg(lastText), keys = modelKeys(r.type);
    const m = findModel(own, packs) || (/누끼/.test(own) ? { fam: "bgremove", vr: "" } : null) || findModel(text, packs) || (/누끼/.test(text) ? { fam: "bgremove", vr: "" } : null);
    r.key = ""; r.why = "";
    if (!m) return;
    const fam = keys.filter((k) => k.key.startsWith(m.fam + "/"));
    const hit = keys.find((k) => k.key === `${m.fam}/${m.vr ?? ""}`) || (m.vr || fam.length !== 1 ? null : fam[0]);
    if (hit) r.key = hit.key;
    else if (!m.vr && fam.length > 1) r.why = "변형이 여러 개입니다";
    else r.why = r.type === "model_get" ? "이미 받은 모델입니다" : "받아 둔 것이 없는 모델입니다";
  }

  // ------------------------------------------------------------ 카드 그리기
  function card(r) {
    const head = HEAD[r.type] || r.type;
    const ck = r.type === "none" ? "" : `<input type="checkbox" data-f="on"${r.on ? " checked" : ""} aria-label="이 일 하기">`;
    const n = galN(), selHint = n ? `선별 갤러리에서 지금 고른 ${n.toLocaleString()}장에 적용합니다(실행할 때 장수가 달라져 있으면 한 번 더 묻습니다).` : "⚠ 선별 갤러리에서 고른 이미지가 없습니다 — 먼저 이미지를 고르세요.";
    let body = "";
    if (r.type === "generate") {
      const chars = [...L().characters].sort((a, b) => a.name.localeCompare(b.name, "ko"));
      const cur = (LIBUI.sel().character_ids || []).map((id) => (L().characters.find((c) => c.id === id) || {}).name).filter(Boolean).join(", ") || "없음";
      const froms = [...new Set((r.clist || []).map((c) => c.from))];
      const chips = froms.map((p) => `<div class="cmdchipg">${p ? `<span class="cmdfrom">${escH(p)}</span>` : ""}${r.clist.filter((c) => c.from === p).map((c) => `<label class="ck"><input type="checkbox" data-f="cx" data-cid="${escH(c.id)}"${r.coff[c.id] ? "" : " checked"}> ${escH(c.name)}${dupName(c) ? ` <span class="hint">(${escH(dupName(c))})</span>` : ""}</label>`).join("")}</div>`).join("");
      const oopt = `<option value="__none"${r.oid === "__none" ? " selected" : ""}>의상 없이</option><option value="__nobase"${r.oid === "__nobase" ? " selected" : ""}>기본 의상만 빼고</option>`;
      const shared = (L().outfits || []).map((o) => `<option value="${o.id}"${o.id === r.oid ? " selected" : ""}>${escH(o.name)}</option>`).join("");
      body = r.multi ? `<div class="cmdchars"><span class="cmdclab">캐릭터 <b data-h="cn">${charsOn(r).length}</b>/${r.clist.length}명</span>${chips || `<span class="hint">(없음)</span>`}<label class="cmdcadd">더하기 <select data-f="cadd"><option value="">캐릭터 고르기…</option>${[...L().characters].filter((c) => !r.clist.some((x) => x.id === c.id)).sort((a, b) => a.name.localeCompare(b.name, "ko")).map((c) => `<option value="${escH(c.id)}">${escH(((L().char_folders || []).find((f) => f.id === c.folder_id) || {}).name ? ((L().char_folders || []).find((f) => f.id === c.folder_id) || {}).name + " / " : "")}${escH(c.name)}</option>`).join("")}</select></label></div>
        <label>방식 <select data-f="each"><option value="1"${r.each !== "0" ? " selected" : ""}>캐릭터마다 따로 (한 장에 한 명)</option><option value="0"${r.each === "0" ? " selected" : ""}>한 장에 같이</option></select></label>
        <label>의상 <select data-f="oid"><option value="">캐릭터 설정대로</option>${oopt}${shared}</select></label>` : "";
      body += r.multi ? "" : `<label>캐릭터 <select data-f="cid"><option value=""${r.cid === "" ? " selected" : ""}>지금 켠 캐릭터 그대로 (${escH(cur)})</option>${r.cid === null ? `<option value="__x" selected>⚠ '${escH(r.cname)}' 못 찾음 — 고르세요</option>` : ""}${chars.map((c) => `<option value="${c.id}"${c.id === r.cid ? " selected" : ""}>${escH(c.name)}</option>`).join("")}</select></label>
        <label>의상 <select data-f="oid"><option value="">캐릭터 기본</option>${oopt}${outfitsFor(r.cid).map((o) => `<option value="${o.id}"${o.id === r.oid ? " selected" : ""}>${escH(o.name)}</option>`).join("")}</select></label>`;
      body += `
        <label>배경 <select data-f="bg"><option value="">설정대로</option><option value="none"${r.bg === "none" ? " selected" : ""}>배경 없음</option>${allBgs().map((b) => `<option value="${b.id}"${b.id === r.bg ? " selected" : ""}>${escH(b.name)}</option>`).join("")}</select></label>
        <label>씬 <select data-f="scope">${r.scope ? "" : `<option value="" selected>⚠ 고르세요</option>`}${scopeOpts(r, newCount() > 0, false)}</select></label>
        ${r.scope ? "" : `<p class="hint cmdwarn">⚠ ${escH(r.miss || "생성할 씬이 정해지지 않았습니다")} — 위에서 씬을 고르세요.</p>`}
        <label>씬마다 <input type="number" min="1" max="50" data-f="count" value="${r.count}"> 장</label>
        <label class="wide">추가 태그 <input type="text" data-f="extra" value="${escH(r.extra)}" placeholder="(없음)"></label>
        <p class="hint cmdterm" data-h="fix" hidden></p>
        <p class="hint" data-h="cnt">${genText(r)}</p>
        <p class="hint cmdwarn" data-h="cwarn" hidden></p>
        ${r.nosel && r.scope !== "selected" ? `<p class="hint cmdwarn">⚠ 씬 탭에서 고른 씬이 없어 그룹 전체로 잡았습니다 — '씬' 을 확인하세요.</p>` : ""}`;
    } else if (r.type === "curate") {
      body = `<label>씬 <select data-f="scope">${r.scope.startsWith("s:") ? opt(r.scope, `씬: ${galLabel(r.scope.slice(2))}`, true) : ""}${scopeOpts(r, false, true)}</select></label>
        <label>씬마다 <input type="number" min="1" max="50" data-f="count" value="${r.count}"> 장 ★선별</label>
        <label class="ck"><input type="checkbox" data-f="hands"${r.hands ? " checked" : ""}> 손 이상 빼기</label>
        <label class="ck"><input type="checkbox" data-f="dry"${r.dry ? " checked" : ""}> 미리보기만(표시 안 함)</label>
        <label class="wide">더 뺄 태그 <input type="text" data-f="ban" value="${escH(r.ban)}" placeholder="단부루 태그, 띄어 써서 여러 개"></label>
        <p class="hint">태거(자동선별)가 미분류 이미지에서 씬마다 고릅니다. 이미 ★ 있는 씬은 모자란 만큼만. '손 이상 빼기' 는 태거가 알아본 것(${HAND_TAGS.join(", ")})만 거르므로 손가락 오류를 모두 잡지는 못합니다. 규칙에 걸린 것은 자동선별 설정대로 ✕제외 표시됩니다.</p>`;
    } else if (r.type === "make_scene") {
      const ng = plan.filter((x) => x.type === "make_group" && x.on);
      body = `<label>이름 <input type="text" data-f="name" value="${escH(r.name)}"></label>
        <label>그룹 <select data-f="gid">${ng.map((x) => opt("new:" + x.i, `새 그룹: ${x.name}`, r.gid === "new:" + x.i)).join("")}${groups().map((g) => opt(g.id, g.name, g.id === r.gid)).join("")}</select></label>
        <label>장수 <input type="number" min="1" max="50" data-f="count" value="${r.count}"></label>
        <label class="wide">프롬프트 <textarea data-f="prompt" rows="2" spellcheck="false">${escH(r.prompt)}</textarea></label>
        <label class="wide">네거티브 <input type="text" data-f="negative" value="${escH(r.negative)}"></label>
        <p class="hint cmdterm" data-h="fix" hidden></p><p class="hint cmdwarn" data-h="unk" hidden></p>`;
    } else if (r.type === "edit_scene") {
      body = `<label>씬 <select data-f="sid">${r.sid ? "" : `<option value="" selected>⚠ '${escH(r.name || "")}' 못 찾음 — 고르세요</option>`}${sceneOpts(r.sid)}</select></label>
        <label>방식 <select data-f="mode">${opt("add", "태그 더하기", r.mode === "add")}${opt("replace", "프롬프트 통째로 바꾸기", r.mode === "replace")}${opt("remove", "태그 빼기", r.mode === "remove")}</select></label>
        <label class="wide">태그 <textarea data-f="add" rows="2" spellcheck="false">${escH(r.add)}</textarea></label>
        <p class="hint" data-h="after" hidden></p><p class="hint cmdterm" data-h="fix" hidden></p><p class="hint cmdwarn" data-h="unk" hidden></p>`;
    } else if (r.type === "make_group") {
      body = `<label class="wide">그룹 이름 <input type="text" data-f="name" value="${escH(r.name)}"></label>`;
    } else if (r.type === "cleanup") {
      const cur = galScene(), one = r.scope.startsWith("s:") ? r.scope.slice(2) : "";
      const nsel = LIBUI.sel().scene_ids.length;
      body = `<label>대상 <select data-f="scope">${r.scope ? "" : `<option value="" selected>⚠ 고르세요</option>`}${opt("all", "모든 씬(씬 없음 포함)", r.scope === "all")}${one ? opt("s:" + one, `씬: ${galLabel(one)}`, true) : ""}${nsel ? opt("sel", `씬 탭에서 고른 씬 (${nsel}개)`, r.scope === "sel") : ""}${cur && cur !== one ? opt("s:" + cur, `갤러리에서 보는 씬: ${galLabel(cur)}`, false) : ""}${groups().map((g) => opt("g:" + g.id, `그룹: ${g.name} (${scenesOf(g.id).length}씬)`, r.scope === "g:" + g.id)).join("")}</select></label>
        <p class="hint" data-h="info"><b>${escH(cleanInfo(r))}</b></p>
        <p class="hint">★선별·보류는 남기고 미분류·제외 이미지만 Windows 휴지통으로 보냅니다(.json·내보내기 사본 포함, 생성 기록도 지워 갤러리에 다시 안 나옴). 모델·캐릭터 구분 없이 모두 대상입니다. '실행' 을 누르면 장수를 다시 세어 한 번 더 묻습니다.</p>`;
    } else if (r.type === "mark") {
      body = `<label>표시 <select data-f="status">${Object.entries(ST).map(([k, l]) => opt(k, l, k === r.status)).join("")}</select></label><p class="hint">${selHint}</p>`;
    } else if (r.type === "hide") {
      body = `<label>할 일 <select data-f="mode">${opt("add", "고른 이미지 숨기기", r.mode === "add")}${opt("sel", "고른 이미지만 다시 보이기('숨긴 이미지' 보기에서)", r.mode === "sel")}${opt("all", "숨긴 이미지 모두 다시 보이기", r.mode === "all")}</select></label>
        <p class="hint">${r.mode === "add" ? selHint + " 파일·★ 표시는 그대로이고 '숨긴 이미지' 에서 되돌릴 수 있습니다." + (galHidden() ? " ⚠ 지금은 '숨긴 이미지' 보기라 숨길 수 없습니다." : "")
          : r.mode === "sel" ? (galHidden() ? selHint : "⚠ 선별 갤러리의 '숨긴 이미지' 보기에서 이미지를 고른 뒤 실행하세요.")
          : "숨겨 둔 이미지를 모두 선별 갤러리에 다시 보이게 합니다(한 번 더 묻습니다)."}</p>`;
    } else if (r.type === "nukki") {
      body = `<p class="hint">${selHint} 배경을 지운 PNG 를 따로 만듭니다(원본은 그대로).</p>`;
    } else if (r.type === "lora_add") {
      body = `<p class="hint">${selHint} LoRA 학습용 데이터셋에 넣습니다.</p>`;
    } else if (r.type === "export") {
      body = `<label>방법 <select data-f="kind">${opt("zip", "ZIP 으로 묶기(창이 뜸)", r.kind === "zip")}${opt("folder", "★선별을 폴더로 복사(이름을 물음)", r.kind === "folder")}${opt("rejected", "제외 이미지를 '_제외됨' 폴더로 옮기기(확인을 물음)", r.kind === "rejected")}</select></label>`;
    } else if (r.type === "cancel") {
      body = `<label>대상 <select data-f="kind">${opt("current", "지금 만드는 장만", r.kind === "current")}${opt("all", "대기열 전체(되돌릴 수 없음)", r.kind === "all")}</select></label><p class="hint" data-h="info">${escH(queueInfo())}</p>`;
    } else if (r.type === "free") {
      body = `<p class="hint">그림 모델을 GPU·RAM 에서 내립니다. 다음 생성 때 다시 올리느라 조금 기다립니다. 생성 중에는 하지 않습니다.</p><p class="hint" data-h="info">${escH(queueInfo())}</p>`;
    } else if (r.type === "set_model") {
      const F = CFG.families, ready = (v) => { const p = ((M && M.packs) || []).find((x) => x.id === r.fam), x = p && p.variants.find((y) => y.id === v); return !x || x.ready; };
      body = `<label>모델 <select data-f="fam">${Object.entries(F).map(([k, f]) => opt(k, f.label, k === r.fam)).join("")}</select></label>
        <label>변형 <select data-f="vr">${Object.entries(F[r.fam].variants).map(([k, v]) => opt(k, v.label + (ready(k) ? "" : " (받지 않음)"), k === r.vr)).join("")}</select></label>
        ${r.miss ? `<p class="hint cmdwarn">⚠ 모델 이름을 알아보지 못했습니다 — 고르세요.</p>` : ""}${ready(r.vr) ? "" : `<p class="hint cmdwarn">⚠ 이 변형은 아직 받지 않았습니다 — 바꾸지 못합니다. '이미지 모델 받기' 로 먼저 받으세요.</p>`}<p class="hint">변형을 바꾸면 스텝·CFG·샘플러가 그 변형의 기본값으로 바뀝니다.</p>`;
    } else if (r.type === "set_params") {
      body = PARAMS.map(([k, l, lo, hi, st]) => `<label>${l} <input type="number" data-f="${k}" data-opt="1" min="${lo}" max="${hi}" step="${st}" value="${r[k] ?? ""}" placeholder="그대로"${k === "seed" ? ' class="w6"' : ""}>${k === "batch" ? " 장" : ""}</label>`).join("")
        + `<p class="hint">빈칸은 지금 값 그대로 둡니다. 시드를 적으면 '시드 고정' 이 켜집니다. 크기는 모델 배수에 맞춰 서버가 다듬습니다.</p>`;
    } else if (r.type === "set_prompt") {
      body = `<label>칸 <select data-f="field">${opt("prompt", "추가 프롬프트", r.field === "prompt")}${opt("negative", "추가 네거티브", r.field === "negative")}</select></label>
        <label>방식 <select data-f="mode">${opt("add", "뒤에 붙이기", r.mode === "add")}${opt("replace", "바꿔 넣기", r.mode === "replace")}</select></label>
        <label class="wide">넣을 글 <textarea data-f="text" rows="2" spellcheck="false">${escH(r.text)}</textarea></label><p class="hint cmdterm" data-h="fix" hidden></p><p class="hint cmdwarn" data-h="unk" hidden></p>`;
    } else if (r.type === "select") {
      body = `<label class="wide">캐릭터 <input type="text" data-f="cnames" value="${escH(r.cnames)}" placeholder="(그대로) — 이름을 쉼표로"></label>
        <label>방식 <select data-f="mode">${opt("replace", "이 캐릭터만 켜기", r.mode === "replace")}${opt("add", "더 켜기", r.mode === "add")}${opt("remove", "끄기", r.mode === "remove")}</select></label>
        <label>씬 그룹 <select data-f="gid"><option value="">그대로</option>${groups().map((g) => opt(g.id, g.name, g.id === r.gid)).join("")}</select></label>
        <label>씬 선택 <select data-f="sc">${opt("", "그대로", !r.sc)}${opt("all", "그룹의 씬 모두 고르기", r.sc === "all")}${opt("none", "선택 해제", r.sc === "none")}</select></label>
        <p class="hint cmdwarn" data-h="miss" hidden></p>`;
    } else if (r.type === "preset") {
      body = presets().length ? `<label>프리셋 <select data-f="pid">${r.pid ? "" : `<option value="" selected>⚠ '${escH(r.target || "")}' 못 찾음 — 고르세요</option>`}${presets().map((p) => opt(p.id, p.name, p.id === r.pid)).join("")}</select></label>
        <p class="hint">프리셋에 저장된 모델·스텝·CFG·크기 등을 한꺼번에 적용합니다.</p>` : `<p class="hint cmdwarn">저장해 둔 프리셋이 없습니다.</p>`;
    } else if (r.type === "open") {
      body = `<label>열 곳 <select data-f="screen">${Object.entries(SCREENS).map(([k, l]) => opt(k, l, k === r.screen)).join("")}</select></label>`
        + (r.screen === "gallery" ? `<label>씬 <input type="text" data-f="name" value="${escH(r.name)}" placeholder="(지금 보던 대로)"></label>
        <label>상태 <select data-f="status">${opt("", "그대로", !r.status)}${opt("all", "전체", r.status === "all")}${Object.entries(ST).map(([k, l]) => opt(k, l, k === r.status)).join("")}</select></label>` : "");
    } else if (r.type === "theme") {
      body = `<label>테마 <select data-f="theme">${r.theme ? "" : `<option value="" selected>⚠ 고르세요</option>`}${Object.entries(THEMES).map(([k, l]) => opt(k, l, k === r.theme)).join("")}</select></label>`;
    } else if (r.type === "model_get" || r.type === "model_remove") {
      const keys = modelKeys(r.type), get = r.type === "model_get";
      body = !M ? `<p class="hint">이미지 모델 목록을 읽는 중…</p>`
        : !keys.length ? `<p class="hint cmdwarn">${get ? "새로 받을 모델이 없습니다(모두 받았음)." : "지울 수 있는 모델이 없습니다."}</p>`
        : `<label>모델 <select data-f="key">${r.key ? "" : `<option value="" selected>⚠ ${escH(r.why || `'${r.target || ""}' 를 알아보지 못했습니다`)} — 고르세요</option>`}${keys.map((k) => opt(k.key, k.label, k.key === r.key)).join("")}</select></label>
        <p class="hint">${get ? `Hugging Face 에서 받습니다(그 모델의 공통 파일 중 없는 것 포함). 디스크 여유 ${M.free != null ? gbs(M.free) + " GB" : "알 수 없음"}. 받는 동안에도 생성은 계속되고, 진행은 ☰ → '이미지 모델 받기·지우기' 에서 봅니다.`
          : "Windows 휴지통으로 보냅니다. 마지막 변형이면 공통 파일도 같이 지웁니다. '실행' 을 누르면 지워질 파일을 보여 주고 한 번 더 묻습니다."}</p>`;
    } else if (r.type === "quit") {
      body = `<p class="hint">앱과 내부 엔진을 끕니다. 생성 대기열·자동 선별·LoRA 학습·모델 받기가 남아 있으면 끄지 않습니다. 다른 할 일이 같이 있으면 그것부터 한 뒤 맨 마지막에, 한 번 더 묻고 끕니다.</p>`;
    } else body = `<p>${escH(r.message || "이 지시는 할 수 있는 일로 바꾸지 못했습니다. 더 구체적으로 적어 주세요.")}</p>`;
    const note = r.message && r.type !== "none" ? `<p class="hint">LLM: ${escH(r.message)}</p>` : "";
    return `<div class="cmdact ${r.type}${DANGER.has(r.type) ? " danger" : ""}${r.on ? "" : " off"}" data-i="${r.i}"><div class="cmdhead">${ck}<b>${head}</b></div><div class="cmdbody">${body}${note}</div></div>`;
  }
  // 글을 고칠 때마다 카드를 통째로 다시 그리면 커서가 달아나므로, 안내 줄만 제자리에서 바꾼다
  function hints(r) {
    const box = q("cmdPlan"), el = box && box.querySelector(`.cmdact[data-i="${r.i}"]`); if (!el || !plan || plan[r.i] !== r) return;
    const set = (h, t, bold) => { const p = el.querySelector(`[data-h="${h}"]`); if (!p) return; p.hidden = !t; if (bold) p.innerHTML = `<b>${escH(t)}</b>`; else p.textContent = t || ""; };
    set("fix", r.type === "edit_scene" && r.mode === "remove" ? "" : fixText(r));
    if (r.type === "generate") {
      const p = el.querySelector('[data-h="cnt"]'); if (p) p.innerHTML = genText(r);
      const n = el.querySelector('[data-h="cn"]'); if (n) n.textContent = charsOn(r).length;
      set("cwarn", genWarn(r));
    }
    if (r.type === "make_scene") set("unk", unkText(r.prompt));
    else if (r.type === "set_prompt") set("unk", unkText(r.text));
    else if (r.type === "edit_scene") {
      const sc = L().scenes.find((x) => x.id === r.sid);
      set("after", sc ? `지금: ${cut(sc.prompt, 220) || "(빈 프롬프트)"}  →  바뀐 뒤: ${cut(editPrompt(sc.prompt, r.add, r.mode), 320) || "(빈 프롬프트)"}` : "");
      set("unk", r.mode === "remove" ? "" : unkText(r.add));
    } else if (r.type === "cleanup") set("info", cleanInfo(r), true);
    else if (r.type === "cancel" || r.type === "free") set("info", queueInfo());
    else if (r.type === "select") {
      const miss = tagList(r.cnames).filter((n) => !match(L().characters, n, ""));
      set("miss", miss.length ? `⚠ 못 찾은 캐릭터: ${miss.join(", ")} — 이름을 고쳐 주세요` : "");
    }
  }
  function render() {
    const box = q("cmdPlan");
    if (!plan) { box.hidden = true; box.innerHTML = ""; return; }
    const can = plan.some((r) => r.on);
    const both = plan.some((r) => r.on && r.type === "generate") && plan.some((r) => r.on && r.type === "curate");
    box.innerHTML = `<div class="cmdtop"><span>계획 — 확인하고 고친 뒤 실행하세요</span><button type="button" class="iconbtn" data-a="close" title="닫기 (Esc)">✕</button></div>
      <div class="cmdacts">${plan.map(card).join("")}</div>
      ${plan.some((r) => r.type === "make_scene" || r.type === "edit_scene" || r.type === "set_prompt") ? `<p class="hint cmdterm">${terms.length ? `낱말 풀이: ${escH(terms.join(" · "))}. ` : ""}${exNames.length ? `참고한 내 씬: ${escH(exNames.join(" · "))}. ` : ""}LLM 이 모르는 말은 짐작해서 씁니다 — 뜻이 다르면 프롬프트를 고치고, LLM 채팅의 장기 기억에 '낱말 = 태그' 꼴로 적어 두면 다음부터 그 태그를 씁니다.</p>` : ""}
      ${both ? `<p class="hint cmdwarn">⚠ 자동 선별은 지금 있는 미분류 이미지에 바로 실행됩니다. 이번에 넣는 생성분까지 고르려면 생성이 끝난 뒤 선별만 다시 지시하세요.</p>` : ""}
      <div class="cmdfoot"><button type="button" class="primary small" data-a="run"${can ? "" : " disabled"}>실행</button><button type="button" class="ghost small" data-a="close">취소</button></div>`;
    box.hidden = false;
    plan.forEach(hints);
  }
  function readCard(el) {
    const r = plan[Number(el.closest(".cmdact").dataset.i)], f = el.dataset.f;
    if (el.type === "checkbox") r[f] = el.checked;
    else if (el.type === "number") {
      if (el.value.trim() === "" && el.dataset.opt) r[f] = null;
      else {
        const lo = el.min !== "" ? Number(el.min) : 1, hi = el.max !== "" ? Number(el.max) : 50, st = Number(el.step) || 1;
        let v = Number(el.value); v = Number.isFinite(v) ? v : lo;
        v = Number.isInteger(st) ? Math.round(v) : Math.round(v * 100) / 100;   // 정수 칸(장수·스텝·시드)에 소수를 적어도 정수로
        r[f] = Math.max(lo, Math.min(hi, v));
        if (String(r[f]) !== el.value.trim()) el.value = r[f];
      }
    } else r[f] = el.value;
    if (f === "cid") { r.cid = el.value === "__x" ? null : el.value; if (!String(r.oid).startsWith("__")) r.oid = ""; }
    if (f === "cx") { delete r.cx; if (el.checked) delete r.coff[el.dataset.cid]; else r.coff[el.dataset.cid] = true; }
    if (f === "cadd") { const c = L().characters.find((x) => x.id === el.value); delete r.cadd; if (c && !r.clist.some((x) => x.id === c.id)) r.clist.push({ id: c.id, name: c.name, from: "" }); }
    if (f === "fam") { r.miss = false; r.vr = (S.per[r.fam] || {}).variant || Object.keys(CFG.families[r.fam].variants)[0]; }
    if (f === "scope" && r.type === "cleanup") countClean(r);
    return [r, f];
  }
  // 카드를 띄운 뒤 뒤에서 읽어 채우는 것: 태그 목록, 정리할 장수, 대기열, 이미지 모델 목록
  async function prepare() {
    const my = ++pseq, same = () => plan && my === pseq, has = (...t) => plan.some((r) => t.includes(r.type));
    const jobs = [];
    if (has("make_scene", "edit_scene", "set_prompt") && window.TAGAC && TAGAC.load) jobs.push(Promise.resolve().then(() => TAGAC.load()).then(() => { if (same()) plan.forEach(hints); }).catch(() => {}));
    for (const r of plan) if (r.type === "cleanup") jobs.push(countClean(r));
    if (has("cancel", "free", "quit")) jobs.push(fetch("/api/status?lite=1", { cache: "no-store" }).then((x) => x.json()).then((d) => { QS = d.jobs; if (same()) plan.forEach(hints); }).catch(() => {}));
    if (has("model_get", "model_remove", "set_model")) jobs.push(fetch("/api/imgmodels/status", { cache: "no-store" }).then((x) => x.json()).then((d) => {
      M = d; if (!same()) return;
      for (const r of plan) if ((r.type === "model_get" || r.type === "model_remove") && r.key === null) pickModelKey(r);
      render();
    }).catch(() => {}));
    await Promise.all(jobs);
  }

  // ------------------------------------------------------------ 실행 (종류마다 한 일을 한 줄로 돌려준다. 건너뛰면 "… 안 함")
  const fire = (el, ...evs) => evs.forEach((e) => el.dispatchEvent(new Event(e, { bubbles: true })));
  const needSel = () => { if (!galN()) throw new Error("선별 갤러리에서 먼저 이미지를 고르세요"); return GALLERY.targets(); };
  async function selFor(r, what) {
    const t = needSel(), was = Number(r.seln || 0);
    if (t.length !== was && !(await askConfirm(`카드를 띄울 때는 ${was.toLocaleString()}장을 골라 두었는데 지금은 ${t.length.toLocaleString()}장입니다. 지금 고른 ${t.length.toLocaleString()}장에 ${what}?`))) return null;
    return t;
  }
  async function queueNow() { const d = await (await fetch("/api/status?lite=1", { cache: "no-store" })).json(); return d.jobs || {}; }
  const RUN = {
    async edit_scene(r) {
      const sc = L().scenes.find((x) => x.id === r.sid); if (!sc) throw new Error("고칠 씬을 고르세요");
      if (!tagList(r.add).length) throw new Error(r.mode === "replace" ? "바꿔 넣을 프롬프트가 비어 있습니다(씬 프롬프트를 비우지 않았습니다)" : "더하거나 뺄 태그가 비어 있습니다");
      const next = editPrompt(sc.prompt, r.add, r.mode);
      if (next === (sc.prompt || "")) return `씬 '${sc.name}' 은 바뀔 것이 없음`;
      await api("/api/library/upsert", { kind: "scene", item: { id: sc.id, prompt: next } });
      await LIBUI.reload();
      return `씬 '${sc.name}' 프롬프트 고침`;
    },
    async cleanup(r) {
      const b = cleanBody(r);
      if (b.scenes && !b.scenes.length) return "정리할 씬이 없음";
      const d = await api("/api/curate/scene_cleanup", { ...b, dry_run: true });
      if (!d.count) return `${cleanWhere(r)}: 지울 이미지 없음`;
      if (!(await askConfirm(`${cleanWhere(r)} 에서 ★선별·보류 ${d.keep}장은 남기고, 미분류·제외 ${d.count}장을 Windows 휴지통으로 보냅니다(.json·내보내기 사본 포함). 생성 기록도 같이 지워져서 갤러리에는 다시 나타나지 않습니다. 진행할까요?`))) return "씬 정리 안 함";
      const x = await api("/api/curate/scene_cleanup", { ...b, dry_run: false, expect: d.count });
      try { GALLERY.refresh(); if (window.loadHistory) loadHistory(); } catch (e) {}
      return `${x.images}장을 휴지통으로 보냄(★선별·보류 ${x.keep}장은 그대로)`;
    },
    async mark(r) {
      const t = await selFor(r, `'${ST[r.status]}' 표시를 할까요`); if (!t) return "표시 안 함";
      if (!(await GALLERY.mark(r.status, t))) throw new Error("표시하지 못했습니다(서버가 거부함). 갤러리를 다시 읽었습니다");
      return `${t.length}장을 '${ST[r.status]}' 로 표시`;
    },
    async hide(r) {
      if (r.mode === "all" || r.mode === "remove") {
        if (!(await askConfirm("숨긴 이미지를 모두 선별 갤러리에 다시 보이게 할까요?"))) return "다시 보이기 안 함";
        const x = await api("/api/gallery/unhide_all", {}); try { GALLERY.refresh(); } catch (e) {}
        return `숨긴 ${x.count}장을 다시 보이게 함`;
      }
      const hid = galHidden();
      if (r.mode === "sel" && !hid) throw new Error("선별 갤러리의 '숨긴 이미지' 보기에서 이미지를 고른 뒤 다시 하세요");
      if (r.mode === "add" && hid) throw new Error("지금은 '숨긴 이미지' 보기라 숨길 수 없습니다. 갤러리로 돌아가 이미지를 고른 뒤 다시 하세요");
      const t = await selFor(r, r.mode === "sel" ? "다시 보이게 할까요" : "숨길까요"); if (!t) return r.mode === "sel" ? "다시 보이기 안 함" : "숨기기 안 함";
      if (!(await GALLERY.hide(t))) throw new Error("서버가 거부해 바꾸지 못했습니다. 갤러리를 다시 읽었습니다");
      return r.mode === "sel" ? `${t.length}장을 다시 보이게 함` : `${t.length}장을 갤러리에서 숨김`;
    },
    async nukki(r) { const t = await selFor(r, "누끼를 딸까요"); if (!t) return "누끼 안 함"; GALLERY.nukki(t); return `누끼 ${t.length}장 시작`; },
    async lora_add(r) { const t = await selFor(r, "LoRA 데이터셋에 넣을까요"); if (!t) return "데이터셋 넣기 안 함"; q("galLoraAdd").click(); return `LoRA 데이터셋에 ${t.length}장 넣기`; },
    async export(r) { goTab("gallery"); q({ zip: "galZip", folder: "galExport", rejected: "galMoveRej" }[r.kind]).click(); return { zip: "ZIP 창을 엶", folder: "선별 폴더 복사를 물음", rejected: "제외 이미지 옮기기를 물음" }[r.kind]; },
    async cancel(r) {
      const j = await queueNow(), id = j.current && (j.current.id || j.current);
      if (r.kind === "all") {
        const n = Number(j.queue_count ?? (j.queue || []).length);
        if (!j.current && !n) return "대기열이 비어 있어 취소하지 않음";
        if (!(await askConfirm(`만드는 중 ${j.current ? 1 : 0}장과 대기 ${n.toLocaleString()}개를 모두 취소할까요? 되돌릴 수 없습니다(대기열은 다시 넣어야 합니다).`))) return "전체 취소 안 함";
        const x = await api("/api/cancel_all", {}); return x.message || "대기열 전체 취소";
      }
      if (!id) return "지금 만드는 그림이 없어 취소하지 않음";
      const x = await api("/api/cancel", { id }); return x.message || "지금 만드는 장 취소";
    },
    async free() {
      const j = await queueNow(); if (j.current || Number(j.queue_count ?? (j.queue || []).length)) throw new Error("생성 대기열이 남아 있을 때는 모델 메모리를 비우지 않습니다. 대기열이 끝난 뒤 다시 하세요");
      const x = await api("/api/free", {}); return x.message || "모델을 메모리에서 내림";
    },
    async set_model(r) {
      const F = CFG.families[r.fam]; if (!F) throw new Error("모델을 고르세요");
      collect(); S.family = r.fam; if (!S.per[r.fam]) S.per[r.fam] = defaultsFor(r.fam); refs = S.per[r.fam].refs || []; renderAll();
      const vs = q("variant");
      const want = r.vr && F.variants[r.vr] && vs.value !== r.vr, can = want && [...vs.options].some((o) => o.value === r.vr && !o.disabled);
      if (can) { vs.value = r.vr; fire(vs, "change"); }
      saveLocal();
      return `모델: ${F.label} · ${(F.variants[q("variant").value] || {}).label || ""}${want && !can ? ` ('${F.variants[r.vr].label}' 은 받지 않아 못 바꿈)` : ""}`;
    },
    async set_params(r) {
      const did = [];
      for (const [k, l] of PARAMS) {
        if (r[k] === null || r[k] === undefined || r[k] === "") continue;
        const el = q(k === "batch" ? "count" : k); if (!el) continue;
        if (k === "seed") { const rs = q("randomSeed"); if (rs && rs.checked) { rs.checked = false; fire(rs, "change"); } el.disabled = false; }
        el.value = r[k]; fire(el, "input", "change"); did.push(`${l} ${r[k]}`);
      }
      if (!did.length) return "바꿀 설정이 없음";
      collect(); saveLocal();
      return "설정: " + did.join(", ");
    },
    async set_prompt(r) {
      const el = q(r.field), t = String(r.text || "").trim(), name = r.field === "negative" ? "추가 네거티브" : "추가 프롬프트";
      if (!el) throw new Error(`'${name}' 칸을 찾지 못했습니다`);
      if (!t) return "넣을 글이 없음";
      const pre = r.mode === "add" && el.value.trim() && !/[,\n]\s*$/.test(el.value) ? ", " : "";
      let ok = false;
      if (el.offsetParent) {   // 보이는 칸이면 Ctrl+Z 로 되돌릴 수 있게 넣는다
        el.focus(); if (r.mode === "replace") el.select(); else el.setSelectionRange(el.value.length, el.value.length);
        try { ok = document.execCommand("insertText", false, pre + t); } catch (e) {}
      }
      if (!ok) { el.value = r.mode === "replace" ? t : el.value + pre + t; fire(el, "input"); }
      if (window.TAGAC && TAGAC.hush) TAGAC.hush();
      return `'${name}' 칸에 ${r.mode === "replace" ? "바꿔 넣음" : "붙임"}`;
    },
    async select(r) {
      const s = LIBUI.sel(), names = tagList(r.cnames), did = [];
      const ids = names.map((n) => match(L().characters, n, "")).filter(Boolean).map((c) => c.id);
      if (names.length && ids.length !== names.length) throw new Error("캐릭터 이름 중 못 찾은 것이 있습니다. 카드에서 고쳐 주세요");
      if (ids.length) {
        const cur = s.character_ids || [];
        s.character_ids = r.mode === "add" ? [...cur, ...ids.filter((x) => !cur.includes(x))] : r.mode === "remove" ? cur.filter((x) => !ids.includes(x)) : ids;
        did.push(`캐릭터 ${r.mode === "remove" ? "끔" : "켬"}: ${names.join(", ")}`);
      }
      if (r.gid) { S.libGroup = r.gid; did.push(`씬 그룹: ${(groups().find((g) => g.id === r.gid) || {}).name || ""}`); }
      if (r.sc === "none") { s.scene_ids = []; did.push("씬 선택 해제"); }
      else if (r.sc === "all") {
        const add = scenesOf(S.libGroup).map((x) => x.id);
        s.scene_ids = [...s.scene_ids, ...add.filter((x) => !s.scene_ids.includes(x))]; did.push(`그룹의 씬 ${add.length}개 선택`);
      }
      if (!did.length) return "고를 것이 없음";
      saveLocal(); LIBUI.renderAll(); LIBUI.schedulePreview();
      return did.join(", ");
    },
    async preset(r) { const p = presets().find((x) => x.id === r.pid); if (!p) throw new Error("프리셋을 고르세요"); PRESETS.apply(p); return `프리셋 '${p.name}' 적용`; },
    async open(r) {
      const lib = (name) => { if (document.body.dataset.view === "chat") goTab("gen"); const t = document.querySelector(`#libTabs .tab[data-tab="${name}"]`); if (t) t.click(); };   // 채팅 탭에서는 오른쪽 패널이 안 보인다
      const s = r.screen;
      if (["gen", "scene", "chat"].includes(s)) goTab(s);
      else if (s === "gallery") {
        const sc = r.name ? match(L().scenes, r.name, "") : null;
        if (r.name && !sc) throw new Error(`씬 '${r.name}' 을 찾지 못했습니다`);
        if (sc) UI.showSceneInGallery(sc.name); else goTab("gallery");
        if (r.status) { q("galStatus").value = r.status; GALLERY.refresh(); }
      } else if (s === "history") lib("hist");
      else if (s === "characters") lib("chars");
      else if (s === "output_folder") await api("/api/open_folder", {});
      else if (s === "image_models") IMGMODELS.open();
      else if (s === "llm_models") q("btnLlm").click();
      else if (s === "llm_helper") LLMHELP.open();
      else if (s === "auto_curate") { goTab("gallery"); q("galAuto").click(); }
      else if (s === "hidden_images") { goTab("gallery"); const b = q("galHiddenView"); if (b.hidden) return "숨긴 이미지가 없음"; if (!b.classList.contains("on")) b.click(); }
      else if (s === "nais_import") q("btnImport").click();
      return `${SCREENS[s] || s} 열기`;
    },
    async theme(r) { const b = document.querySelector(`#themeSw [data-theme="${r.theme}"]`); if (!b) throw new Error("테마를 고르세요"); b.click(); return `테마: ${THEMES[r.theme]}`; },
    async model_get(r) {
      if (!r.key) throw new Error("받을 모델을 고르세요");
      const [family, variant] = r.key.split("/");
      const x = await api("/api/imgmodels/download", { items: [{ family, variant }] });
      if (window.IMGMODELS && IMGMODELS.refresh) try { IMGMODELS.refresh(); } catch (e) {}
      return x.added && x.added.length ? "모델 받기를 시작함(☰ → 이미지 모델 받기·지우기 에서 진행을 봄)" : "새로 받을 것이 없음";
    },
    async model_remove(r) {
      if (!r.key) throw new Error("지울 모델을 고르세요");
      const [family, variant] = r.key.split("/"), body = { family, variant };
      const d = await api("/api/imgmodels/delete", { ...body, dry: true });
      if (!d.files.length) return "지울 모델 파일이 없음";
      const lines = d.files.map((f) => `· ${f.key} (${gbs(f.size)} GB)`).join("\n");
      const kept = (d.kept || []).length ? `\n\n남기는 파일:\n${d.kept.map((k) => `· ${k.key} — ${k.why}`).join("\n")}` : "";
      if (!(await askConfirm(`이 모델 파일을 지울까요?\n${lines}${kept}\n\nWindows 휴지통으로 보냅니다. 디스크 공간 ${gbs(d.bytes)} GB 는 휴지통을 비워야 돌아옵니다.\n(휴지통 한도보다 큰 파일은 Windows 가 바로 지울 수 있습니다.) 지운 뒤에도 언제든 다시 받을 수 있습니다.`))) return "모델 지우기 안 함";
      const x = await api("/api/imgmodels/delete", body);
      if (window.refreshModelFiles) try { refreshModelFiles(); } catch (e) {}
      return x.removed ? `모델을 휴지통으로 보냄(${gbs(x.bytes)} GB)` : "지울 모델 파일이 없음";
    },
    async quit() {
      const j = await queueNow();
      const n = Number(j.queue_count ?? (j.queue || []).length);
      if (j.current || n) throw new Error(`생성 대기열이 남아 있어 끄지 않았습니다(만드는 중 ${j.current ? 1 : 0}장, 대기 ${n}개)`);
      let ac = {}; try { ac = await (await fetch("/api/auto_curate/status", { cache: "no-store" })).json(); } catch (e) {}
      if (ac.running) throw new Error("자동 선별이 도는 중이라 끄지 않았습니다");
      const get = async (u) => { try { return await (await fetch(u, { cache: "no-store" })).json(); } catch (e) { return {}; } };
      if ((await get("/api/train/status")).running) throw new Error("LoRA 학습이 도는 중이라 끄지 않았습니다");
      const im = await get("/api/imgmodels/status"), lm = await get("/api/llm/status");
      if (im.current || (im.queue || []).length || lm.current || (lm.queue || []).length) throw new Error("모델을 받는 중이라 끄지 않았습니다");
      if (!(await askConfirm("앱과 내부 엔진을 종료할까요?"))) return "앱 종료 안 함";
      await api("/api/shutdown", {});
      document.body.innerHTML = "<p style='padding:40px'>종료했습니다. 다시 쓰려면 바탕화면의 '로컬 스튜디오' 를 실행하세요.</p>";
      return "앱 종료";
    },
  };
  async function run() {
    const todo = plan.filter((r) => r.on).sort((a, b) => (a.type === "quit") - (b.type === "quit"));   // 앱 종료는 맨 마지막에
    for (const r of todo) {
      if (r.type === "cleanup" && !r.scope) return toast("정리할 대상을 고르세요");
      if (r.type === "edit_scene" && r.mode === "replace" && !tagList(r.add).length) return toast("바꿔 넣을 프롬프트가 비어 있습니다");
      if (r.type === "generate" && !r.multi && r.cid === null) return toast("캐릭터를 고르세요");
      if (r.type === "generate" && r.multi && !charsOn(r).length) return toast("캐릭터를 한 명 이상 고르세요");
      if (r.type === "generate" && r.scope !== "new" && !sceneIds(r).length) return toast("생성할 씬이 없습니다. 씬을 고르세요");
      if (r.type === "make_group" && !String(r.name || "").trim()) return toast("그룹 이름을 적으세요");
      if (r.type === "make_scene" && String(r.gid).startsWith("new:") && !todo.some((x) => x.type === "make_group" && "new:" + x.i === r.gid)) return toast(`씬 '${r.name}' 을 넣을 그룹을 고르세요`);
      if (r.type === "edit_scene" && !r.sid) return toast("고칠 씬을 고르세요");
      if (r.type === "theme" && !r.theme) return toast("테마를 고르세요");
      if ((r.type === "model_get" || r.type === "model_remove") && !r.key) return toast("모델을 고르세요");
      if (r.type === "preset" && !r.pid) return toast("프리셋을 고르세요");
    }
    // 서버는 한 번(캐릭터 한 명)에 5,000장까지 받는다. 캐릭터마다 따로 넣으므로 합계는 그보다 커도 된다(실수만 막는다)
    const gens = todo.filter((r) => r.type === "generate").map(genTotal);
    const big = gens.find((g) => g.per > 5000);
    if (big) return toast(`${big.each ? "캐릭터 한 명에 " : "한 번에 "}${big.per.toLocaleString()}장은 너무 많습니다(최대 5,000장) — 씬이나 장수를 줄이세요`);
    const total = gens.reduce((a, g) => a + g.total, 0);
    if (total > MAX_TOTAL) return toast(`모두 ${total.toLocaleString()}장은 너무 많습니다(최대 ${MAX_TOTAL.toLocaleString()}장)`);
    if (running) return;
    running = true;
    try {
      const mg = todo.filter((r) => r.type === "generate" && r.multi).map((r) => { const g = genTotal(r); return g.each ? `캐릭터 ${g.n}명 × 씬 ${g.sc}개 × ${r.count}장` : `캐릭터 ${g.n}명이 한 장에 같이, 씬 ${g.sc}개 × ${r.count}장`; });
      if (total > 300 && !(await askConfirm(`모두 ${total.toLocaleString()}장을 대기열에 넣습니다${mg.length ? ` (${mg.join(" + ")})` : ""}. 계속할까요?`))) return;
      await runPlan(todo);
    } finally { running = false; }
  }
  let running = false;
  const MAX_TOTAL = 20000;
  async function runPlan(todo) {
    if (!plan) return;
    const p = plan; plan = null; pseq++; render();
    const made = [], done = [], newG = {};
    for (const r of todo) if (r.type === "generate" && r.scope !== "new") r.ids = sceneIds(r);   // 새 씬을 만들기 전 목록으로 고정
    try {
      // 1) 그룹·씬을 먼저 만든다(뒤의 생성이 '이 계획에서 만들 씬' 을 쓸 수 있게)
      for (const r of todo) {
        if (r.type !== "make_group") continue;
        const it = await api("/api/library/upsert", { kind: "scene_group", item: { name: String(r.name).trim() } });
        newG["new:" + r.i] = it.id; done.push(`그룹 '${r.name}' 추가`);
      }
      for (const r of todo) {
        if (r.type !== "make_scene") continue;
        const it = await api("/api/library/upsert", { kind: "scene", item: { name: r.name, group_id: newG[r.gid] || r.gid || null, prompt: r.prompt, negative: r.negative, count: r.count } });
        made.push(it.id); done.push(`씬 '${r.name}' 추가`);
      }
      if (made.length || Object.keys(newG).length) await LIBUI.reload();
      // 2) 나머지는 적힌 순서대로
      for (const r of todo) {
        if (r.type === "make_group" || r.type === "make_scene") continue;
        if (r.type === "generate") {
          const ids = r.scope === "new" ? made : r.ids;
          if (!ids.length) continue;
          const byId = (id) => L().characters.find((x) => x.id === id);
          // cids: 이번 요청의 캐릭터(null = 지금 켠 캐릭터 그대로)
          const send = async (cids) => {
            const body = baseBody();
            const comp = { ...body.compose, scene_id: ids[0] };
            if (cids) comp.character_ids = cids;
            if (r.bg) comp.bg_override = r.bg;
            const ovr = outfitOvr(r, (comp.character_ids || []).map(byId).filter(Boolean));
            if (ovr) comp.outfit_override = ovr;
            if (r.extra.trim()) comp.extra = [comp.extra, r.extra.trim()].filter((x) => x && x.trim()).join(", ");
            body.compose = comp;
            body.scene_ids = ids; body.count_each = r.count; body.keep_seed = false; body.use_scene_size = q("useSceneSize") ? q("useSceneSize").checked : true;
            const res = await api("/api/generate_scenes", body);
            if (typeof watching !== "undefined") res.jobs.forEach((j) => watching.add(j.id));
            return res;
          };
          if (r.multi && r.each !== "0") {   // 캐릭터마다 따로: 한 명씩 차례로 넣는다(중간에 막히면 어디까지 넣었는지 알린다)
            const cs = charsOn(r).filter((c) => byId(c.id));
            let n = 0, k = 0;
            for (const c of cs) {
              status(`대기열에 넣는 중… ${k + 1}/${cs.length} (${c.name})`);
              try { n += (await send([c.id])).jobs.length; k++; } catch (e) {
                if (k) done.push(`캐릭터 ${k}명(${cs.slice(0, k).map((x) => x.name).join(", ")}) ${n.toLocaleString()}장까지 대기열에 넣음 — '${c.name}' 부터는 안 넣음`);
                throw e;
              }
            }
            done.push(`캐릭터 ${k}명 × 씬 ${ids.length}개 × ${r.count}장 = ${n.toLocaleString()}장 대기열에 넣음`);
          } else {
            const res = await send(r.multi ? charsOn(r).map((c) => c.id) : r.cid ? [r.cid] : null);
            done.push(`${r.multi ? `캐릭터 ${charsOn(r).length}명 같이, ` : ""}씬 ${res.scenes}개 × ${r.count}장 = ${res.jobs.length}장 대기열에 넣음`);
          }
        } else if (r.type === "curate") {
          const g = r.scope.startsWith("g:") ? groups().find((x) => x.id === r.scope.slice(2)) : null;
          const ban = [...(r.hands ? HAND_TAGS : []), ...String(r.ban || "").split(/[\s,]+/).filter(Boolean)];
          const one = r.scope.startsWith("s:") ? r.scope.slice(2) : "";
          await api("/api/auto_curate", { count: r.count, dry_run: !!r.dry, scene: one, groups: g ? [g.name] : [], ban });
          done.push(`자동 선별 시작(${one ? "씬 " + galLabel(one) : g ? g.name : "모든 씬"}, 씬마다 ${r.count}장${r.dry ? ", 미리보기" : ""})`);
          watchCurate();
        } else if (RUN[r.type]) {
          const msg = await RUN[r.type](r);
          if (msg) done.push(msg);
        }
      }
      status(done.join(" · ") || "할 일이 없었습니다", "ok");
      toast(done.join(" · ") || "할 일이 없었습니다", 5000);
    } catch (e) {
      status(`멈춤: ${e.message}${done.length ? ` (먼저 한 것: ${done.join(", ")})` : ""}`, "err");
      toast(e.message, 6000);
      if (!done.length && !plan) { plan = p; render(); prepare(); }   // 그 사이 새 계획 카드가 떴으면 덮지 않는다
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
    const o = { id: f.id, quant: f.quant, build: P.build || null };
    if ([8192, 16384, 32768].includes(P.ctx)) o.n_ctx = P.ctx;   // 기억 길이(LLM 도우미 창에서 고름). 지금 켜진 것과 다르면 서버가 모델을 다시 올린다
    return o;
  }
  // 지금 앱 상황(LLM 이 '고른 이미지', '지금 그룹' 같은 말을 알아듣게)
  function appCtx() {
    const s = LIBUI.sel(), g = groups().find((x) => x.id === S.libGroup), o = {};
    o.group = g ? g.name : ""; o.selected = s.scene_ids.length;
    o.characters = (s.character_ids || []).map((id) => (L().characters.find((c) => c.id === id) || {}).name).filter(Boolean);
    try { o.view = { gen: "생성 탭", scene: "씬 탭", gallery: "선별 갤러리", chat: "LLM 채팅" }[document.body.dataset.view] || ""; } catch (e) {}
    try { o.model = `${fam().label} · ${variantCfg().label}`; } catch (e) {}
    try { o.gal_selected = GALLERY.count(); const sc = GALLERY.scene(); o.gallery = (sc ? `씬 '${GALLERY.label(sc)}' ` : "모든 씬 ") + (q("galCounts").textContent || "").trim(); } catch (e) {}
    return o;
  }
  async function send(history) {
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
      const body = { text, ctx: appCtx(), ...m };
      if (Array.isArray(history) && history.length) body.history = history;
      const r = await api("/api/llm/plan", body);
      terms = Array.isArray(r.terms) ? r.terms : [];
      exNames = Array.isArray(r.examples) ? r.examples.map(String) : [];
      plan = resolve(r.actions);
      render();
      status(`${r.sec}초 · 계획 ${plan.length}개 — 확인 후 실행`);
      q("cmdIn").value = "";
      prepare();
    } catch (e) {
      status(e.message, "err");
      if (e.help) q("cmdSt").insertAdjacentHTML("beforeend", ` <button type="button" class="ghost small" id="cmdHelp">LLM 도우미 열기</button>`);
    } finally {
      clearInterval(curT); busy = false; q("cmdGo").disabled = false;
    }
  }

  function init() {
    if (!q("cmdBar")) return;
    q("cmdGo").onclick = () => send();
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
      if (b.dataset.a === "close") { plan = null; render(); status(""); q("cmdIn").focus(); }
      else if (b.dataset.a === "run") run();
    });
    box.addEventListener("change", (e) => {
      if (!e.target.dataset.f || !plan) return;
      const [r, f] = readCard(e.target);
      // 합계·목록·안내가 바뀌는 것만 다시 그린다(글 칸은 제자리에서 안내 줄만 고친다)
      if (["on", "cid", "scope", "count", "sid", "mode", "fam", "screen", "kind", "key", "gid", "cadd"].includes(f) || (f === "name" && r.type === "make_group")) render();
      else hints(r);
    });
    box.addEventListener("input", (e) => {
      if (!e.target.dataset.f || !plan || e.target.type === "number" || e.target.type === "checkbox" || e.target.tagName === "SELECT") return;
      const [r] = readCard(e.target); hints(r);
    });
    box.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { plan = null; render(); q("cmdIn").focus(); e.stopPropagation(); }
      else e.stopPropagation();   // 카드 안 입력이 갤러리 단축키로 새지 않게
    });
  }
  init();
  // LLM 채팅 탭의 '계획 만들기': 그 문장으로 계획 카드를 만든다(실행은 카드에서 사람이 누름). history = 앞 대화 몇 마디
  function ask(text, history) {
    if (!q("cmdBar") || busy) { if (busy) toast("앞의 지시를 처리하는 중입니다"); return; }
    const old = q("cmdIn").value.trim();   // 명령줄에 써 두던 글은 지우지 않고 ↑ 기록으로 남긴다
    if (old && old !== String(text || "").trim()) { hist = [old, ...hist.filter((h) => h !== old)].slice(0, 30); try { localStorage.setItem(HKEY, JSON.stringify(hist)); } catch (e) {} }
    q("cmdIn").value = String(text || "");
    return send(history);
  }
  return { send, ask, pick: llmPick, get plan() { return plan; }, current: () => (plan ? lastText : ""), types: Object.keys(HEAD) };
})();
