# iyiCAM

Modular 2D / 2.5D CAM for CNC routers, written in Python with a PySide6 (Qt)
user interface. It covers the 2D side of ArtCAM — vector layers, sheets,
material setup, profile / pocket / drill / engrave / V-carve toolpaths, true
shape nesting and template post-processors — and everything is extensible
with Python plugins.

> **Türkçe özet:** iyiCAM, CNC router'lar için ArtCAM'in 2D tarafına alternatif, modüler bir CAM
> yazılımıdır. Vektör katmanları, sheet'ler, malzeme/derinlik ayarı, kontür (profil), cep, delme,
> gravür, V-oyma ve kakma (inlay) takım yolları, döner eksen (A) sarma, döşeme (tiling), MDF kapak
> sihirbazı, tek çizgi (orta hat) yazı ve izleme, her biri kendi kesim yönüyle kesim sırası
> stratejileri ve akıllı başlangıç noktaları, köprüler (tab), rampa ve giriş/çıkış yayları, gerçek
> şekil nesting (fire/artan ve düzensiz şekilli plakalara da), NcStudio / Mach3 / Mach4 / Fanuc /
> LinuxCNC / Syntec postprocessor'ları, takım veritabanı ve kesme hızı hesaplayıcı, malzeme kaldırma
> simülasyonu, G-kod görüntüleme, bitmap'ten vektöre izleme, vektör doktoru, kırpma aracı ve Python
> eklenti sistemi içerir. Arayüz İngilizcedir. Kurulum ve kullanım aşağıdadır; eklenti yazımı için [docs/plugins.md](docs/plugins.md),
> postprocessor düzenleme için [docs/postprocessors.md](docs/postprocessors.md), kesim sırası ve
> akıllı başlangıç noktaları için [docs/cut_order.md](docs/cut_order.md), fire plakalara ve düzensiz
> şekilli plakalara nesting için [docs/nesting.md](docs/nesting.md) dosyalarına bakın.

> **Lisans ve sorumluluk reddi:** [iyicam/locale/legal_tr.txt](iyicam/locale/legal_tr.txt)
> ([English](iyicam/locale/legal_en.txt)). Kurulumda ve ilk açılışta kabul ettirilir; Yardım > Lisans ve sorumluluk
> reddi'nden okunur. Üretilen G-kodunu makineye göndermeden önce doğrulamak ve makine güvenliği kullanıcıya aittir.
> Metin örnek şablondur: köşeli parantezli [ALANLARI] doldurun (doldurulmadıkça `packaging/build.py` uyarır) ve bir
> hukuk danışmanına kontrol ettirin. Metin değişince `iyicam/legal.py` içindeki `LEGAL_VERSION` artırılırsa yeniden sorulur.

## Features

**Workspace**
- **Tabs**: every project (model) is open in a tab of its own, each with its own drawing, selection, tool, undo
  history and sheets; the layer, sheet, selection and toolpath panels, the menus and the Python console follow
  the tab that is open. New, open (a file that is open already is shown, not opened twice), close (asks to save),
  duplicate, reopen a closed tab (Ctrl+Shift+T), Ctrl+PgUp / PgDown, middle-click to close, drag files onto the
  window, and the tabs come back the next time the program is started
