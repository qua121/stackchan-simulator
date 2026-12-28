// Expected places are read from the official code: m5stack-avatar (Face.cpp, Eye.cpp, Mouth.cpp,
// Effect.h, Balloon.h, BatteryIcon.h) and the product's firmware (avatar/skins/default, ws_call.cpp).
import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { Clock, FakeCanvas, load, setGlobal } from './browser.mjs';
import { deviceFace } from './m5stack_avatar.mjs';

const WHITE = '#ffffff', BLACK = '#000000', RED = '#eb5545', GREEN = '#67ce67';
const NEUTRAL = 0, HAPPY = 1, SLEEPY = 2, DOUBT = 3, SAD = 4, ANGRY = 5;
// m5stack-avatar breathes once in 5 s
const REST = 0, BREATH_IN = 1250, BREATH_OUT = 3750;
const RIGHT_EYE = [60, 70, 120, 120], LEFT_EYE = [200, 70, 260, 120], MOUTH = [80, 110, 250, 235];
const CORNER = [250, 0, 319, 69]; // where the effects are

let FaceRenderer, clock, face, canvas, images, chance;

beforeEach(async () => {
  clock = new Clock();
  images = [];
  chance = 0.999;
  Math.random = () => chance;
  setGlobal('document', { createElement: () => new FakeCanvas() });
  setGlobal('Image', class {
    constructor() { this.width = 0; this.height = 0; images.push(this); }
    arrive(width, height) { Object.assign(this, { width, height }); this.onload(); }
  });
  ({ FaceRenderer } = await load('face_renderer.js'));
  start();
});

function start() {
  face = new FaceRenderer();
  ({ canvas } = face);
}

function draw(now = clock.now) {
  canvas.clear();
  clock.frame(now);
  assert.deepEqual([canvas.context.saved, canvas.context.state.clips], [[], []]); // nothing is left for the next frame
  return canvas;
}

const text = (wanted) => canvas.texts.find((t) => t.text === wanted);

/** [size in px, x, y, align, color] of a text, which must stand on its middle line. */
function style(wanted) {
  const { font, x, y, align, baseline, color } = text(wanted);
  assert.equal(baseline, 'middle');
  return [Number(font.match(/^(\d+)px (sans-serif|monospace)$/)[1]), x, y, align, color];
}

// --- m5stack-avatar ------------------------------------------------------ //

test('is as large as the screen of the device', () => {
  assert.deepEqual([canvas.width, canvas.height], [320, 240]);
});

test('the resting face: eyes of 17 px and a flat mouth', () => {
  draw(REST);
  assert.equal(canvas.pixel(0, 0), BLACK);
  assert.deepEqual(canvas.box(WHITE, RIGHT_EYE), [82, 85, 98, 101]); // around (90, 93)
  assert.deepEqual(canvas.box(WHITE, LEFT_EYE), [222, 88, 238, 104]); // around (230, 96)
  assert.deepEqual(canvas.box(WHITE, MOUTH), [118, 146, 207, 149]); // 90 x 4
  assert.equal(canvas.box(WHITE, CORNER), null);
});

test('breathing moves the face by up to 3 px, and the mouth by 2 more', () => {
  draw(BREATH_IN);
  assert.deepEqual(canvas.box(WHITE, RIGHT_EYE), [82, 88, 98, 104]);
  assert.deepEqual(canvas.box(WHITE, MOUTH), [118, 151, 207, 154]);
  draw(BREATH_OUT);
  assert.deepEqual(canvas.box(WHITE, RIGHT_EYE), [82, 82, 98, 98]);
  assert.deepEqual(canvas.box(WHITE, MOUTH), [118, 141, 207, 144]);
});

for (const [open, w, h] of [[0, 90, 4], [0.5, 70, 32], [1, 50, 60], [-1, 90, 4], [2, 50, 60]]) {
  test(`the mouth open by ${open} is ${w} x ${h}`, () => {
    face.update({ mouthOpen: open });
    const [left, top, right, bottom] = draw(REST).box(WHITE, MOUTH);
    assert.deepEqual([right - left + 1, bottom - top + 1], [w, h]);
    assert.deepEqual([left, top], [163 - w / 2, 148 - h / 2]);
  });
}

test('happy: only the top of the eyes, as an arch, and a heart', () => {
  face.update({ expression: HAPPY });
  draw(REST);
  assert.deepEqual(canvas.box(WHITE, RIGHT_EYE), [82, 85, 98, 92]);
  assert.equal(canvas.pixel(90, 90), BLACK);
  assert.equal(canvas.pixel(90, 86), WHITE);
  assert.equal(canvas.pixel(274, 50), WHITE);
  assert.equal(canvas.pixel(286, 50), WHITE);
  assert.equal(canvas.pixel(280, 60), WHITE);
  assert.equal(canvas.pixel(280, 45), BLACK); // between the two halves
  const [left, top, right, bottom] = canvas.box(WHITE, CORNER);
  assert.deepEqual([left, top, right], [268, 44, 292]);
  assert.ok(bottom >= 62 && bottom <= 64); // the point: 50 + 6 + 2 * 4.24
});

