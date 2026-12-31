/* iyiCAM web: isolated groups of sheets, as the engine's core/scope.py says them (the rules the panels, the toolpath window,
 * nesting and Save G-code keep to).  An isolated group has its own layers and toolpaths (their `sheet_group`), and nothing
 * of the rest of the project is on its sheets; whatever changes a group goes through the engine (op `sheet_scope`). */

/** the isolated group a sheet is in ("" = the rest of the project) */
export const scopeOf = s => (s && s.isolated && s.group ? s.group : "");
export const isIsolated = (project, g) => !!g && project.sheets.some(s => s.group === g && s.isolated);
/** the sheets on the same side as `sheet` ("every sheet" for whatever is done from it) */
export function sheetsWith(project, sheet) {
  const side = scopeOf(sheet);
  return project.sheets.filter(s => (side ? s.group === side && s.isolated : !scopeOf(s)));
}
/** whether a layer is there on a sheet (Layer.applies) */
export function layerApplies(l, sheet) {
  if (!sheet) return true;
  if (sheet.isolated && sheet.group) return l.sheet_group === sheet.group || (Array.isArray(l.sheets) && l.sheets.includes(sheet.id));
  if (!Array.isArray(l.sheets) && !l.sheet_group) return true;
  return (Array.isArray(l.sheets) && l.sheets.includes(sheet.id)) || (!!l.sheet_group && sheet.group === l.sheet_group);
}
export const layersFor = (project, sheet) => project.layers.filter(l => layerApplies(l, sheet));
/** whether a toolpath belongs to the side of `sheet` */
export function toolpathOnSide(project, t, sheet) {
  const side = scopeOf(sheet);
  return side ? t.sheet_group === side : !isIsolated(project, t.sheet_group || "");
}
/** where a toolpath of other vectors than it had is calculated (the engine's core.tpvectors.place): `{sheet_group, sheets}` */
export function placeOf(project, t) {
  const ids = new Set(t.selection.vectors), g = t.sheet_group || "", as = { sheet_group: g, sheets: t.sheets ?? null };
  const holding = project.sheets.filter(s => s.vectors.some(v => ids.has(v.id)));
  if (!holding.length) return as;
  const side = isIsolated(project, g) ? g : "", here = holding.filter(s => scopeOf(s) === side);
  if (!here.length) return { sheet_group: scopeOf(holding[0]), sheets: null };
  const inside = as.sheets ? here.every(s => as.sheets.includes(s.id)) : !g || here.every(s => s.group === g);
  return inside ? as : { sheet_group: side, sheets: null };
}
/** the sheets a toolpath cuts on: those it is kept to that hold vectors of it (the engine's cam.job.sheets_for) */
export function cutSheets(project, t) {
  const sel = t.selection || {}, ids = new Set((sel.mode === "layers" ? sel.layers : sel.vectors) || []);
  const holds = s => s.vectors.some(v => ids.has(sel.mode === "layers" ? v.layer : v.id));
  if (!Array.isArray(t.sheets)) return project.sheets.filter(s => (t.sheet_group ? s.group === t.sheet_group : !scopeOf(s)) && holds(s));
  const base = project.sheets.filter(s => t.sheets.includes(s.id)), on = base.filter(holds);
  return on.length || (!base.length && sel.mode === "layers") ? on : project.sheets.filter(holds);
}
/** take a sheet away with the toolpaths that are its alone (as the engine's Project.remove_sheet); the ids of those that went */
export function removeSheet(project, id) {
  const gone = project.sheets.find(s => s.id === id), went = [];
  if (!gone) return went;
  const rest = project.sheets.filter(s => s !== gone);
  project.toolpaths = project.toolpaths.filter(t => {
    const sel = t.selection || {}, layers = sel.mode === "layers", ids = new Set((layers ? sel.layers : sel.vectors) || []);
    const has = s => s.vectors.some(v => ids.has(layers ? v.layer : v.id)), on = Array.isArray(t.sheets) ? t.sheets : null;
    if (layers && on && on.length === 1 && on[0] === id && !has(gone))        // (its parts moved before: it goes on cutting them there)
      t.sheets = rest.filter(s => scopeOf(s) === scopeOf(gone) && has(s)).map(s => s.id);
    else if (on) t.sheets = on.filter(i => i !== id);
    let goes;
    if (!layers && ids.size && rest.some(has)) goes = false;
    else if (!layers && ids.size && has(gone)) goes = true;
    else if (on) goes = on.includes(id) && !t.sheets.length;
    else goes = !!t.sheet_group && t.sheet_group === gone.group && !rest.some(s => s.group === gone.group);
    if (goes) went.push(t.id);
    return !goes;
  });
  project.sheets = rest;
  return went;
}
/** a new thickness for `sheet` (as the engine's cam.job.set_thickness). `which`: "same", the sheets of its side of the same old
 *  thickness too, "all" of its side, "this" only. A toolpath cut exactly as deep as the old thickness follows, when every sheet
 *  it cuts on changed */
export function setThickness(project, sheet, value, which = "this") {
  const m = project.material, thick = s => (s.thickness != null ? s.thickness : m.thickness), old = thick(sheet);
  const side = sheetsWith(project, sheet);
  const those = which === "all" ? side : which === "same" ? side.filter(s => Math.abs(thick(s) - old) < 1e-6) : [sheet];
  if (!those.includes(sheet)) those.push(sheet);
  if (Math.abs(old - value) > 1e-9) for (const t of project.toolpaths) {
    const d = t.params && t.params.cut_depth;
    if (typeof d !== "number" || t.params.through || Math.abs(d - old) > 1e-6) continue;
    const on = cutSheets(project, t);
    if (on.length && on.every(s => those.includes(s))) t.params.cut_depth = value;
  }
  for (const s of those) s.thickness = value;
  if (which !== "this" && Math.abs(m.thickness - old) < 1e-6) {
    for (const s of project.sheets) if (s.thickness == null) s.thickness = m.thickness;
    m.thickness = value;
  }
}
/** the groups that are not isolated (those one may choose from the rest of the project) */
export const openGroups = project => [...new Set(project.sheets.filter(s => s.group && !s.isolated).map(s => s.group))];
