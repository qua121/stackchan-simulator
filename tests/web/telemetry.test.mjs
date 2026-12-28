import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { FakeElement, load, setGlobal } from './browser.mjs';

let CircularGauge, TorqueGraph, host;

beforeEach(async () => {
  setGlobal('document', { createElementNS: (_, tag) => new FakeElement(tag) });
  ({ CircularGauge, TorqueGraph } = await load('telemetry.js'));
  host = new FakeElement('div');
});

const GREEN = '#38d39f', YELLOW = '#e6d24a', ORANGE = '#f5a623', RED = '#ff5d5d';

function gauge(ratio) {
  const it = new CircularGauge(host);
  if (ratio !== undefined) it.set(ratio);
  const [track, bar] = host.find('circle').map((c) => Number(c.attributes['stroke-dasharray'].split(' ')[0]));
  const [text, label] = host.find('text');
  return {
    filled: bar / track, color: host.find('circle')[1].attributes.stroke,
    text: text.textContent, textColor: text.attributes.fill, label: label.textContent,
  };
}

test('the gauge starts empty, above the caption that is already there', () => {
  const caption = host.appendChild(new FakeElement('span'));
  const { filled, text, label } = gauge();
  assert.deepEqual([filled, text, label], [0, '0%', '負荷率']);
  assert.deepEqual(host.children.map((c) => c.tag), ['svg', 'span']);
  assert.equal(host.children[1], caption);
});

test('the gauge is three quarters of a circle in the middle, open at the bottom', () => {
  gauge();
  const { cx, cy, r, 'stroke-dasharray': dashes } = host.find('circle')[0].attributes;
  assert.deepEqual([cx, cy], ['60', '60']);
  assert.equal(host.find('svg')[0].attributes.viewBox, '0 0 120 120');
  const [line, whole] = dashes.split(' ').map(Number);
  assert.ok(Math.abs(whole - 2 * Math.PI * r) < 1e-9);
  assert.ok(Math.abs(line / whole - 0.75) < 1e-9);
  assert.equal(host.find('g')[0].attributes.transform, 'rotate(135 60 60)');
});

for (const [ratio, color, text, filled] of [
  [0, GREEN, '0%', 0],
  [0.499, GREEN, '50%', 0.499],
  [0.5, YELLOW, '50%', 0.5],
  [0.799, YELLOW, '80%', 0.799],
  [0.8, ORANGE, '80%', 0.8],
  [0.99, ORANGE, '99%', 0.99],
  [1, RED, '100%', 1],
  [1.2, RED, '120%', 1],
]) {
  test(`the gauge at ${ratio}`, () => {
    const seen = gauge(ratio);
    assert.ok(Math.abs(seen.filled - filled) < 1e-9);
    assert.equal(seen.color, color);
    assert.equal(seen.text, text);
    assert.equal(seen.textColor === RED, ratio >= 1);
  });
}

const points = (graph) => (graph.path.attributes.d ?? '').split(/ ?[ML]/).filter(Boolean)
  .map((p) => p.split(' ').map(Number));
const height = (line) => Number(line.attributes.y1);

test('the graph shows nothing until there is a line to draw', () => {
  const graph = new TorqueGraph(host);
  graph.push(0.1);
  assert.deepEqual(points(graph), []);
  graph.push(0.1);
  assert.equal(points(graph).length, 2);
});

test('the graph is one line, drawn over the zero line and the limits', () => {
  const graph = new TorqueGraph(host);
  for (const v of [0, 0.1, 0.2]) graph.push(v);
  const [svg] = host.children;
  assert.equal(svg.attributes.viewBox, '0 0 300 120');
  assert.deepEqual(svg.children, [graph.zeroLine, graph.limitPos, graph.limitNeg, graph.path]);
  assert.match(graph.path.attributes.d, /^M[^ML]+L[^ML]+L[^ML]+$/);
});

test('up is positive, and the limits lie at the stall torque', () => {
  const graph = new TorqueGraph(host);
  graph.setStall(0.5);
  for (const v of [0, 0.5, -0.5, 0.6, -0.6]) graph.push(v);
  const ys = points(graph).map(([, y]) => y);
  assert.equal(ys[0], 60);
  assert.ok(Math.abs(ys[1] - height(graph.limitPos)) <= 0.05);
  assert.ok(Math.abs(ys[2] - height(graph.limitNeg)) <= 0.05);
  assert.ok(ys[1] < ys[0] && ys[0] < ys[2]);
  assert.deepEqual(ys.slice(3), [4, 116]); // the edges: 1.2 times the stall torque
  assert.equal(height(graph.zeroLine), 60);
  for (const line of [graph.zeroLine, graph.limitPos, graph.limitNeg]) {
    assert.equal(line.attributes.y1, line.attributes.y2);
    assert.deepEqual([line.attributes.x1, line.attributes.x2], ['4', '296']);
  }
});

for (const nothing of [0, -1, null, undefined]) {
  test(`a stall torque of ${nothing} is ignored`, () => {
    const graph = new TorqueGraph(host);
    graph.setStall(nothing);
    graph.push(0.225);
    graph.push(0.225);
    assert.ok(Math.abs(points(graph)[0][1] - height(graph.limitPos)) <= 0.05);
  });
}

test('the graph is filled from the left, then forgets the oldest', () => {
  const graph = new TorqueGraph(host, 3);
  graph.push(-0.27);
  graph.push(0);
  assert.deepEqual(points(graph), [[4, 116], [150, 60]]);
  graph.push(0);
  graph.push(0.27);
  assert.deepEqual(points(graph), [[4, 60], [150, 60], [296, 4]]);
});