test('sleepy: only the bottom of the eyes, and two bubbles', () => {
  face.update({ expression: SLEEPY });
  draw(REST);
  assert.deepEqual(canvas.box(WHITE, RIGHT_EYE), [82, 95, 98, 101]);
  const circles = canvas.lines.map(({ points }) => {
    const xs = points.map(([x]) => x), ys = points.map(([, y]) => y);
    const mid = (v) => (Math.min(...v) + Math.max(...v)) / 2 - 0.5;
    return [mid(xs), mid(ys), (Math.max(...xs) - Math.min(...xs)) / 2].map(Math.round);
  });
  assert.deepEqual(circles, [[290, 40, 10], [288, 38, 2], [270, 52, 6], [269, 51, 1]]);
});

test('doubt: a drop of sweat, and eyes as at rest', () => {
  face.update({ expression: DOUBT });
  draw(REST);
  assert.deepEqual(canvas.box(WHITE, RIGHT_EYE), [82, 85, 98, 101]);
  const drop = canvas.box(WHITE, [270, 80, 319, 130]);
  assert.deepEqual([drop[0], drop[2], drop[3]], [283, 297, 117]);
  assert.ok(drop[1] >= 96 && drop[1] <= 97); // 14 px above its middle
  assert.equal(canvas.pixel(290, 100), WHITE);
  assert.equal(canvas.pixel(284, 100), BLACK);
});

test('angry: the eyelids fall to the inside, sad: to the outside', () => {
  // [upper left, upper right] corner of an eye
  const corners = (x, y) => [canvas.pixel(x - 5, y - 3), canvas.pixel(x + 5, y - 3)];
  face.update({ expression: ANGRY });
  draw(REST);
  assert.deepEqual(corners(90, 93), [WHITE, BLACK]);
  assert.deepEqual(corners(230, 96), [BLACK, WHITE]);
  face.update({ expression: SAD });
  draw(REST);
  assert.deepEqual(corners(90, 93), [BLACK, WHITE]);
  assert.deepEqual(corners(230, 96), [WHITE, BLACK]);
  assert.equal(canvas.pixel(90, 99), WHITE);
});

test('angry: the outline of a cross', () => {
  face.update({ expression: ANGRY });
  draw(REST);
  assert.deepEqual(canvas.box(WHITE, CORNER), [268, 38, 291, 61]);
  assert.equal(canvas.pixel(280, 50), BLACK);
  assert.equal(canvas.pixel(276, 40), WHITE);
  assert.equal(canvas.pixel(280, 40), BLACK);
  assert.equal(canvas.pixel(270, 46), WHITE);
  draw(BREATH_OUT); // it grows both ways
  assert.deepEqual(canvas.box(WHITE, CORNER), [264, 34, 295, 65]);
});

test('sad: three lines from the top', () => {
  face.update({ expression: SAD });
  draw(REST);
  assert.deepEqual([255, 270, 285].map((x) => canvas.box(WHITE, [x - 3, 0, x + 5, 60])),
    [[255, 0, 257, 14], [270, 0, 272, 21], [285, 0, 287, 29]]);
  draw(BREATH_IN);
  assert.deepEqual(canvas.box(WHITE, [280, 0, 290, 60]), [285, 0, 287, 35]);
});

test('the effects breathe', () => {
  const size = (expression, now, area) => {
    face.update({ expression });
    const [left, , right] = draw(now).box(WHITE, area);
    return right - left;
  };
  assert.ok(size(HAPPY, BREATH_IN, CORNER) > size(HAPPY, BREATH_OUT, CORNER));
  const sweat = [270, 80, 319, 130];
  assert.ok(size(DOUBT, BREATH_IN, sweat) < size(DOUBT, BREATH_OUT, sweat)); // the other way
});

