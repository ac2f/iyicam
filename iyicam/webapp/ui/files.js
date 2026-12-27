/* iyiCAM web: files of this device (a picker, a download) and files of the workshop PC (the agent, through the files API
 * behind a file browser).  Without an agent only the device is offered. */
import { h, fill } from "./dom.js";
import { dialog, confirmBox, alertBox } from "./dialog.js";
import { files as filesApi } from "./engine.js";
import { icon } from "./icons.js";

/** bytes to a base64 string and back (the engine's way of carrying bytes) */
export function toB64(bytes) {
  let s = "";
  const CH = 0x8000;
  for (let i = 0; i < bytes.length; i += CH) s += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
  return btoa(s);
}
export function fromB64(b64) {
  const s = atob(b64), out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out;
}
export const textBytes = t => new TextEncoder().encode(t);

let agentStatus = null;
/** `{agent: {name} | null, roots, server}`: whether there is a workshop PC to browse.  `server`: a server that shares
 *  files answered and the person is signed in to it, so a missing agent is worth saying (it is not running, or not
 *  connected) rather than offering this device alone without a word. */
export async function agent(refresh = false) {
  if (agentStatus && !refresh) return agentStatus;
  const F = await filesApi();
  if (!F) return (agentStatus = { agent: null, roots: [], server: false });
  try {
    const st = await F.status();
    agentStatus = { agent: st.agent && st.agent.connected !== false ? st.agent : (st.roots && st.roots.length ? { name: "this computer" } : null),
      roots: st.roots || [], server: !!st.signed_in };
  } catch { agentStatus = { agent: null, roots: [], server: false }; }
  return agentStatus;
}

const OFFLINE = "The workshop PC is not connected. Start the agent there (iyiCAM: Edit > Server and Agent > Start, or tick \"Start when I sign in to Windows\"), then try again.";

/** The choice between this device and the workshop PC.  Without an agent the workshop PC button says so and asks the
 *  server again when pressed (the agent may have come since).  Resolves "device", "agent" or undefined. */
function chooseWhere(title, st, deviceButton, agentLabel) {
  const note = h("p", { class: "dlg-text choose-note", hidden: !!st.agent }, OFFLINE);
  const label = h("span", null, st.agent ? agentLabel(st.agent) : "Workshop PC (not connected)");
  const agentBtn = h("button", { class: "btn big" + (st.agent ? "" : " off"), onclick: async () => {
    if (!st.agent) {
      agentBtn.disabled = true;
      const now = await agent(true);
      agentBtn.disabled = false;
      if (!now.agent) { note.hidden = false; return; }
      st.agent = now.agent;
      label.textContent = agentLabel(now.agent);
    }
    dlg.close("agent");
  } }, icon("folder", 18), " ", label);
  const dlg = dialog({ title, width: 380, body: h("div", { class: "choose" }, deviceButton(() => dlg), agentBtn, note),
    buttons: [{ label: "Cancel", value: undefined }] });
  return dlg;
}

// ------------------------------------------------------------------------------------------ this device
/** an iPhone or iPad (iPadOS says it is a Mac, but a Mac has no touch screen) */
export const isIOS = (nav = navigator) => /iPhone|iPad|iPod/.test(nav.userAgent || "") ||
  (/Macintosh/.test(nav.userAgent || "") && (nav.maxTouchPoints || 0) > 1);

// The kinds of file iOS knows by their extension.  Given any other one (.cdr, .plt, .icam, .nc ...) its picker greys
// those files out and they cannot be chosen, so there it is given no list at all and the file is checked after.
const IOS_KNOWN = new Set(["png", "jpg", "jpeg", "gif", "bmp", "tif", "tiff", "webp", "heic", "pdf", "svg", "txt", "json"]);

/** the `accept` of the file input on this device: none on iOS when it names a kind iOS does not know */
export function pickerAccept(accept, ios = isIOS()) {
  if (!ios || !accept) return accept;
  const exts = accept.split(",").map(a => a.trim().toLowerCase()).filter(a => a.startsWith("."));
  return exts.every(e => IOS_KNOWN.has(e.slice(1))) ? accept : "";
}

/** whether a file name is one of `accept` (".dxf,.plt,image/*"; empty: any) */
export function accepted(name, accept) {
  if (!accept) return true;
  const ext = "." + (String(name).includes(".") ? String(name).split(".").pop().toLowerCase() : "");
  const items = accept.split(",").map(a => a.trim().toLowerCase()).filter(Boolean);
  return items.some(a => a === ext || (a === "image/*" && /^\.(png|jpe?g|gif|bmp|tiff?|webp|heic)$/.test(ext)));
}

