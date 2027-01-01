# iyiCAM as a service (`iyicam.service`)

The engine behind a plain JSON interface: no window, no `Controller`, no files the caller has to name. The **web app runs
it in the browser** (Pyodide in a Web Worker, through `iyicam/webapp/bridge.py`, which calls the `op_<name>` functions of
`iyicam/service/ops.py`; see [web.md](web.md) and [webapp/](webapp/)). `ServiceHost` below (with its jobs) is for scripts,
other programs and the tests: there is no longer a server that does the CAM work, and the old `/api/<operation>`, hub and
agent of the earlier web page are gone.

Every operation takes the **whole project as data** (the `.icam` JSON) and returns data. Nothing is remembered between
calls: the project lives where it is edited, this runs where the heavy work and the files are. What the GUI's
`Controller` does after a calculation (keep the cut order, move smart start points into the vectors, calculate again)
is done the same way here, so the G-code equals the desktop program's.

```python
from iyicam.service import ServiceHost

host = ServiceHost()                                   # one per process
schema = host.handle("schema")                         # forms, posts, file formats, tools
out = host.handle("import", {"name": "a.dxf", "data_b64": "..."})      # -> {"project": {...}, "report": {...}}
job = host.handle("job.start", {"op": "compute", "payload": {"project": out["project"]}})
host.handle("job.status", {"id": job["id"]})           # {"state": "running", "k": 3, "n": 10, "label": "..."}
host.handle("job.result", {"id": job["id"]})
```

`host.handle(op, payload)` never raises: a failure is `{"error": code, "message": "...", "params": {...}}`
(`host.call` raises `ServiceError` instead). Codes are stable; the message is English.

Install: `pip install iyicam` (no Qt needed: the service uses only the core dependencies). User posts, tools and
plugins are read from `~/.iyicam` (`IYICAM_HOME`); `IYICAM_SERVICE_PLUGINS=0` leaves plugins out.

## Operations

