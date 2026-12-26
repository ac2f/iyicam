/* iyiCAM web: the colours and the pictures of the drawing, painted as the desktop does (gui/looks.py). */
import G from "./geom.js";

const HEX = /^#[0-9a-f]{6}$/i;
const GRADIENT = /^(linear|radial)\(([^;]*);(.*)\)$/;

function gradient(fill) {
  const m = GRADIENT.exec(fill || "");
  if (!m) return null;
  const at = m[2].split(",").map(Number);
  const stops = m[3].split(",").map(s => { const [c, p] = s.trim().split(/\s+/); return [Math.min(1, Math.max(0, Number(p))), c]; });
  if (stops.length < 2 || at.some(Number.isNaN) || stops.some(([p, c]) => Number.isNaN(p) || !HEX.test(c))) return null;
  return { kind: m[1], at, stops };
}

function paint(ctx, fill, vec) {
  if (HEX.test(fill)) return fill;
  const g = gradient(fill);
  if (!g) return null;
  const b = G.vbox(vec), w = b.x1 - b.x0, hh = b.y1 - b.y0, cx = b.x0 + w / 2, cy = b.y0 + hh / 2;
  let q;
  if (g.kind === "linear") {
    const a = g.at[0] * Math.PI / 180, dx = Math.cos(a), dy = Math.sin(a), r = Math.abs(dx) * w / 2 + Math.abs(dy) * hh / 2;
    q = ctx.createLinearGradient(cx - dx * r, cy - dy * r, cx + dx * r, cy + dy * r);
  } else {
    const x = b.x0 + g.at[0] * w, y = b.y0 + g.at[1] * hh;
    q = ctx.createRadialGradient(x, y, 0, x, y, Math.max(1e-9, Math.hypot(w, hh) / 2));
  }
  for (const [p, c] of g.stops) q.addColorStop(p, c);
  return q;
}

const images = new Map();       // the pixels by the name the project keeps them under: an image, a canvas, or null (being read)
const read = data => new Promise((ok, no) => {
  const i = new Image();
  i.onload = () => ok(i); i.onerror = no;
  i.src = `data:${data.startsWith("/9j") ? "image/jpeg" : "image/png"};base64,${data}`;
});
async function load(name, d, done) {
  images.set(name, null);
  try {
    let img = await read(d.data);
    if (d.mask) {                                  // (how solid each spot is: a grey picture)
      const m = await read(d.mask), c = document.createElement("canvas");
      c.width = img.width; c.height = img.height;
      const x = c.getContext("2d");
      x.drawImage(m, 0, 0, c.width, c.height);
      const grey = x.getImageData(0, 0, c.width, c.height).data;
      x.clearRect(0, 0, c.width, c.height); x.drawImage(img, 0, 0);
      const px = x.getImageData(0, 0, c.width, c.height);
      for (let i = 3; i < grey.length; i += 4) px.data[i] = grey[i - 3];
      x.putImageData(px, 0, 0);
      img = c;
    }
    images.set(name, img);
    done();
  } catch { /* a picture this browser cannot read: its frame is drawn */ }
}

function picture(ctx, vec, project, done) {
  const ref = vec.picture, name = ref.image, stored = typeof name === "object" ? name : (project.images || {})[name];
  if (!stored || !stored.data) return;
  const key = typeof name === "object" ? stored.data : name;
  if (!images.has(key)) load(key, stored, done);
  const img = images.get(key), f = G.flatOf(vec);
  if (!img || !f.length || f[0].pts.length < 4) return;
  const [ll, lr, , ul] = f[0].pts, [a, b, c, d] = ref.crop || [0, 0, 1, 1];
  ctx.save();
  if (f.length > 1) {
    const p = new Path2D();
    for (const { pts } of f.slice(1)) { pts.forEach(([x, y], i) => (i ? p.lineTo(x, y) : p.moveTo(x, y))); p.closePath(); }
    ctx.clip(p, "evenodd");
  }
  ctx.transform(lr[0] - ll[0], lr[1] - ll[1], ll[0] - ul[0], ll[1] - ul[1], ul[0], ul[1]);
  ctx.drawImage(img, a * img.width, b * img.height, (c - a) * img.width, (d - b) * img.height, 0, 0, 1, 1);
  ctx.restore();
}

/** The picture or the fill of a vector (the context is in sheet coordinates); `done` is called when a picture was read. */
export function paintFill(ctx, vec, project, done) {
  if (vec.picture) { picture(ctx, vec, project, done); return; }
  const f = vec.fill && paint(ctx, vec.fill, vec);
  if (f) { ctx.fillStyle = f; ctx.fill(G.pathOf(vec), "evenodd"); }
}
/** The id of the topmost vector whose fill (or picture) is under the point: a click inside a coloured shape takes it. */
export function hitInside(vectors, x, y, ok) {
  for (let i = vectors.length - 1; i >= 0; i--) {
    const v = vectors[i], b = (v.fill || v.picture) && G.vbox(v);
    if (!b || x < b.x0 || x > b.x1 || y < b.y0 || y > b.y1 || !ok(v)) continue;
    const flats = G.flatOf(v).filter(f => f.closed), over = v.picture && flats.length > 1 ? flats.slice(1) : flats;
    if (over.filter(f => G.inside(f.pts, x, y)).length % 2) return v.id;
  }
  return null;
}
/** The colour of the vector's own line: null for the colour of its layer, "none" for no line. */
export const ownLine = vec => (vec.stroke === "none" ? "none" : HEX.test(vec.stroke || "") ? vec.stroke : null);
