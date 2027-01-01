# Nesting on leftovers and plates of any shape

Nesting places the parts of a job on plates so that little material is wasted. A
plate is not only a new rectangular sheet: it can be a **leftover** of any shape
(an L, a plate with a bite or a hole, a trapezoid), the **free area** of a sheet
that already carries parts, or a new sheet, in any number of sizes and quantities.

## Plates

| Plate | What it is | Where it comes from |
|---|---|---|
| New sheet | a rectangle of the *New sheet width / height*, as many as needed | the nesting dialog |
| Stock plate | a rectangle or **any shape**, with a quantity (0 = unlimited) | **Nesting ▸ Stock of Plates...** |
| Free area of a sheet | the sheet's material around the vectors that stay on it | *Place on* in the nesting dialog |

Plates are filled one after the other, **leftovers first**, smallest free area
first, then the other stock plates, then new sheets. Each plate takes the biggest
parts that still fit before the next plate is started, so a small leftover is
filled with what suits it and new sheets are only opened when the leftovers are
full. Parts that fit on no plate are reported and stay where they are.

## Several plate sizes and a reserve plate

List the sheets you have, **each size with its own quantity**: *3 sheets of 1000 x 2000 and 2 of 1500 x 2000*. They are
used in the order of the list (or by **Order of the plates**: *leftovers first, then small to large* (the default of the
desktop program), *as listed*, *large to small*, or **cheapest mix**, see below). Parts that do not fit
a sheet go on the next size; a size that nothing fits on is skipped.

When all the plates are full and parts are left, the **reserve plate** takes them: a sheet size of its own (the *Reserve / new
sheet* width and height), as many sheets as needed, or at most *Reserve sheets at most* of them. **The reserve is always the last
to be started**, whatever its size is compared with the plates before it, and its sheets are called *Reserve 1*, *Reserve 2*...
With no reserve (*Use reserve sheets* off, `--no-reserve`, `"reserve": false`) what does not fit is reported and stays where it is.
Without any plates listed the reserve size is simply the size of the new sheets, as it always was.

**Cheapest mix** (`best`) looks for the plates whose areas add up to the least: *one 1500 x 3000 and one 1000 x 2000* (6.5 m²)
instead of four 1000 x 2000 (8 m²). The orders the sizes can be used in are laid out first; then every mix of the sizes, within
their quantities, that costs less than the best layout so far is listed, the ones with too little room for the parts are left
out, and the promising ones are laid out, several times each with the parts that were left over going first. Leftovers and
sheets with parts on them cost nothing and are used first; a sheet that is empty once its parts are taken off costs its area like
a new one; the reserve is used only when the plates listed are full. It never uses more than the order listed. The result says
what the plates add up to in m² and which other mixes all parts fitted on. It is a search, not a proof: a tight mix may need
a longer *Time limit*.

* **Desktop**: *Nesting ▸ Plates* tab: *Add plate...* (a size and a quantity, or any shape below), *Up* / *Down* (the order),
  the *Use* boxes and quantities for this run; the reserve and the order are on the *Settings* tab.
* **Page**: *Nesting*: *Plate sizes* (a row per size with shape and quantity; *Add plate size*, *Leftover of this sheet*), the order,
  *Reserve plate*.
* **Command line**: `--plate WxH[:N]` (repeat it, in the order the sizes are used), `--plate-circle D[:N]`, `--reserve WxH[:N]`,
  `--no-reserve`, `--plate-order listed|leftovers|largest|best`, `--place-on new|current|all`.
* **Service**: `plates`, `reserve`, `plate_order`, `place_on` in the settings of `nest` ([service.md](service.md)).

```
python -m iyicam nest job.icam -o nested.icam --quantity 40 --plate 1000x2000:3 --plate 1500x2000:2 --reserve 1200x2400
```

## Plates of any shape

A plate is any outline, not only a rectangle: a **circle** (with an optional hole in the middle), an **ellipse**, a **regular
polygon**, a **rounded rectangle**, an **L** or **any polygon with holes** (a leftover scanned or measured, drawn as vectors, or
the material left on a cut sheet). The parts keep the border gap to the edge of the plate and to its holes. Curves are made
of corners that lie on the curve, so a part inside the polygon is inside the shape (the error is below 0.05 mm).