| operation | payload | answer |
|---|---|---|
| `ping` | | `{ok, api, iyicam, plugin_errors}` — `api` is the version of this interface (`API_VERSION`) |
| `schema` | | `operations` (toolpath types with their parameters), `commands`, `posts`, `importers`, `exporters`, `tools`, `tool_types`, `sequence` (cut order options), `origins`, `layer_colors`, `cdr` (can CorelDRAW files be read here: `{available, converters, install, reads}`) |
| `validate` | `project` | `{ok, project, counts}` — the project as this program would write it, or `invalid_project` |
| `import` | `name`, `data_b64`, `thickness?`, `project?`, `sheet?`, `options?` | `{project, report, added}`; with `project` the drawing is added to it. `report.via` says how a `.cdr` file was read, e.g. `CorelDRAW X3 (builtin)`; its errors keep their own codes (`cdr_not_cdr`, `cdr_version`, `cdr_text_only`, `cdr_failed`, `cdr_timeout`, ...), see [cdr.md](cdr.md) |
| `export` | `project`, `format` (`dxf` `svg` `icam`, …), `sheet?` (id or `"all"`), `selection?`, `options?`, `file_name?` | `{files: [{name, mime, data_b64}]}` |
| `command` | `project`, `command` (an id from `schema`), `sheet?`, `selection?`, `values?`, `active_layer?` | `{ok, project, selection, messages, changed, result}`; `result` is what the command handed back, `{title, messages, report: [{title, rows: [[label, value]]}], warnings, data}` (the page shows a `report` in a window); `command_failed` leaves nothing changed |
| `compute` | `project`, `sheets?`, `toolpaths?`, `optimise_starts?`, `preview?`, `preview_step?` | `{results, patch, totals, seconds}` — see below |
| `gcode` | `project`, `post` (or `post_draft`: a post not saved, see `post_save`), `sheets?`, `file_name?`, `program_number?` | `{files: [{name, mime, text, sheet}], errors, warnings, ok, checks: [{kind, level, text, toolpath, layer, place: {sheet, vectors, box}}], tools}`: `checks` is the last look before cutting (`level`: `ok`, `look`, `wrong`), `tools` the tools with a number of their own to give when two have the same |
| `posts` | | `{posts, errors, specs, glossary}` — every post as a *draft* (`id, name, description, extension, extends, options, blocks`, with every option and block as the post has it, and `builtin`, `editable`), the files of the user's posts that cannot be loaded, a description of every option / block / variable in English and Turkish (`specs`, for building a form) and the glossary of G-code words (`glossary.en`, `glossary.tr`) |
| `post_save` | `post` (a draft; no `id`: one is made of the name) | `{saved, file, warnings, posts, errors, specs, glossary}` — writes `~/.iyicam/posts/<id>.toml` with only what differs from the post it `extends`; `invalid_post` says what is wrong (a built-in post is never overwritten) |
| `post_delete` | `id` | `{deleted, posts, …}` — only posts of the user |
| `post_preview` | `post` (a draft) | `{files: [{name, text}], warnings}` — the G-code of a small sample job (arcs, a drilling, two tools) written with the draft; `invalid_post` or `post_failed` (an unknown `{variable}`) with the reason |
| `gcode_explain` | `lines` (the lines of a file up to the one asked, at most 5000), `index?`, `lang?` (`en` `tr`), `post?` | `{summary, words: [{word, text}], arc, at, index}` — what the line says; for an arc the centre and the radius as a place on the sheet |
| `simulate` | `project`, `sheet?`, `cells?`, `resolution?` | `{png_b64, width_px, height_px, resolution, extent, sheet, time_s}` |
| `nest` | `project`, `objects?` (by default the parts of the sheets: not the screw holes, the drawn waste, pictures, locked and hidden layers), `quantities?`, `sheet?`, `settings` (the options of `iyicam nest`, and the plates below) | `{project, placed, unplaced, plates, sheets, squeezed, suggestion}`; every sheet has `reserve` (made of the reserve size because the plates were full) |
| `leftover` | `project`, `sheet?`, `clearance?`, `min_width?`, `min_area?` | `{sheet, plates}` — the material left on a cut sheet as plates (`outline` polygons) that go into the `plates` of a nesting |
| `plugins` | | `{plugins: [{key, name, version, author, description, enabled, loaded, error, kind, removable, provides}], install, plugins_on, folder, limits}` — the plugins of the engine and what each one registered (`provides`: commands, operations, importers, exporters, posts, gcode_filters, hooks, gui) |
| `plugin_install` | `name` (`x.py` / `x.zip`), `data_b64` | the answer of `plugins` with `installed` and `plugin`; `invalid_plugin` (a file that is refused, with why), `plugin_install_off`, `plugins_off`; the plugin is loaded at once and the next `schema` lists what it added |
| `plugin_set` | `key`, `action` (`enable` `disable` `reload` `remove`) | the answer of `plugins`; `plugin_not_found`, `plugin_not_removable` (a Python package installed with pip) |

The plates of a `nest` are in `settings`: `plates` is a list of the plate sizes of this job in the order they are used, each
`{width, height, quantity?}` (a rectangle; quantity 1 by default, 0 = as many as needed), or with a `shape` (`rect`,
`rounded` with `radius`, `circle` with `diameter` and an optional `hole`, `ellipse`, `polygon` with `sides` and `diameter`,
`l` with `notch_width` and `notch_height`) or an `outline` (polygons of any shape, the first is the boundary, the others
holes); `name`, `thickness` and `leftover` are optional. `reserve` is `{width, height, quantity?}`, the sheets that are started
when the plates are full (`quantity` 0 = as many as needed), or `false` for none (what does not fit is reported); without
`reserve` the `width` and `height` of the settings are the reserve. `plate_order` is `listed` (the default when `plates` are
given), `leftovers`, `largest` or `best` (the sizes are combined so that the plates used add up to the least area; `plate_lines` of the answer says what they come to, and which other mixes all parts fitted on). `place_on` is `new`, `current` (the free area of the sheet `sheet`, around what stays on it, first) or `all`. `area` says which part of such a sheet is used: `free` (every free spot), `past` (only past the parts on it) or `drawn` (inside `drawn`: sheet id -> list of `[x0, y0, x1, y1]`); `min_leftover` leaves out what is narrower. `rest`: `past` or `all` draws what is left of the sheets on the layer Waste. `combined: true` uses steps of several sizes together (`steps`: "90, 45, 15, 5, 1") and lays edges flush. The reserve
sheets are always the last to be started.