const NAMES = ['neutral', 'happy', 'sleepy', 'doubt', 'sad', 'angry'];
// ms, mouth, gaze up or down (a turn to the side would tilt the picture)
const MOMENTS = [[0, 0, 0], [400, 0.33, 0.9], [1250, 0.7, -0.9], [1700, 0, 0.4], [2900, 1, 0], [3300, 0.51, -1], [3750, 0.2, 1]];
for (const [expression, name] of NAMES.entries()) {
  test(`${name}: the same pixels as on the device, at any time of a breath`, () => {
    for (const [now, open, gaze] of MOMENTS) {
      for (const eyesOpen of [true, false]) {
        face.update({ expression, mouthOpen: open, eyes: [0, gaze] });
        face._blinkOpen = eyesOpen ? 1 : 0;
        face._blinkCloseUntil = Infinity;
        draw(now);
        const wanted = deviceFace(name, Math.sin((now / 5000) * 2 * Math.PI), open, [0, gaze], eyesOpen);
        const different = [];
        wanted.forEach((on, i) => {
          if ((canvas.pixel(i % 320, Math.floor(i / 320)) === WHITE) !== (on === 1)) different.push([i % 320, Math.floor(i / 320)]);
        });
        // The edges of triangles belong to the triangle on the device; only an ideal line has none
        const allowed = { neutral: 0, happy: 8, sleepy: 0, doubt: 5, sad: 5, angry: 5 }[name];
        assert.ok(different.length <= allowed, `${now} ms, ${different.length}: ${different.join(' ')}`);
      }
    }
  });
}

test('an unknown expression is drawn as neutral', () => {
  face.update({ expression: 9 });
  draw(REST);
  assert.deepEqual(canvas.box(WHITE, RIGHT_EYE), [82, 85, 98, 101]);
  assert.equal(canvas.box(WHITE, CORNER), null);
});

test('blinks: a line of 16 x 4 for 0.3 to 0.5 s', () => {
  chance = 0;
  start();
  draw(2499);
  const height = () => { const [, top, , bottom] = canvas.box(WHITE, RIGHT_EYE); return bottom - top + 1; };
  assert.equal(height(), 17);
  draw(2500);
  const [left, , right] = canvas.box(WHITE, RIGHT_EYE);
  assert.deepEqual([right - left + 1, height()], [16, 4]);
  draw(2799);
  assert.equal(height(), 4);
  draw(2800);
  assert.equal(height(), 17);
  draw(5299);
  assert.equal(height(), 17);
  draw(5300);
  assert.equal(height(), 4);
});

test('the longest times between blinks, and of a blink', () => {
  const closed = (now) => { const [, top, , bottom] = draw(now).box(WHITE, RIGHT_EYE); return bottom - top === 3; };
  chance = 1;
  start();
  assert.deepEqual([4499, 4500, 4989, 4990, 9489, 9490].map(closed), [false, true, true, false, false, true]);
});

test('looks elsewhere every 0.5 to 2.5 s', () => {
  const looks = (now) => { draw(now); return face._gaze().y; };
  chance = 0;
  start();
  face.update({ gazeMode: 'saccade' });
  assert.equal(looks(499), 0);
  assert.equal(looks(500), -1);
  chance = 1; // the look at 1000 also decides on the next: 2.5 s
  assert.deepEqual([looks(999), looks(1000)], [-1, 1]);
  chance = 0.75;
  assert.deepEqual([looks(3499), looks(3500)], [1, 0.5]);
});

const LIMITS = { panRange: 2, tiltRange: { min: 0, max: 1 } };

test('the eyes follow the head by up to 3 px, and the face leans by 5 degrees', () => {
  face.update({ pan: 0, tilt: 1, ...LIMITS });
  assert.deepEqual(draw(REST).box(WHITE, RIGHT_EYE), [82, 82, 98, 98]); // up
  face.update({ pan: 0, tilt: 0, ...LIMITS });
  assert.deepEqual(draw(REST).box(WHITE, RIGHT_EYE), [82, 88, 98, 104]); // down
  face.update({ pan: 2, tilt: 0.5, ...LIMITS });
  const middle = ([left, top, right, bottom]) => [(left + right + 1) / 2, (top + bottom + 1) / 2];
  const turned = (x, y, degrees) => {
    const t = (degrees * Math.PI) / 180;
    return [160 + (x - 160) * Math.cos(t) - (y - 120) * Math.sin(t), 120 + (x - 160) * Math.sin(t) + (y - 120) * Math.cos(t)];
  };
  const eye = middle(draw(REST).box(WHITE, [60, 60, 120, 120]));
  const expected = turned(93.5, 93.5, 5);
  eye.forEach((v, i) => assert.ok(Math.abs(v - expected[i]) <= 1, `${eye} is not ${expected}`));
  face.update({ pan: 1, tilt: 0.5, ...LIMITS });
  const half = middle(draw(REST).box(WHITE, [60, 60, 120, 120]));
  turned(91.5, 93.5, 2.5).forEach((v, i) => assert.ok(Math.abs(v - half[i]) <= 1));
  face.update({ pan: -9, tilt: 0.5, ...LIMITS }); // beyond the range
  const other = middle(draw(REST).box(WHITE, [60, 60, 120, 120]));
  turned(87.5, 93.5, -5).forEach((v, i) => assert.ok(Math.abs(v - other[i]) <= 1));
});