* **Desktop**: *Add plate...* ▸ *Shape*; *Manage stock...* ▸ *From selected vectors* (draw the outline, holes inside it) and
  *Leftover of sheet...*.
* **Page**: a plate row's *Shape*; *Leftover of this sheet* adds the pieces the current sheet leaves (`leftover` in the service) as
  plates of their own shape.
* **Service / command line**: `{"shape": "circle", "diameter": 1200}`, `--plate-circle 1200`, `"outline": [[[x, y], ...], ...]`,
  stock files (below).

## The stock

**Nesting ▸ Stock of Plates...** keeps the plates of the project (saved with it):

* **Add plate...** a rectangle: name, size, quantity, leftover or not.
* **From selected vectors** draw the outline of a leftover (and the holes or
  damaged places in it as closed vectors inside) and select them: each outline
  becomes a plate of that shape. This is also how a scanned or measured leftover
  is entered.
* **Leftover of sheet...** after a sheet is cut, the material left on it becomes
  plates for the next job: choose the width of the cut round the parts, the narrowest
  strip and the smallest piece worth keeping. Several pieces become several plates.
  (Also available directly as **Nesting ▸ Add Leftover of Current Sheet to Stock...**
  and **Add Selected Vectors to Stock**.)
* **Load... / Save...** stock files (JSON) are shared between projects and shops.

**The waste as vectors**: Vectors ▸ Draw the Waste Material... draws what is left of the sheet round its parts as closed
vectors on the layer *Waste*, in their place. They are no parts and no obstacles for a nesting, until they are put on another
layer.

**Gap to the parts already on the sheet** (`--fixed-gap`; `fixed_gap` in the service): what is nested beside parts that were cut
before keeps this far from them; the gap between the new parts stays as it is. 0, or less than the gap between parts: the same gap.

**Alignment lines on every sheet** (also *Vectors ▸ Create ▸ Alignment Lines*): short open lines cut at the edges of a sheet, to lay
it on the machine again later exactly as it was. A line on the right or left edge gives the X, one on the top or bottom edge the
Y; all the lines of an edge have the same value. How many on each edge is set (one on the right and two on the top to begin with),
as are their length, the tool and the depth of their toolpath, and the room to the screws. They are in line with the screw holes of
the edge when it has some, between the screws, and on what is left past the parts: the material beside the parts goes with them. The
values (those of the G-code) are shown after the nesting, are in the job report, and can be asked for with *Values of the Alignment
Lines*. When the sheet is nested onto again, the lines on what is left stay and count, nothing is put on them, and new ones go in
line with them. `--lines [RIGHT,TOP,LEFT,BOTTOM]`; `lines` in the service.

**Screw holes that hold the plate down**: the nesting window has a table of the plates (the sheets that are there, every plate
of the stock, new sheets), each with settings of its own: size, distance from every edge, spacing, along the outline of a
leftover, a drilling toolpath. *The holes first* makes them obstacles, so the parts keep clear of them; *the parts first*
puts them where there is room. The settings of a plate of the stock are kept with the plate, the others with the project
(`nesting/plate_holes.py`).

Per plate: *quantity* (0 = as many as needed), *leftover* (used before new sheets)
and an own *thickness* (the sheet gets it, and so its toolpath depth and G-code).

## Nesting

**Nesting ▸ Nest Parts...** (Ctrl+Shift+N). Select the vectors to nest (or none for
everything on the sheet) and set the quantities of the parts. Besides the usual
settings (border gap, gap between parts, rotation, gravity, attempts, tolerance):

* **Place on** the current sheet first, all sheets first, or the stock and new
  sheets only. A sheet that already carries other vectors is used around them: the
  vectors that stay are obstacles that keep the gap between parts. A blank current
  sheet takes the *new sheet* size, as before.
* **On a sheet with parts on it** every free spot between them, *only past the parts* (the rectangle round what is on the
  sheet is left alone: once the parts are cut out, the material between them is gone), or *only the places I draw*. The tab
  **Place on the sheet** shows it: green is nested onto, red lines are left alone, grey stays. Dragging draws a place
  (several are possible; the corners catch the edges of the sheet and of the parts), a right click takes one away. What is
  drawn is used as drawn; the other two leave out what is narrower than *Leftover narrower than this is not used*. The
  places are kept with the project (`--area`, `--min-leftover`; `area`, `drawn`, `min_leftover` in the service).