`fixed_gap`: the gap to the parts that are on the sheets already, when it is more than `spacing`. `lines`: alignment lines on every
sheet used, `true` or an object (`right`, `top`, `left`, `bottom`: how many on each edge; `length`, `margin`, `with_screws`,
`screw_room`, `vector_distance`, `past`, `tool`, `depth`); the answer's `lines` has the `axis`, `value` and `middle` of each, as the
G-code has them, `line_notes` what found no room.

`compute` returns, for every toolpath and sheet, its `warnings`, `error`, `stats` (time, lengths, depth, extent) and
(unless `preview: false`) a `preview`: polylines of the cutting moves with their deepest Z (`cuts`), the moves in the
air (`rapids`) and the holes (`drills`), thinned to a size a phone can draw. `patch` is what the calculation changed in
the project itself: `vectors` (the vectors whose start points were moved, whole) and `sequences` (the cut order of each
toolpath). Give `toolpaths` to calculate only some; the others are then not seen by them (a warning about a cut inside
a part another toolpath cut free needs them).

## Jobs

`compute`, `gcode`, `simulate` and `nest` (and `command`, `import`, `export`) can run as jobs, for a caller that cannot
wait (a request/response channel with a time limit, a phone that may be put to sleep):

| | |
|---|---|
| `job.start` `{op, payload, keep?, wait?}` | `{id, state: "queued"}` (`too_busy` when 16 jobs are already waiting or running); `keep` makes it a **kept job**, see below |
| `job.status` `{id}` | `{state: queued│running│done│error│cancelled, k, n, label, elapsed, error}` |
| `job.cancel` `{id}` | cooperative: the calculation looks at the flag and stops |
| `job.result` `{id, device?}` | the answer of the operation, or its error; can be fetched again until the job is forgotten (30 min; a kept job: see below). `device` notes who was given it |
| `jobs` `{device?}` | the **kept jobs**, newest first: `[{id, kind, state, k, n, label, created, finished, title, device_label, mine, delivered, deliveries, size, has_result, error}]` and `recent` (3) |
| `job.dismiss` `{id}` | take a kept job off the list (one that is running is cancelled first) |

A job keeps no document, only its progress and result. Without `job.start`, a long operation called directly runs in
the calling thread.

### Kept jobs (the last three)

A job runs at the engine, in its own thread, whatever its caller does: a phone that loses its connection, a browser that is
closed or goes to sleep does not stop it. A job started with `keep: {title, device, device_label}` (the page does it for
nesting: `device` is an id the page made for itself and keeps in its browser, `device_label` a name like `Android · Chrome`)
is one of the **last three jobs** of the engine:

* it stays, with its result, until three newer ones push it out (a job that is not over is never pushed out) or for a week;
  `jobs` lists them, from any device, and `job.result` gives the result again whenever it is asked for;
* the engine notes which devices were given the result (`delivered` is for the `device` asked with, `mine` says that device
  started the job): a device that comes back finds what it has not received and can **ask its person before it takes it**;
  a job that was over within the call that started it counts as given to the device that started it;
* they are written to `~/.iyicam/jobs` (`index.json` and one gzip file per result, mode 600; a result larger than 256 MB stays
  in memory only), so **restarting the engine does not lose a finished job**; one that was still running then is `error` with
  `interrupted`. An unreadable index means no kept jobs, nothing more. With a hub the files are those of the agent's computer;
  while the agent is away the server's own engine answers (see [web.md](web.md#when-the-agent-is-away-the-server-answers)): the
  answers are the same, the header `X-Engine` says `agent` or `server`, and what needs the PC (`list`, `open`, `save`,
  `save_files`, `post_save`, `post_delete`) answers `needs_agent` (503).

## Tested against the program itself

`tests/test_service.py` checks that the answers equal the program's: G-code equal to `iyicam gcode`, a layout equal to
`iyicam nest`, every command equal to running it directly, every answer strict JSON (no NaN, no objects), and that a
wrong request is an error code and never an exception.

## Numbers for a browser implementation

A browser can edit the project itself (move, turn, scale, align, arrays, …) and use this only for what needs the
engine. To keep the two the same, `tools/make_js_golden.py` runs the real commands on a project of every kind of shape
and writes inputs and results to a JSON file; the JavaScript tests of the other project run the same inputs and compare.
Make it again whenever one of the commands in its `LOCAL` list changes:

```bash
python tools/make_js_golden.py -o ../Cnc-Assistant/tests/js/fixtures/golden.json
```