test('the eyes look by the place of the tilt within its range', () => {
  const y = (tilt) => { face.update({ tilt, tiltRange: { min: 1, max: 2 } }); return face._gaze().y; };
  assert.deepEqual([y(1), y(1.25), y(1.5), y(2), y(0), y(9)], [1, 0.5, 0, -1, 1, -1]);
});

test('without a range the eyes stay; a range of nothing does not break them', () => {
  face.update({ pan: 1, tilt: 1 });
  assert.deepEqual(draw(REST).box(WHITE, RIGHT_EYE), [82, 85, 98, 101]);
  face.update({ tilt: 0.5, tiltRange: { min: 0.5, max: 0.5 } });
  assert.deepEqual(draw(REST).box(WHITE, RIGHT_EYE), [82, 85, 98, 101]);
});

test('the eyes that the server gives come before those from the angles', () => {
  face.update({ pan: 0, tilt: 1, ...LIMITS, eyes: [0, 1] });
  assert.deepEqual(draw(REST).box(WHITE, RIGHT_EYE), [82, 88, 98, 104]);
});

test('a saccade ignores the head, and "both" adds the two', () => {
  const top = () => draw().box(WHITE, [60, 60, 120, 125])[1];
  chance = 0.5; // the middle: no turn
  clock.now = 0;
  face.update({ pan: 0, tilt: 0, ...LIMITS, gazeMode: 'saccade' });
  assert.equal(top(), 85);
  // only the vertical part: the first number is x
  const numbers = [0.5, 0, 0.5];
  Math.random = () => numbers.shift() ?? 0.5;
  clock.now = 2500; // breath 0 again
  assert.equal(top(), 82);
  face.update({ gazeMode: 'both' });
  assert.equal(top(), 86); // 1 - 0.35 of 3 px
  face.update({ gazeMode: 'follow' });
  assert.equal(top(), 88);
  Object.assign(face, { gazeMode: 'both', _followX: 0.5, _saccadeX: 1, _followY: 0.5, _saccadeY: 0.2 });
  assert.deepEqual(face._gaze(), { x: 0.85, y: 0.57 });
});

test('the balloon: an ellipse as wide as the text, which may leave the screen', () => {
  face.update({ speech: 'ABCｱあ' }); // 4 * 16 + 32 px
  draw(REST);
  assert.deepEqual(canvas.box(WHITE, [100, 170, 319, 239]), [124, 181, 315, 239]); // the tip of the tail is at 180
  const it = text('ABCｱあ');
  assert.deepEqual([it.x, it.y, it.align, it.color, it.maxWidth], [225 - 16, 220, 'center', BLACK, 96]);
  assert.equal(canvas.pixel(190, 187), WHITE); // the tail
  assert.deepEqual(style('ABCｱあ').slice(0, 1), [32]);
  face.update({ mouthOpen: 1 }); // the balloon has a black edge of 2 px over the mouth
  face.update({ speech: 'ああああ' });
  draw(REST);
  assert.equal(canvas.pixel(180, 177), WHITE);
  assert.equal(canvas.pixel(181, 180), BLACK);
  face.update({ speech: null, mouthOpen: 0 });
  draw(REST);
  assert.equal(canvas.texts.length, 0);
  assert.equal(canvas.box(WHITE, [100, 170, 319, 239]), null);
});

test('a number that is missing keeps the last one', () => {
  face.update({ expression: SAD, mouthOpen: 1 });
  face.update({});
  draw(REST);
  assert.equal(canvas.pixel(285, 20), WHITE);
  assert.equal(canvas.pixel(163, 170), WHITE);
});

// --- AI_StackChan_Ex ------------------------------------------------------ //

test('the battery: its frame, filled from the right', () => {
  face.battery = { level: 50, charging: false };
  draw(REST);
  assert.deepEqual(canvas.box(WHITE, CORNER), [305, 5, 319, 19]);
  const frames = canvas.lines.map(({ points: [a, , c] }) => [...a, ...c]);
  assert.deepEqual(frames, [[285.5, 10.5, 289.5, 14.5], [290.5, 5.5, 319.5, 19.5]]);
  face.battery = { level: 7, charging: false };
  assert.deepEqual(draw(REST).box(WHITE, CORNER), [318, 5, 319, 19]); // 2.1 px
});