- **Modern look**: light and dark themes (or the system's, also while the program runs), icons and drawing that
  follow the theme, a quick tool bar (new, open, save, undo, redo, zoom, nest, toolpath, simulate, G-code),
  flat tabs, docks and inputs. View ▸ Appearance or Edit ▸ Preferences
- **English or Turkish** (Türkçe): Edit ▸ Preferences ▸ Language (automatic: the language of the computer); the
  window changes when the program starts again. The translations are `iyicam/locale/<language>.json`
- A **packaged program** (no Python needed) for Windows, Linux and macOS: [docs/packaging.md](docs/packaging.md)

**Design**
- Vectors made of lines, arcs and cubic beziers; open or closed; compound vectors (text, groups)
- **Colours and pictures**: vectors have fills (plain, linear and radial gradients) and outlines of their own, pictures (PNG, JPG,
  BMP, ...) lie among them; they come in from CDR, PDF, EPS and SVG and go out to PDF, EPS and SVG. A colour palette (left button:
  fill, right button: outline), the order (front, back), pictures shown inside a shape, a layer per colour. Shift+F9: outlines only
- **Shaping** (one panel and one menu, Vectors ▸ Shaping): weld, subtract, intersect, exclude, divide, cut with a line, combine
  (Ctrl+L), break apart (Ctrl+K), separate the inside from the outside, contour (offset)
- **The waste as vectors** (Vectors ▸ Draw the Waste Material...): what is left of the sheet, to cut it up or to keep it
- Vector layers (colour, show/hide, lock, active layer) and multiple **sheets** per project
- **Groups of sheets and of layers, made by dragging**: a sheet (or a layer) dropped on another makes a group of the two,
  dropped on a group goes into it, dropped beside the groups comes out; a group of layers is shown and locked as one.
  **Isolated groups** (Sheets panel: 🔒, or right click ▸ Isolate; a single sheet becomes a group of its own): a part of
  the project of its own. Its **layers, toolpaths, nesting and G-code are its own**, and nothing of the rest of the project
  is on its sheets (nor anything of it on theirs). Isolating takes along what is on the sheets: the layers of their vectors are
  copied into the group, and the toolpaths that were calculated there become the group's (moved, or copied when they were
  on other sheets too, each with the vectors of its side). A new layer or toolpath made on an isolated sheet is the
  group's; nesting from it nests onto its sheets and keeps the new sheets in it; Save G-code of every sheet writes its
  sheets (from the rest: the sheets that are not isolated). Ending the isolation keeps what is the group's. This replaces
  keeping toolpaths and layers to chosen sheets: a toolpath is on the side of the project it is made on
- **After a nesting that made new sheets**, iyiCAM asks which group they go into: the group of the sheet the nesting started
  on (the default), another group, a new one or none (on an isolated group they stay in it)
- **Snapping** that is rigid and exact: when a selection is dragged, its *features* (the corners, the middles of the
  sides and the centre of its box, a few vectors down to their nodes) click onto nodes, middles, centres and
  quadrant points of arcs, crossings of vectors, the sheet, guides and the grid, to the coordinates themselves, not
  where the mouse happens to be; the pointer of the drawing tools does the same, and clings level with a node
  (same X or same Y, with a dotted line) when no point is near. The reach is in screen pixels (Preferences), what
  caught the pointer lets go a little later, a marker and its name show what it is (also in the status bar), the
  grid is rigid at every zoom, Shift keeps the axis, **Alt** switches snapping off while dragging; the status bar has
  buttons for grid / vectors / level / edges (F7, F8, Shift+F8, Shift+F7)
- **Transform panel** (next to *Selection*; Alt+F7 position, Alt+F8 rotate, Alt+F9 scale and mirror, Alt+F10 size,
  Alt+F11 slant): type the numbers, pick the reference point of the selection (corners, sides, centre) and press
  Apply. Turn by any angle about the reference point, the sheet corner or a point, quarter and half turns, flip,
  scale %, set a size (keeping the proportions), slant, move to a place or by an amount, and **make copies**
  (the first one moved by the transformation, the next one by it twice, ...: a row of five copies is one go).
  What was typed is remembered
- **Ctrl+drag** copies a vector while moving it, **Ctrl+X / Ctrl+C / Ctrl+V** cut, copy and paste (also between
  tabs) and **right-clicking a vector** offers cut, copy, paste, duplicate, delete, Transform, Arrange, node
  editing, geometry commands and new toolpaths
- Drawing tools: polyline / bezier (click or drag), line, rectangle, circle, ellipse, polygon,
  star, 3-point arc, text (any installed font), measure, **trim** (cut away the piece of a vector
  between crossings)
- Rulers and draggable guide lines; snapping to nodes, midpoints, arc centres, sheet corners,
  guides and the grid
