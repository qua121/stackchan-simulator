import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { FakeAudioContext, load, setGlobal } from './browser.mjs';

let playSound;

beforeEach(async () => {
  FakeAudioContext.all = [];
  setGlobal('AudioContext', FakeAudioContext);
  setGlobal('navigator', { userActivation: { hasBeenActive: true } });
  ({ playSound } = await load('sound_effects.js'));
});

const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-9, `${a} is not ${b}`);
// [frequency, start, length]
const notes = (context, from = 0) => context.started.map(
  (s) => [s.frequency.value, s.at - from - 0.02, s.stoppedAt - s.at].map((v) => Math.round(v * 1e6) / 1e6 + 0),
);

test('the short beep of AI_StackChan is 1000 Hz for 100 ms', async () => {
  await playSound('beep', 50);
  const [context] = FakeAudioContext.all;
  assert.equal(context.state, 'running');
  assert.deepEqual(notes(context), [[1000, 0, 0.1]]);
});

test('the low beep is 600 Hz for 100 ms', async () => {
  await playSound('low_beep', 50);
  assert.deepEqual(notes(FakeAudioContext.all[0]), [[600, 0, 0.1]]);
});

test('the alarm is five groups of three beeps, 1.2 s apart', async () => {
  await playSound('alarm', 50);
  const all = notes(FakeAudioContext.all[0]);
  assert.equal(all.length, 15);
  assert.deepEqual(all.slice(0, 4), [[1200, 0, 0.05], [1200, 0.1, 0.05], [1200, 0.2, 0.05], [1200, 1.2, 0.05]]);
  assert.deepEqual(all.at(-1), [1200, 5, 0.05]);
});

test('each note fades to nothing by its end, through the volume', async () => {
  await playSound('beep', 25);
  const [context] = FakeAudioContext.all;
  const fade = context.started[0].to;
  const [[loud, start], [quiet, end]] = fade.gain.changes;
  assert.ok(loud > quiet && quiet < 0.01);
  near(start, 0.02);
  near(end, 0.12);
  assert.equal(fade.to.gain.value, 0.25);
  assert.equal(fade.to.to, context.destination);
});

test('the shutter is two clicks of noise', async () => {
  await playSound('shutter', 100);
  const { started } = FakeAudioContext.all[0];
  assert.deepEqual(started.map((s) => Number(s.at.toFixed(6))), [0.02, 0.11]);
  started.forEach(({ to: { gain: { changes: [[loud, start], [quiet, end]] } } }, i) => {
    near(start, [0.02, 0.11][i]);
    near(end - start, 0.05);
    assert.ok(loud > quiet);
  });
  assert.equal(started[0].buffer.numberOfChannels, 1);
  const samples = started[0].buffer.getChannelData(0);
  assert.equal(samples.length, 2400);
  assert.ok(samples.every((s) => s >= -1 && s <= 1));
  assert.ok(samples.some((s) => s < 0) && samples.some((s) => s > 0));
});

test('later sounds use the same output, from the present moment', async () => {
  await playSound('beep', 100);
  const [context] = FakeAudioContext.all;
  context.currentTime = 9;
  context.started.length = 0;
  await playSound('beep', 100);
  assert.equal(FakeAudioContext.all.length, 1);
  assert.deepEqual(notes(context, 9), [[1000, 0, 0.1]]);
});

test('sounds from before the first click are dropped', async () => {
  navigator.userActivation.hasBeenActive = false;
  await playSound('beep', 100);
  assert.equal(FakeAudioContext.all.length, 0);
});

test('a browser that does not tell about clicks still plays', async () => {
  setGlobal('navigator', {});
  await playSound('beep', 100);
  assert.equal(FakeAudioContext.all[0].started.length, 1);
});

test('an unknown sound is ignored', async () => {
  await playSound('no_such_sound', 100);
  assert.equal(FakeAudioContext.all.length, 0);
});

// tests/test_browser.py passes the names in
const names = JSON.parse(process.env.STACKCHAN_SOUNDS ?? '[]');
test('every sound of the server can be played', { skip: !names.length && 'run by pytest' }, async () => {
  for (const name of names) {
    await playSound(name, 100);
    const [context] = FakeAudioContext.all;
    assert.ok(context?.started.length, name);
    context.started.length = 0;
  }
});