* **Combined steps, as tight as possible** (*Rotation*): the angles of several steps together (90, 45, 15, 5 and 1 by
  default) and edges laid flush against each other. The first layouts are made with the coarse angles; then parts are taken
  out, turned and put back closer (`nesting/tight.py`). Any list of more than eight angles works like this. It always ends:
  after the time limit, but at least 20 seconds are taken for the small steps; *Finish now* beside the progress puts in the
  best layout so far (`--combined`; `combined`, `steps` in the service).
* **Squeeze parts in** also looks when everything lies on one plate already: a layout that gets clearly shorter with parts
  tilted or nearer to the edge is suggested (or taken).
* **Draw what is left of the sheets** draws it after the nesting as closed vectors on the layer *Waste*: the one piece past
  the parts, or everything round them (`--draw-rest past|all`; `rest` in the service).
* **Plates of the stock** tick the plates to use and change their quantities for
  this run.
* **Start new sheets when needed** off: only the leftovers and stock plates are
  used, whatever does not fit is reported.
* **Take the plates used out of the stock** counts the quantity of used plates down;
  a used up leftover leaves the stock. Undo restores it together with the sheets.

Every plate used becomes a **sheet** of its own size, outline and thickness, named
after the plate (*Leftover 1*, *Offcut 2*, ...). The border gap is kept to the edge of
the plate, to its holes and cut-outs; the gap between parts is kept between parts and
to what is fixed on a plate.

## Rows and columns: lining the parts up along X or Y

**Arrangement** (desktop: *Strategy* tab; page: *Dizme* / *Arrangement*; `--arrange` on the command line; `arrange` in the
service) decides how the parts are put down:

| | |
|---|---|
| **Free** (default) | the parts interlock at the best place of the feasible area, as described above: the least material |
| **Rows along X** | the parts are **lined up along the X axis, a row at a time**; the rows are stacked along Y |
| **Columns along Y** | the parts are **lined up along the Y axis, a column at a time**; the columns are stacked along X |

Rows and columns start in the **corner** chosen (bottom left, bottom right, top left, top right; `--corner bl|br|tl|tr`): the
first part is in that corner and the strips grow from it. A strip is as thick as the first part put in it (the biggest
first, in the order of the strip: tallest first for rows, widest first for columns), a part goes in the first strip it
fits in, at the angle (of those the rotation settings allow) that wastes the least of the strip's thickness, and the last
strip may grow while the plate has room. A part that fits no strip starts a new sheet like in free nesting.

It is **tidy and predictable** (a row shares its baseline, the order of the parts is the order of the strips, straight cuts
along a row), not the most economical: the parts are lined up by their **bounding boxes**, so an L-shaped part wastes the corner
that free nesting would have filled. The gap between parts and the border gap are kept as always, and the outlines are
checked against the plate: a plate that is not a rectangle, with parts fixed on it, is respected (a part slides along its
strip to a place that is on the plate). Squeezing and polishing are not used for strips; several attempts only try other
orders of the parts.

**Free nesting in one direction.** *Direction* (Strategy) says how the free nesting fills the sheet:

| Direction | The parts | What is left |
|---|---|---|
| **Along X** (default) | across the sheet first, the layout grows upwards | one strip across the whole width, on top |
| **Along Y** | up the sheet first, the layout grows to the right | one strip along the whole height, on the right |
| **Automatic** | every direction is tried, the layout with the least area is kept | wherever that layout leaves it |
| Smallest area / Lower left corner | gathered into the smallest rectangle / towards the corner | |

A direction chosen is **kept**: only it is tried, and of its layouts the one that is shortest along it wins (then the
least area), also when the best layout is polished, so the leftover strip is as big as it can be. With *Automatic* the
layouts are judged by their area only and any direction may win. On the command line `--direction along_x` (the older
`--gravity` / `--gravity-only` still work); in the engine `gravity` + `gravity_only` (`nesting.nest.DIRECTIONS`).
Settings saved before *Direction* existed are read as Along X, or as the direction they were kept to.

## Speed, progress and cancelling

Nesting runs in the background: once its window is closed with OK, the program is free — work on other sheets or in
other tabs, or start a nesting of another project. The status bar shows how far it is, with **Cancel** (it stops at
once and changes nothing). When it is over the layout goes into its project (one undo step) and a window says what was
placed; the view goes to the nested sheet only if you are still on the sheet it was started from. If the vectors being
nested (or the sheets nested onto) were changed meanwhile, the layout is not put in and nothing changes: nest again.
One nesting at a time per project; closing its tab cancels it. What keeps it fast:

* **Outline points per part** (default 300, 0 = no limit): a part whose outline has more
  points is simplified further before it is nested. Outlines from DXF files, text or traced
  curves can have hundreds of points, and the work grows with the square of that. The price is that such parts end
  up further from their neighbours: the old default of 40 made the letters of a text up to 6 mm fatter on every side,
  and 14 sets of texts in many fonts and sizes used 4 % more sheet than with 300 (in about the same time, the search
  having a time limit). A setting of 40 remembered from before is raised to 300.
  With a *Time limit*, a big job of curved parts gets a smaller budget when the first pass alone would take more than
  about 75 % of the time (the work grows with the parts squared and the points cubed: 212 letters at 300 points took
  474 s for one pass, at 100 points 173 s, at 40 points 49 s); the finest budget that fits is taken. Without a time
  limit the setting is used as it is. Plain parts (rectangles, rounded corners, L shapes) are not
  touched. *Outline tolerance* is the least that is simplified.
* Parts with the same outline (copies drawn separately, anywhere on the sheet) share their
  work; outlines that look the same when turned (a rectangle at 0° and 180°, a square at every
  quarter turn) are tried once.
* Only the neighbours that really get in the way of a part are looked at in detail.

Copies lying on top of each other are looked at once: identical outlines (a doubled drawing) count as one,
and a pile of more than about a hundred different shapes on one spot is refused with a message ("shapes lie on
top of each other"), because putting such a pile together takes minutes and cannot be interrupted.

The search itself is fast too: the no-fit polygons of the parts already placed are taken out of the feasible area once and
only the new ones at every further step (the area is never made again from scratch), a no-fit polygon is kept as an array with
its bounding box, and the convex pieces of a part are prepared once for all the sums they take part in. The layouts are the same
as before, place by place (checked), and the 543 letters of a real sign on three 156 x 305 cm sheets took 7.7 s for one
pass instead of 26.5 s, eight attempts 17 s instead of 51 s.

**Every processor.** A nesting uses all the processors of the computer (the same algorithm, its independent parts at
once): the no-fit polygons of every pair of parts are made on all of them; the attempts that do not depend on one
another (the plain orders: biggest first in every gravity, by side, by height ...) are laid out at once, one per
processor, and compared as one after the other would be (the best layout is the same); the random variations of the best
order come a round at a time, as many as there are processors; the polishing at the end runs as one search per
processor, the first with the random numbers one processor would use, the best kept. **Processor use** (Strategy)
sets how the helpers run: *low priority* (the default: the computer stays smooth, what you do meanwhile comes first),
*normal*, or *high* (the nesting comes first and ends soonest; other programs slow down). `--priority` on the command
line. On 113 curved parts (60 kinds, gears with 120 points, L shapes, frames with holes), 30
attempts without a time limit took 26 s on 4 processors instead of 68 s on one, with the same layout. With a *Time
limit* the time is used as before, by that many searches at once: more is tried in the same time. A small job (a few
seconds on one processor) is done without helpers: starting them would take longer. `IYICAM_NEST_PROCESSES` sets how
many (0 or 1: none). The result is the same every time on the same computer; on one with another number of processors
it may differ (as good, or better with more of them). On an NVIDIA graphics card there is an experimental way of its own
(below).

If nesting is still slow: fewer angles (90° steps instead of 15°), fewer *Optimisation
attempts*, fewer outline points. On the command line: `--max-points N`.

## Experimental: on the graphics card

**Settings > Preferences > Experimental > Nesting on the graphics card (NVIDIA)** (off by default; `--gpu` on the command
line). It needs an NVIDIA card and CuPy (`pip install cupy-cuda12x[ctk]`, or `pip install iyicam[gpu]`: the CUDA libraries
come with it, no CUDA Toolkit is needed). Switching it on offers to install CuPy when it is not there: into the
Python the program runs in, or, for the packaged program (which does not carry CuPy), into `~/.iyicam/gpu`, where it
is read from then. Without them, or for what the card does
not do (plates that are not rectangles, parts fixed on a plate, rows / columns, squeezing in, a least leftover, the
directions *Smallest area* and *Towards the corner*), the nesting is the usual one, unchanged; the status bar says why.

The card does not make no-fit polygons. The plate is a bitmap (about 2500 pixels along it: 1 mm on a 2440 mm plate), every
part at every angle too (the pixels it covers some of), and where a part can go is looked for at every pixel of the plate
at once, in the order of the direction (the first free place is the best); a free place is free. The part is then slid
the way the direction pulls it (left and down, or down and left) until it touches a part or the edge, worked out exactly
from the outlines, and marked on the plate where it really lies, so the parts lie against one another and the room the
pixels add is at most a pixel, the same everywhere. Many layouts are made side by side: the plain orders, then plate after
plate the next plate of the best few layouts filled in many ways, the fullest going on (what decides the plates a layout
takes is how full the ones before the last are). The best layout is checked exactly at the end (every part on its plate,
no two closer than the gap, with the same geometry as the usual way); a layout that fails the check is never taken.

Measured on an Intel Core i3-6098P (2 cores, 4 threads) with a GeForce GTX 960 (2 GB), six jobs of 113 to 127 curved parts
(60 kinds: gears, stars, L shapes, frames with holes, `tools/bench_nesting.py --seed 1 ... 6`), 30 attempts:

| job | the processors (4) | the graphics card |
|---|---|---|
| seed 1 | 63 s: 3 plates, 57.1 / 56.2 / 16.7 % | 19 s: 3 plates, 55.7 / 58.1 / 16.1 % |
| seed 2 | 70 s: 3 plates, 62.9 / 54.5 / 24.1 % | 17 s: 3 plates, 63.1 / 54.4 / 23.9 % |
| seed 3 | 105 s (other work ran meanwhile): 3 plates, 54.2 / 61.6 / 46.1 % | 35 s: 3 plates, 52.2 / 64.1 / 45.7 % |
| seed 4 | 74 s: 3 plates, 53.2 / 62.5 / 24.1 % | 17 s: 3 plates, 53.4 / 64.1 / 22.2 % |
| seed 5 | 86 s: 3 plates, 56.1 / 55.0 / 21.2 % | 20 s: 3 plates, 52.8 / 56.6 / 23.0 % |
| seed 6 | 84 s: 3 plates, 56.0 / 58.2 / 33.1 % | 18 s: 3 plates, 60.7 / 55.4 / 31.3 % |

So: 3.8 times faster, every layout valid, as many plates, and on five of the six jobs less on the last plate (the plates
before it fuller: what the nesting judges a layout by). It is still marked experimental until it has been used on real
jobs; the usual way stays the default.

## Using the least material

Nesting places the parts one by one at the best place of the feasible area. What "best" is and in which
order the parts come decides how much of the sheet is used, so several layouts are made and the best one
is kept: **Optimisation attempts** (default 30; 1 is one quick pass).

* The first attempt puts the biggest parts first in the *Direction* chosen. With *Along X* / *Along Y* it judges a
  place by the far edge of the part (where it reaches up / right), so of its angles the one that keeps the layout
  lowest wins (letters lie down); the next one by its near edge (rectangles keep their columns), and the better
  layout is kept.
  The following ones try (with *Automatic* only) the other directions (left, bottom, smallest area, shortest layout along X or Y) and other orders of
  the parts (by area, longest side, height, width). After those the best order is shuffled a little.
* A layout is better when it places more parts, then uses fewer (cheaper) sheets, then uses less of the last
  sheet: with a direction chosen it is shorter along it, otherwise the rectangle round the parts on it is smaller.
* When more than one plate was needed, the same parts are tried on **one plate less**: those that were left for the last plate go
  to the front, the others are laid round them, and again with whoever is left over then. (A long narrow part comes late by its
  area, finds no room and used to get a plate of its own.) This has some seconds of its own, 10 at most, also when the
  *Time limit* was used up by the first layouts.
* The best layout is polished (ruin and recreate): a few parts are taken out (the ones that set its extent, or a part
  and its neighbours) and put back where they fit best now, while the others stay; a change is kept when the layout
  gets shorter along the direction chosen (Automatic: when the rectangle round everything gets smaller), or as short
  with its parts lower down: the parts sink into the gaps step by step, and the room they leave lets a later step
  shorten the layout.
* With a *Time limit* the time that is left is used: the best order is shaken up (a few parts swapped, then more),
  laid out and polished again, and kept when it is better. The search stops early when nothing better came for a
  long while. On 14 sets of texts (3 to 7 words in 11 fonts, 40 to 400 mm, with bars, stars and L shapes) all this
  together used about 6 % less sheet than before.
* The work is shared between the attempts (the no-fit polygons are made once), so ten attempts cost a lot
  less than ten times one. The result is the same every time for the same settings.

**Time limit** (seconds, default 120, 0 = none; `--time-limit` on the command line): the search stops when the time is
up and keeps the best layout found so far, which is never worse than the first pass. The first pass is
always finished. A small job is done long before (the search stops when nothing better comes for a while); hundreds
of curved parts use less material with more time: 394 letters on 1000 x 2000 sheets used 4.8 % less sheet with
600 s than with 60 s (finer outlines for the first pass, more search after it). A remembered 30 s, the old default,
is raised to 120 s.

On a 2440 x 1220 sheet with 22 mixed parts (rounded rectangles, L, T and U shapes, circles, arrows) one pass
used 89 % of the sheet, the search 81-84 %; 24 rectangles of many sizes needed 2 sheets in one pass and 1 with
the search.

## Inner pieces and holes

* **Inner pieces stay with their part** (*Parts* in the dialog, `--group-inner`): whatever lies inside a part,
  the pieces in its holes too, moves with it. Off (the default): a piece in a hole is a part of its own and is
  nested separately, as before.
* **Place smaller parts in the holes of parts** (`--fill-holes`): the holes of a part (closed vectors inside
  it that hold nothing that stays, and holes inside the part's own vector, such as the counter of a letter) can
  take other parts. A part nests in a hole, around a part, in a hole of a hole... the parts keep the gap to
  the edge of the hole. Do not use it when the inner closed vectors are only drawn (engraved) and not cut
  through: their material is not removed. The cut order cuts a part nested in a hole before the hole.

## Rotation

How parts may turn is set in three steps, the most specific wins:

1. **Rotation** in the nesting dialog, for every part: *No rotation*, *0 / 180°*,
   90, 45 or 15° steps, **Steps of my own...** (any step in degrees, e.g. 22.5) or
   **List of angles...** (any angles, e.g. `0, 22.5, 90`).
2. **Rotation by layer**: every layer of the parts being nested has its own rule.
3. **Rotation of a part**: *Like its layer* (the default) or its own rule. Select
   several rows of the parts table and use **Apply** to set them together (the
   selected vectors, or everything on a layer).

The rules:

| Rule | Angles the part may take |
|---|---|
| As set above | the angles of the Rotation setting |
| Never rotate | 0° only (for materials with a grain, patterns, ...) |
| 0 / 180° only | 0° and 180° |
| Tilt up to ±X° | -X° ... +X° in steps of *Step of limited rotation* |
| Tilt up to ±X° or flipped 180° | the same and turned by 180° |
| Steps of X° | every X° round the circle |

The rules are saved with the project and stay when a nesting is undone. A part that
may not rotate (or only a little) is never tilted by squeezing either.

## Squeezing parts in

Sometimes a part does not fit although it would with a little give: tilted a few
degrees off its angle, or a few millimetres closer to the plate's edge than the
border gap. **Squeeze parts in** (off by default) looks for exactly that:

* **Tilt by up to** X° (in steps of *Tilt step*; 0 = never tilt) and
  **Closer to the edge by up to** Y mm (what a part may take from the border gap;
  0 = never).
* **Suggest it, I decide**: the layout is made as usual; when squeezing parts in
  would place parts that do not fit or save a plate, a window lists what would be
  done ("Part 3 x2: tilted 6°", "Part 5: 1 mm closer to the edge") and you choose
  **Squeeze them in** or **Keep it as it is**. **Squeeze in automatically** takes the
  better layout without asking. Nothing is offered when it would not help.
* The gentlest squeeze is used for every part: the smallest tilt first, then
  coming closer to the edge in four steps, then both. Parts that fit as they are
  stay as they are. The result lists every squeezed part and by how much.

## Sheets of any shape

A sheet made from a leftover has an **outline** (material only inside it), shown on
the drawing with the area outside shaded, and listed with *(shape)* in the sheets
panel. The outline can also be set by hand: draw the plate as closed vectors
(holes inside it), select them and use **Nesting ▸ Set Sheet Outline from Selected
Vectors** (the sheet is moved so the outline starts at X0 Y0, with everything on it);
**Clear Sheet Outline** (or the sheet properties) makes it a rectangle again.

The rest of the program knows the plate is not a rectangle:

* **Cut order.** The edge of the plate holds like a sheet's edge; beyond it there
  is nothing, so a piece of scrap enclosed by cuts and an outline's cut-out is
  recognised as loose, and a cut next to the cut-out is not. It is worked out as
  quickly as on a rectangle (the outside of the plate counts as cut already), so a
  welded plate with a hundred parts takes seconds, not minutes, and a cut found in
  loose scrap is moved forward as it is on a rectangle.
* **Smart start points** do not count on material beyond the outline.
* **Warnings** report a toolpath that cuts outside the outline.
* **Simulation** leaves no material outside the outline.
* **G-code** takes its origin from the bounding box of the plate, like any sheet.

## Command line

```
python -m iyicam nest job.icam -o nested.icam --leftover 900x600:2 --leftover 500x500
python -m iyicam nest job.icam -o nested.icam --stock leftovers.json --no-new-sheets
```

`--leftover WxH[:N]` adds rectangular leftovers (N of them), `--stock FILE` a stock
file, `--no-project-stock` ignores the stock saved in the project, `--no-new-sheets`
uses only those plates, `--keep-stock` keeps the used plates in the project's stock.

```
python -m iyicam nest job.icam -o nested.icam --iterations 20 --gravity reach_x --fill-holes
python -m iyicam nest job.icam -o nested.icam --angles 0,22.5,90 --rotate-layer Grain=none
python -m iyicam nest job.icam -o nested.icam --squeeze-angle 5 --squeeze-margin 3 --apply-squeeze
```

`--time-limit SECONDS` stops the search for a better layout after that long, `--group-inner` keeps
inner pieces with their outer part (see above), `--fill-holes` puts small parts into the holes of big ones.

`--angles LIST` any angles instead of `--rotation` (the step), `--rotate-layer
LAYER=RULE` (`none`, `flip`, `limit:X`, `limit-flip:X`, `step:X`, `default`; repeat
for more layers), `--tilt-step` the step of `limit:X`. `--squeeze-angle`,
`--squeeze-margin` and `--squeeze-step` set the limits of squeezing; a better layout is
printed as a suggestion, `--apply-squeeze` takes it.

## Stock file

```json
{"format": "iyicam-stock", "version": 1,
 "items": [{"name": "Offcut", "width": 700, "height": 300, "outline": null,
            "quantity": 2, "leftover": true, "thickness": null},
           {"name": "L leftover", "width": 500, "height": 400,
            "outline": [[[0, 0], [500, 0], [500, 200], [250, 200], [250, 400], [0, 400]]],
            "quantity": 1, "leftover": true, "thickness": 12.0}]}
```

`outline` lists polygons in the plate's own coordinates (origin at the lower left of
its bounding box); several polygons are outer boundaries and holes (even-odd).

## How it works

Parts are inflated by half the gap and placed one by one on a plate at the best vertex
of the feasible area: the area where the part lies inside the plate, outside the
no-fit polygons of the parts already placed. For a plate of any shape the part must
not touch the plate's boundary and must have its reference point in the material:
the boundary of the plate swept by the part is taken away from the plate shifted by
that reference point. The feasible area of such a plate has zero width slivers where a part
only touches the boundary with that point (lying outside the plate or in a hole), so the
position chosen is checked against the plate once more and the next best one is taken when it
fails. Plates, shapes and rotations are cached, so several plates of one kind cost no more than
one.

## Rectangles: the rectangle packer

Parts that are rectangles (or rectangles with rounded or cut corners: the box round the part holds at least 99 % of
it) on rectangular plates are packed by a rectangle packer (`iyicam/nesting/rects.py`, the MaxRects method) next
to the free-form nesting: it tries many orders of the parts and several rules, and its layout is taken only when it
is better than the free-form one (everything placed first, then fewer plates, then less used on the last plate), so a
job of other shapes is nested exactly as before. It is used when at least 80 % of the area is rectangles that may
turn by right angles only, no part holds others (*fill holes* off), the arrangement is free and squeezing is off;
a part that is not a rectangle (lettering, say) is packed as the box round it. A hand-made layout of 270 rectangles
that covers 90 % of its seven plates (the free-form nesting left 41 of them out) is packed completely, the gaps
and margins as asked, in a few seconds.