test('the battery shows a flash while charging', () => {
  face.battery = { level: 90, charging: true };
  draw(REST);
  assert.equal(canvas.pixel(303, 10), BLACK);
  assert.equal(canvas.pixel(295, 10), WHITE);
  const lines = canvas.lines.slice(2).map(({ points: [a, b] }) => [...a, ...b]);
  // from BatteryIcon.h, at (285, 5), through the middle of the pixels
  assert.deepEqual(lines, [[20, 0, 15, 8], [20, 0, 20, 7], [18, 15, 23, 7], [18, 8, 18, 15]].map(
    ([x1, y1, x2, y2]) => [285.5 + x1, 5.5 + y1, 285.5 + x2, 5.5 + y2],
  ));
  assert.ok(canvas.lines.every((l) => l.color === WHITE && l.width === 1));
  assert.deepEqual(canvas.box(BLACK, [293, 5, 319, 19]), [301, 7, 307, 19]); // inside the lines
});

test('a page leaves in steps of 60 px every 50 ms, with the battery but not the address', () => {
  face.battery = { level: 100, charging: false };
  face.panel = 'http://192.168.0.2/';
  const eye = (area) => canvas.box(WHITE, area);
  face.setPageTurn(1);
  draw(0);
  assert.equal(eye(RIGHT_EYE)[0], 82);
  draw(50);
  assert.equal(eye([0, 70, 119, 125])[0], 22);
  draw(99);
  assert.equal(eye([0, 70, 119, 125])[0], 22);
  assert.equal(canvas.box(WHITE, [220, 0, 319, 40])[2], 259);
  face.setPageTurn(1); // every state message repeats it
  draw(100);
  assert.equal(eye([60, 70, 200, 125])[0], 102); // the other eye: 222 - 120
  assert.equal(text(face.panel).x, 0);
  face.setPageTurn(0);
  assert.equal(eye.call(draw(149), RIGHT_EYE)[0], 82);
  face.setPageTurn(-1);
  draw(199);
  assert.equal(eye([120, 70, 200, 125])[0], 142);
});

test('the window over the face', () => {
  face.page = 'talk';
  face.update({ mouthOpen: 1 });
  face.panel = 'Wake word';
  draw(REST);
  assert.deepEqual([...style('Wake word'), text('Wake word').maxWidth], [20, 0, 11, 'left', WHITE, 200]);
  assert.equal(canvas.pixel(98, 93), WHITE);
  face.battery = { level: 100, charging: false };
  face.page = 'volume';
  draw(REST);
  assert.equal(text('Wake word').maxWidth, 150);
});

test('the address stands at the bottom, on every page', () => {
  face.panel = 'http://192.168.0.2/';
  face.update({ speech: 'ああああ' });
  draw(REST);
  assert.deepEqual([canvas.pixel(220, 209), canvas.box(WHITE, [0, 210, 319, 239])], [WHITE, null]); // over the balloon
  face.update({ speech: '' });
  for (const page of ['talk', 'status', 'volume']) {
    face.page = page;
    draw(REST);
    assert.deepEqual([canvas.texts.length, text(face.panel).x, text(face.panel).y], [1, 0, 221]);
  }
});

test('the status page has two tabs and one line for each line', () => {
  face.page = 'status';
  face.panel = 'Version: 1\nIP: 10.0.0.1';
  draw(REST);
  const tab = (x) => canvas.pixel(x + 6, 12);
  assert.deepEqual([tab(6), tab(162)], ['#008e8c', '#e6e3e6']);
  assert.deepEqual([text('System').color, text('AI Service').color], [WHITE, BLACK]);
  assert.deepEqual(['Version: 1', 'IP: 10.0.0.1'].map((t) => [text(t).x, text(t).y]), [[10, 48], [10, 68]]);
  assert.deepEqual(style('System').slice(1), [6 + 76, 21, 'center', WHITE]);
  assert.deepEqual(style('AI Service').slice(1), [162 + 76, 21, 'center', BLACK]);
  assert.deepEqual(style('IP: 10.0.0.1'), [15, 10, 68, 'left', BLACK]);
  assert.deepEqual([canvas.pixel(0, 0), canvas.pixel(160, 230)], ['#080808', WHITE]);
  assert.deepEqual(canvas.box(WHITE, [0, 100, 319, 239]), [2, 100, 316, 236]); // and the line around it
  assert.deepEqual(canvas.box('#008e8c'), [6, 6, 156, 32]);
  assert.deepEqual(canvas.box('#e6e3e6'), [162, 6, 312, 32]);
  assert.deepEqual(canvas.lines.map((l) => l.color), ['#bdbebd', '#008e8c', '#bdbebd']);
  face.panel = 'Service: x';
  draw(REST);
  assert.deepEqual([tab(6), tab(162)], ['#e6e3e6', '#008e8c']);
  assert.equal(text('Service: x').color, BLACK);
});

// --- the official product -------------------------------------------------- //