- Selection with move / scale / rotate handles, window and crossing selection, nudging. A selection is dragged from
  anywhere inside its box (a rectangle's empty middle too); the handles stand just outside it, and a small selection has
  only its corner handles. **Vectors ▸ Edit ▸ Resize Handles (Mouse)** switches the handles off (drag only). The arrow keys
  move a selection by an **automatic** step that follows the zoom (a round number of about 10 pixels: far moves more, close
  finer) or a **fixed** one (**Vectors ▸ Edit ▸ Arrow Key Step**, also in Preferences); Shift ×10, Ctrl ÷10; with
  snapping to the grid on, the fixed step is the grid's
- A new toolpath starts from the default settings every time (allowance, depths, passes ...) and **asks for its tool** from
  the tool database first (the one chosen last for that kind is selected; Preferences can switch the question off). The tool
  comes as it is in the database: a feed rate changed for one toolpath stays that toolpath's. A toolpath that was just made
  (also from a package, a copy or a rename that keeps the original) is selected in the Toolpaths panel and is the one the
  cut order panel and *Simulate the selected* show, on the desktop and on the page
- **Toolpath packages** (Toolpaths ▸ Toolpath Packages / Use a Package): several toolpaths kept together (an outside cut 10 mm
  off at 2 mm deep, an inside cut 3 mm in at 1 mm deep, ... with one tool) and made at once on the selection; the tool, the
  depths and allowances can be changed for that time; names and a new toolpath group with `{variables}`
  (`{package} S{sheet_number}-{n:02}` -> `Contour S3-01`, then `-02`). *Save Selected Toolpaths as a Package* makes one.
  A package goes on the selected vectors **or on layers**: each of its toolpaths on its own layers (by name: the outside
  cut on `Outer`, the inside cut on `Inner`) or on the layers checked, changeable for that time
- **Vector library** (Vectors ▸ Vector Library, a panel beside Project): drawings kept to be put in again, in **groups
  within groups**, made, renamed, deleted, moved up / down and dragged into each other; the selection is kept with a name,
  a double click puts it in the middle of the view (on the current layer or the layers it came from); search, a picture,
  import / export of a group (`.icamlib`); `vector_library.json` in the user folder
- **Columns** of the Layers, Sheets, Toolpaths and Cut Order lists: any width, dragged to another place, switched off by a right click
  on the headings; remembered.
- **Every menu function has a keyboard shortcut that can be changed** (Edit ▸ Keyboard Shortcuts...); **Ctrl+R repeats** the
  last action with the same values (as in CorelDRAW); redo is Ctrl+Y or Ctrl+Shift+Z; Rotate... by numbers is Ctrl+Shift+R
- **Node editing**: drag nodes and bezier handles, insert / delete nodes, convert spans
  (line / arc / bezier), set the start point, break, close, reverse
- Vector commands: offset (round / sharp), weld, subtract, intersect, join with tolerance,
  close, group / ungroup / explode, fillet, chamfer, **dog-bone / T-bone** corners, smooth
  (fit arcs), simplify, **fit length to cutting steps** (LED neon strips), **straighten lines** (askew lines made exactly 0° / 90°, all of them or those between picked nodes), convert to polyline, delete duplicates, move / position / rotate /
  **turn to the smallest box** (an S turned to where it takes the least room) / scale / set size / mirror, align, distribute, rectangular and circular arrays, **copy along a
  vector**, **text on a curve**, bounding box, select open / similar / invert
- **Screw holes (hold-down)** (Vectors ▸ Create): circles along the edges of the sheet for the screws that hold
  the material, every edge its own distance from the edge and spacing (or none); a hole whose even place is where
  the tool cuts (the calculated toolpaths, else the vectors grown by the tool's reach) moves along the edge, and
  nearer to or farther from it, within the tolerances to the nearest free place. Drill them at their centres with a
  drilling toolpath (layer *Screw holes*)
- **Alignment lines** (Vectors ▸ Create, and after a nesting): short lines cut at the edges of what is left of a sheet, in line
  with the screws and clear of them; their X and Y are reported, so that the sheet can be laid on the machine again exactly as it was
- **Vector Doctor**: finds open, nearly closed, tiny, duplicate and self-crossing vectors and fixes
  what it can
- **Door / panel wizard**: cabinet (MDF) doors with stacked square / rounded / cove /
  chamfered / arched panels, decorative groove lines and, when tools are chosen, the
  pocket, panel edge, groove and cut-out toolpaths
- **Bitmap tracing**: turn logos and scanned drawings (PNG, JPG, BMP, ...) into outline vectors
  or into **centre lines**
- **Centre line (single line)**: single strokes along the middle of closed shapes, e.g. any
  installed font turned into single line text for fast engraving
- DXF import (lines, arcs, circles, polylines with bulges, exact cubic and periodic splines,
  ellipses, solids, blocks, planes tilted in space, units, gap joining) and export; SVG import
  (transforms, units exact to the micron, Inkscape layers) and export; HPGL (`.plt`) import and export
  for cutting plotters and bending machines (the form CorelDRAW writes; pens as layers, user units, encoded polylines,
  Beziers; a drawing far from the origin lands on the sheet, hair gaps of outlines are closed); **CorelDRAW (`.cdr`, versions 5 to X8, and newer ones up to 2026 tried and said to be
  unchecked) import with nothing to install** (a port of libcdr's geometry, checked against libcdr itself; [docs/cdr.md](docs/cdr.md)).
  **ArtCAM models and projects (`.art`, `.3dp`, ArtCAM 2008 to 2018) open as a project**: a sheet of the model's size
  for each toolpath (for the toolpaths that cut the same vectors), the vectors the toolpaths cut and the 2D profiles
  with ArtCAM's tool, feeds, heights, depths, allowance, side and direction ([docs/artcam.md](docs/artcam.md)). **An import says
  what it could not bring in** (hatches, text, ...) instead of dropping it silently; the shapes are
  checked against an independent reading of the files

**Machining**
- Material setup: thickness, Z zero top / bottom, XY origin (9 positions), safe Z,
  rapid-down clearance, home position, per-sheet thickness override
- **Model ▸ Rotate / Mirror** (as in ArtCAM): the whole sheet a quarter or half turn, or mirrored left / right or top /
  bottom (the back side of a plate), with its vectors, the outline of a leftover and the tabs clicked on it; a quarter
  turn swaps the width and the height
- **View ▸ Draw Toolpaths Solid** (Ctrl+Shift+L): what the tool cuts, as wide as the tool at its depth and shaded
  by depth (light near the surface, the full colour at the bottom), under the vectors, as ArtCAM draws a toolpath solid
- Tool database: end mills, ball nose, bull nose, V-bits, engraving tools, drills with
  feeds, speeds, stepdown / stepover, tool numbers, coolant; import / export; chip load based
  **feeds & speeds calculator** with material presets; **groups** made, renamed and removed (empty ones kept); tool
  names with `{variables}` (`T{number:02} Ø{diameter} {type}` -> `T03 Ø6 End Mill`)
- Toolpaths select vectors explicitly **or by layer** (layer based toolpaths work on every
  sheet — ideal together with nesting), can be saved and loaded as templates
- **Profile**: outside / inside / on, climb / conventional, allowance, sharp corners,
  finish pass, flat or ramped (3D) **tabs** placed automatically or **clicked on the drawing**,
  linear or spiral **ramping**, arc / line **lead in/out**, overlap, holes before outlines, user
  controlled start points
- **Pocket**: offset or raster strategy (raster lines along X, along Y or at an angle), islands, wall allowance and finish pass,
  automatic clean-up of missed material, plunge / zig-zag ramp / helix entry, **rest machining**
  after a larger tool
- **Drilling**: centres, circles only or circles matching the drill, peck, dwell,
  drill point compensation; canned cycles (G81/G83) when the post supports them
- **Engrave**: follow vectors at a depth or at a depth derived from a V-bit line width
- **V-carve**: exact inscribed-circle carving, flat depth with automatic flat area clearing
- **Inlay**: V-carve inlay pocket and the matching mirrored plug with a glue gap
  (fit checked by simulating both halves)
- **Fluting**: follow vectors with linear or S-curve depth ramps at both ends
- **Rotary axis wrapping**: draw on the unrolled cylinder, get A-axis G-code with inverse time
  (G93) or corrected feed rates
- **Heights**: the project's **safe Z** (the height the tool travels at between cuts), the rapid-down clearance,
  Z zero, thickness and the home position are in **Toolpaths ▸ Material Setup** (Ctrl+Shift+M, also a button on
  the tool bar) and shown at the foot of the Toolpaths panel and in the Save G-code window; every toolpath has a
  **Heights** box at the top of its Settings tab to give it a safe Z and clearance of its own (clamps, say); the
  end of the program never goes lower than the toolpaths traveled
- **Cut Order panel** (Ctrl+Alt+O): the order, the cutting direction and the start points of every cut shown
  on the drawing (numbers from blue to red, the route between the cuts, arrows along the cuts: orange clockwise,
  green counter-clockwise, start points marked good / by hand / to check), with a **preview** (pink) of any change
  and what it saves or moves before it is applied, a list of the cuts to reorder (buttons, dragging, picking), and
  a box that changes the start point of one cut (along the cut, at a corner, picked or dragged on the drawing)
  without changing its place in the order. **Start points by hand** (B): click or slide on a vector and the start
  clings to corners, middles and arc extremes (a ring names it before the click), `]` / `[` step to the next /
  previous corner, and a corner / side / opposite point for any number of selected vectors is one undo step
- **The cut order drawn with a line** (**O**): hold the button and draw over the parts; they are cut in the order the line crosses
  them, from the number you type ([docs/cut_order.md](docs/cut_order.md#drawing-the-order-with-a-line)).
- **How it cuts, from the side**: the window of a toolpath plays the passes, the ramp / helix / pecks, the safe Z, the clearance and the
  thickness of the material with the settings as they are typed. The **cut depth of a new toolpath is 0** until one is typed or
  *Cut through material* is ticked (it is off for a new toolpath); one made with no depth is said to cut nothing.
- **Cut order**: **smart (shortest route, optimised)**, shortest travel, rows / columns / diagonals from any corner, zig-zag sweeps,
  smallest parts first, centre out or edges in; automatic or frozen, picked on the drawing from any
  position; every strategy with its own cutting direction (climb, conventional, clockwise,
  counter-clockwise or mirrored with the sweep). Inside-first and loose-scrap rules guarantee
  nothing is cut once it is free ([docs/cut_order.md](docs/cut_order.md))
- **Smart start points**: a cut closes where it starts, so the start is put in the **closing zone**
  of the sweep: every part closes on its right side, 5 % of the side above its bottom right corner for
  a sweep from bottom left to top right (mirrored and turned for the other sweeps, for the actual
  cutting direction), and only where the sheet beyond it is still there (never next to a neighbour
  already cut, never in loose scrap); the order is made to suit it (a cut goes before the neighbours
  that lie next to its zone); never on a corner, never plunging into a cut; a counter the outside cut
  cannot enter is cut before the outline; a new node on the vector; hand-set starts are kept; moving one
  recalculates only that cut and the ones after it ([docs/cut_order.md](docs/cut_order.md#smart-start-points))
- **Tiling**: machine sheets longer than the machine in bands, one G-code file per tile
- Time estimates, warnings, height-map **material removal simulation**, HTML job report; the **metres** the selected
  toolpaths, those of the sheet or all of them cut (*Toolpaths ▸ Toolpath Length*);
  long calculations run in the background with a Cancel button, the program stays alive
- **G-code backplot**: open any G-code file, see it over the sheet and simulate it

**Nesting** – true shape nesting with no-fit polygons (or **rows along X / columns along Y**, lined up from a chosen corner, also on the page): rotations (none / 180 / 90 / 45 /
15 degree steps), part spacing, border gap, quantities, several sheets, holes and
engravings travel with their part (a part drawn inside another part's hole is recognised as
a separate part), **a search for the layout that uses the least material** (other directions
and orders of the parts, then a polish of the best layout; one attempt stays a quick pass),
**inner pieces kept with their part or nested on their own, and other parts placed in the
holes of parts**. **Several plate sizes with their own quantities and a reserve plate** (3 sheets of one size, 2 of another, what does not fit on sheets of the reserve size, always started last; order as listed / large to small / best fit), **plates of any shape (circle, ellipse, polygon, L, a measured leftover)**; **leftovers and plates of any shape**: a stock of
plates (L shapes, plates with holes and bites, offcuts, sheet sizes, with quantities and own
thickness) is nested onto leftovers first, around what is already on a sheet, and the plates
used are counted down; the material left on a cut sheet becomes the next job's plates; sheets
with an outline are understood by cut order, start points, warnings and simulation
([docs/nesting.md](docs/nesting.md)). Rotation is free (an own step, any list of angles, or **steps of every size combined**, edges laid flush) and
can be limited per part or layer (never rotate, 0 / 180°, tilt up to ±X°, ...); an optional
**squeeze** suggestion finds parts that fit when tilted a few degrees or taken a few mm closer
to the edge, and lets you decide. **Which part of a used sheet is nested onto** is chosen (every free spot, past the parts, places drawn on a picture), and what is left
is drawn as a vector. Nesting runs in the background (the program stays alive, Cancel and *Finish now* work at once);
complex outlines are simplified to a point budget, so 25 organic parts take seconds, not minutes.
Re-nesting what is already nested never adds or loses a vector (checked by fuzzing), and vectors
drawn twice on top of each other are reported first

**Post-processors** – template based, defined in TOML, with inheritance (`extends`).
Included: NcStudio (Weihong, single spindle — one file per tool), NcStudio ATC, Mach3,
Mach4, Fanuc / ISO, LinuxCNC, Syntec. Options cover units, number formats, IJK or R arcs,
arc splitting, helical arcs, modal suppression, line numbers, comments, canned cycles,
CRLF line endings and more. A built-in editor (a form for every option, a text box with variable buttons for every block, a preview on a sample
part, in the desktop program and on the page) creates custom posts without writing TOML, and any line of G-code
can be explained (what `G2 X20 Y0 I5 J0` means: the centre of the arc as a place, the radius, ...).

**Extensibility** – plugins add toolpath strategies, vector commands, post-processors,
importers, exporters, G-code filters, event hooks and GUI extensions. The built-in
features are registered through the very same API. A Python console and a command line
interface allow scripting and batch work.

## As a service (for the mobile page and for scripts)

`iyicam.service` is the engine behind a plain JSON interface: import, export, vector commands, toolpath calculation,
G-code, simulation and nesting, with the project passed as data and long work as jobs (progress, cancel). The
[CNC-Assistant](https://github.com/ac2f/Cnc-Assistant) mobile page uses it to open the drawings on a computer from a
phone; see [docs/service.md](docs/service.md).

`iyicam serve` serves the **web app**: the desktop program's interface in a browser, where **the browser does all the CAM
work** (this same Python package runs in the page with Pyodide, so the toolpaths and the G-code are the desktop's). The server
only serves the app and signs people in with a key; `iyicam agent` on the workshop PC (it connects outward) shares folders so the
app can open and save files there, or `iyicam serve --local --root DIR` shares the folders of the computer it runs on. See
[docs/web.md](docs/web.md) and [docs/webapp/](docs/webapp/).

## Installation

**Without Python:** a packaged program is built by `packaging/build_windows.bat` (or `packaging/build_unix.sh`) or
by the GitHub workflow; see [docs/packaging.md](docs/packaging.md). `iyicam selftest` (or `iyicam-cli selftest`
in a package) uses every part of the program once and says what does not work.

**From the source:** Python 3.11 or newer is required.

```bash
git clone https://github.com/ac2f/iyicam.git
cd iyicam
pip install -e ".[gui]"      # core + PySide6 user interface
iyicam                      # or: python -m iyicam
```

On Linux the Qt platform libraries may need to be installed (for example
`libegl1 libxkbcommon0 libfontconfig1` on Debian / Ubuntu).

On Windows use a **64-bit** Python (the *Windows installer (64-bit)* from python.org):
PySide6 has no wheels for 32-bit Python, and `pip install -e ".[gui]"` then ends with
*No matching distribution found for PySide6-Essentials*. Check with
`python -c "import struct; print(struct.calcsize('P') * 8)"` (it must print 64). A virtual
environment avoids the "normal site-packages is not writeable" warning:

```bat
py -3.13 -m venv .venv
.venv\Scripts\activate
python -m pip install -e ".[gui]"
iyicam
```

On Windows `packaging\desktop_windows.bat` does this for you and opens the program: double-click it (the first time it
makes `.venv-build` and installs, later it only opens the window). It is independent of anything else running on the
computer, such as the CNC-Assistant agent.

(Turkçe: Windows'ta **64 bit** Python gerekir; 32 bit Python'da PySide6 kurulamaz.)

## Quick start

1. **File ▸ New** — set the sheet size and material thickness.
2. Draw with the tools on the left or **File ▸ Import Vectors** (DXF / SVG).
3. **Toolpaths ▸ Material Setup** — Z zero, XY origin, safe Z.
4. Select vectors and create a toolpath (**Toolpaths ▸ New Toolpath** or the *New* button in
   the Toolpaths panel). Pick the tool, set depths, tabs, ramps...
5. **Simulate** (F6) and check the warnings in the Toolpaths panel.
6. **Save G-code** (Ctrl+Shift+E), choose the post-processor for your controller. The file names are made of prefixes
   with variables, dates in any form among them (`{project_date:%y%m%d}` the day the project was made, `{date:%d.%m.%y}`
   today), and the revision counts up, for every combination of toolpaths on its own, on every save, only when the toolpaths changed, once a day or never, as chosen
   (see [docs/postprocessors.md](docs/postprocessors.md)).

For production work put the vectors on layers (e.g. *Cut*, *Pocket*, *Drill*), create
layer based toolpaths and use **Nesting ▸ Nest Parts** — the toolpaths are calculated on
every sheet the nesting creates.

Useful keys: `S` select, `N` nodes, `P` polyline, `L` line, `R` rectangle, `C` circle,
`E` ellipse, `G` polygon, `A` arc, `T` text, `M` measure, `X` trim, `F` zoom extents, wheel to zoom,
middle button or Space+drag to pan, `Esc` back to selection, `F5` recalculate, `F6` simulate,
`F7`/`F8` grid / vector snapping. **Help ▸ Keyboard Shortcuts** lists them all.

## Command line

```bash
python -m iyicam posts                                    # list post-processors
python -m iyicam import drawing.dxf -o job.icam --thickness 18     # also .svg .plt .cdr
python -m iyicam export job.icam -o parts.dxf --dxf-version 2000   # layers and their colours are kept
python -m iyicam nest job.icam -o nested.icam --width 2800 --height 2100 --spacing 8
python -m iyicam info nested.icam                         # sheets, times, warnings
python -m iyicam gcode nested.icam --post ncstudio --sheet all -o out/job.nc
```

## Files and folders

| What | Where |
|------|-------|
| Projects | `*.icam` (JSON) |
| Toolpath templates | `*.icamtpl` |
| Tool library | `~/.iyicam/tools.json` |
| User post-processors | `~/.iyicam/posts/*.toml` |
| Plugins | `~/.iyicam/plugins/` (`*.py` or packages; the web page and the phone install, switch and remove them too: [docs/plugins.md](docs/plugins.md)) |
| Settings | `~/.iyicam/settings.json` |

Set the `IYICAM_HOME` environment variable to use another folder.

### What the program remembers

Nothing has to be entered twice. `settings.json` keeps, between sessions:

* the values of every dialog: new project (size, thickness), material setup (heights, zero, origin, home;
  a new project starts with it), toolpaths (the settings **and the tool** of the last toolpath of each kind),
  nesting (all options, also the quantities of the parts in the project), import and export options, G-code
  saving (post-processor, sheets, tiling), vector commands, text, text on curve, bitmap tracing, feeds & speeds,
  stock plates and leftovers;
* the cut order and start point choices (strategy, inner pieces first, smart start points) for new toolpaths;
* the **last folder** of every kind of file: projects, imports, exports, G-code, stock, tools, images,
  templates, plugins (a kind never used starts where the last file dialog was);
* the window size, position and docks, the size of the larger dialogs (nesting, toolpaths, export, tools, posts,
  stock, plugins), units, grid, snaps and display options.

A damaged or hand-edited settings file is read as far as it is valid; a folder that cannot be written to is not
an error.

## Architecture

```
iyicam/
  core/        geometry kernel (geom, clip, arcfit), shapes, vector operations, document
               model, parameters, commands, registry, tool library, undo
  cam/         moves, toolpath strategies (profile, pocket, drill, engrave, vcarve, inlay),
               cut order (sequence) and smart start points,
               ordering, job calculation, simulation
  post/        post-processor engine, TOML loader, built-in posts, G-code export
  nesting/     no-fit polygon nesting on plates of any shape, part grouping, stock of leftovers
  formats/     DXF, SVG, HPGL, CorelDRAW and ArtCAM import, DXF, SVG, HPGL, PDF and EPS export
  plugins/     plugin API and manager
  builtins/    built-in features, registered like a plugin
  gui/         PySide6 user interface (controller, canvas, tools, panels, dialogs)
  service/     the engine behind a JSON interface (no window): ops.py is what the web app calls in the browser, see docs/service.md
  webapp/      the web app (plain HTML, CSS and JavaScript, no build step) and the engine that runs this package in the browser
  share/       `iyicam serve` (the app, the key, the files API) and `iyicam agent` (shares folders), see docs/web.md
  cli.py       command line interface
examples/plugins/   example plugins (surfacing toolpath, G-code statistics, box maker)
docs/               plugin, post-processor and service documentation
tools/              make_js_golden.py: the numbers a browser implementation of the editing is tested against
tests/              pytest suite (geometry, toolpaths, posts, nesting, formats, plugins, GUI)
```

Internally everything is millimetres with Y up and Z = 0 at the material top; posts apply
the origin, Z zero and unit conversions when writing G-code.

## Development

```bash
pip install -e ".[dev]"
QT_QPA_PLATFORM=offscreen pytest
```

`tests/test_gcode_integrity.py` posts jobs with many combinations of settings through
the real post-processors and checks the G-code text itself against the drawing:
pass depths and step (against a model of the material left), final depth, rapids,
feed rates, tool clearance, cutting direction, cut-out, tool changes and the
program frame. It also damages good G-code to prove each check notices.

How the program is tested besides the usual unit tests (all in `tests/`):

| File | What it does |
|---|---|
| `test_gui_sweep.py` | A robot answers every dialog and clicks every menu action (with everything selected, nothing selected, an empty project), every drawing tool with mouse and keys, and creates every toolpath type in six situations; an exception, a "critical" box or a warning that looks like a fault fails the test |
| `test_panels.py`, `test_render.py`, `test_memory.py`, `test_busy.py`, `test_cli.py` | the layer / sheet / toolpath / properties panels with extreme numbers, painting with every display option, zoom and size, what is remembered between sessions (a window is closed and a new one opened), long calculations and Cancel, every command line command and mistake |
| `test_cam_fuzz.py` | random drawings (open, tiny, self-crossing, huge, doubled) and random settings through every toolpath type and post: no toolpath may fail, no G-code may hold `nan` or absurd coordinates |
| `test_command_fuzz.py` | every vector command with random settings and selections: no exception, no broken or destroyed vector, undo and redo restore exactly, a refused command changes nothing |
| `test_chaos.py` | a long random session (vectors, commands, layers, sheets, toolpaths, nesting, saving) after which undoing everything gives the first project and redoing it the last |
| `test_thin.py`, `test_geom.py` | the fast centre-line thinning against the plain algorithm, shapes with no area and piles of shapes on one spot (refused with a message, never a hang) |
| `test_import_fidelity.py` | DXF compared with an independent reading, SVG and HPGL with exactly known shapes |
| `test_isolation.py` | Isolated groups of sheets: isolating a sheet or a group (layers copied, toolpaths moved or copied with the vectors of each side), what is calculated where, ending the isolation, sheets put in and taken out (no vector left on a layer that is not there), renaming, the project file, sheets made from an isolated one, the engine (`sheet_scope`, nesting on its own, the group of the new sheets, G-code of a side) and the desktop panels; `check_isolation.js` the same on the web, with dragging |
| `test_model_turn_solid.py` | Model ▸ Rotate / Mirror on the vectors, a leftover's outline and clicked tabs (every way, back to the start, other sheets left alone, the engine, the web menu), the solid drawing of toolpaths (levels by depth, colours, the desktop's pixels) |
| `test_artcam.py` | ArtCAM `.art` / `.3dp` of 2008 and 2018 made by `artcam_builder.py` byte for byte: the compound file, every setting of a profile, sheets and shared vectors, iyiCAM's profile on the vectors running on ArtCAM's line, the engine (web) and the desktop; real files when `IYICAM_ARTCAM_SAMPLES` names a folder of them |
| `test_cdr.py`, `test_cdr_native.py` | CorelDRAW files: recognition (RIFF and ZIP, versions), the built-in reader on files made by `cdr_builder.py` for every version 5 to X8 and object kind, **compared with libcdr's own output** (`cdr2xhtml`, when installed), damaged files, programs of the person's own (errors that say what to do, time limit, Cancel, no process left behind), the service and the command line; a real drawing when `IYICAM_CDR_SAMPLE` names one |
| `test_nesting_*.py` | an independent check of every layout (overlap, spacing, border, counts) and fuzzing that nesting and re-nesting never adds or loses a vector |

The fuzz tests run a small, reproducible set of cases. For a long run set
`IYICAM_FUZZ_CASES=300 IYICAM_FUZZ_SEED=7` (commands) or `IYICAM_CHAOS_SEEDS=40 IYICAM_CHAOS_STEPS=60` (sessions).
