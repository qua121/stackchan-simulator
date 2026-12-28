// The parts of a browser that the dashboard's modules use, for tests in Node.js.
import { readFileSync } from 'node:fs';

const WEB = new URL('../../src/stackchan_sim/web/', import.meta.url);
const JS = new URL('static/js/', WEB);
const ADDONS = new URL('static/vendor/', WEB);
let loads = 0;

/** A file of the web interface, such as 'static/index.html'. */
export const read = (path) => readFileSync(new URL(path, WEB), 'utf8');

const asUrl = (source) => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`;
const urls = new Map(); // of three.js, which has to be one and the same for all

/** Put the places of the imported modules into a source, as the import map of the page does. */
function resolve(source, directory, fakes) {
  return source.replace(/( from )(['"])([^'"\n]+)\2/g, (_, from, quote, name) => {
    if (fakes[name]) return `${from}'${asUrl(resolve(fakes[name], directory, {}))}'`; // it may import the real one
    const file = name === 'three' ? new URL('three.module.js', ADDONS)
      : new URL(name.replace('three/addons/', ADDONS.href), directory);
    if (!urls.has(file.href)) urls.set(file.href, asUrl(resolve(readFileSync(file, 'utf8'), file, fakes)));
    return `${from}'${urls.get(file.href)}'`;
  });
}

/** Import a module of the dashboard afresh. Works without a package.json, in any Node.js.
 *  `fakes` are sources to use in place of the modules that it imports. */
export function load(name, fakes = {}) {
  const file = new URL(name, JS);
  return import(asUrl(`${resolve(readFileSync(file, 'utf8'), file, fakes)}\n// ${loads++}`));
}

export function setGlobal(name, value) {
  Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
}

/** A clock and frames that only move when told to. */
export class Clock {
  constructor() {
    this.now = 0;
    this.frames = [];
    setGlobal('performance', { now: () => this.now });
    setGlobal('requestAnimationFrame', (draw) => this.frames.push(draw));
  }

  frame(now = this.now) {
    this.now = now;
    for (const draw of this.frames.splice(0)) draw(now);
  }
}

export class FakeElement {
  constructor(tag) {
    this.tag = tag;
    this.attributes = {};
    this.children = [];
    this.textContent = '';
  }

  get firstChild() { return this.children[0] ?? null; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  appendChild(child) { this.children.push(child); return child; }
  insertBefore(child, before) {
    this.children.splice(before ? this.children.indexOf(before) : this.children.length, 0, child);
  }

  find(tag) {
    return this.children.flatMap((c) => [...(c.tag === tag ? [c] : []), ...c.find(tag)]);
  }
}

const inside = (points, x, y) => {
  let winding = 0;
  points.forEach(([x1, y1], i) => {
    const [x2, y2] = points[(i + 1) % points.length];
    const side = (x2 - x1) * (y - y1) - (x - x1) * (y2 - y1);
    if (y1 <= y && y2 > y && side > 0) winding++;
    if (y1 > y && y2 <= y && side < 0) winding--;
  });
  return winding !== 0;
};

/** A 2D canvas that remembers what was painted, so that a test can ask for one pixel. */
export class FakeCanvas {
  constructor() {
    this.painted = [];   // { inside(x, y), color }
    this.texts = [];     // { text, x, y, align, ... }, where they are on the screen
    this.images = [];    // { image, x, y, width, height }
    this.lines = [];     // { points, color }
    this.context = new FakeContext(this);
  }

  getContext() { return this.context; }
  toDataURL(type, quality) { return `data:${type};base64,${quality}`; }

  clear() { this.painted = []; this.texts = []; this.images = []; this.lines = []; }

  /** The colour in the middle of a pixel. */
  pixel(x, y) {
    return this.painted.findLast((shape) => shape.inside(x + 0.5, y + 0.5))?.color ?? null;
  }

  /** [left, top, right, bottom] of the pixels of a colour, within an area of the same form. */
  box(color, [left, top, right, bottom] = [0, 0, 319, 239]) {
    let found = null;
    for (let y = top; y <= bottom; y++) {
      for (let x = left; x <= right; x++) {
        if (this.pixel(x, y) !== color) continue;
        found ??= [x, y, x, y];
        found = [Math.min(found[0], x), found[1], Math.max(found[2], x), y];
      }
    }
    return found;
  }
}

class FakeContext {
  constructor(canvas) {
    this.canvas = canvas;
    this.state = { matrix: [1, 0, 0, 1, 0, 0], clips: [] };
    this.saved = [];
    this.paths = [];
  }

  save() { this.saved.push({ ...this.state }); }
  restore() { if (this.saved.length) this.state = this.saved.pop(); }
  _multiply([a, b, c, d, e, f]) {
    const [A, B, C, D, E, F] = this.state.matrix;
    this.state.matrix = [
      A * a + C * b, B * a + D * b, A * c + C * d, B * c + D * d, A * e + C * f + E, B * e + D * f + F,
    ];
  }

  translate(x, y) { this._multiply([1, 0, 0, 1, x, y]); }
  rotate(t) { this._multiply([Math.cos(t), Math.sin(t), -Math.sin(t), Math.cos(t), 0, 0]); }
  _at(x, y) {
    const [a, b, c, d, e, f] = this.state.matrix;
    return [a * x + c * y + e, b * x + d * y + f];
  }

