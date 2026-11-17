// 세팅 프리셋: 모델·변형·스텝·CFG·샘플러·스케줄러·품질 프리셋·크기·참조 설정·LoRA·옵션을 이름 붙여 저장하고 한 번에 불러온다.
// '프롬프트 포함'을 켜고 저장하면 고정 프롬프트·캐릭터·추가 프롬프트·네거티브도 같이 저장한다(씬은 저장하지 않음).
window.PRESETS = (() => {
  const $ = (id) => document.getElementById(id);
  const list = () => ((window.LIBUI && LIBUI.lib && LIBUI.lib()) || {}).presets || [];
  function snapshot(withPrompt) {
    collect();
    const c = cur(), d = {
      family: S.family, variant: c.variant, steps: c.steps, cfg: c.cfg, sampler: c.sampler, scheduler: c.scheduler,
      preset: c.preset, size: c.size, width: c.width, height: c.height, qualityPrefix: !!c.qualityPrefix,
      refGuide: (c.refGuides || {})[c.variant], refStrength: c.refStrength, refEnd: c.refEnd,
      loras: (c.loras || []).map((x) => ({ file: x.file, weight: x.weight, on: x.on !== false })),
      escapeParens: !!c.escapeParens, regionSplit: S.regionSplit !== false, sceneBg: S.sceneBg || "",
      useSceneSize: $("useSceneSize") ? $("useSceneSize").checked : undefined, withPrompt: !!withPrompt };
    if (withPrompt) {
      const s = (window.LIBUI && LIBUI.sel) ? LIBUI.sel() : (c.sel || {});
      Object.assign(d, { prompt: c.prompt || "", negative: c.negative || "", fixed_id: s.fixed_id || null, character_ids: (s.character_ids || []).slice() });
    }
    return d;
  }
  function apply(p) {
    const d = p.data || {};
    if (!CFG.families[d.family]) return toast("이 프리셋의 모델을 찾을 수 없습니다");
    collect(); S.family = d.family; if (!S.per[d.family]) S.per[d.family] = defaultsFor(d.family);
    const c = S.per[d.family], F = CFG.families[d.family];
    if (F.variants[d.variant]) c.variant = d.variant;
    for (const k of ["steps", "cfg", "sampler", "scheduler", "size", "width", "height", "refStrength", "refEnd"]) if (d[k] !== undefined) c[k] = d[k];
    if (d.preset && F.presets[d.preset]) c.preset = d.preset;
    c.qualityPrefix = !!d.qualityPrefix; c.escapeParens = !!d.escapeParens;
    if (d.refGuide !== undefined && d.refGuide !== null) { c.refGuides = c.refGuides || {}; c.refGuides[c.variant] = d.refGuide; }
    if (Array.isArray(d.loras)) {
      const used = new Map(d.loras.filter((x) => x.on).map((x) => [x.file, x.weight]));
      c.loras = (c.loras || []).map((x) => (used.has(x.file) ? { ...x, on: true, weight: used.get(x.file) } : { ...x, on: false }));
      for (const [f, w] of used) if (!c.loras.some((x) => x.file === f)) c.loras.push({ file: f, weight: w, on: true });
    }
    S.regionSplit = d.regionSplit !== false; S.sceneBg = d.sceneBg || "";
    if (d.useSceneSize !== undefined && $("useSceneSize")) $("useSceneSize").checked = !!d.useSceneSize;
    if (d.withPrompt) {
      c.prompt = d.prompt || ""; c.negative = d.negative || "";
      const keep = (c.sel && c.sel.scene_ids) || [];
      c.sel = { fixed_id: d.fixed_id || null, character_ids: (d.character_ids || []).slice(), scene_id: keep[0] || null, scene_ids: keep };
    }
    S.presetId = p.id; saveLocal(); renderAll();
    if (window.LIBUI && LIBUI.renderAll) LIBUI.renderAll();
    toast(`프리셋 '${p.name}' 을(를) 불러왔습니다` + (d.withPrompt ? " (프롬프트·캐릭터 포함)" : ""));
  }
  function render() {
    const s = $("presetSel"); if (!s) return;
    const v = S.presetId || "";
    s.innerHTML = ""; s.add(new Option(list().length ? "세팅 프리셋 고르기…" : "저장한 프리셋 없음", ""));
    for (const p of list()) {
      const d = p.data || {}, F = CFG.families[d.family];
      const tag = F ? `${F.label || d.family}${F.variants[d.variant] ? " · " + (F.variants[d.variant].label || "").split(" — ")[0] : ""} · ${d.steps}스텝 · CFG ${d.cfg}` : "";
      s.add(new Option(`${p.name}${d.withPrompt ? " ✎" : ""}  —  ${tag}`, p.id));
    }
    s.value = list().some((p) => p.id === v) ? v : "";
    $("presetDel").disabled = $("presetOver").disabled = !s.value;
  }
  async function save(asNew) {
    const withPrompt = $("presetWithPrompt").checked;
    const curP = list().find((p) => p.id === $("presetSel").value);
    let name = curP && !asNew ? curP.name : await askText("프리셋 이름", curP && asNew ? curP.name + " 복사" : "");
    if (name == null) return; name = name.trim(); if (!name) return toast("이름을 입력하세요");
    if (curP && !asNew && !(await askConfirm(`'${curP.name}' 프리셋을 지금 설정으로 덮어쓸까요?`))) return;
    const r = await api("/api/library/upsert", { kind: "preset", item: { id: curP && !asNew ? curP.id : undefined, name, data: snapshot(withPrompt) } });
    if (window.LIBUI && LIBUI.reload) await LIBUI.reload(); else await LIBUI.init?.();
    S.presetId = r.id; saveLocal(); render(); toast(`프리셋 '${name}' 저장`);
  }
  async function del() {
    const p = list().find((x) => x.id === $("presetSel").value); if (!p) return;
    if (!(await askConfirm(`'${p.name}' 프리셋을 지울까요? (이미지·설정에는 영향 없음)`))) return;
    await api("/api/library/delete", { kind: "preset", id: p.id });
    if (window.LIBUI && LIBUI.reload) await LIBUI.reload();
    S.presetId = ""; saveLocal(); render(); toast("프리셋을 지웠습니다");
  }
  function bind() {
    $("presetSel").onchange = () => {
      const p = list().find((x) => x.id === $("presetSel").value);
      $("presetDel").disabled = $("presetOver").disabled = !p;
      if (p) apply(p); else { S.presetId = ""; saveLocal(); }
    };
    $("presetSave").onclick = () => save(true).catch((e) => toast("저장 실패: " + e.message));
    $("presetOver").onclick = () => save(false).catch((e) => toast("저장 실패: " + e.message));
    $("presetDel").onclick = () => del().catch((e) => toast("삭제 실패: " + e.message));
  }
  let tries = 0;
  (function boot() {
    if (typeof CFG !== "undefined" && CFG && window.LIBUI && LIBUI.lib && LIBUI.lib()) { bind(); render(); return; }
    if (tries++ < 100) setTimeout(boot, 200);
  })();
  return { render, apply, snapshot };
})();