/** pick files of this device: `[{name, bytes}]` (empty when cancelled).  A file of a kind that is not in `accept`
 *  (possible on iOS, which is given no list) is refused with a word, not opened. */
export function pickDeviceFiles(accept = "", multiple = false) {
  return new Promise(resolve => {
    const inp = h("input", { type: "file", accept: pickerAccept(accept), multiple, style: { display: "none" } });
    inp.addEventListener("change", async () => {
      const out = [], bad = [];
      for (const f of inp.files) {
        if (!accepted(f.name, accept)) { bad.push(f.name); continue; }
        out.push({ name: f.name, bytes: new Uint8Array(await f.arrayBuffer()) });
      }
      inp.remove();
      if (bad.length) {
        const kinds = accept.split(",").map(a => a.trim()).filter(a => a.startsWith(".")).map(a => a.slice(1).toUpperCase());
        await alertBox(`${bad.join(", ")}: this kind of file cannot be opened here.` + (kinds.length ? ` It can open: ${kinds.join(", ")}.` : ""));
      }
      resolve(out);
    });
    inp.addEventListener("cancel", () => { inp.remove(); resolve([]); });
    document.body.append(inp);
    inp.click();
  });
}
export function download(name, data, mime = "application/octet-stream") {
  const blob = new Blob([data], { type: mime });
  const a = h("a", { href: URL.createObjectURL(blob), download: name, style: { display: "none" } });
  document.body.append(a); a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
}
/** a real Save (the same file again) where the browser allows it; returns the handle, or null (a download was made) */
export async function saveOnDevice(name, data, mime, handle) {
  if (window.showSaveFilePicker) {
    try {
      handle = handle || await window.showSaveFilePicker({ suggestedName: name, types: [{ description: name.split(".").pop().toUpperCase(), accept: { [mime]: ["." + name.split(".").pop()] } }] });
      const w = await handle.createWritable(); await w.write(data); await w.close();
      return handle;
    } catch (e) { if (e && e.name === "AbortError") throw e; }
  }
  download(name, data, mime);
  return null;
}

// ------------------------------------------------------------------------------------------ the workshop PC
const base = p => String(p).split(/[\\/]/).pop();
const joinPath = (dir, name) => (dir ? dir.replace(/[\\/]+$/, "") + (dir.includes("\\") && !dir.includes("/") ? "\\" : "/") + name : name);
const extOf = n => (n.includes(".") ? n.split(".").pop().toLowerCase() : "");

// the kinds of file the type filter offers (each only with the extensions the dialog shows)
const KINDS = [
  ["Projects", ["icam"]],
  ["Drawings", ["dxf", "svg", "plt", "hpgl", "hpg", "cdr"]],
  ["Images", ["png", "jpg", "jpeg", "bmp", "gif", "tif", "tiff", "webp"]],
  ["G-code", ["nc", "tap", "ngc", "cnc", "gcode", "mpf", "txt", "cam", "eia", "anc", "iso", "tp", "fan", "h", "m", "pgm", "u00"]],
];
const SORT_KEY = "iyicam.files.sort";
const SORTS = ["name", "type", "mtime", "size"];
const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/** letters as the search compares them: any case, Turkish i and dotted letters alike (as the agent does) */
export const foldName = s => String(s).toLocaleLowerCase("tr").normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/ı/g, "i");

/** whether a name matches what was typed: every word somewhere in it, or the whole name with * and ? */
export function nameMatcher(query) {
  const q = foldName(query.trim());
  if (!q) return () => true;
  if (/[*?]/.test(q)) {
    const re = new RegExp("^" + q.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\?/g, ".") + "$");
    return name => re.test(foldName(name));
  }
  const words = q.split(/\s+/);
  return name => { const n = foldName(name); return words.every(w => n.includes(w)); };
}

/** folders first, then files; both in the order asked (`by`: name, type, mtime, size; folders have no type or size, so
 *  those keep them in the order of their names) */
export function sortEntries(items, { by = "name", desc = false } = {}) {
  const d = desc ? -1 : 1;
  const key = (a, b) => {
    if (by === "mtime") return (a.mtime || 0) - (b.mtime || 0);
    if (a.dir) return 0;
    if (by === "size") return (a.size || 0) - (b.size || 0);
    if (by === "type") return collator.compare(extOf(a.name), extOf(b.name));
    return 0;
  };
  const cmp = (a, b) => (key(a, b) || collator.compare(a.name, b.name)) * d;
  return [...items.filter(i => i.dir).sort(cmp), ...items.filter(i => !i.dir).sort(cmp)];
}