  beginPath() { this.paths = []; }
  moveTo(x, y) { this.paths.push([this._at(x, y)]); }
  lineTo(x, y) {
    if (!this.paths.length) this.paths.push([]);
    this.paths.at(-1).push(this._at(x, y));
  }

  rect(x, y, w, h) { this.roundRect(x, y, w, h, 0); }
  roundRect(x, y, w, h, radius) {
    const r = Math.min(radius, w / 2, h / 2);
    const corners = [[x + w - r, y + r, -1], [x + w - r, y + h - r, 0], [x + r, y + h - r, 1], [x + r, y + r, 2]];
    this.paths.push(corners.flatMap(([cx, cy, quarter]) => Array.from({ length: 13 }, (_, i) => {
      const t = ((quarter + i / 12) * Math.PI) / 2;
      return this._at(cx + r * Math.cos(t), cy + r * Math.sin(t));
    })));
  }

  arc(x, y, r, from, to) { this.ellipse(x, y, r, r, 0, from, to); }
  ellipse(x, y, rx, ry, turn, from, to) {
    if (turn) throw new Error('not made for a turned ellipse');
    this.paths.push(Array.from({ length: 180 }, (_, i) => {
      const t = from + (i / 180) * Math.min(to - from, 2 * Math.PI);
      return this._at(x + rx * Math.cos(t), y + ry * Math.sin(t));
    }));
  }

  bezierCurveTo(x1, y1, x2, y2, x, y) {
    const p = [this.paths.at(-1).at(-1), this._at(x1, y1), this._at(x2, y2), this._at(x, y)];
    for (let i = 1; i <= 30; i++) {
      const t = i / 30;
      const k = [(1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3];
      this.paths.at(-1).push([0, 1].map((axis) => p.reduce((sum, at, j) => sum + k[j] * at[axis], 0)));
    }
  }

  _paint(paths) {
    const { clips } = this.state;
    const xs = paths.flat().map(([x]) => x), ys = paths.flat().map(([, y]) => y);
    const [left, top, right, bottom] = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
    this.canvas.painted.push({
      color: this.fillStyle,
      inside: (x, y) => x >= left && x <= right && y >= top && y <= bottom
        && paths.some((p) => inside(p, x, y)) && clips.every((p) => inside(p, x, y)),
    });
  }

  clip() { this.state.clips = [...this.state.clips, ...this.paths]; }
  fill() { this._paint(this.paths); }
  fillRect(x, y, w, h) {
    this._paint([[this._at(x, y), this._at(x + w, y), this._at(x + w, y + h), this._at(x, y + h)]]);
  }

  stroke() {
    const { strokeStyle: color, lineWidth: width } = this;
    for (const points of this.paths) this.canvas.lines.push({ points, color, width });
  }

  strokeRect(x, y, w, h) {
    const points = [this._at(x, y), this._at(x + w, y), this._at(x + w, y + h), this._at(x, y + h)];
    this.canvas.lines.push({ points, color: this.strokeStyle, width: this.lineWidth });
  }

  // Every character is 10 px wide
  measureText(text) { return { width: 10 * [...text].length }; }
  fillText(text, x, y, maxWidth) {
    [x, y] = this._at(x, y);
    const { textAlign: align, textBaseline: baseline, font, fillStyle: color } = this;
    const [clip] = this.state.clips;
    this.canvas.texts.push({ text, x, y, align, baseline, font, color, maxWidth, clip });
  }

  drawImage(image, x, y, width = image.width, height = image.height) {
    [x, y] = this._at(x, y);
    this.canvas.images.push({ image, x, y, width, height });
  }
}

/** Web Audio, which writes down what was started and when. */
export class FakeAudioContext {
  static all = [];

  constructor(options = {}) {
    FakeAudioContext.all.push(this);
    Object.assign(this, { currentTime: 0, state: 'suspended', sampleRate: 48000, started: [], ...options });
    this.destination = { name: 'speaker' };
    this.audioWorklet = { addModule: async (url) => { this.module = url; } };
  }

  async resume() { this.state = 'running'; }
  async suspend() { this.state = 'suspended'; }
  close() { this.state = 'closed'; }

  _node(more) {
    return { connect(to) { this.to = to; return to; }, ...more };
  }

  _source(more) {
    const { started } = this;
    return this._node({
      ...more,
      start(at) { this.at = at; started.push(this); },
      stop(at) { this.stoppedAt = at ?? 'now'; },
    });
  }

  createGain() {
    const changes = [];
    return this._node({
      gain: {
        value: 1,
        changes,
        setValueAtTime: (value, at) => changes.push([value, at]),
        exponentialRampToValueAtTime: (value, at) => changes.push([value, at]),
      },
    });
  }

  createOscillator() { return this._source({ frequency: { value: 440 } }); }
  createBufferSource() { return this._source({ buffer: null }); }
  createMediaStreamSource(stream) { this.microphone = this._node({ stream }); return this.microphone; }
  createBuffer(channels, length, rate) {
    const samples = Array.from({ length: channels }, () => new Float32Array(length));
    return {
      length, sampleRate: rate, duration: length / rate, numberOfChannels: channels,
      getChannelData: (channel) => samples[channel],
    };
  }
}
