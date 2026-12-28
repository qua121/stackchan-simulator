// The default face as the device draws it: the arithmetic of m5stack-avatar's Face.cpp, Eye.cpp,
// Mouth.cpp and Effect.h (MIT, Shinya Ishikawa) with its integers, one pixel at a time.
const W = 320, H = 240;
const int = Math.trunc;
const div = (a, b) => int(a / b);

class Bitmap {
  constructor() { this.on = new Uint8Array(W * H); }

  _set(test, on) {
    for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) if (test(x, y)) this.on[y * W + x] = on;
  }

  rect(x, y, w, h, on = 1) {
    [x, y, w, h] = [x, y, w, h].map(int);
    this._set((px, py) => px >= x && px < x + w && py >= y && py < y + h, on);
  }

  circle(x, y, r, on = 1) { this._set((px, py) => (px - x) ** 2 + (py - y) ** 2 <= (r + 0.5) ** 2, on); }

  triangle(points, on = 1) {
    const p = points.map((at) => at.map(int));
    this._set((px, py) => {
      const sides = p.map(([x, y], i) => {
        const [nx, ny] = p[(i + 1) % 3];
        return (nx - x) * (py - y) - (ny - y) * (px - x);
      });
      return sides.every((s) => s >= 0) || sides.every((s) => s <= 0);
    }, on);
  }
}

/** `breath` is -1..1, `gaze` [horizontal, vertical] in -1..1, `open` the mouth. */
export function deviceFace(expression, breath, open, gaze, eyesOpen) {
  const it = new Bitmap();
  const h = int(4 + 56 * open), w = int(50 + 40 * (1 - open));
  it.rect(163 - div(w, 2), int(148 + breath * 3) - div(h, 2) + breath * 2, w, h);

  for (const [top, left, isLeft] of [[93, 90, false], [96, 230, true]]) {
    const r = 8, x = left + int(gaze[0] * 3), y = int(top + breath * 3) + int(gaze[1] * 3);
    if (!eyesOpen) {
      it.rect(x - r, y - 2, r * 2, 4);
      continue;
    }
    it.circle(x, y, r);
    if (expression === 'angry' || expression === 'sad') {
      const [x0, y0, x1] = [x - r, y - r, x + r];
      it.triangle([[x0, y0], [x1, y0], [isLeft !== (expression === 'sad') ? x0 : x1, y0 + r]], 0);
    }
    if (expression === 'happy') {
      it.circle(x, y, int(r / 1.5), 0);
      it.rect(x - r, y, r * 2 + 4, r + 2, 0);
    }
    if (expression === 'sleepy') it.rect(x - r, y - r, r * 2 + 4, r + 2, 0);
  }

  if (expression === 'doubt') {
    const y = 110 + Math.floor(5 * -breath), r = 7 + Math.floor(7 * 0.2 * -breath);
    const a = int((Math.sqrt(3) * r) / 2);
    it.circle(290, y, r);
    it.triangle([[290, y - r * 2], [290 - a, y - r * 0.5], [290 + a, y - r * 0.5]]);
  } else if (expression === 'angry') {
    const r = int(12 + Math.abs(12 * 0.4 * breath)), third = div(r, 3), wide = div(r * 2, 3);
    it.rect(280 - third, 50 - r, wide, r * 2);
    it.rect(280 - r, 50 - third, r * 2, wide);
    it.rect(280 - third + 2, 50 - r, wide - 4, r * 2, 0);
    it.rect(280 - r, 50 - third + 2, r * 2, wide - 4, 0);
  } else if (expression === 'happy') {
    const r = 12 + Math.floor(12 * 0.4 * breath), half = div(r, 2), a = (Math.SQRT2 * r) / 4;
    it.circle(280 - half, 50, half);
    it.circle(280 + half, 50, half);
    for (const tip of [50, 50 + half + 2 * a]) {
      it.triangle([[280, tip], [280 - half - a, 50 + a], [280 + half + a, 50 + a]]);
    }
  } else if (expression === 'sad') {
    const r = int(30 + Math.abs(6 * breath));
    it.rect(255, 0, 3, div(r, 2));
    it.rect(270, 0, 3, div(r * 3, 4));
    it.rect(285, 0, 3, r);
  }
  return it.on;
}
