/* The flows of the first round, end to end against the real engine: a toolpath from its window, G-code, simulation,
 * nesting, a command form, import, new project, layers and sheets, files of the agent.
 *   KEY=... NODE_PATH=$(npm root -g) node check_flows.js */
const { open, shot, loadFixture } = require("./lib");
const results = [];
const ok = (name, cond, extra = "") => { results.push(cond); console.log(cond ? "ok  " : "FAIL", name, extra); };
const SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 100 50"><rect x="5" y="5" width="40" height="30" fill="none" stroke="black"/><circle cx="70" cy="25" r="15" fill="none" stroke="black"/></svg>';

(async () => {
  const { browser, page, errors } = await open();
  // (a call that opens a window must not be awaited: it resolves when the window closes)
  const A = (fn, ...a) => page.evaluate(([fn, a]) => { window.__iyicam.A[fn](...a); }, [fn, a]);
  const doc = () => page.evaluate(() => { const d = window.__iyicam.app.cur; return { name: d.name, n: d.sheet.vectors.length, tps: d.project.toolpaths.map(t => t.name), sheets: d.project.sheets.length, layers: d.project.layers.length,
    results: d.results ? d.results.results.length : 0, stale: d.stale, sel: d.selection.length, w: d.sheet.width, sim: !!d.sim, docs: window.__iyicam.app.docs.length, dirty: d.dirty }; });
  const waitIdle = () => page.waitForFunction(() => !window.__iyicam.app.busy, null, { timeout: 120000 });

  // -- import an SVG into the open project through the File menu
  await page.evaluate(() => window.__iyicam.A.runItem("file.import_vectors"));
  await page.waitForSelector(".dlg"); // (no agent chooser when the agent offers only this computer? it asks)
  const chooser = await page.locator(".dlg button:has-text('This device')").count();
  if (chooser) { const [fc] = await Promise.all([page.waitForEvent("filechooser"), page.click(".dlg button:has-text('This device')")]); await fc.setFiles({ name: "shapes.svg", mimeType: "image/svg+xml", buffer: Buffer.from(SVG) }); }
  await page.waitForFunction(() => window.__iyicam.app.cur.sheet.vectors.length > 0, null, { timeout: 60000 });
  let d = await doc();
  ok("Import Vectors reads an SVG", d.n >= 2 && d.sel >= 2, `${d.n} vectors, ${d.sel} selected`);
  // -- a command form: Offset
  await A("runItem", "vectors.edit.offset"); await page.waitForSelector(".dlg"); await shot(page, "flow_offset");
  await page.click(".dlg .btn.primary"); await waitIdle(); await page.waitForTimeout(300);
  d = await doc(); ok("a command runs from its form (Offset)", d.n >= 2);
  await A("undo");
  // -- a toolpath from its window
  await page.evaluate(() => { const { app, A } = window.__iyicam; A.select(app.cur.sheet.vectors.map(v => v.id)); });
  await A("newToolpath", "profile");
  await page.waitForSelector(".dlg"); await page.click(".dlg .btn.primary:has-text('Select')"); await page.waitForSelector(".tpwin");
  await shot(page, "flow_tp_window");
  await page.click(".tpwin .btn.primary"); await waitIdle(); await page.waitForTimeout(500);
  d = await doc(); ok("Calculate in the toolpath window adds a toolpath and its result", d.tps.length === 1 && d.results === 1 && !d.stale, JSON.stringify(d.tps));
  await shot(page, "flow_after_toolpath");
  // -- edit it, change the name, keep the original
  await page.evaluate(() => { const d = window.__iyicam.app.cur; window.__iyicam.A.editToolpath(d.project.toolpaths[0].id); });
  await page.waitForSelector(".tpwin"); await page.fill(".tpwin .tp-top input[type=text]", "Outline"); await page.click(".tpwin .btn.primary"); await waitIdle(); await page.waitForTimeout(400);
  d = await doc(); ok("editing a toolpath renames it", d.tps[0] === "Outline", JSON.stringify(d.tps));
  // -- simulate
  await A("simulate"); await waitIdle(); await page.waitForTimeout(500);
  d = await doc(); ok("Simulate gives a picture of the cut", d.sim); await shot(page, "flow_sim");
  // -- G-code downloaded
  await page.evaluate(() => window.__iyicam.A.runItem("file.save_g_code")); await page.waitForSelector(".dlg"); await shot(page, "flow_gcode");
  const dl = page.waitForEvent("download", { timeout: 60000 });
  await page.click(".dlg .btn.primary");
  await page.waitForSelector(".dlg .choose", { timeout: 60000 });          // (where to: this device or the agent)
  await page.click(".dlg button:has-text('Download to this device')");
  const download = await dl; const path = await download.path();
  const text = require("fs").readFileSync(path, "utf8");
  ok("Save G-code downloads a file with G-code", /G0|G1|M3/.test(text), download.suggestedFilename());
  // -- nesting
  await page.evaluate(() => { const { app, A } = window.__iyicam; A.select([]); });
  await A("nest"); await page.waitForSelector(".nestdlg"); await page.click(".nestdlg .btn.primary:has-text('Nest')");
  await page.waitForSelector(".dlg .report", { timeout: 120000 }); await shot(page, "flow_nest_report"); await page.click(".dlg .btn.primary"); await waitIdle();
  d = await doc(); ok("Nest Parts nests", d.n >= 2);
  // -- layers and sheets
  await page.evaluate(() => window.__iyicam.A.layerOps.add()); d = await doc(); ok("a layer is added", d.layers === 2);
  await page.evaluate(() => window.__iyicam.A.sheetOps.add()); d = await doc(); ok("a sheet is added and opened", d.sheets === 2 && d.n === 0);
  await page.keyboard.press("Control+z"); await page.keyboard.press("Control+z"); d = await doc(); ok("undo takes them back", d.sheets === 1 && d.layers === 1);
  // -- a deleted sheet takes the toolpath kept to it off the project's sheets; one whose parts were moved before goes on there
  const del = await page.evaluate(async () => {
    const { app, A } = window.__iyicam, d = app.cur, keep = JSON.stringify(d.project), at = d.sheetId, L = d.project.layers[0].id;
    A.sheetOps.add(); const second = d.sheetId; d.sheet.vectors = [];
    d.project.sheets[0].vectors = [{ id: "a", layer: L, contours: [] }];
    const tp = sheets => ({ id: "t", name: "t", op: "profile", params: {}, enabled: true, sheets, selection: { mode: "layers", layers: [L], vectors: [] }, tool: {} });
    d.project.toolpaths = [tp([second])]; await A.sheetOps.remove();
    const follows = d.project.toolpaths[0].sheets.join() === at;
    A.sheetOps.add(); d.project.toolpaths = [tp([d.sheetId])]; d.sheet.vectors = [{ id: "b", layer: L, contours: [] }];
    const p = A.sheetOps.remove(); await new Promise(r => setTimeout(r, 300)); [...document.querySelectorAll(".dlg button")].find(b => b.textContent.includes("Delete")).click(); await p;
    const gone = d.project.toolpaths[0].sheets.length === 0;
    d.project = JSON.parse(keep); d.sheetId = at; return { follows, gone };
  });
  ok("a deleted sheet takes its toolpath along", del.gone); ok("a toolpath whose parts were moved goes on there", del.follows);
  // -- the Toolpaths panel: moving, Shift and Delete keep to the toolpaths it lists (those of the sheet shown)
  const lst = await page.evaluate(async () => {
    const { app, A } = window.__iyicam, d = app.cur, keep = JSON.stringify(d.project), S1 = d.sheetId, L = d.project.layers[0].id, wait = ms => new Promise(r => setTimeout(r, ms));
    const vec = id => ({ id, layer: L, name: "", contours: [] });
    d.sheet.vectors = [vec("va")]; A.sheetOps.add(); const S2 = d.sheetId; d.sheet.vectors = [vec("vb")]; A.sheetOps.open(S1);
    const tp = (id, s, v) => ({ id, name: id, op: "profile", group: "", params: {}, enabled: true, sheets: [s], selection: { mode: "vectors", layers: [], vectors: [v] }, tool: { name: "T" } });
    d.edit("x", p => { p.toolpaths = [tp("a1", S1, "va"), tp("b1", S2, "vb"), tp("a2", S1, "va"), tp("b2", S2, "vb")]; }); await wait(2500);
    const row = id => [...document.querySelectorAll(".toolpaths .trow")].find(r => r.dataset.id === id), names = () => d.project.toolpaths.map(t => t.id).join(" ");
    const press = async t => { document.querySelector(`.toolpaths .btnrow [title="${t}"]`).click(); await wait(2500); };
    row("a2").click(); await press("Move up"); const up = names(); await press("Move down");
    row("a1").click(); row("a2").dispatchEvent(new MouseEvent("click", { bubbles: true, shiftKey: true })); const shift = d.toolpathSelection.join(" ");
    d.toolpathSelection = ["a1", "b1"]; await press("Delete"); const left = names();
    d.project = JSON.parse(keep); d.sheetId = S1; d.toolpathSelection = []; return { up, shift, left };
  });
  ok("a toolpath moves past the next one listed", lst.up === "a2 a1 b1 b2", lst.up); ok("Shift takes only what is listed", lst.shift === "a1 a2", lst.shift);
  ok("Delete leaves the toolpaths of other sheets", lst.left === "a2 b1 b2", lst.left);
  // -- the Layers panel of an isolated sheet: its own layers, their order, never without one
  const lay = await page.evaluate(async () => {
    const { app, A } = window.__iyicam, d = app.cur, keep = JSON.stringify(d.project), S1 = d.sheetId, was = d.layerId;
    const mk = (id, g) => ({ id, name: id, color: "#000000", visible: true, locked: false, ...(g ? { sheet_group: g } : {}) }), names = () => d.project.layers.map(l => l.id).join(" ");
    d.edit("x", p => { p.layers = [mk("p1"), mk("a", "G"), mk("p2"), mk("b", "G")]; for (const s of p.sheets) s.vectors = []; p.toolpaths = []; });
    A.sheetOps.add(); d.sheet.group = "G"; d.sheet.isolated = true; d.layerId = "b";
    A.layerOps.move("b", -1); const moved = names();
    await A.layerOps.remove("b"); const next = d.layerId; await A.layerOps.remove("a"); const left = names();
    d.project = JSON.parse(keep); d.sheetId = S1; d.layerId = was; return { moved, next, left };
  });
  ok("a layer moves past the next one shown", lay.moved === "p1 b a p2", lay.moved); ok("then the current layer is one of the sheet", lay.next === "a", lay.next);
  ok("the last layer of a sheet stays", lay.left === "p1 a p2", lay.left);
  // -- new project
  await A("runItem", "file.new"); await page.waitForSelector(".dlg");
  await page.click(".dlg .btn.primary"); await waitIdle(); await page.waitForTimeout(300);
  d = await doc(); ok("New makes a new tab", d.docs === 2, d.name);
  // -- files of the agent: open the demo project through the file browser
  await page.evaluate(() => window.__iyicam.A.runItem("file.open")); await page.waitForSelector(".dlg");
  const hasAgent = await page.locator(".dlg button:has-text('this computer'), .dlg .choose .btn.big").count();
  ok("Open offers the device and the workshop PC", hasAgent >= 2, String(hasAgent));
  await page.click(".dlg .choose .btn.big >> nth=1"); await page.waitForSelector(".filebrowser .fb-row"); await shot(page, "flow_browser");
  await page.click(".fb-row >> nth=0"); await page.click(".fb-row:has-text('jobs')"); await page.waitForSelector(".fb-row:has-text('demo.icam')");
  await page.dblclick(".fb-row:has-text('demo.icam')"); await waitIdle();
  await page.waitForFunction(() => window.__iyicam.app.docs.length === 3, null, { timeout: 60000 });
  d = await doc(); ok("a project of the agent opens", d.n === 19 && d.name === "demo", `${d.name} ${d.n}`);
  // -- save to the agent
  await page.evaluate(() => window.__iyicam.A.runItem("file.save_as")); await page.waitForSelector(".dlg");
  await page.click(".dlg .choose .btn.big >> nth=1"); await page.waitForSelector(".filebrowser .fb-row"); await page.click(".fb-row >> nth=0"); await page.click(".fb-row:has-text('jobs')"); await page.waitForSelector(".fb-row:has-text('demo.icam')");
  await page.fill(".filebrowser input[type=text]", "copy.icam"); await page.click(".dlg .btn.primary");
  const replace = page.locator(".dlg .btn.primary:has-text('Replace')");          // (the file is there from an earlier run)
  await Promise.race([replace.waitFor({ timeout: 4000 }).then(() => replace.click()).catch(() => {}), waitIdle()]);
  await waitIdle(); await page.waitForTimeout(500);
  d = await doc(); ok("Save As writes to the agent and clears the dirty mark", !d.dirty);
  // -- the drawing is not locked while the engine works: what is changed meanwhile is not lost
  const meanwhile = await page.evaluate(async () => {
    const { app, A } = window.__iyicam, out = {}, wait = ms => new Promise(r => setTimeout(r, ms));
    const { mergeProjects } = await import("./ui/state.js");
    const call = app.engine.call;
    let gate = null;
    app.engine.call = async function (...a) { const r = await call.apply(this, a); if (gate) await gate; return r; };
    const during = async (work, change) => { let open; gate = new Promise(r => { open = r; }); const w = work(); await wait(50); change(); open(); gate = null; await w; };
    const d = app.cur, box = JSON.parse(JSON.stringify(d.sheet.vectors.find(v => v.contours.length).contours));
    const defaults = id => Object.fromEntries(app.schema.commands.find(c => c.id === id).params.map(p => [p.name, p.default]));
    A.addContours(box, "One", false); const one = d.sheet.vectors.at(-1).id;
    A.addContours(box, "Two", true); const two = d.sheet.vectors.at(-1).id, n = d.sheet.vectors.length;
    let mine;
    await during(() => A.runCommand("edit.offset", defaults("edit.offset")), () => { A.addContours(box, "Mine", false); mine = d.sheet.vectors.at(-1).id; A.select([one]); A.deleteSelection(); });
    const now = d.sheet.vectors.map(v => v.id);
    out.command = now.includes(mine) && !now.includes(one) && now.includes(two) && now.length === n + 1 && d.undoLabel().startsWith("Offset");
    A.undo(); out.undo = d.sheet.vectors.length === n && d.sheet.vectors.some(v => v.id === mine);
    d.stale = true;
    await A.recalc(); out.fresh = !d.stale;
    if (d.project.toolpaths.length) { await during(() => A.recalc(), () => A.addContours(box, "Later", false)); out.stale = d.stale; } else out.stale = "no toolpath";
    out.watches = d.watches.size;
    app.engine.call = call;
    // the merge itself: a part moved to another sheet by the answer, changed, deleted and added by the person
    const V = (id, x) => ({ id, x }), P = (a, b, tps = []) => ({ name: "p", sheets: [{ id: "s1", vectors: a }, { id: "s2", vectors: b }], toolpaths: tps });
    const m = mergeProjects(P([V("a", 0), V("b", 0), V("c", 0)], [], [{ id: "t", name: "T", depth: 1 }]),
      P([V("a", 5), V("c", 0), V("n", 0)], [], [{ id: "t", name: "Mine", depth: 1 }]),
      P([V("c", 9)], [V("a", 1), V("b", 1)], [{ id: "t", name: "T", depth: 2 }]));
    out.merge = JSON.stringify(m) === JSON.stringify(P([V("c", 9), V("n", 0)], [V("a", 1)], [{ id: "t", name: "Mine", depth: 2 }])) || JSON.stringify(m);
    return out;
  });
  ok("a drawing changed while a command runs keeps the change", meanwhile.command === true && meanwhile.undo === true, JSON.stringify(meanwhile));
  ok("toolpaths are out of date when the drawing changed while they were calculated", meanwhile.fresh === true && meanwhile.stale === true && meanwhile.watches === 0, JSON.stringify(meanwhile));
  ok("the answer and the changes of the person are put together", meanwhile.merge === true, String(meanwhile.merge));
  // -- a locked layer is not changed; a part cut out and pasted on another sheet keeps its toolpath
  const kept = await page.evaluate(async () => {
    const { app, A } = window.__iyicam, out = {}, d = app.cur, same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    const v = d.sheet.vectors.find(x => x.contours.length), layer = d.project.layers.find(l => l.id === v.layer);
    A.setTool("select");
    layer.locked = true;
    A.select([v.id]);
    const was = JSON.stringify(d.project);
    A.deleteSelection(); A.moveSelection(5, 5); A.nudge(1, 0, {}); await A.transformSelection([1, 0, 0, 1, 3, 3], "Move"); A.cutSelection(); await A.runCommand("xform.rot180", {});
    out.locked = JSON.stringify(d.project) === was;
    layer.locked = false;
    const from = d.sheetId, t = { ...JSON.parse(JSON.stringify(d.project.toolpaths[0])), id: "tkept", sheets: [from], selection: { mode: "vectors", vectors: [v.id], layers: [] } };
    d.project.toolpaths.push(t);
    const b = { ...JSON.parse(JSON.stringify(d.sheet)), id: "sheetb", name: "B", vectors: [] };
    d.project.sheets.push(b);
    A.select([v.id]); A.cutSelection(); d.sheetId = "sheetb"; A.paste();
    out.moved = same(d.sheet.vectors.map(x => x.id), [v.id]) && same(d.project.toolpaths.find(x => x.id === "tkept").sheets, [from, "sheetb"]);
    A.paste(); out.copy = new Set(d.sheet.vectors.map(x => x.id)).size === 2;
    return out;
  });
  ok("vectors on a locked layer stay as they are", kept.locked === true, JSON.stringify(kept));
  ok("a part cut out and pasted on another sheet keeps its toolpath", kept.moved === true && kept.copy === true, JSON.stringify(kept));
  console.log(errors.join("\n") || "no page errors");
  ok("no page errors", errors.length === 0);
  await browser.close();
  process.exit(results.every(Boolean) ? 0 : 1);
})().catch(e => { console.error(e); process.exit(2); });