const part = (more = {}) => ({ x: 0, y: 0, rotation: 0, weight: 100, size: 0, ...more });
const NOTHING = { heart: null, blush: false, dizzy: null };
const product = ({ left, right, mouth, decorations } = {}) => ({
  left_eye: part(left), right_eye: part(right), mouth: part({ weight: 0, pivot: 0, ...mouth }),
  decorations: { ...NOTHING, ...decorations },
});
const P_LEFT = [50, 60, 135, 140], P_RIGHT = [186, 60, 270, 140], P_MOUTH = [100, 118, 220, 190];

function drawProduct(parts, now = REST) {
  face.update({ avatar: product(parts) });
  return draw(now);
}

test('the resting face of the product', () => {
  drawProduct();
  assert.deepEqual(canvas.box(WHITE, P_LEFT), [80, 94, 99, 113]); // 20 px around (90, 104)
  assert.deepEqual(canvas.box(WHITE, P_RIGHT), [220, 94, 239, 113]);
  assert.deepEqual(canvas.box(WHITE, P_MOUTH), [115, 143, 204, 148]); // 90 x 6 around (160, 146)
});

test('its parts move by 16 px at 100', () => {
  drawProduct({ left: { x: 100, y: -100 }, right: { x: -100, y: 50 }, mouth: { x: -50, y: 100 } });
  assert.deepEqual(canvas.box(WHITE, P_LEFT), [96, 78, 115, 97]);
  assert.deepEqual(canvas.box(WHITE, [186, 60, 270, 140]), [204, 102, 223, 121]);
  assert.deepEqual(canvas.box(WHITE, [90, 122, 230, 190]), [107, 159, 196, 164]);
});

test('its eyes are 8 to 32 px wide, and the lid falls from above', () => {
  drawProduct({ left: { size: -100 }, right: { size: 100 } });
  assert.deepEqual(canvas.box(WHITE, P_LEFT), [86, 100, 93, 107]);
  assert.deepEqual(canvas.box(WHITE, P_RIGHT), [214, 88, 245, 119]);
  drawProduct({ left: { weight: 35 }, right: { weight: 0 } });
  assert.deepEqual(canvas.box(WHITE, P_LEFT), [81, 107, 98, 113]); // 7 of 20 px
  assert.equal(canvas.box(WHITE, P_RIGHT), null);
});

test('a turned lid covers another side', () => {
  drawProduct({ left: { weight: 50, rotation: 900 }, right: { weight: 50, rotation: 1800 } });
  assert.deepEqual(canvas.box(WHITE, P_LEFT), [80, 94, 89, 113]);
  assert.deepEqual(canvas.box(WHITE, P_RIGHT), [220, 94, 239, 103]);
});

test('its mouth is narrower and rounder the more it opens', () => {
  drawProduct({ mouth: { weight: 100, pivot: 100 } });
  assert.deepEqual(canvas.box(WHITE, P_MOUTH), [130, 121, 189, 170]);
  assert.equal(canvas.pixel(131, 122), BLACK); // corners of 16 px
  drawProduct({ mouth: { weight: 50, pivot: 50 } });
  assert.deepEqual(canvas.box(WHITE, P_MOUTH), [122, 132, 196, 159]);
});

test('its mouth turns about the middle that it had when it was turned', () => {
  drawProduct({ mouth: { weight: 0, pivot: 0, rotation: 900 } });
  assert.deepEqual(canvas.box(WHITE, P_MOUTH), [157, 118, 162, 190]); // cut off by the area
  drawProduct({ mouth: { weight: 0, pivot: 100, rotation: 1800 } });
  // upper left corner (115, 143), so half a turn is about (145, 168)
  assert.deepEqual(canvas.box(WHITE, [80, 118, 220, 239]), [85, 187, 174, 192]);
});

test('its decorations', () => {
  drawProduct({ decorations: { heart: 0, blush: true } });
  assert.deepEqual(canvas.box('#f7a59e'), [33, 139, 286, 156]); // (160 ± 108, 148)
  assert.equal(canvas.pixel(160, 148), WHITE);
  assert.equal(canvas.pixel(268, 50), '#e13232');
  const [left, top, right, bottom] = canvas.box('#e13232');
  assert.ok(left > 240 && top > 25 && right < 296 && bottom < 70);
  assert.ok(Math.abs((left + right + 1) / 2 - 268) <= 1);
  drawProduct({ decorations: { heart: 900 } });
  const turned = canvas.box('#e13232');
  assert.ok(turned[3] - turned[1] > turned[2] - turned[0]);
});

