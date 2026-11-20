"use strict";
// LoRA 패널: models\loras 의 LoRA 를 골라 가중치와 함께 생성에 붙인다. 고른 목록은 모델(Anima·Krea·Qwen)마다 따로 기억한다.
window.LORAUI = (() => {
  const FAM = { anima: "Anima", krea2: "Krea 2", qwen21: "Qwen-Image 2.1", moss: "MOSS-Image", sdxl: "SD1.5/SDXL" };
  let all = [], dir = "", loaded = false;
  const el = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const mine = () => { const c = cur(); if (!Array.isArray(c.loras)) c.loras = []; return c.loras; };
  const info = (file) => all.find((x) => x.file === file);
  const mb = (n) => (n >= 1e9 ? (n / 1e9).toFixed(1) + "GB" : Math.round(n / 1e6) + "MB");

  async function load(force) {
    if (loaded && !force) return;
    try { const r = await api("/api/loras"); all = r.items || []; dir = r.dir || ""; loaded = true; } catch (e) { all = []; }
  }
  function famTag(i) {
    if (!i) return `<span class="lfam miss">파일 없음</span>`;
    if (!i.family) return `<span class="lfam unk" title="어느 모델용인지 파일에서 알아내지 못했습니다. ▾ 로 정해 주세요">모델 모름</span>`;
    const bad = i.family !== S.family;
    return `<span class="lfam${bad ? " bad" : ""}" title="${i.family_set ? "직접 정한 구분" : "파일 정보로 어림한 구분"}">${esc(FAM[i.family] || i.family)}${i.family_set ? "" : "?"}</span>`;
  }
  function render() {
    const list = mine(), box = el("loraList");
    const on = list.filter((x) => x.on !== false && Number(x.weight) !== 0).length;
    el("loraCount").textContent = list.length ? `${on}/${list.length}` : "";
    if (!list.length) { box.innerHTML = `<p class="hint">LoRA 없음. <b>+ LoRA 추가</b> 로 고릅니다.</p>`; return; }
    box.innerHTML = list.map((x, k) => {
      const i = info(x.file), name = i ? i.name : x.file.split("/").pop().replace(/\.safetensors$/i, "");
      const trig = (i && (i.trigger || (i.tags || [])[0])) || "";
      return `<div class="lora${x.on === false ? " off" : ""}" data-k="${k}">
        <div class="lrow"><label class="tsw" title="켜기/끄기"><input type="checkbox" class="lon"${x.on === false ? "" : " checked"}><i></i></label>
          <span class="lname" title="${esc(x.file)}">${esc(name)}</span>${famTag(i)}
          <button class="iconbtn lmenu" type="button" title="모델 구분·트리거 정하기">▾</button>
          <button class="iconbtn ldel" type="button" title="목록에서 빼기">✕</button></div>
        <div class="lrow"><input type="range" class="lw" min="-1" max="2" step="0.05" value="${Number(x.weight)}"><input type="number" class="lwn" min="-2" max="2" step="0.05" value="${Number(x.weight)}">
          ${trig ? `<button class="ghost small ltrig" type="button" title="추가 프롬프트에 트리거 넣기: ${esc(trig)}">트리거</button>` : ""}</div>
        <div class="ledit" hidden>
          <div class="row tight"><span class="hint">모델</span><select class="lfamsel grow">
            <option value="">자동(${esc(i && i.guess ? FAM[i.guess] || i.guess : "모름")})</option>
            ${Object.entries(FAM).map(([k, v]) => `<option value="${k}"${i && i.family_set && i.family === k ? " selected" : ""}>${v}${k === "sdxl" ? " (이 앱에서 못 씀)" : ""}</option>`).join("")}</select></div>
          <div class="row tight"><span class="hint">트리거</span><input type="text" class="ltrigin grow" value="${esc(i ? i.trigger : "")}" placeholder="${esc(i && i.tags && i.tags.length ? i.tags.slice(0, 3).join(", ") : "예: goldie_style")}"></div>
          ${i && i.tags && i.tags.length ? `<p class="hint">학습 태그 상위: ${esc(i.tags.join(", "))}</p>` : ""}
          ${i ? `<p class="hint">${esc(x.file)} · ${mb(i.size)}${i.rank ? ` · rank ${esc(i.rank)}` : ""}${i.error ? " · " + esc(i.error) : ""}</p>` : `<p class="hint kowarn">models\\loras 에서 이 파일을 찾지 못했습니다.</p>`}
        </div></div>`;
    }).join("");
  }
  function save() { saveLocal(); render(); }
  function renderPick() {
    const qv = el("loraSearch").value.trim().toLowerCase(), showAll = el("loraAll").checked, have = new Set(mine().map((x) => x.file));
    const items = all.filter((i) => (showAll || !i.family || i.family === S.family) && (!qv || (i.name + " " + i.file + " " + (i.tags || []).join(" ")).toLowerCase().includes(qv)));
    const hidden = all.filter((i) => i.family && i.family !== S.family).length;
    el("loraPickList").innerHTML = (items.length ? items.map((i) => `<button type="button" class="lpit${have.has(i.file) ? " have" : ""}" data-f="${esc(i.file)}">
        <span class="lname">${esc(i.name)}</span>${famTag(i)}<span class="hint">${mb(i.size)}</span></button>`).join("")
      : `<p class="hint">${all.length ? "조건에 맞는 LoRA 가 없습니다." : `LoRA 파일이 없습니다. <b>폴더 열기</b>로 연 폴더(${esc(dir)})에 .safetensors 를 넣고 ↻ 를 누르세요.`}</p>`)
      + (hidden && !showAll ? `<p class="hint">다른 모델용 ${hidden}개는 숨겼습니다.</p>` : "");
  }
  async function openPick() {
    const p = el("loraPick");
    if (!p.hidden) { p.hidden = true; return; }
    await load(true); p.hidden = false; renderPick(); el("loraSearch").focus();
  }
  async function setMeta(file, fields) {
    try { await api("/api/loras/meta", Object.assign({ file }, fields)); await load(true); render(); } catch (e) { toast(e.message); }
  }
  function insertTrigger(t) {
    const ta = el("prompt"), v = ta.value.trim();
    if (v.split(",").map((s) => s.trim().toLowerCase()).includes(t.toLowerCase())) return toast("이미 추가 프롬프트에 있습니다");
    ta.value = v ? `${v.replace(/,\s*$/, "")}, ${t}` : t;
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    toast(`트리거 '${t}' 를 추가 프롬프트에 넣었습니다`);
  }
  function init() {
    el("loraAdd").onclick = openPick;
    el("loraReload").onclick = async () => { await load(true); renderPick(); render(); };
    el("loraFolder").onclick = async () => { try { const r = await api("/api/loras/open", {}); toast("LoRA 폴더: " + r.path, 4000); } catch (e) { toast(e.message); } };
    el("loraSearch").oninput = renderPick; el("loraAll").onchange = renderPick;
    el("loraPickList").onclick = (e) => {
      const b = e.target.closest(".lpit"); if (!b) return;
      const f = b.dataset.f, list = mine();
      if (list.some((x) => x.file === f)) return toast("이미 고른 LoRA 입니다");
      if (list.length >= 6) return toast("LoRA 는 6개까지 붙일 수 있습니다");
      const i = info(f);
      list.push({ file: f, weight: i && i.weight != null ? i.weight : 1.0, on: true });
      el("loraPick").hidden = true; save();
      if (i && i.family && i.family !== S.family) toast(`${FAM[i.family] || i.family}용으로 보이는 LoRA 입니다. 이 모델에서는 효과가 없거나 그림이 깨질 수 있습니다`, 5000);
    };
    const box = el("loraList");
    box.addEventListener("input", (e) => {
      const row = e.target.closest(".lora"); if (!row) return; const x = mine()[Number(row.dataset.k)];
      if (e.target.classList.contains("lw") || e.target.classList.contains("lwn")) {
        const v = Math.max(-2, Math.min(2, Number(e.target.value) || 0)); x.weight = Math.round(v * 100) / 100;
        row.querySelector(e.target.classList.contains("lw") ? ".lwn" : ".lw").value = x.weight; saveLocal();
        el("loraCount").textContent = `${mine().filter((y) => y.on !== false && Number(y.weight) !== 0).length}/${mine().length}`;
      }
    });
    box.addEventListener("change", (e) => {
      const row = e.target.closest(".lora"); if (!row) return; const x = mine()[Number(row.dataset.k)];
      if (e.target.classList.contains("lon")) { x.on = e.target.checked; save(); }
      else if (e.target.classList.contains("lfamsel")) setMeta(x.file, { family: e.target.value || null });
      else if (e.target.classList.contains("ltrigin")) setMeta(x.file, { trigger: e.target.value.trim() });
    });
    box.addEventListener("click", (e) => {
      const row = e.target.closest(".lora"); if (!row) return; const k = Number(row.dataset.k), x = mine()[k];
      if (e.target.closest(".ldel")) { mine().splice(k, 1); save(); }
      else if (e.target.closest(".lmenu")) { const ed = row.querySelector(".ledit"); ed.hidden = !ed.hidden; }
      else if (e.target.closest(".ltrig")) { const i = info(x.file); insertTrigger((i && (i.trigger || (i.tags || [])[0])) || ""); }
    });
    document.addEventListener("mousedown", (e) => { const p = el("loraPick"); if (!p.hidden && !e.target.closest("#loraPick") && !e.target.closest("#loraAdd")) p.hidden = true; });
    load().then(render);
  }
  // 생성 요청에 넣을 목록(켠 것, 가중치 0 아닌 것)
  const request = () => mine().filter((x) => x.on !== false && Number(x.weight) !== 0).map((x) => ({ file: x.file, weight: Number(x.weight) }));
  return { init, render: () => { el("loraPick").hidden = true; render(); }, request, load };
})();
