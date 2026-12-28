import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { load, setGlobal } from './browser.mjs';

let Mic, sent;

beforeEach(async () => {
  sent = [];
  setGlobal('sampleRate', 1000);
  setGlobal('AudioWorkletProcessor', class { port = { postMessage: (samples) => sent.push(samples) }; });
  setGlobal('registerProcessor', (name, processor) => { assert.equal(name, 'mic'); Mic = processor; });
  await load('mic_worklet.js');
});

const make = (frameSeconds) => new Mic({ processorOptions: { frameSeconds } });

test('collects the small blocks of the browser into frames', () => {
  const mic = make(0.005);
  assert.equal(mic.process([[Float32Array.from([1, 2, 3])]]), true);
  assert.equal(sent.length, 0);
  mic.process([[Float32Array.from([4, 5, 6])]]);
  mic.process([[Float32Array.from([7, 8, 9, 10])]]);
  assert.deepEqual(sent.map((s) => [...s]), [[1, 2, 3, 4, 5], [6, 7, 8, 9, 10]]); // not the same memory twice
});

test('one block can hold several frames', () => {
  make(0.002).process([[Float32Array.from([1, 2, 3, 4, 5])]]);
  assert.deepEqual(sent.map((s) => [...s]), [[1, 2], [3, 4]]);
});

test('goes on while nothing is connected', () => {
  assert.equal(make(0.002).process([[]]), true);
  assert.deepEqual(sent, []);
});