function loadSort() {
  try {
    const s = JSON.parse(localStorage.getItem(SORT_KEY) || "null");
    if (s && SORTS.includes(s.by)) return { by: s.by, desc: !!s.desc };
  } catch { /* no storage here */ }
  return { by: "name", desc: false };
}
function saveSort(s) { try { localStorage.setItem(SORT_KEY, JSON.stringify(s)); } catch { /* no storage here */ } }

const fmtSize = n => (n > 1e6 ? (n / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " kB");
function fmtDate(sec) {
  if (!sec) return "";
  const d = new Date(sec * 1000), now = new Date();
  const opt = d.getFullYear() === now.getFullYear() ? { day: "2-digit", month: "short" } : { day: "2-digit", month: "short", year: "numeric" };
  return d.toLocaleDateString(undefined, opt) + " " + d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}
const parentOf = p => (p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "");

/** a file browser on the roots of the agent.  `mode`: "open" resolves `{path, name}`, "save" resolves `{path}`
 *  (the folder and the name typed), "folder" resolves `{path}` of the folder.  `exts`: the extensions shown (all when empty).
 *  The names can be filtered as they are typed, searched for in every folder below (Enter), sorted by a click on a
 *  column, and narrowed to one kind of file. */
export async function browse({ mode = "open", title = "Workshop PC", exts = [], name = "", ext = "" }) {
  const F = await filesApi();
  let cwd = "", items = [], found = null, chosen = null, busy = 0;
  let sort = loadSort();
  const allowed = e => !exts.length || exts.includes(e);
  const list = h("div", { class: "fb-list", role: "listbox" });
  const crumbs = h("div", { class: "fb-path" });
  const head = h("div", { class: "fb-head" });
  const nameInp = h("input", { type: "text", value: name, placeholder: "File name", autofocus: mode === "save" });
  const searchInp = h("input", { type: "search", class: "fb-search", placeholder: "Search", "aria-label": "Search" });
  const kindSel = h("select", { class: "fb-kind", "aria-label": "Kind of file" });
  const msg = h("div", { class: "fb-msg" });
  const note = h("div", { class: "fb-note" });

  /** the extensions the kind filter lets through (null: every one the dialog shows) */
  function kindExts() {
    const v = kindSel.value;
    if (v.startsWith("k:")) return (KINDS.find(k => k[0] === v.slice(2)) || [0, []])[1].filter(allowed);
    if (v.startsWith("e:")) return [v.slice(2)];
    return null;
  }
  function fillKinds() {
    const keep = kindSel.value;
    const present = new Set([...items, ...(found ? found.entries : [])].filter(i => !i.dir).map(i => extOf(i.name)).filter(e => e && allowed(e)));
    const opts = [h("option", { value: "" }, exts.length ? "All shown kinds" : "All kinds")];
    for (const [label, list] of KINDS) {
      const these = list.filter(allowed);
      if (these.length && (these.length > 1 || !exts.length)) opts.push(h("option", { value: "k:" + label }, `${label} (${these.slice(0, 4).join(", ")}${these.length > 4 ? ", …" : ""})`));
    }
    const each = [...new Set([...present, ...(keep.startsWith("e:") ? [keep.slice(2)] : [])])].sort();
    if (each.length) opts.push(h("optgroup", { label: "Extension" }, each.map(e => h("option", { value: "e:" + e }, "." + e))));
    fill(kindSel, opts);
    kindSel.value = [...kindSel.options].some(o => o.value === keep) ? keep : "";
  }

  function shown() {
    const ke = kindExts();
    const typed = nameMatcher(searchInp.value);
    const src = found ? found.entries : items;
    return src.filter(i => (i.dir || (allowed(extOf(i.name)) && (!ke || ke.includes(extOf(i.name))))) && (found || typed(i.name)));
  }
  function header() {
    const col = (by, label, cls) => h("button", { type: "button", class: "fb-col " + cls + (sort.by === by ? " on" : ""), "aria-sort": sort.by === by ? (sort.desc ? "descending" : "ascending") : null,
      title: "Sort by " + label.toLowerCase(), onclick: () => { sort = { by, desc: sort.by === by ? !sort.desc : by === "mtime" || by === "size" }; saveSort(sort); render(); } },
      label, sort.by === by ? h("span", { class: "fb-arrow" }, sort.desc ? "▼" : "▲") : null);
    fill(head, col("name", "Name", "n"), col("type", "Type", "t"), col("mtime", "Modified", "d"), col("size", "Size", "s"));
  }
  function render() {
    header();
    const rows = sortEntries(shown(), sort);
    const up = !found && cwd ? row({ name: "..", dir: true, up: true }, () => open(parentOf(cwd))) : null;
    fill(list, up, rows.filter(i => i.dir || mode !== "folder").map(i => row(i, i.dir
      ? () => open(i.path)
      : () => pick(i), i.dir ? null : () => { if (!chosen || chosen.path !== i.path) return; searchInp.blur(); dlg.buttons.find(b => b.primary).el.click(); })),
    !rows.length ? h("div", { class: "fb-empty" }, found ? "Nothing found" + (found.partial ? " (not every folder was looked in)" : "") : searchInp.value.trim() || kindSel.value ? "Nothing matches here. Press Enter to search the folders inside." : "(empty)") : null);
    if (found) fill(note, `${found.entries.length}${found.partial ? "+" : ""} found ${cwd ? "in " + cwd : "in every shared folder"}`,
      found.from === "cache" ? " (from the folders already known: the workshop PC did not search)" : found.partial ? " (the search stopped before it looked in every folder)" : "",
      " · ", h("a", { href: "#", onclick: e => { e.preventDefault(); clearSearch(); } }, "Back to the folder"));
    else fill(note, items.length && rows.length !== items.filter(i => i.dir || allowed(extOf(i.name))).length ? `${rows.length} of ${items.length} shown` : "");
    mark();
  }
  function row(i, onclick, ondbl) {
    const where = found && !i.up ? parentOf(i.path) : "";
    // (one click opens a folder: the second click of a double click lands on the list of that folder, and must do nothing there)
    const click = e => { if (e.detail < 2) onclick(); };
    return h("div", { class: "fb-row", role: "option", dataset: { path: i.path || "", name: i.name }, title: i.path || "", onclick: click, ondblclick: ondbl },
      h("span", { class: "n" }, icon(i.dir ? "folder" : "file", 16), h("span", { class: "nm" }, i.name, where ? h("small", { class: "w" }, where) : null)),
      h("span", { class: "t" }, i.dir || i.up ? "" : extOf(i.name).toUpperCase()),
      h("span", { class: "d" }, i.up ? "" : fmtDate(i.mtime)),
      h("span", { class: "s" }, i.dir || i.size == null ? "" : fmtSize(i.size)));
  }
  function pick(f) {
    chosen = f;
    if (mode === "save") {
      nameInp.value = f.name;
      if (found && parentOf(f.path) !== cwd) { const p = f.path; open(parentOf(p)).then(() => { chosen = items.find(i => i.path === p) || null; mark(); }); return; }
    }
    mark();
  }
  function mark() { for (const r of list.children) r.classList.toggle("on", !!chosen && r.dataset.path === chosen.path); }
  function crumbsFor(path) {
    const parts = path ? path.split("/") : [];
    const out = [h("a", { href: "#", onclick: e => { e.preventDefault(); open(""); } }, "Folders")];
    parts.forEach((p, k) => { out.push(" / ", h("a", { href: "#", onclick: e => { e.preventDefault(); open(parts.slice(0, k + 1).join("/")); } }, p)); });
    return out;
  }
  async function open(path) {
    const my = ++busy;
    fill(msg, ""); fill(note, "Loading…");
    try {
      const got = await F.list(path);
      if (my !== busy) return;
      items = got; cwd = path; found = null; chosen = null;
      searchInp.value = "";
      searchInp.placeholder = path ? "Search in " + base(path) : "Search every shared folder";
      fill(crumbs, crumbsFor(path));
      fillKinds(); render();
    } catch (e) { if (my === busy) { fill(note, ""); fill(msg, "Cannot list this folder: " + (e.message || e)); } }
  }
  async function search() {
    const q = searchInp.value.trim(), ke = kindExts() || (exts.length ? exts : null);
    if (!q && !kindSel.value) { searchInp.focus(); return; }
    const my = ++busy;
    fill(msg, ""); fill(note, h("span", { class: "fb-busy" }, "Searching " + (cwd ? base(cwd) : "every shared folder") + "…"));
    try {
      const r = await F.search(cwd, q, { exts: ke || [] });
      if (my !== busy) return;
      found = { ...r, entries: r.entries.filter(i => (mode === "folder" ? i.dir : i.dir || allowed(extOf(i.name)))) };
      chosen = null;
      fillKinds(); render();
    } catch (e) { if (my === busy) { fill(note, ""); fill(msg, "Cannot search: " + (e.message || e)); } }
  }
  function clearSearch() { found = null; searchInp.value = ""; render(); }

  searchInp.addEventListener("input", () => { if (found && !searchInp.value.trim()) found = null; if (!found) render(); });
  kindSel.addEventListener("change", () => { if (found) search(); else render(); });
  const tools = h("div", { class: "fb-tools" },
    h("div", { class: "fb-find" }, searchInp, h("button", { type: "button", class: "btn small", title: "Search the folders inside too (Enter)", onclick: search }, icon("search", 16))),
    kindSel);
  const body = h("div", { class: "filebrowser" }, crumbs, tools, h("div", { class: "fb-table" }, head, list), note,
    mode === "save" ? h("label", { class: "row" }, h("span", { class: "lab" }, "Name"), nameInp) : null, msg);
  const dlg = dialog({ title, body, width: 680, className: "fb-dlg",
    onEscape: () => { if (document.activeElement === searchInp && (searchInp.value || found)) { clearSearch(); return false; } },
    buttons: [{ label: "Cancel", value: undefined },
      { label: mode === "save" ? "Save here" : mode === "folder" ? "Choose this folder" : "Open", primary: true, value: "ok",
        onclick: async () => {
          if (document.activeElement === searchInp) { search(); return false; }        // (Enter in the search box searches)
          if (mode === "open" && !chosen) return false;
          if (mode === "save") {
            let n = nameInp.value.trim();
            if (!n) return false;
            if (ext && extOf(n) !== ext) n += "." + ext;
            if (!cwd) { fill(msg, "Open a folder first."); return false; }
            nameInp.value = n;
          }
        } }] });
  open("");
  const r = await dlg.done;
  if (r !== "ok") return null;
  if (mode === "open") return { path: chosen.path, name: chosen.name };
  if (mode === "folder") return { path: cwd };
  return { path: joinPath(cwd, nameInp.value.trim()), name: nameInp.value.trim(), dir: cwd };
}

/** Where to open a file from: "This device" or the workshop PC.  Resolves `{name, bytes, path?}` or null. */
export async function openFile({ title = "Open", accept = "", exts = [] } = {}) {
  const st = await agent(true);                                        // (asked afresh: the agent may have come or gone since)
  if (!st.agent && !st.server) { const f = await pickDeviceFiles(accept); return f[0] || null; }
  let choice;
  const dlg = chooseWhere(title, st, d => h("button", { class: "btn big", onclick: async () => { const f = await pickDeviceFiles(accept); if (f[0]) { choice = { ...f[0] }; d().close("device"); } } }, icon("open", 18), " This device"),
    a => a.name || "Workshop PC");
  const r = await dlg.done;
  if (r === "device") return choice;
  if (r !== "agent") return null;
  const pick = await browse({ mode: "open", title: st.agent.name || "Workshop PC", exts });
  if (!pick) return null;
  const F = await filesApi();
  return { name: pick.name, path: pick.path, bytes: await F.read(pick.path) };
}

/** Where to save: this device (download) or the agent.  Resolves `{where: "device", name}` or `{where: "agent", path, name}` or null. */
export async function saveWhere({ title = "Save", name, ext, folderOnly = false }) {
  const st = await agent(true);
  if (!st.agent && !st.server) return { where: "device", name };
  const dlg = chooseWhere(title, st, d => h("button", { class: "btn big", onclick: () => d().close("device") }, icon("save", 18), " Download to this device"),
    a => `Save to ${a.name || "the workshop PC"}`);
  const r = await dlg.done;
  if (r === "device") return { where: "device", name };
  if (r !== "agent") return null;
  const p = await browse({ mode: folderOnly ? "folder" : "save", title: st.agent.name || "Workshop PC", name, ext });
  if (!p) return null;
  return { where: "agent", path: p.path, name: p.name || name, dir: p.dir || p.path };
}

/** write bytes to the agent, asking before an existing file is replaced */
export async function writeAgent(path, bytes) {
  const F = await filesApi();
  try { return await F.write(path, bytes, { overwrite: false }); } catch (e) {
    if (!/exist/i.test(String(e && (e.code || e.message)))) throw e;
    if (!(await confirmBox(`${base(path)} exists. Replace it?`, { yes: "Replace" }))) throw Object.assign(new Error("cancelled"), { code: "cancelled" });
    return F.write(path, bytes, { overwrite: true });
  }
}
export { joinPath, base as baseName };