test('its eyes are spirals while it is dizzy', () => {
  drawProduct({ decorations: { dizzy: 900 } });
  assert.equal(canvas.box(WHITE, P_LEFT), null);
  const [a, b] = canvas.lines;
  assert.deepEqual([a.color, a.width], [WHITE, 3]);
  const reach = Math.max(...a.points.map(([x, y]) => Math.hypot(x - 90, y - 104)));
  assert.ok(reach > 14 && reach <= 16); // about as wide as the largest eye
  assert.ok(Math.max(...a.points.map(([, y]) => y)) > 114 && Math.min(...a.points.map(([, y]) => y)) < 94);
  assert.equal(canvas.lines.length, 2);
  a.points[0].forEach((v, i) => assert.ok(Math.abs(v - [90, 104][i]) < 1e-9));
  b.points[0].forEach((v, i) => assert.ok(Math.abs(v - [230, 104][i]) < 1e-9));
  const angle = ({ points: [[x0, y0], [x, y]] }) => (Math.atan2(y - y0, x - x0) * 180) / Math.PI;
  assert.ok(Math.abs(angle(b) - angle(a) - 45) < 1e-6);
  drawProduct({ decorations: { dizzy: 0 } });
  assert.ok(Math.abs(angle(a) - angle(canvas.lines[0]) - 90) < 1e-6);
});

test('its bubble: short texts to the right, wide ones in the middle', () => {
  const say = (speech) => { face.update({ avatar: product(), speech }); return draw().box(WHITE, [0, 215, 319, 220]); };
  assert.deepEqual(say('A'), [181, 215, 270, 220]); // 90 px around 226
  assert.deepEqual(style('A'), [20, 226, 221, 'center', BLACK]);
  assert.deepEqual(canvas.box(WHITE, [226, 190, 226, 239]), [226, 194, 226, 239]);
  assert.equal(canvas.pixel(182, 195), BLACK); // round ends
  assert.equal(canvas.pixel(200, 190), WHITE); // the arrow
  // 200 px + 40, around 160 + 66 - 39
  assert.deepEqual(say('x'.repeat(20)), [67, 215, 306, 220]);
  assert.equal(say('')?.length, undefined);
});

test('its bubble joins lines, and lets a long text run round', () => {
  const long = 'x'.repeat(35);
  face.update({ avatar: product(), speech: 'a\n b' });
  draw();
  assert.ok(text('a b'));
  clock.now = 1000;
  face.update({ avatar: product(), speech: 'y'.repeat(28) });
  assert.equal(draw().texts.length, 1); // 280 px just fits
  face.update({ avatar: product(), speech: long });
  assert.deepEqual(draw().texts.map((t) => t.x), [20, 400]); // 350 px and a gap of 30
  assert.deepEqual(style(long), [20, 20, 221, 'left', BLACK]);
  const xs = text(long).clip.map(([x]) => x);
  assert.deepEqual([Math.min(...xs), Math.max(...xs)], [20, 300]); // cut off at the margins
  face.update({ avatar: product(), speech: long });
  assert.deepEqual(draw(2000).texts.map((t) => t.x), [-20, 360]);
  assert.deepEqual(draw(1000 + 9500).texts.map((t) => t.x), [20, 400]); // once round
});

test('its setup screen shows the number of the device under the heart', () => {
  face.setupId = 'A1B2C3';
  drawProduct({ decorations: { heart: 0 } });
  assert.equal(canvas.pixel(2, 2), '#edf4ff');
  assert.deepEqual(canvas.box('#b8d3fd', [0, 60, 319, 239]), [29, 74, 290, 125]);
  assert.deepEqual(style('ID: A1B2C3').slice(1), [160, 100, 'center', '#26206a']);
  const [first, second] = ['Look for me in the app', 'to start setup.'].map(style);
  assert.deepEqual([first[1], second[1]], [160, 160]);
  // two lines of 24 px, whose bottom is 26 px above the edge
  assert.ok(second[2] > first[2] + 20 && second[2] + 13 <= 240 - 25 && first[2] > 160);
  assert.equal(canvas.pixel(268, 50), '#e13232');
});

test('a call hides the face behind two buttons', () => {
  face.setCall({ caller: 'くあ', accepted: false, elapsed_s: 0 });
  drawProduct();
  assert.equal(canvas.pixel(90, 104), BLACK);
  assert.deepEqual(canvas.box(RED), [55, 118, 118, 181]); // 64 px around (87, 150)
  assert.deepEqual(canvas.box(GREEN), [201, 118, 264, 181]);
  assert.deepEqual(style('くあ'), [24, 160, 57, 'center', WHITE]);
  assert.deepEqual(style('Decline'), [14, 87, 197, 'center', WHITE]);
  assert.deepEqual(style('Accept'), [14, 233, 197, 'center', WHITE]);
  assert.deepEqual([style('×').slice(1), style('✓').slice(1)], [[87, 150, 'center', WHITE], [233, 150, 'center', WHITE]]);
  assert.equal(canvas.pixel(57, 120), BLACK); // round
});

