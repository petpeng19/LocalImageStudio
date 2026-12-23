"use strict";
// 선별 갤러리: 씬 목록 · 선별(★)/보류/제외/미분류 · 여러 장 선택 · 키보드 · 크게 보기 · 인페인트 · 씬 정리 · 폴더/ZIP 내보내기
window.GALLERY = (() => {
  let items = [], selected = new Set(), focus = -1, anchor = -1, viewerIdx = -1, timer = null;
  // 이미지가 수천 장이면 한꺼번에 그리면 느려서, PAGE 장씩 그리고 스크롤이 끝에 가까워지면 더 그린다.
  // 선택·상태 변경은 바뀐 칸만 고친다(전체를 다시 그리지 않음).
  const PAGE = 240;
  let byRel = new Map(), nodes = [], shown = 0, moreObs = null, sentinel = null;
  let scene = "", sceneCounts = {}, sceneNames = [];
  let hidMode = false, hidCount = 0; // 갤러리에서 숨긴 이미지 보기 모드
  const el = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const ST = { pick: "★ 선별", hold: "보류", reject: "✕ 제외", none: "" };
  const active = () => !el("side-gallery").hidden;
  // 씬 이름 → 별명(씬 편집창의 '별명'). 같은 이름 씬이 여러 그룹에 있으면 별명을 '/' 로 잇는다
  function sceneAlias(k) {
    const L = window.LIBUI && LIBUI.lib && LIBUI.lib(); if (!L || !k) return "";
    return [...new Set((L.scenes || []).filter((s) => s.name === k && s.alias).map((s) => s.alias))].join(" / ");
  }
  const sceneLabel = (k) => (k === "__none__" ? "씬 없음" : (sceneAlias(k) ? `${k} · ${sceneAlias(k)}` : k));
  const blocking = () => ["inpaintModal", "zipModal", "askModal", "autoModal", "acModal", "llmModal", "imModal", "importModal", "llmHelpModal", "rpModal", "dtModal", "layModal"].some((id) => el(id) && !el(id).hidden);

  // 그림 격자가 스크롤되는 칸: 새 배치에서는 격자만(.nxgv), 기존 배치에서는 가운데 전체(.center)
  const scroller = () => el("galGrid").closest(".nxgv, .center");
  const tellFocus = () => { if (window.LAYOUT) LAYOUT.focus(items[focus]); }; // 새 배치 C 의 큰 그림·분류 표시
  function renderChars(list, counts) {
    const s = el("galChar"), cur = s.value;
    s.innerHTML = `<option value="">모든 캐릭터</option>` + list.map((k) => `<option value="${esc(k)}">${esc(k)} (${counts[k] || 0})</option>`).join("");
    s.value = list.includes(cur) ? cur : "";
    s.classList.toggle("on", !!s.value);
  }
  // 화면을 먼저 바꾸고 서버에는 뒤에서 차례로 보낸다(누를 때마다 서버 응답을 기다리지 않게)
  let mut = 0, sendQ = Promise.resolve();
  function send(fn) {
    const p = sendQ.then(fn);
    sendQ = p.catch(() => {});
    return p.then((r) => { clearTimeout(timer); timer = setTimeout(refresh, 600); return r; },
      (e) => { toast(e.message, 5000); clearTimeout(timer); mut++; refresh(); });
  }
  // 목록에서 바로 빼기: 남은 칸은 그대로 두고 번호만 다시 매긴다(전체를 다시 그리지 않음)
  function dropLocal(rels) {
    const rm = new Set(rels.filter((r) => byRel.has(r))); if (!rm.size) return;
    mut++;
    const old = items, oldNodes = nodes; let nf = -1, nv = -1;
    items = []; nodes = [];
    for (let i = 0; i < old.length; i++) {
      if (i === focus) nf = items.length;
      if (i === viewerIdx) nv = items.length;
      const d = oldNodes[i];
      if (rm.has(old[i].rel)) { if (d) d.remove(); continue; }
      if (d) { d.dataset.i = items.length; nodes[items.length] = d; }
      items.push(old[i]);
    }
    shown = nodes.length;
    byRel = new Map(items.map((x, i) => [x.rel, i]));
    selected = new Set([...selected].filter((rel) => byRel.has(rel)));
    focus = Math.min(nf, items.length - 1); viewerIdx = Math.min(nv, items.length - 1); anchor = -1;
    if (!items.length) { render(); selInfo(); return; }
    if (shown < Math.min(items.length, PAGE)) showMore(PAGE, true); else if (sentinel) sentinel.hidden = shown >= items.length;
    paint();
    el("galCounts").textContent = el("galCounts").textContent.replace(/표시 \d+장/, `표시 ${items.length}장`); updateCountsSel();
  }
  // 마지막으로 받아 온 조건(필터). 조건이 같으면 그려 둔 칸 수·스크롤 위치를 지키고, 목록까지 같으면 칸을 다시 만들지 않는다
  let lastQ = null, rseq = 0;
  // 목록이 그대로이거나 맨 앞에 새 이미지만 붙었으면(생성이 도는 중에 선별할 때) 붙은 장수, 아니면 -1. 목록은 최신순이다
  function addedHead(a, b) {
    const k = b.length - a.length;
    if (!a.length || k < 0 || k > PAGE) return -1;
    for (let i = 0; i < a.length; i++) {
      const x = a[i], y = b[i + k];
      if (x.rel !== y.rel || x.path !== y.path || x.censor !== y.censor || x.detail !== y.detail || x.nukki !== y.nukki || x.inpaint !== y.inpaint || x.scene !== y.scene) return -1;
    }
    return k;
  }
  async function refresh() {
    const m = mut, my = ++rseq;
    const q = new URLSearchParams({ status: el("galStatus").value, family: el("galFamily").value, char: el("galChar").value, scene, q: el("galSearch").value, hidden: hidMode ? "1" : "0" });
    const qs = q.toString();
    const r = await api("/api/gallery?" + qs);
    if (m !== mut) return; // 받아 오는 사이에 화면에서 먼저 바꾼 게 있으면 이 응답은 버린다(곧 다시 받아 옴)
    if (my !== rseq) return; // 더 나중에 보낸 요청이 있으면 그 응답만 쓴다(씬을 빠르게 넘길 때 순서가 뒤바뀌지 않게)
    const sameQ = qs === lastQ; lastQ = qs;
    renderChars(r.chars || [], r.char_counts || {});
    const vRel = items[viewerIdx]?.rel, fRel = items[focus]?.rel, old = items, keep = shown, fNode = nodes[focus];
    items = r.items; sceneCounts = r.scene_counts || {}; sceneNames = r.scenes || [];
    if (scene && !sceneCounts[scene]) scene = "";
    byRel = new Map(items.map((x, i) => [x.rel, i]));
    selected = new Set([...selected].filter((rel) => byRel.has(rel)));
    if (vRel && byRel.has(vRel)) viewerIdx = byRel.get(vRel);
    if (fRel && byRel.has(fRel)) focus = byRel.get(fRel);
    if (focus >= items.length) focus = items.length - 1;
    if (viewerIdx >= items.length) viewerIdx = items.length - 1;
    const c = r.counts;
    el("galCounts").textContent = `★ 선별 ${c.pick} · 보류 ${c.hold} · ✕ 제외 ${c.reject} · 미분류 ${c.none}  (표시 ${items.length}장${selected.size ? `, 선택 ${selected.size}장` : ""})`;
    if (!hidMode) el("pickBadge").textContent = c.pick || "";
    hidCount = r.gal_hidden || 0;
    if (hidMode && !hidCount) { hidMode = false; return refresh(); } // 숨긴 이미지가 다 없어지면 보통 보기로
    const hv = el("galHiddenView");
    hv.hidden = !hidCount && !hidMode;
    hv.textContent = hidMode ? "← 갤러리로 돌아가기" : `숨긴 이미지 ${hidCount}장`;
    hv.classList.toggle("on", hidMode);
    el("galHide").textContent = hidMode ? "다시 보이기" : "숨기기";
    el("galHideAll").textContent = hidMode ? "모두 다시 보이기" : "전체 숨기기";
    document.body.classList.toggle("galhidmode", hidMode);
    markFilters();
    renderScenes();
    const k = sameQ ? addedHead(old, items) : -1;
    if (k >= 0) {
      // 목록이 그대로면(선별 직후의 확인용 새로고침 등) 그려 둔 칸을 그대로 쓰고 바뀐 표시만 고친다 — 깜빡임·스크롤 튐 없음.
      // 맨 앞에 새 이미지가 붙었으면 그 칸만 새로 만들어 앞에 끼우고, 보고 있던 칸이 제자리에 있게 스크롤을 맞춘다(수천 칸을 다시 만들지 않음)
      if (k) {
        const g = el("galGrid"), sc = scroller(), ref = fNode && fNode.isConnected ? fNode : null, top0 = ref ? ref.getBoundingClientRect().top : 0;
        const frag = document.createDocumentFragment(), add = [];
        for (let i = 0; i < k; i++) { const d = tile(items[i], i); add.push(d); frag.appendChild(d); }
        for (let i = 0; i < nodes.length; i++) if (nodes[i]) nodes[i].dataset.i = i + k;
        nodes = add.concat(nodes); shown += k;
        g.insertBefore(frag, g.firstChild);
        if (ref && sc && sc.scrollTop > 0) sc.scrollTop += ref.getBoundingClientRect().top - top0;
      }
      const ch = [];
      for (let i = 0; i < old.length; i++) {
        const n = items[i + k];
        if (old[i].prompt !== undefined) { n.prompt = old[i].prompt; n.negative = old[i].negative; }
        if (old[i].status !== n.status || old[i].lora !== n.lora) ch.push(i + k);
      }
      // 선택·초점 표시도 지금 상태에 맞춘다(같은 씬을 다시 눌러 선택을 비운 경우 등): 표시가 붙어 있는 칸과 붙어야 할 칸만
      for (const d of el("galGrid").querySelectorAll(".gitem.sel, .gitem.focus")) ch.push(Number(d.dataset.i));
      ch.push(focus, ...idxOf([...selected]));
      paint(ch);
    } else {
      if (!sameQ) { const sc = scroller(); if (sc) sc.scrollTop = 0; } // 조건을 바꿨으면 새 목록의 맨 위부터
      render(sameQ ? keep : 0);
      if (!sameQ && focus >= 0 && nodes[focus]) nodes[focus].scrollIntoView({ block: "center" }); // 보던 이미지가 새 목록에도 있으면 그 자리를 보여 준다
    }
    selInfo(); loraSummary();
  }
  // 걸려 있는 필터를 한눈에: 기본값이 아닌 칸에 표시하고 '필터 지우기' 버튼을 보인다
  function markFilters() {
    const st = el("galStatus").value !== "all", fm = !!el("galFamily").value, ch = !!el("galChar").value, tx = !!el("galSearch").value.trim();
    el("galStatus").classList.toggle("on", st); el("galFamily").classList.toggle("on", fm); el("galSearch").classList.toggle("on", tx);
    el("galReset").hidden = !(st || fm || ch || tx);
    return st || fm || ch || tx;
  }
  function resetFilters() {
    el("galStatus").value = "all"; el("galFamily").value = ""; el("galChar").value = ""; el("galSearch").value = "";
    focus = -1; selected.clear(); refresh();
  }
  // 선택 상태(3줄 오른쪽): 여러 장을 골랐으면 '선택 N장' + 해제, 아니면 초점이 있는 이미지의 순번 / 전체
  function selInfo() {
    const b = el("galSelN"), box = el("galSelInfo"), multi = selected.size > 1;
    b.textContent = multi ? `선택 ${selected.size.toLocaleString()}장` : (focus >= 0 && items[focus] ? `${(focus + 1).toLocaleString()} / ${items.length.toLocaleString()}` : (items.length ? `${items.length.toLocaleString()}장` : ""));
    box.classList.toggle("multi", multi); el("galSelClear").hidden = !multi; tellFocus();
  }
  // 지금 목록(필터·씬·검색 적용, 아직 안 그린 칸 포함) 전체를 고른다. 이미 전부 골라져 있으면 해제
  function selectAll() {
    if (!items.length) return;
    if (selected.size === items.length) return clearSel();
    selected = new Set(items.map((x) => x.rel));
    if (focus < 0) focus = 0;
    anchor = focus; paint(); updateCountsSel();
    toast(`${items.length.toLocaleString()}장을 모두 골랐습니다 (Esc 로 해제)`);
  }
  function clearSel() {
    if (!selected.size) return;
    const before = idxOf([...selected]); selected.clear(); anchor = focus; paint(before); updateCountsSel();
  }
  // ------------------------------------------------------------ LoRA 학습 데이터셋 (출력 이미지\선별\LoRA)
  let trainTimer = null, trainName = "";
  const PH = { setup: "학습 도구 설치", caching: "모델·캐시 준비", training: "학습", converting: "ComfyUI 형식 변환" };
  let loraOpen = false;
  // LoRA 데이터셋·학습 영역 전체 접기(기본: 접힘, 브라우저에 기억)
  let loraFold = true;
  try { loraFold = localStorage.getItem("lisLoraFold") !== "0"; } catch (e) {}
  let miniTimer = null;
  async function loraMini() {
    clearTimeout(miniTimer);
    const m = el("loraMini"); if (!m) return;
    let t; try { t = await api("/api/train/status"); } catch (e) { m.textContent = ""; return; }
    if (t.running) {
      const pct = t.total ? Math.round((t.step / t.total) * 100) : 0;
      m.innerHTML = `<span class="lsrun">학습 중 ${t.total ? pct + "%" : esc(PH[t.phase] || t.phase)}${t.total ? ` · 에폭 ${t.epoch}/${t.epochs} · 남은 ${esc(t.eta || "-")}` : ""}</span>`;
      miniTimer = setTimeout(loraMini, 8000);
    } else {
      m.innerHTML = t.phase === "done" ? `<span class="lsok">최근 학습 완료</span>` : t.phase === "failed" ? `<span class="lswarn">⚠ 최근 학습 실패</span>` : "";
    }
  }
  async function loraSummary() {
    const box = el("galLoraSum");
    box.classList.toggle("folded", loraFold);
    box.parentElement.classList.toggle("lsopen", !loraFold);
    if (loraFold) {
      clearTimeout(trainTimer);
      let n = ""; try { const r = await api("/api/lora_set/summary"); n = `${r.total}장`; } catch (e) {}
      box.innerHTML = `<div class="lshead"><button class="ghost small" id="loraFoldBtn" type="button" title="LoRA 데이터셋·학습 펼치기">▸ LoRA 데이터셋·학습 <b>${n}</b></button><span id="loraMini"></span></div>`;
      el("loraFoldBtn").onclick = () => { loraFold = false; try { localStorage.setItem("lisLoraFold", "0"); } catch (e) {} loraSummary(); };
      loraMini();
      return;
    }
    clearTimeout(miniTimer);
    let r; try { r = await api("/api/lora_set/summary"); } catch (e) { box.textContent = ""; return; }
    const pct = (n) => (r.total - r.no_meta ? Math.round((n / (r.total - r.no_meta)) * 100) : 0);
    const line = (g) => Object.entries(r.groups[g]).filter(([, v]) => v).map(([k, v]) => `${esc(k)} ${v}`).join(" · ");
    box.innerHTML = `<div class="lshead"><button class="ghost small" id="loraFoldBtn" type="button" title="LoRA 데이터셋·학습 접기">▾ 접기</button><button class="ghost small" id="loraSumToggle" type="button">${loraOpen ? "▾" : "▸"} LoRA 데이터셋 <b>${r.total}장</b></button>`
      + (r.warnings.length ? `<span class="lswarn">⚠ ${esc(r.warnings[0])}${r.warnings.length > 1 ? ` 외 ${r.warnings.length - 1}건` : ""}</span>` : (r.total ? `<span class="lsok">쏠림 없음</span>` : ""))
      + `<button class="ghost small" id="loraSetFolder" type="button">폴더 열기</button></div><div class="ltrain" id="loraTrain"></div>`
      + (loraOpen ? `<div class="lsbody">
        ${["배경", "구도", "자세", "체형"].map((g) => `<p><b>${g}</b> ${line(g) || "-"}</p>`).join("")}
        <p><b>캐릭터</b> ${Object.entries(r.characters).map(([k, v]) => `${esc(k)} ${v}`).join(" · ") || "-"}</p>
        ${r.warnings.map((w) => `<p class="lswarn">⚠ ${esc(w)}</p>`).join("")}
        ${r.no_meta ? `<p class="hint">생성 정보(.json)가 없는 ${r.no_meta}장은 분포에서 뺐습니다.</p>` : ""}
        <p class="hint">프롬프트 태그로 센 어림값입니다. 흰 배경 비율 ${pct(r.groups["배경"]["흰·단색 배경"])}%. 배경·구도·자세·체형·캐릭터가 고르게 섞일수록 그림체만 학습됩니다.</p></div>` : "");
    el("loraSumToggle").onclick = () => { loraOpen = !loraOpen; loraSummary(); };
    el("loraFoldBtn").onclick = () => { loraFold = true; try { localStorage.setItem("lisLoraFold", "1"); } catch (e) {} loraSummary(); };
    el("loraSetFolder").onclick = () => api("/api/lora_set/open", {}).then((x) => toast("LoRA 데이터셋 폴더: " + x.path, 4000)).catch((e) => toast(e.message));
    trainRefresh();
  }
  // ---------------------------------------------------------------- LoRA 학습 (sd-scripts, PC 안에서)
  async function trainRefresh() {
    const box = el("loraTrain"); if (!box || loraFold) return;
    clearTimeout(trainTimer);
    let t; try { t = await api("/api/train/status"); } catch (e) { box.innerHTML = ""; return; }
    if (!trainName) trainName = (t.params && t.params.name) || "mystyle";
    const ds = t.dataset || {};
    if (t.running) {
      const pct = t.total ? Math.round((t.step / t.total) * 100) : 0;
      box.innerHTML = `<p><b>LoRA 학습 중</b> · ${esc(PH[t.phase] || t.phase)}${t.total ? ` · ${t.step}/${t.total} 스텝 (${pct}%) · 에폭 ${t.epoch}/${t.epochs} · 남은 시간 ${esc(t.eta || "-")}${t.loss != null ? ` · loss ${t.loss}` : ""}` : ` · ${esc(t.message || "")}`}
        <button class="ghost small" id="trainStop" type="button">멈추기</button></p>
        <div class="tbar"><i style="width:${pct}%"></i></div><p class="hint">학습 중에는 이미지 생성이 막힙니다. 앱을 끄면 학습도 멈춥니다.</p>`;
      el("trainStop").onclick = async () => { if (!(await askConfirm("진행 중인 LoRA 학습을 멈출까요? 이미 저장된 중간 결과(에폭마다)는 남습니다."))) return; await api("/api/train/stop", {}); trainRefresh(); };
      trainTimer = setTimeout(trainRefresh, 5000);
      return;
    }
    const last = t.phase === "done" ? `<p class="lsok">최근 학습 완료: ${esc((t.outputs || []).join(", "))} (LoRA 패널에서 고를 수 있습니다)</p>`
      : t.phase === "failed" ? `<p class="lswarn">⚠ 최근 학습 실패: ${esc(t.error || t.message || "")}</p>`
      : t.phase === "stopped" ? `<p class="hint">최근 학습은 멈췄습니다.</p>` : "";
    box.innerHTML = `${last}<div class="row tight"><span class="hint">LoRA 학습</span>
        <input type="text" id="trainNameIn" class="grow" value="${esc(trainName)}" title="LoRA 이름 겸 트리거 단어(영문·숫자·_·-)">
        <label class="hint">에폭 <input type="number" id="trainEpochs" min="1" max="100" value="${(t.params && t.params.epochs) || 16}" style="width:56px"></label>
        <button class="ghost small" id="trainCaps" type="button" title="캡션(.txt)이 없는 이미지에 생성 프롬프트로 캡션을 만듭니다">캡션 만들기</button>
        <button class="primary small" id="trainStart" type="button">학습 시작</button></div>
        <p class="hint">이미지 ${ds.images || 0}장 · 캡션 ${ds.captions || 0}개${t.installed ? "" : " · 처음 시작하면 학습 도구(sd-scripts)를 이 앱 폴더 안에 설치합니다"}</p>`;
    const nm = () => (el("trainNameIn").value.trim().replace(/[^A-Za-z0-9_\-]/g, "") || "mystyle");
    el("trainNameIn").onchange = () => { trainName = nm(); el("trainNameIn").value = trainName; };
    el("trainCaps").onclick = async () => {
      try { const r = await api("/api/lora_set/captions", { trigger: nm() }); toast(`캡션 ${r.made}개 만듦 (있던 ${r.kept}개는 그대로)${r.no_meta.length ? ` · 생성 정보 없는 ${r.no_meta.length}장은 건너뜀` : ""}`, 4000); trainRefresh(); }
      catch (e) { toast(e.message); }
    };
    el("trainStart").onclick = async () => {
      trainName = nm(); const ep = Math.max(1, Math.min(100, Number(el("trainEpochs").value) || 16));
      if (!(await askConfirm(`'${trainName}' LoRA 를 학습할까요? Anima Base 기준, 이미지 ${ds.images}장 × ${ep} 에폭. 학습하는 동안(대략 수십 분) GPU 를 학습이 쓰므로 이미지 생성이 막힙니다. 결과는 models\\loras 에 들어갑니다.`))) return;
      try { await api("/api/train/start", { params: { name: trainName, epochs: ep } }); toast("LoRA 학습을 시작했습니다"); }
      catch (e) { toast(e.message, 5000); }
      trainRefresh();
    };
  }
  async function loraAdd(rels) {
    rels = rels || targets(); if (!rels.length) return toast("먼저 이미지를 고르세요");
    const r = await api("/api/lora_set/add", { rels });
    const ch = idxOf(rels); for (const i of ch) items[i].lora = true;
    toast(`LoRA 데이터셋에 ${r.added}장 추가${r.already ? ` (이미 있음 ${r.already})` : ""}${r.missing ? ` (원본 없음 ${r.missing})` : ""} — 지금 ${r.total}장`, 4000);
    paint(ch); loraSummary(); if (!el("viewer").hidden) showViewer();
  }
  async function loraRemove(rels) {
    rels = (rels || targets()).filter((r) => (items[byRel.get(r)] || {}).lora);
    if (!rels.length) return toast("고른 이미지 중 LoRA 데이터셋에 있는 것이 없습니다");
    if (!(await askConfirm(`LoRA 폴더의 사본 ${rels.length}장(이미지·.json·캡션)을 휴지통으로 보냅니다. 원본과 선별 상태는 그대로입니다.`))) return;
    const r = await api("/api/lora_set/remove", { rels });
    const ch = idxOf(rels); for (const i of ch) items[i].lora = false;
    toast(`LoRA 데이터셋에서 ${rels.length}장을 뺐습니다 — 지금 ${r.total}장`);
    if (el("galStatus").value === "lora") await refresh(); else { paint(ch); loraSummary(); }
    if (!el("viewer").hidden) showViewer();
  }
  function loraToggle(rels) {
    rels = rels || targets(); if (!rels.length) return toast("먼저 이미지를 고르세요");
    const allIn = rels.every((r) => (items[byRel.get(r)] || {}).lora);
    return allIn ? loraRemove(rels) : loraAdd(rels.filter((r) => !(items[byRel.get(r)] || {}).lora));
  }
  // ------------------------------------------------------------ 왼쪽 씬 목록
  function renderScenes() {
    const box = el("galSceneList"); box.innerHTML = "";
    const keys = [...sceneNames]; if (sceneCounts.__none__) keys.push("__none__");
    const total = Object.values(sceneCounts).reduce((a, x) => a + x.total, 0);
    const picks = Object.values(sceneCounts).reduce((a, x) => a + (x.pick || 0), 0);
    const mk = (key, label, n, p) => {
      const b = document.createElement("button"); b.type = "button";
      b.className = "sitem" + (scene === key ? " on" : "") + (key === "__none__" ? " none" : "");
      b.innerHTML = `<span class="snm">${esc(label)}</span>${p ? `<span class="spk">★${p}</span>` : ""}<span class="sct">${n}</span>`;
      b.title = key ? `${label} — 전체 ${n}장 · ★선별 ${p || 0}` : "모든 씬";
      b.onclick = () => { scene = key; focus = -1; selected.clear(); refresh(); };
      box.appendChild(b);
    };
    mk("", "모든 씬", total, picks);
    for (const k of keys) { const x = sceneCounts[k]; mk(k, sceneLabel(k), x.total, x.pick); }
    if (sceneJump) { sceneJump = false; sceneIntoView(); }
    const cl = el("galCleanScene");
    cl.hidden = false;
    if (scene) {
      const x = sceneCounts[scene] || {}, n = (x.none || 0) + (x.reject || 0);
      cl.textContent = `이 씬 정리 (${n}장 삭제)`; cl.disabled = !n;
      cl.title = `'${sceneLabel(scene)}' 에서 ★선별·보류는 남기고 미분류·제외 이미지를 휴지통으로 보냅니다 — 단축키 D(확인창이 뜹니다)`;
    } else {
      const n = Object.values(sceneCounts).reduce((a, x) => a + (x.none || 0) + (x.reject || 0), 0);
      cl.textContent = `모든 씬 정리 (${n}장 삭제)`; cl.disabled = !n;
      cl.title = "모든 씬(씬 없음 포함)에서 ★선별·보류는 남기고 미분류·제외 이미지를 휴지통으로 보냅니다 — 단축키 D(확인창이 뜹니다)";
    }
  }
  function setScene(name) { scene = name || ""; }
  // [ ] (또는 Q·E): 왼쪽 씬 목록 순서대로 이전·다음 씬(맨 위 '모든 씬' 포함, 양 끝에서는 멈춤). 목록을 눌렀을 때와 똑같이 초점·선택을 비운다
  let sceneJump = false;
  // 고른 씬이 씬 목록 밖에 있으면 목록만 스크롤한다(본문 스크롤은 건드리지 않음)
  function sceneIntoView() {
    const box = el("galSceneList"), on = box.querySelector(".sitem.on"), sd = box.parentElement;
    if (on && sd) { const t = on.offsetTop, h = sd.clientHeight; if (t < sd.scrollTop + 34) sd.scrollTop = Math.max(0, t - 34); else if (t + on.offsetHeight > sd.scrollTop + h - 8) sd.scrollTop = t + on.offsetHeight - h + 8; }
  }
  function stepScene(d) {
    const keys = ["", ...sceneNames]; if (sceneCounts.__none__) keys.push("__none__");
    const i = Math.max(0, keys.indexOf(scene)), n = Math.max(0, Math.min(keys.length - 1, i + d));
    if (keys[n] === scene) return;
    scene = keys[n]; focus = -1; selected.clear(); sceneJump = true;
    // 목록의 표시는 바로 옮기고, 이미지는 키에서 손을 뗀 뒤 한 번만 받아 온다(키를 누르고 있어도 요청이 쌓이지 않게)
    const list = el("galSceneList").children;
    for (let k = 0; k < list.length; k++) list[k].classList.toggle("on", k === n);
    sceneIntoView(); selInfo();
    clearTimeout(timer); timer = setTimeout(refresh, 140);
  }
  function tile(it, i) {
    const d = document.createElement("div");
    d.className = tileClass(it, i);
    d.innerHTML = `<img loading="lazy" decoding="async" src="/thumbs/${encodeURI(it.path)}" alt=""><span class="st">${ST[it.status] || ""}</span>${it.censor ? '<span class="ipmark crmark">검열</span>' : it.nukki ? '<span class="ipmark nkmark">누끼</span>' : it.detail ? '<span class="ipmark dtmark">보정</span>' : it.inpaint ? '<span class="ipmark">인페인트</span>' : ""}${it.lora ? '<span class="loramark" title="LoRA 데이터셋에 있음">LoRA</span>' : ""}<span class="cap">${esc((it.scene ? sceneLabel(it.scene) + " · " : "") + (CFG.families[it.family]?.label || "") + " · " + it.seed)}</span>`;
    d.dataset.i = i;
    return d;
  }
  const tileClass = (it, i) => `gitem ${it.status}` + (selected.has(it.rel) ? " sel" : "") + (i === focus ? " focus" : "");
  function showMore(upto, exact) {
    const g = el("galGrid"), end = Math.min(items.length, exact ? upto : Math.max(upto || 0, shown + PAGE));
    if (end <= shown) return;
    const frag = document.createDocumentFragment();
    for (let i = shown; i < end; i++) { const d = tile(items[i], i); nodes[i] = d; frag.appendChild(d); }
    shown = end;
    if (sentinel) g.insertBefore(frag, sentinel); else g.appendChild(frag);
    if (sentinel) sentinel.hidden = shown >= items.length;
  }
  function render(keep) {
    const g = el("galGrid"); g.innerHTML = ""; nodes = []; shown = 0;
    if (moreObs) moreObs.disconnect();
    if (!items.length) {
      sentinel = null;
      const filt = markFilters();
      g.innerHTML = `<p class="hint emptygrid">${hidMode ? "숨긴 이미지가 없습니다." : "조건에 맞는 이미지가 없습니다."}${filt ? ` 위쪽 필터(분류·모델·캐릭터·검색)가 걸려 있습니다. <button class="ghost small" type="button" data-reset>필터 지우기</button>` : (scene ? " 왼쪽 목록에서 다른 씬이나 '모든 씬' 을 골라 보세요." : " 생성 화면이나 씬 화면에서 이미지를 만들면 여기에 모입니다.")}</p>`;
      return;
    }
    sentinel = document.createElement("div"); sentinel.className = "gmore"; g.appendChild(sentinel);
    showMore(Math.max(focus >= 0 ? focus + 1 : 0, keep || 0));
    // 더 그린 뒤에는 표식을 다시 지켜보게 한다: 빠르게 맨 아래까지 내려 표식이 줄곧 화면 근처에 있으면 '들어옴' 알림이 다시 오지 않아 더 불러오기가 멈추던 것을 막는다
    if (!moreObs) moreObs = new IntersectionObserver((es) => {
      if (!es.some((e) => e.isIntersecting)) return;
      showMore();
      if (sentinel && shown < items.length) { moreObs.unobserve(sentinel); moreObs.observe(sentinel); }
    }, { rootMargin: "800px" });
    moreObs.observe(sentinel);
  }
  // 바뀐 칸만 다시 칠하기 (i 를 안 주면 그려진 칸 전부의 테두리·선택만 갱신)
  function paint(idx) {
    const list = idx || nodes.map((_, i) => i);
    for (const i of list) {
      const d = nodes[i], it = items[i]; if (!d || !it) continue;
      const cls = tileClass(it, i); if (d.className !== cls) d.className = cls;
      const st = d.querySelector(".st"); if (st && st.textContent !== (ST[it.status] || "")) st.textContent = ST[it.status] || "";
      const lm = d.querySelector(".loramark");
      if (it.lora && !lm) d.querySelector(".st").insertAdjacentHTML("afterend", '<span class="loramark" title="LoRA 데이터셋에 있음">LoRA</span>');
      else if (!it.lora && lm) lm.remove();
    }
  }
  const idxOf = (rels) => rels.map((r) => byRel.get(r)).filter((i) => i !== undefined);
  function clickItem(i, e) {
    const rel = items[i].rel, prevSel = new Set(selected);
    if (e.shiftKey && anchor >= 0) { const [a, b] = [Math.min(anchor, i), Math.max(anchor, i)]; for (let k = a; k <= b; k++) selected.add(items[k].rel); }
    else if (e.ctrlKey || e.metaKey) { selected.has(rel) ? selected.delete(rel) : selected.add(rel); anchor = i; }
    else { selected = new Set([rel]); anchor = i; }
    const before = new Set([focus, ...idxOf([...prevSel])]);
    focus = i; paint([...before, ...idxOf([...selected])]); updateCountsSel();
  }
  function updateCountsSel() { const t = el("galCounts").textContent.replace(/, 선택 \d+장/, ""); el("galCounts").textContent = selected.size ? t.replace(/\)$/, `, 선택 ${selected.size}장)`) : t; selInfo(); }
  // ------------------------------------------------------------ 갤러리에서만 숨기기 (파일은 그대로)
  async function hideSel(rels) {
    rels = rels || targets(); if (!rels.length) return toast("먼저 이미지를 고르세요");
    const mode = hidMode;
    if (!el("viewer").hidden) el("viewer").hidden = true;
    selected.clear(); dropLocal(rels);
    toast(mode ? `${rels.length}장을 다시 갤러리에 보이게 했습니다` : `${rels.length}장을 갤러리에서 숨겼습니다(파일은 그대로) — '숨긴 이미지' 에서 되돌릴 수 있습니다`, 4000);
    return send(() => api("/api/gallery/hide", { rels, hidden: !mode }));
  }
  async function hideAll() {
    if (hidMode) {
      if (!(await askConfirm(`숨긴 이미지 ${hidCount}장을 모두 갤러리에 다시 보이게 할까요?`))) return;
      const r = await api("/api/gallery/unhide_all", {}); hidMode = false; selected.clear();
      toast(`${r.count}장을 다시 보이게 했습니다`); return refresh();
    }
    if (!items.length) return toast("숨길 이미지가 없습니다");
    const filt = el("galStatus").value !== "all" || el("galFamily").value || el("galChar").value || scene || el("galSearch").value.trim();
    if (!(await askConfirm(`${filt ? "지금 필터에 맞는 " : ""}이미지 ${items.length}장을 모두 선별 갤러리에서 숨깁니다. 파일·★선별 표시·LoRA 데이터셋은 그대로이고, '숨긴 이미지' 에서 되돌릴 수 있습니다. 숨길까요?`))) return;
    const r = await api("/api/gallery/hide", { rels: items.map((x) => x.rel), hidden: true }); selected.clear();
    toast(`${r.count}장을 갤러리에서 숨겼습니다`, 4000); refresh();
  }
  function targets() { if (selected.size) return [...selected]; if (focus >= 0 && items[focus]) return [items[focus].rel]; return []; }
  async function setStatus(status, rels) {
    rels = rels || targets(); if (!rels.length) return toast("먼저 이미지를 고르세요");
    const ch = idxOf(rels); for (const i of ch) items[i].status = status;
    const filter = el("galStatus").value;
    // 상태별 보기에서 다른 상태로 바꾸면 그 이미지는 목록에서 바로 빠진다
    if (["pick", "hold", "reject", "none"].includes(filter) && filter !== status) dropLocal(rels); else { mut++; paint(ch); }
    tellFocus();
    if (!el("viewer").hidden) showViewer();
    toast(`${rels.length}장을 '${ST[status] || "미분류"}' 로 표시했습니다`);
    return send(() => api("/api/curate", { rels, status }));   // 서버가 거부하면 빈 값(LLM 계획 실행이 성공으로 잘못 알리지 않게)
  }
  // ------------------------------------------------------------ 크게 보기
  // 목록에는 프롬프트를 싣지 않으므로(용량), 크게 보기·인페인트에서 필요할 때 받아 온다
  // 받아 온 프롬프트는 rel 별로 기억해 둔다(목록을 새로 받아도 다시 묻지 않게). 같은 이미지를 동시에 두 번 묻지 않는다.
  const dcache = new Map();
  function detail(it) {
    if (it.prompt !== undefined) return Promise.resolve(it);
    const c = dcache.get(it.rel);
    if (c && !c.then) { Object.assign(it, c); return Promise.resolve(it); }
    const p = c || api("/api/gallery/detail?rel=" + encodeURIComponent(it.rel))
      .then((d) => { dcache.set(it.rel, d); if (dcache.size > 400) dcache.delete(dcache.keys().next().value); return d; },
        () => { dcache.delete(it.rel); return { prompt: "", negative: "" }; });
    if (!c) dcache.set(it.rel, p);
    return p.then((d) => { if (it.prompt === undefined) Object.assign(it, d); return it; });
  }
  // 크게 보기 원본: 서버가 원본 PNG 를 캐시하지 말라고(no-store) 보내므로 직접 받아 메모리에 둔다.
  // 지금 장과 앞뒤 장을 미리 받아 두면 넘길 때 바로 바꿔 끼울 수 있다(최근 10장만 보관).
  const vcache = new Map();
  function vload(it) {
    if (!it) return null;
    let c = vcache.get(it.rel);
    if (c) { vcache.delete(it.rel); vcache.set(it.rel, c); return c; }
    c = { url: null };
    c.ready = fetch("/outputs/" + encodeURI(it.path))
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(r.status))))
      .then((b) => {
        c.url = URL.createObjectURL(b);
        const im = new Image(); im.src = c.url;
        // 미리 그림으로 풀어 둔다(끝까지 기다리지는 않음)
        return Promise.race([im.decode().catch(() => {}), new Promise((r) => setTimeout(r, 1500))]).then(() => c.url);
      })
      .catch(() => { if (vcache.get(it.rel) === c) vcache.delete(it.rel); return null; });
    vcache.set(it.rel, c);
    while (vcache.size > 10) {
      const [k, v] = vcache.entries().next().value; vcache.delete(k);
      if (v.url) URL.revokeObjectURL(v.url); else v.ready.then((u) => u && URL.revokeObjectURL(u));
    }
    return c;
  }
  let vtok = 0, vcurBtns = [];
  function openViewer(i) { viewerIdx = i; el("viewer").hidden = false; showViewer(); }
  function showViewer() {
    const it = items[viewerIdx]; if (!it) { el("viewer").hidden = true; return; }
    const img = el("viewerImg"), my = ++vtok, c = vload(it);
    if (c.url) img.src = c.url;
    else {
      img.src = "/thumbs/" + encodeURI(it.path); // 목록에서 이미 받아 둔 썸네일로 바로 바꾸고, 원본이 오면 갈아 끼운다
      c.ready.then((u) => { if (my === vtok) img.src = u || "/outputs/" + encodeURI(it.path); });
    }
    el("viewerLora").textContent = it.lora ? "LoRA에서 빼기 (L)" : "LoRA로 저장 (L)";
    el("viewerLora").classList.toggle("on", !!it.lora);
    el("viewer").dataset.st = it.status;
    for (const b of vcurBtns) b.classList.toggle("on", b.dataset.vcur === it.status);
    el("viewerMeta").innerHTML = `<p class="vhead"><b class="vst">${ST[it.status] || "미분류"}</b><span class="vpos">${(viewerIdx + 1).toLocaleString()} / ${items.length.toLocaleString()}</span><span class="vflags">${it.censor ? "흰색 검열본" : it.nukki ? "누끼(투명 배경)" : it.detail ? "얼굴·손 보정본" : it.inpaint ? "인페인트 결과" : ""}${it.lora ? ((it.censor || it.nukki || it.detail || it.inpaint) ? " · " : "") + "LoRA 데이터셋" : ""}</span></p>
      <p>${esc(CFG.families[it.family]?.label || "")} · ${esc(it.variant)} · ${esc(it.mode)} · ${it.size?.join("×")} · 시드 ${it.seed}</p>
      <p>고정: ${esc(it.fixed || "-")}<br>캐릭터: ${esc((it.characters || []).join(", ") || "-")}<br>씬: ${esc(it.scene ? sceneLabel(it.scene) : "-")}</p>
      <pre id="viewerPrompt">${esc(it.prompt ?? "불러오는 중…")}</pre><p class="hint">${esc(it.path)}</p>`;
    if (it.prompt === undefined) detail(it).then(() => { if (items[viewerIdx] === it) { const p = el("viewerPrompt"); if (p) p.textContent = it.prompt || ""; } });
    // 다음 장·이전 장을 미리 받아 둔다(원본 + 프롬프트)
    for (const d of [1, -1, 2]) { const n = items[viewerIdx + d]; if (n) { vload(n); if (d !== 2) detail(n); } }
  }
  function move(d) {
    const before = [focus, ...idxOf([...selected])];
    // 초점이 아직 안 그린 칸으로 갈 때만 더 그린다(예전에는 키를 누를 때마다 240칸씩 더 그려서 금방 수천 칸이 쌓였다)
    if (!el("viewer").hidden) { viewerIdx = Math.max(0, Math.min(items.length - 1, viewerIdx + d)); focus = viewerIdx;
      // 한 장만 고른 상태면 고른 것도 지금 보는 그림으로 옮긴다(닫고 S 를 누르면 처음 그림이 선별되던 것). 여러 장 고른 것은 그대로 둔다
      if (selected.size < 2 && items[focus]) { selected = new Set([items[focus].rel]); anchor = focus; }
      showViewer(); if (focus >= shown) showMore(focus + 1); paint([...before, focus]); selInfo(); return; }
    focus = Math.max(0, Math.min(items.length - 1, (focus < 0 ? 0 : focus + d))); selected = new Set(items[focus] ? [items[focus].rel] : []); anchor = focus;
    if (focus >= shown) showMore(focus + 1); paint([...before, focus]); selInfo();
    const n = nodes[focus]; n && n.scrollIntoView({ block: "nearest" });
  }
  // ↑↓ : 같은 열의 윗줄·아랫줄로. 한 줄의 칸 수는 화면에 적어 둔 값(--cols)만 읽는다(키를 누를 때 배치를 다시 계산시키지 않게)
  const NARROW = window.matchMedia("(max-width: 860px)");
  const colCount = () => (NARROW.matches ? 2 : Math.max(1, Number(el("galGrid").style.getPropertyValue("--cols")) || 4));
  function moveRow(dir) {
    if (focus < 0) return move(1);
    const c = colCount(), last = items.length - 1, t = focus + dir * c;
    if (t < 0) return;                                                             // 첫 줄에서 ↑: 그대로
    if (t > last) { if (Math.floor(focus / c) < Math.floor(last / c)) move(last - focus); return; } // 마지막 줄이 덜 찼으면 맨 끝 칸으로
    move(dir * c);
  }
  const menusClosed = () => ["themeSw", "appMenu", "galMoreMenu", "galKeysMenu"].every((id) => !el(id) || el(id).hidden) && !(window.LAYOUT && LAYOUT.popOpen());
  function onKey(e) {
    if (!active() && el("viewer").hidden) return;
    if (blocking()) return;
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    if (["INPUT", "TEXTAREA", "SELECT"].includes(tag)) return;
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.code === "KeyA" && el("viewer").hidden && menusClosed()) { e.preventDefault(); selectAll(); return; }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const inViewer = !el("viewer").hidden;
    const rel = () => (inViewer ? [items[viewerIdx]?.rel].filter(Boolean) : null);
    const k = e.key;
    // S 는 한글 입력 상태(ㄴ)에서도 되도록 물리 키(e.code)로 확인한다
    if (e.code === "KeyS") { e.preventDefault(); setStatus("pick", rel()); }
    else if (k === "ArrowRight") { e.preventDefault(); move(1); }
    else if (k === "ArrowLeft") { e.preventDefault(); move(-1); }
    else if (k === "ArrowDown" && !inViewer) { e.preventDefault(); moveRow(1); }
    else if (k === "ArrowUp" && !inViewer) { e.preventDefault(); moveRow(-1); }
    // 씬 넘기기: [ ] 와 왼손 Q(이전)·E(다음). Q·E·D 는 한글 입력 상태에서도 되도록 물리 키로 확인한다
    else if ((k === "]" || k === "[" || e.code === "KeyE" || e.code === "KeyQ") && !inViewer) { e.preventDefault(); stepScene(k === "]" || e.code === "KeyE" ? 1 : -1); }
    // D: 씬 정리(버튼과 같음 — 몇 장인지 확인창이 뜨고, 거기서 확인해야 휴지통으로 간다). 누르고 있어도 한 번만
    else if (e.code === "KeyD" && !inViewer) { e.preventDefault(); if (!e.repeat) cleanScene(); }
    else if (k === "1" || k === " ") { e.preventDefault(); const r = rel() || targets(); const it = items[byRel.get(r[0])]; setStatus(it && it.status === "pick" && k === " " ? "none" : "pick", r); }
    else if (k === "2") setStatus("hold", rel());
    else if (k === "3" || e.code === "KeyX") setStatus("reject", rel());
    else if (k === "0") setStatus("none", rel());
    else if (e.code === "KeyL") { e.preventDefault(); loraToggle(rel()); }
    else if (e.code === "KeyH") { e.preventDefault(); hideSel(rel()); }
    else if (e.code === "KeyB") { e.preventDefault(); nukkiGo(rel() || targets()); }
    else if (k === "Enter" && !inViewer && focus >= 0) { if (window.LAYOUT && LAYOUT.on()) e.preventDefault(); openViewer(focus); } // 새 배치: 방금 누른 버튼이 Enter 로 또 눌리지 않게
    else if (k === "Escape" && inViewer) el("viewer").hidden = true;
    else if (k === "Escape" && selected.size > 1 && menusClosed()) clearSel();
  }
  // ------------------------------------------------------------ 누끼 따기 (배경을 지워 투명 PNG 로 원본 옆에 저장)
  let nkTimer = null, nkSeen = -1;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  async function nukkiModel() {
    let st;
    try { st = await api("/api/nukki/status"); }
    catch (e) { throw new Error("누끼 기능은 앱을 한 번 다시 시작한 뒤에 쓸 수 있습니다 (지금 켜진 앱은 이전 버전으로 돌고 있어요)"); }
    if (st.model_ready) return true;
    if (st.download.state !== "downloading") {
      if (!(await askConfirm("누끼 기능은 배경 제거 모델(BiRefNet)을 처음 한 번 이 PC 로 받아야 합니다. 받는 곳: Hugging Face 'Comfy-Org/BiRefNet'(MIT 라이선스), 저장 위치: models\\background_removal. 크기와 진행률은 받는 동안 아래에 표시됩니다. 이미지는 이 PC 안에서만 처리하고 밖으로 보내지 않습니다. 지금 받을까요?"))) return false;
      await api("/api/nukki/download", {});
    }
    for (;;) {
      await sleep(1000);
      st = await api("/api/nukki/status");
      const d = st.download;
      if (st.model_ready) { toast("누끼 모델 준비 완료"); return true; }
      if (d.state === "error") { toast("누끼 모델을 받지 못했습니다: " + (d.error || ""), 8000); return false; }
      const mb = (n) => Math.round((n || 0) / 1048576) + "MB";
      toast(`누끼 모델 받는 중… ${d.total ? Math.floor((d.part / d.total) * 100) + "% (" + mb(d.part) + " / " + mb(d.total) + ")" : mb(d.part)}`, 1500);
    }
  }
  async function nukkiGo(rels) {
    rels = (rels || []).filter(Boolean);
    if (!rels.length) return toast("누끼를 딸 이미지를 고르세요");
    try {
      if (!(await nukkiModel())) return;
      const r = await api("/api/nukki", { rels });
      nkSeen = -1;
      toast(`${r.queued}장 누끼 따는 중… 끝나면 원본 옆에 '누끼' 표시 이미지로 올라옵니다`, 3500);
      nukkiPoll();
    } catch (e) { toast(e.message, 6000); }
  }
  function nukkiPoll() {
    clearTimeout(nkTimer);
    nkTimer = setTimeout(async () => {
      let st;
      try { st = await api("/api/nukki/status"); } catch (e) { return nukkiPoll(); }
      const r = st.run, n = r.done + r.failed;
      if (n !== nkSeen) { nkSeen = n; clearTimeout(timer); timer = setTimeout(refresh, 300); }
      if (r.busy) { toast(`누끼 따는 중 ${n}/${r.total}`, 1600); return nukkiPoll(); }
      const last = r.errors.length ? r.errors[r.errors.length - 1].error : "";
      toast(`누끼 ${r.done}장 완료${r.failed ? ` · 실패 ${r.failed}장 (${last})` : ""}`, r.failed ? 8000 : 3500);
    }, 1200);
  }
  // ------------------------------------------------------------ 씬 정리 (★선별·보류 남기고 휴지통으로)
  let cleaning = false;   // 장수를 세는 동안·확인창이 떠 있는 동안 다시 누른 것(D 키 연타)은 무시한다
  async function cleanScene() {
    if (cleaning || el("galCleanScene").hidden) return;
    cleaning = true;
    try {
      const target = scene || "__all__", where = scene ? `'${sceneLabel(scene)}'` : "모든 씬(씬 없음 포함)";
      const fam = el("galFamily").value, gch = el("galChar").value;
      const famLabel = (gch ? `캐릭터 '${gch}' ` : "") + (fam ? (CFG.families[fam]?.label || fam) + " " : "") + (fam || gch ? "이미지 중 " : "");
      const r = await api("/api/curate/scene_cleanup", { scene: target, family: fam, char: gch, dry_run: true });
      if (!r.count) return toast("지울 이미지가 없습니다(모두 ★선별 또는 보류)");
      const ok = await askConfirm(`${where} ${famLabel}★선별·보류 ${r.keep}장은 남기고, 미분류·제외 ${r.count}장을 Windows 휴지통으로 보냅니다(.json·내보내기 사본 포함). 생성 기록도 같이 지워져서 갤러리에는 다시 나타나지 않습니다. 진행할까요?`);
      if (!ok) return;
      // 한 씬을 정리했으면 끝난 뒤 목록의 다음 씬으로 넘어간다(정리하는 동안 목록이 바뀌어도 되게 지금 정해 둠).
      // '모든 씬' 정리이거나 마지막 씬이면 그 자리에 머문다
      const keys = ["", ...sceneNames]; if (sceneCounts.__none__) keys.push("__none__");
      const ki = scene ? keys.indexOf(scene) : -1, next = ki >= 0 && ki + 1 < keys.length ? keys[ki + 1] : null;
      const d = await api("/api/curate/scene_cleanup", { scene: target, family: fam, char: gch, dry_run: false, expect: r.count });
      if (next !== null && scene === target) { scene = next; sceneJump = true; }
      toast(`${d.images}장을 휴지통으로 보냅니다(파일 옮기기는 뒤에서 진행). ★선별·보류 ${d.keep}장은 그대로입니다.`
        + (next !== null && scene === next ? ` 다음 씬 '${sceneLabel(next)}' 로 넘어갑니다.` : ""), 5000);
      selected.clear(); focus = -1; mut++; await refresh(); if (window.loadHistory) loadHistory();
    } catch (e) { toast(e.message, 6000); }
    finally { cleaning = false; }
  }
  // ------------------------------------------------------------ 자동 선별 (자동선별\auto_curate.py 를 앱이 대신 실행)
  let autoTimer = null;
  function openAuto() {
    const ok = scene && scene !== "__none__";
    el("autoScopeScene").disabled = !ok;
    el("autoScopeSceneLabel").textContent = ok ? `지금 고른 씬('${sceneLabel(scene)}')만` : "지금 고른 씬만 (왼쪽 목록에서 씬을 고르면 사용)";
    el(ok ? "autoScopeScene" : "autoScopeAll").checked = true;
    el("autoModal").hidden = false;
    pollAuto(true);
  }
  function showAuto(s) {
    const lg = el("autoLog");
    lg.hidden = !(s.log && s.log.length);
    lg.textContent = (s.log || []).join("\n"); lg.scrollTop = lg.scrollHeight;
    el("autoGo").disabled = !!s.running;
    el("autoGo").textContent = s.running ? "실행 중…" : "자동 선별 시작";
    el("autoReport").hidden = !s.report;
    el("autoReport").onclick = () => window.open("/api/auto_curate/report?name=" + encodeURIComponent(s.report), "_blank");
    let msg = "";
    if (!s.tool_exists) msg = "자동선별 도구가 없습니다. 설치 폴더에 '자동선별' 폴더가 있는지 확인하세요.";
    else if (!s.installed) msg = "처음 한 번 '자동선별\\설치.bat' 을 실행해 태거 모델을 받아야 합니다.";
    else if (s.running) msg = "태그를 매기는 중입니다. 처음 보는 이미지는 시간이 조금 걸립니다(창을 닫아도 계속 진행).";
    else if (s.code === 0) msg = s.dry ? "미리보기가 끝났습니다. 결과 보고서를 확인하세요." : "끝났습니다. 갤러리에 ★선별 / ✕제외가 표시됐습니다.";
    else if (s.code != null) msg = "오류로 멈췄습니다. 위 메시지를 확인하세요.";
    el("autoResult").textContent = msg;
  }
  async function pollAuto(once) {
    clearTimeout(autoTimer);
    let s; try { s = await api("/api/auto_curate/status"); } catch (e) { el("autoResult").textContent = "앱을 다시 시작해야 자동 선별 버튼이 동작합니다(서버 업데이트)."; return; }
    showAuto(s);
    if (s.running) autoTimer = setTimeout(() => pollAuto(false), 1500);
    else if (!once) {
      if (s.code === 0 && !s.dry) { toast("자동 선별을 마쳤습니다", 4000); await refresh(); }
    }
  }
  async function startAuto() {
    const body = { dry_run: el("autoDry").checked, count: Number(el("autoCount").value) || 5,
      scene: el("autoScopeScene").checked ? scene : "" };
    try { await api("/api/auto_curate", body); } catch (e) { return toast(e.message, 6000); }
    pollAuto(false);
  }
  // ------------------------------------------------------------ ZIP 내보내기
  function openZip() {
    const d = new Date(), z = (n) => String(n).padStart(2, "0");
    el("zipName").value = `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())} 선별`;
    el("zipScopeScene").disabled = !scene; el("zipScopeSceneLabel").textContent = scene ? `지금 고른 씬('${sceneLabel(scene)}')의 ★선별만` : "지금 고른 씬의 ★선별만 (왼쪽 목록에서 씬을 고르면 사용)";
    el(scene ? "zipScopeScene" : "zipScopeAll").checked = true;
    el("zipFam").checked = false; el("zipFamLabel").textContent = el("galFamily").value ? `지금 고른 모델(${CFG.families[el("galFamily").value]?.label})만` : "지금 고른 모델만 (모델 필터를 고르면 사용)";
    el("zipFam").disabled = !el("galFamily").value;
    const gc = el("galChar").value;
    el("zipChar").checked = !!gc; el("zipChar").disabled = !gc;
    el("zipCharLabel").textContent = gc ? `지금 고른 캐릭터(${gc})만` : "지금 고른 캐릭터만 (캐릭터 필터를 고르면 사용)";
    el("zipResult").textContent = ""; el("zipModal").hidden = false; el("zipName").focus();
  }
  async function makeZip() {
    const body = { status: "pick", name: el("zipName").value, include_json: el("zipJson").checked, strip_meta: el("zipStrip").checked, scene_names: el("zipSceneNames").checked,
      by_character: el("zipByChar").checked,
      scene: el("zipScopeScene").checked ? scene : "", family: el("zipFam").checked ? el("galFamily").value : "",
      char: el("zipChar").checked ? el("galChar").value : "" };
    el("zipGo").disabled = true; el("zipResult").textContent = el("zipStrip").checked ? "메타데이터를 지우며 묶는 중…" : "묶는 중…";
    try {
      const r = await api("/api/curate/zip", body);
      const zips = r.zips || [r];
      el("zipResult").innerHTML = (r.zips
        ? `캐릭터 ${zips.length}명 · 총 ${r.count}장 · ${(r.bytes / 1024 / 1024).toFixed(1)}MB<br>` + zips.map((z) => `${esc(z.character)} ${z.count}장 → <code>${esc(z.file)}</code>`).join("<br>")
        : `${r.count}장 · ${(r.bytes / 1024 / 1024).toFixed(1)}MB → <code>${esc(r.file)}</code>`)
        + (r.skipped_hidden ? `<br>갤러리에서 숨긴 ★선별 ${r.skipped_hidden}장은 넣지 않았습니다` : "")
        + (r.strip_meta ? `<br>메타데이터 제거: 이미지 파일 ${r.stripped}개` + (r.strip_failed_n ? ` · <b>실패 ${r.strip_failed_n}개는 ZIP 에서 뺐습니다</b> (${esc(r.strip_failed.join(" / "))})` : "") : "");
      for (let i = 0; i < zips.length; i++) {  // 여러 개면 브라우저가 '여러 파일 다운로드 허용'을 한 번 물을 수 있음
        const a = document.createElement("a"); a.href = "/outputs/" + encodeURI(zips[i].rel); a.download = zips[i].rel.split("/").pop();
        document.body.appendChild(a); a.click(); a.remove();
        if (i < zips.length - 1) await new Promise((ok) => setTimeout(ok, 700));
      }
      toast(`ZIP ${zips.length}개를 만들었습니다(${r.count}장). 다운로드가 시작되고, 출력 폴더의 '선별' 에도 저장돼 있습니다.`, 5000);
    } catch (e) { el("zipResult").textContent = e.message; }
    finally { el("zipGo").disabled = false; }
  }
  function bind() {
    for (const id of ["galStatus", "galFamily", "galChar"]) el(id).onchange = refresh;
    const grid = el("galGrid");
    grid.addEventListener("click", (e) => { const d = e.target.closest(".gitem"); if (d) clickItem(Number(d.dataset.i), e); else if (e.target.closest("[data-reset]")) resetFilters(); });
    grid.addEventListener("dblclick", (e) => { const d = e.target.closest(".gitem"); if (d) openViewer(Number(d.dataset.i)); });
    el("galSearch").oninput = () => { clearTimeout(timer); timer = setTimeout(refresh, 300); };
    for (const b of document.querySelectorAll("#side-gallery [data-cur]")) b.onclick = () => setStatus(b.dataset.cur);
    for (const b of document.querySelectorAll("[data-vcur]")) b.onclick = () => setStatus(b.dataset.vcur, [items[viewerIdx]?.rel].filter(Boolean));
    el("viewerPrev").onclick = () => move(-1); el("viewerNext").onclick = () => move(1);
    vcurBtns = [...document.querySelectorAll("[data-vcur]")];
    // 그림 양옆 넘기기 영역: 눌러도 초점을 가져가지 않게 해서 키보드 흐름(←→·S·Space)이 끊기지 않게 한다
    for (const [id, d] of [["viewerPrevZone", -1], ["viewerNextZone", 1]]) { const z = el(id); if (!z) continue; z.onmousedown = (e) => e.preventDefault(); z.onclick = () => move(d); }
    el("galSelClear").onclick = clearSel;
    el("galSelAll").onclick = selectAll;
    el("galReset").onclick = resetFilters;
    el("viewerClose").onclick = () => { el("viewer").hidden = true; };
    el("galLoraAdd").onclick = () => {
      const t = targets(); if (!t.length) return toast("먼저 이미지를 고르세요");
      const add = t.filter((r) => !(items[byRel.get(r)] || {}).lora);
      if (!add.length) return toast(`고른 ${t.length}장은 이미 LoRA 데이터셋에 있습니다`);
      loraAdd(add);
    };
    el("galLoraDel").onclick = () => loraRemove();
    el("viewerLora").onclick = () => loraToggle([items[viewerIdx]?.rel].filter(Boolean));
    el("viewerInpaint").onclick = async () => { const it = items[viewerIdx]; if (it && window.INPAINT) INPAINT.open(await detail(it)); };
    el("viewerCensor").onclick = async () => { const it = items[viewerIdx]; if (it && window.INPAINT) INPAINT.open(await detail(it), { censor: true }); };
    el("viewerReload").onclick = async () => {
      const it = items[viewerIdx]; if (!it) return;
      const job = await api("/api/job/" + it.job).catch(() => null);
      const h = job && job.params ? job : (await api("/api/history?limit=500")).items.find((x) => x.id === it.job);
      if (h) { reloadSettings(h); el("viewer").hidden = true; document.querySelector('#sideTabs .tab[data-tab="gen"]').click(); }
    };
    el("galCleanScene").onclick = cleanScene;
    el("galHide").onclick = () => hideSel();
    el("galHideAll").onclick = hideAll;
    el("galHiddenView").onclick = () => { hidMode = !hidMode; selected.clear(); focus = -1; refresh(); };
    el("galZip").onclick = openZip;
    el("galNukki").onclick = () => nukkiGo(targets());
    el("viewerNukki").onclick = () => nukkiGo([items[viewerIdx]?.rel]);
    el("galAuto").onclick = openAuto;
    el("autoGo").onclick = startAuto;
    el("autoClose").onclick = () => { el("autoModal").hidden = true; };
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !el("autoModal").hidden) { e.preventDefault(); e.stopImmediatePropagation(); el("autoModal").hidden = true; }
    }, true);
    el("zipGo").onclick = makeZip;
    el("zipClose").onclick = () => { el("zipModal").hidden = true; };
    el("galExport").onclick = async () => {
      const name = await askText("선별 이미지를 복사할 폴더 이름 ('출력 이미지/선별/' 아래에 만듭니다)", (() => { const d = new Date(), z = (n) => String(n).padStart(2, "0"); return `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())} 선별`; })());
      if (name === null) return;
      const r = await api("/api/curate/export", { status: "pick", name }); toast(`${r.copied}장을 복사했습니다: ${r.folder}`, 5000);
      if (r.copied) api("/api/open_folder_path", { path: r.folder }).catch(() => {});
    };
    el("galMoveRej").onclick = async () => {
      if (!(await askConfirm("'제외' 로 표시한 이미지를 '출력 이미지/_제외됨' 폴더로 옮길까요? (지우지 않습니다)"))) return;
      const r = await api("/api/curate/move_rejected", {}); toast(`${r.moved}장을 옮겼습니다: ${r.folder}`, 5000); refresh();
    };
    document.addEventListener("keydown", onKey);
    const fs = el("galFamily"); for (const [k, F] of Object.entries(CFG.families)) fs.add(new Option(F.label, k));
  }
  // LLM 명령줄(llmcmd.js)이 쓰는 것: 고른 이미지, 지금 보는 씬, 표시·숨기기·누끼
  return { init: bind, refresh, setScene, current: () => items[viewerIdx],
    big: vload, bigReady: (it) => { const c = vcache.get(it.rel); return c ? c.url : null; }, view: () => { if (focus >= 0 && items[focus]) openViewer(focus); }, sceneLabel: (k) => (k ? sceneLabel(k) : ""),
    targets, count: () => selected.size, scene: () => scene, label: (k) => sceneLabel(k), mark: setStatus, hide: hideSel, hidden: () => hidMode, nukki: (rels) => nukkiGo(rels || targets()),
    // 자동 검열(censorauto.js)이 '확인 필요' 이미지를 골라 둘 때 쓴다: 지금 목록에 있는 것만 고르고 그 장수를 돌려준다
    select: (rels) => {
      const want = new Set(rels || []);
      selected = new Set(items.filter((x) => want.has(x.rel)).map((x) => x.rel));
      focus = selected.size ? items.findIndex((x) => selected.has(x.rel)) : focus; anchor = focus;
      paint(); updateCountsSel();
      return selected.size;
    } };
})();