test('an accepted call shows the caller and the time under the face', () => {
  clock.now = 5000;
  face.setCall({ caller: 'A', accepted: true, elapsed_s: 59.5 });
  drawProduct({}, 5000);
  assert.equal(canvas.pixel(90, 104), WHITE);
  assert.deepEqual(style('A'), [16, 13, 205, 'left', WHITE]);
  assert.deepEqual(style('00:59'), [14, 13, 224, 'left', GREEN]);
  assert.deepEqual(style('End'), [14, 276, 214, 'center', WHITE]);
  assert.deepEqual(canvas.box(RED), [240, 196, 311, 231]);
  drawProduct({}, 5500);
  assert.ok(text('01:00'));
  face.setCall(null);
  drawProduct({}, 5500);
  assert.equal(canvas.texts.length, 0);
});

test('AI_StackChan_Ex draws its own face on the body of the product', () => {
  face.page = 'talk';
  drawProduct();
  assert.deepEqual(canvas.box(WHITE, RIGHT_EYE), [82, 85, 98, 101]);
});

// --- pictures over the face ------------------------------------------------ //

test('a video frame stands in the middle, as large as it is, while it is wanted', () => {
  face.setVideoFrame('QUJD');
  assert.equal(images[0].src, 'data:image/jpeg;base64,QUJD');
  images[0].arrive(160, 121);
  assert.equal(draw().images.length, 0);
  face.videoShown = true;
  const [{ image, x, y, width, height }] = draw().images;
  assert.equal(image, images[0]);
  assert.deepEqual([x, y, width, height], [80, 60, 160, 121]);
});

test('a frame that cannot be read leaves the one before', () => {
  face.videoShown = true;
  face.setVideoFrame('QQ==');
  images[0].arrive(1, 1);
  face.setVideoFrame('Qg==');
  images[1].onerror?.();
  assert.equal(draw().images[0].image, images[0]);
});

test('the end of the video also ends a frame that is still loading', () => {
  face.videoShown = true;
  face.setVideoFrame('QQ==');
  face.setVideoFrame('');
  images[0].arrive(1, 1);
  assert.equal(draw().images.length, 0);
  face.setVideoFrame('Qg==');
  images[1].arrive(1, 1);
  assert.equal(draw().images[0].image, images[1]);
});

test('an older frame that loads later does not replace a newer one', () => {
  face.videoShown = true;
  face.setVideoFrame('QQ==');
  face.setVideoFrame('Qg==');
  images[1].arrive(1, 1);
  images[0].arrive(1, 1);
  assert.equal(draw().images[0].image, images[1]);
});

test('frames that arrive faster than they load are still shown', () => {
  face.videoShown = true;
  face.setVideoFrame('QQ==');
  face.setVideoFrame('Qg==');
  images[0].arrive(1, 1);
  assert.equal(draw().images[0].image, images[0]);
});

test('a picture from a tool fills the width, once it has loaded', () => {
  face.previewShown = true;
  assert.equal(draw().images.length, 0);
  face.setPreviewImage('/preview/1');
  assert.equal(images[0].src, '/preview/1');
  assert.equal(draw().images.length, 0);
  images[0].arrive(640, 640);
  const [{ x, y, width, height }] = draw().images;
  assert.deepEqual([x, y, width, height], [0, -40, 320, 320]);
  face.previewShown = false;
  assert.equal(draw().images.length, 0);
});

test('a message lies over everything', () => {
  face.toast = 'エラー';
  draw();
  assert.deepEqual(canvas.box(RED), [0, 0, 319, 31]);
  assert.deepEqual(style('エラー'), [16, 160, 16, 'center', WHITE]);
});

// --- the screen as a texture ----------------------------------------------- //

test('tells the 3D view about every new picture', () => {
  let changes = 0;
  face.onChange(() => changes++);
  draw(16);
  draw(32);
  assert.equal(changes, 2);
});

test('a snapshot is of now, also when the tab is hidden', async () => {
  face.update({ expression: SAD });
  assert.equal(await face.snapshot(80), '0.8');
  assert.equal(canvas.pixel(285, 20), WHITE); // no frame was drawn in between
});

for (const how of ['onload', 'onerror']) {
  test(`a snapshot waits for the picture (${how})`, async () => {
    let done = false;
    face.previewShown = true;
    face.setPreviewImage('/preview/1');
    const shot = face.snapshot(50).then(() => { done = true; });
    await new Promise(setImmediate);
    assert.equal(done, false);
    images[0][how]();
    await shot;
    assert.equal(done, true);
  });
}
