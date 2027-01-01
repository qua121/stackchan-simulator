import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { load, read, setGlobal } from './browser.mjs';
import { Document } from './dom.mjs';
import { facts } from './facts.mjs';

const { model, state: STATE, telemetry: TELEMETRY, client_types: CLIENT_TYPES, traffic_capacity: CAPACITY } = facts;
const RAD = Math.PI / 180;
const INPUT_MS = 500;
const HTML = read('static/index.html');

// What the page hands to its other modules: [name, ...arguments]
let stored, calls, page, sockets, now, scene, voice, audio, face, windowEvents, answer;

// Node.js reads a module once, so what it gives must ask for the fake of each test
const fake = (name) => `export function ${name}(...given) {
  const it = globalThis.fakes.${name};
  return new.target ? new it(...given) : it(...given);
}`;
const FAKES = {
  './scene.js': fake('RobotScene'), './face_renderer.js': fake('FaceRenderer'),
  './audio.js': fake('SpeechIO'), './voice.js': fake('Voice'), './sound_effects.js': fake('playSound'),
};

class Recorder {
  constructor(more = {}) {
    Object.assign(this, more);
    return new Proxy(this, {
      get: (target, name) => (name in target || typeof name === 'symbol' || name === 'then' ? target[name]
        : (...given) => { calls.push([name, ...given]); }),
    });
  }
}

class Socket {
  static OPEN = 1;
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    this.listeners = {};
    sockets.push(this);
  }

  addEventListener(type, listener) { this.listeners[type] = listener; }
  send(text) { this.sent.push(JSON.parse(text)); }
  close() { this.closed = true; this.readyState = 3; this.listeners.close(); }
  open() { this.readyState = 1; this.listeners.open(); }
  get(message) { this.listeners.message({ data: typeof message === 'string' ? message : JSON.stringify(message) }); }
}

const $ = (id) => page.getElementById(id);
const last = (name) => calls.findLast(([called]) => called === name)?.slice(1);
const count = (name) => calls.filter(([called]) => called === name).length;
const tell = (message) => sockets.at(-1).get(message);
const telemetry = (more = {}) => tell({ ...TELEMETRY, ...more });
const state = (more = {}) => tell({ ...STATE, ...more });
const settle = () => new Promise(setImmediate);

/** What was sent since the last time, which the server has to know. */
function sent() {
  const messages = sockets.at(-1).sent.splice(0);
  for (const { type } of messages) assert.ok(CLIENT_TYPES.includes(type), type);
  return messages;
}

beforeEach(() => {
  calls = [];
  sockets = [];
  windowEvents = {};
  now = 10000;
  answer = model;
  page = new Document(HTML);
  setGlobal('document', page);
  stored = {};
  setGlobal('localStorage', { getItem: (key) => stored[key] ?? null, setItem: (key, value) => { stored[key] = value; } });
  setGlobal('window', { addEventListener: (type, listener) => { windowEvents[type] = listener; } });
  setGlobal('location', { protocol: 'http:', host: 'robot:8000' });
  setGlobal('performance', { now: () => now });
  setGlobal('WebSocket', Socket);
  setGlobal('fetch', async (path) => { calls.push(['fetch', path]); return { ok: answer !== null, json: async () => structuredClone(answer) }; });
  const canvas = page.createElement('canvas');
  setGlobal('fakes', {
    RobotScene: class { constructor(host) {
      scene = new Recorder({ host, renderer: { domElement: canvas }, build: async (...given) => { calls.push(['build', ...given]); } });
      return scene;
    } },
    FaceRenderer: class { constructor() { face = new Recorder({ canvas: 'the face' }); return face; } },
    SpeechIO: class { constructor() {
      audio = new Recorder({ ttsSupported: true, sttSupported: true, startListening: () => { calls.push(['startListening']); return true; } });
      return audio;
    } },
    Voice: class { constructor() {
      voice = new Recorder({ canPlay: true, canRecord: true, canCapture: true });
      return voice;
    } },
    playSound: (...given) => calls.push(['playSound', ...given]),
  });
});

async function start() {
  await load('app.js', FAKES);
  await settle();
  sockets[0]?.open();
}

/** The page of the official product. */
async function startProduct(more = {}) {
  await start();
  state({ profile: 'm5stack', ...more });
}

// --- the start ------------------------------------------------------------- //

test('every element that the script looks for is on the page', async () => {
  const wanted = [...read('static/js/app.js').matchAll(/\$\('([\w-]+)'\)/g)].map(([, id]) => id);
  assert.ok(wanted.length > 80);
  assert.deepEqual(wanted.filter((id) => $(id) === null), []);
  const ids = [...page._all()].map((el) => el.id).filter(Boolean);
  assert.equal(new Set(ids).size, ids.length);
});

test('shows the profiles and servos of the server, and connects', async () => {
  await start();
  const options = (id) => $(id).querySelectorAll('option').map((o) => [o.value, o.textContent]);
  assert.deepEqual(options('profile-select'), Object.entries(model.profiles).map(([key, p]) => [key, p.name]));
  assert.deepEqual(options('servo-select'), Object.entries(model.servos).map(([key, s]) => [key, s.name]));
  assert.equal($('profile-select').value, model.default_profile);
  assert.equal($('servo-select').value, model.default_servo);
  assert.deepEqual(last('fetch'), ['/api/model']);
  assert.equal(last('build')[1], model.default_profile);
  assert.deepEqual(last('attachFaceCanvas'), ['the face']);
  assert.equal(scene.host, $('canvas-host'));
  assert.equal(sockets[0].url, 'ws://robot:8000/ws');
  assert.equal($('stat-mass').textContent, '187.2 g');
  assert.equal($('stat-headfrac').textContent, '43.8 %');
  assert.equal($('tilt-value').textContent, `${(model.limits.tilt_neutral / RAD).toFixed(1)}°`);
  assert.equal($('pan-value').textContent, '0.0°');
  assert.equal($('gaze-x-value').textContent, '0.300 m');
  assert.deepEqual(sent(), []); // looking at the page changes nothing
});

test('uses the secure connection on a secure page', async () => {
  location.protocol = 'https:';
  await start();
  assert.equal(sockets[0].url, 'wss://robot:8000/ws');
});

test('a name that is missing is replaced by the key', async () => {
  answer = structuredClone(model);
  for (const list of [answer.profiles, answer.servos]) for (const one of Object.values(list)) delete one.name;
  await start();
  assert.equal($('profile-select').querySelectorAll('option')[0].textContent, Object.keys(model.profiles)[0]);
  assert.equal($('servo-select').querySelectorAll('option')[0].textContent, Object.keys(model.servos)[0]);
});

test('starts from what the server calls its default', async () => {
  answer = structuredClone(model);
  const [[, profile], [, servo]] = [Object.keys(model.profiles), Object.keys(model.servos)];
  Object.assign(answer, { default_profile: profile, default_servo: servo });
  answer.limits.tilt_neutral = 30 * RAD;
  answer.servos[servo].stall_torque_Nm = 0.8;
  Object.assign(answer.profiles[profile].limits, { pan_min: -1, pan_max: 2 });
  await start();
  assert.deepEqual([$('profile-select').value, $('servo-select').value, $('tilt-value').textContent], [profile, servo, '30.0°']);
  assert.equal(last('build')[1], profile);
  telemetry({ stall: 0, tilt_torque: 0.4 });
  assert.equal($('gauge-tilt-host').querySelector('text').textContent, '50%');
  assert.equal(last('update')[0].panRange, 2);
});

test('the controls work although the 3D shape cannot be read', async (t) => {
  const errors = t.mock.method(console, 'error', () => {});
  fakes.RobotScene = class { constructor(host) {
    scene = new Recorder({ host, renderer: { domElement: page.createElement('canvas') }, build: async () => { throw new Error('404'); } });
    return scene;
  } };
  await start();
  assert.equal(sockets.length, 1);
  $('reset-btn').click();
  assert.deepEqual(sent(), [{ type: 'reset' }]);
  assert.ok(errors.mock.callCount() >= 1);
});

test('what the browser cannot do is switched off', async () => {
  const { SpeechIO } = fakes;
  fakes.SpeechIO = class { constructor() {
    const it = new SpeechIO();
    Object.assign(it, { ttsSupported: false, sttSupported: false });
    return it;
  } };
  await start();
  assert.deepEqual([$('tts-toggle').disabled, $('listen-btn').disabled], [true, true]);
  assert.match($('audio-hint').textContent, /未対応/);
  audio.sttSupported = false;
  $('listen-btn').disabled = false;
  $('listen-btn').click();
  assert.equal(count('startListening'), 0);
});

// --- the connection -------------------------------------------------------- //

test('asks again for the model until the server gives it', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const fetched = [];
  globalThis.fetch = async (path) => {
    fetched.push(path);
    if (fetched.length === 1) throw new TypeError('no connection');
    return { ok: fetched.length > 3, json: async () => {
      if (fetched.length === 3) throw new SyntaxError('not JSON');
      return structuredClone(model);
    } };
  };
  await start();
  for (const wait of [500, 1000, 2000]) {
    assert.equal(sockets.length, 0);
    assert.equal($('conn-indicator').getAttribute('data-state'), 'closed');
    t.mock.timers.tick(wait - 1);
    await settle();
    const before = fetched.length;
    t.mock.timers.tick(1);
    await settle();
    assert.equal(fetched.length, before + 1);
  }
  assert.deepEqual(fetched, Array(4).fill('/api/model'));
  assert.equal(sockets.length, 1);
  assert.equal($('profile-select').value, model.default_profile);
});

test('connects again, later and later, up to every 8 s', async (t) => {
  const waits = [];
  t.mock.method(globalThis, 'setTimeout', (again, ms) => { waits.push([again, ms]); });
  await load('app.js', FAKES);
  await settle();
  const shown = () => [$('conn-indicator').getAttribute('data-state'), $('conn-label').textContent];
  assert.deepEqual(shown(), ['connecting', '接続中…']);
  for (let i = 0; i < 6; i++) {
    sockets.at(-1).listeners.close();
    assert.equal(shown()[0], 'closed');
    waits.at(-1)[0]();
  }
  assert.deepEqual(waits.map(([, ms]) => ms), [500, 1000, 2000, 4000, 8000, 8000]);
  assert.equal(sockets.length, 7);
  sockets.at(-1).open();
  assert.deepEqual(shown(), ['open', '接続済み']);
  sockets.at(-1).listeners.error();
  assert.equal(sockets.at(-1).closed, true);
  assert.equal(waits.at(-1)[1], 500);
  waits.at(-1)[0]();
  sockets.at(-1).open();
  $('shake-btn').click();
  assert.deepEqual(sent(), [{ type: 'shake' }]); // on the new connection
});

test('nothing is sent while there is no connection', async () => {
  await load('app.js', FAKES);
  await settle();
  $('reset-btn').click();
  assert.deepEqual(sockets[0].sent, []);
});

test('ignores what it does not understand', async (t) => {
  const warned = t.mock.method(console, 'warn', () => {});
  await start();
  tell('{broken');
  tell({ type: 'from the future' });
  tell({ type: 'error', message: 'だめ' });
  assert.deepEqual(warned.mock.calls.map((c) => c.arguments), [['[server error]', 'だめ']]);
});

test('passes sound and pictures on', async () => {
  await start();
  const jpeg = 'QUJD';
  face.snapshot = async (quality) => { calls.push(['snapshot', quality]); return jpeg; };
  for (const [message, name, ...given] of [
    [{ type: 'audio', opus: 'AA', sample_rate: 24000, volume: 3 }, 'play', { type: 'audio', opus: 'AA', sample_rate: 24000, volume: 3 }],
    [{ type: 'audio_pcm', pcm: 'AA' }, 'playPcm', { type: 'audio_pcm', pcm: 'AA' }],
    [{ type: 'audio_gain', gain: 0.4 }, 'setGain', 0.4],
    [{ type: 'stop_audio' }, 'stopPlaying'],
    [{ type: 'sound', name: 'beep', volume: 70 }, 'playSound', 'beep', 70],
    [{ type: 'preview_image', image: 'data:x' }, 'setPreviewImage', 'data:x'],
    [{ type: 'video_frame', jpeg }, 'setVideoFrame', jpeg],
    [{ type: 'take_snapshot', id: 7, quality: 80 }, 'snapshot', 80],
  ]) {
    tell(message);
    assert.deepEqual(last(name), given, message.type);
  }
  await settle();
  assert.deepEqual(sent(), [{ type: 'snapshot', id: 7, jpeg }]);
});

// --- telemetry ------------------------------------------------------------- //

test('shows the angles in degrees', async () => {
  await start();
  telemetry({ pan: -0.5, tilt: 0.25, pan_vel: 1, tilt_vel: -2, gaze_err: 1.239, t: 3.456 });
  const shown = (...ids) => ids.map((id) => $(id).textContent);
  assert.deepEqual(shown('ro-pan', 'ro-tilt', 'ro-panvel', 'ro-tiltvel', 'ro-gazeerr', 'ro-time'),
    ['-28.6°', '14.3°', '57.3°/s', '-114.6°/s', '1.24°', '3.46 s']);
  assert.deepEqual(last('setAngles'), [-0.5, 0.25]);
  telemetry({ gaze_err: null });
  assert.equal($('ro-gazeerr').textContent, '—');
});

test('a tiny motion is not shown as minus zero', async () => {
  await start();
  telemetry({ pan: -1e-6, tilt: -1e-6, pan_vel: -1e-6, tilt_vel: -1e-6 });
  assert.deepEqual(['ro-pan', 'ro-tilt', 'ro-panvel', 'ro-tiltvel'].map((id) => $(id).textContent), ['0.0°', '0.0°', '0.0°/s', '0.0°/s']);
});

test('the load is the torque over that of the stall', async () => {
  await start();
  const loads = () => ['gauge-pan-host', 'gauge-tilt-host'].map((id) => $(id).querySelector('text').textContent);
  telemetry({ stall: 0.5, pan_torque: -0.25, tilt_torque: 0.1 });
  assert.deepEqual(loads(), ['50%', '20%']);
  telemetry({ stall: 0, pan_torque: 0.5, tilt_torque: 0 }); // unknown: keeps the last one
  assert.deepEqual(loads(), ['100%', '0%']);
  telemetry({ stall: 0.8, tilt_torque: 0.8 });
  const [, limit] = $('graph-host').querySelectorAll('line');
  const y = Number($('graph-host').querySelector('path').attributes.d.split(' ').at(-1));
  assert.ok(Math.abs(y - limit.attributes.y1) < 0.1);
});

test('the face gets the expression, the look and the range of the head', async () => {
  await start();
  telemetry({ expression: 4, mouth_open: 0.5, pan: 0.1, tilt: 0.2, eyes: [0.3, 0.4], speech_text: 'やあ', avatar: null });
  const lim = model.profiles[model.default_profile].limits;
  assert.deepEqual(last('update'), [{
    expression: 4, mouthOpen: 0.5, pan: 0.1, tilt: 0.2, eyes: [0.3, 0.4], speech: 'やあ', avatar: null, gazeMode: 'follow',
    panRange: Math.max(-lim.pan_min, lim.pan_max), tiltRange: { min: lim.tilt_min, max: lim.tilt_max },
  }]);
  const [follow, saccade, both] = $('gaze-mode-toggle').querySelectorAll('.segmented__btn');
  saccade.click();
  telemetry();
  assert.equal(last('update')[0].gazeMode, 'saccade');
  both.click();
  assert.deepEqual($('gaze-mode-toggle').querySelectorAll('.is-active'), [both]);
  for (const [button, mode] of [[both, 'both'], [follow, 'follow']]) {
    button.click();
    telemetry();
    assert.equal(last('update')[0].gazeMode, mode);
  }
  assert.deepEqual(sent(), []); // only the picture changes
});

test('the bubble, the reminder and the voice follow the server', async () => {
  await start();
  const bubble = $('speech-bubble');
  telemetry({ speech_text: 'こんにちは', spoken_text: 'こんにちは。', reminder: '薬' });
  assert.deepEqual([bubble.textContent, bubble.classList.contains('is-hidden')], ['こんにちは', false]);
  assert.deepEqual(last('syncSpeech'), ['こんにちは。']);
  assert.deepEqual([$('reminder').hidden, $('reminder-text').textContent], [false, '薬']);
  $('reminder-ok-btn').click();
  assert.deepEqual(sent(), [{ type: 'dismiss_reminder' }]);
  telemetry({ reminder: '' }); // a reminder without a text is still one
  assert.equal($('reminder').hidden, false);
  telemetry();
  assert.deepEqual([bubble.classList.contains('is-hidden'), $('reminder').hidden, $('reminder-text').textContent], [true, true, '']);
});

test('the LEDs', async () => {
  await startProduct();
  assert.equal($('led-card').hidden, false);
  telemetry({ leds: [[255, 0, 1], [0, 0, 0]] });
  telemetry({ leds: [[1, 2, 3], [0, 0, 0]] });
  assert.deepEqual($('leds').children.map((el) => el.style.backgroundColor), ['rgb(1,2,3)', 'rgb(0,0,0)']);
  assert.deepEqual(last('setLeds'), [[[1, 2, 3], [0, 0, 0]]]);
});

// --- the head -------------------------------------------------------------- //

test('a slider moves its own axis only', async () => {
  await start();
  $('pan-slider').enter(30);
  assert.deepEqual(sent(), [{ type: 'set_target', pan: 30 * RAD, tilt: null }]);
  assert.equal($('pan-value').textContent, '30.0°');
  $('tilt-slider').enter(20);
  assert.deepEqual(sent(), [{ type: 'set_target', pan: null, tilt: 20 * RAD }]);
});

test('the product also gets a speed, from the next motion on', async () => {
  await startProduct();
  assert.equal($('speed-row').hidden, false);
  $('speed-slider').enter(300);
  assert.equal($('speed-value').textContent, '300');
  assert.deepEqual(sent(), []);
  $('pan-slider').enter(-10);
  assert.deepEqual(sent(), [{ type: 'set_target', pan: -10 * RAD, tilt: null, speed: 300 }]);
});

test('a hand holds both axes, and lets go', async () => {
  await startProduct();
  $('tilt-slider').value = 30;
  $('hand-toggle').enter(true);
  const [held] = sent();
  assert.deepEqual([held.type, held.tilt], ['hold_head', 30 * RAD]);
  $('pan-slider').enter(10);
  assert.deepEqual(sent(), [{ type: 'hold_head', pan: 10 * RAD, tilt: 30 * RAD }]);
  $('hand-toggle').enter(false);
  assert.deepEqual(sent(), [{ type: 'hold_head', pan: null, tilt: null }]);
});

test('the sliders show where the server wants the head', async () => {
  await startProduct();
  telemetry({ manual: [20 * RAD, 40 * RAD], gaze: [0.1, -0.2, 0.3] });
  assert.deepEqual(['pan-value', 'tilt-value', 'gaze-x-value', 'gaze-y-value', 'gaze-z-value'].map((id) => $(id).textContent),
    ['20.0°', '40.0°', '0.100 m', '-0.200 m', '0.300 m']);
  assert.deepEqual(last('setGazeTarget'), [0.1, -0.2, 0.3]);
  telemetry({ manual: [0, 0], hand: [5 * RAD, 50 * RAD] });
  assert.deepEqual([$('hand-toggle').checked, $('pan-value').textContent, $('tilt-value').textContent], [true, '5.0°', '50.0°']);
  telemetry({ manual: [0, 20 * RAD], hand: null });
  assert.equal($('hand-toggle').checked, false);
  assert.deepEqual(sent(), []);
});

test('a hand that has just let go does not grip again', async () => {
  await startProduct();
  const held = () => { telemetry({ manual: [0, 0.5], hand: [0, 0.5] }); return $('hand-toggle').checked; };
  assert.equal(held(), true);
  $('hand-toggle').enter(false);
  now += INPUT_MS - 1;
  assert.equal(held(), false);
  now += 1;
  assert.equal(held(), true); // another page holds it
});

test('the number beside a slider follows a narrower range', async () => {
  await start();
  $('pan-slider').enter(140);
  state({ profile: 'm5stack' });
  assert.equal($('pan-value').textContent, `${Number($('pan-slider').max).toFixed(1)}°`);
});

test('a slider under a finger, or just moved, is left alone', async () => {
  await start();
  const pan = () => Number($('pan-slider').value);
  const server = (degrees) => telemetry({ manual: [degrees * RAD, 40 * RAD] });
  $('pan-slider').fire('pointerdown');
  server(20);
  assert.equal(pan(), 0);
  for (const end of ['pointerup', 'pointercancel']) {
    $('pan-slider').fire('pointerdown');
    windowEvents[end]();
    server(20);
    assert.equal(pan(), 20);
    server(0);
  }
  for (const [id, value] of [['pan-slider', 50], ['gaze-x', 0.2]]) {
    server(0);
    $(id).enter(value);
    now += INPUT_MS - 1;
    server(10);
    assert.notEqual(pan(), 10, id);
    now += 1;
    server(10);
    assert.equal(pan(), 10, id);
  }
});

test('the range of the sliders is that of the profile', async () => {
  await start();
  for (const [key, { limits: lim }] of Object.entries(model.profiles)) {
    $('profile-select').enter(key);
    const ends = ['pan-slider', 'tilt-slider'].flatMap((id) => [$(id).min, $(id).max]).map(Number);
    [lim.pan_min, lim.pan_max, lim.tilt_min, lim.tilt_max].forEach((v, i) => assert.ok(Math.abs(ends[i] - v / RAD) <= 0.05, key));
    assert.deepEqual(sent(), [{ type: 'set_profile', profile: key }]);
  }
});

test('the modes', async () => {
  await start();
  const [manual, gaze, idle] = $('mode-toggle').querySelectorAll('.segmented__btn');
  const shown = () => [manual, gaze, idle].map((b) => b.classList.contains('is-active'))
    .concat([$('manual-panel'), $('gaze-panel')].map((p) => !p.classList.contains('is-hidden')));
  assert.deepEqual(shown(), [true, false, false, true, false]);
  gaze.click();
  assert.deepEqual(sent(), [{ type: 'set_mode', mode: 'gaze' }]);
  assert.deepEqual(shown(), [false, true, false, false, true]);
  assert.deepEqual(last('setGazeMode'), [true]);
  state({ mode: 'idle' }); // another page or program
  assert.deepEqual(shown(), [false, false, true, true, false]);
  assert.deepEqual(last('setGazeMode'), [false]);
  assert.deepEqual(sent(), []);
  manual.click();
  idle.click();
  assert.deepEqual(sent(), [{ type: 'set_mode', mode: 'manual' }, { type: 'set_mode', mode: 'idle' }]);
});

test('the point to look at, from the sliders', async () => {
  await start();
  $('gaze-y').enter(-0.25);
  assert.deepEqual(sent(), [{ type: 'set_gaze', x: 0.3, y: -0.25, z: 0.1 }]);
  assert.equal($('gaze-y-value').textContent, '-0.250 m');
  assert.deepEqual(last('setGazeTarget'), [0.3, -0.25, 0.1]);
  $('gaze-z').enter(0.3);
  $('gaze-x').enter(0.2);
  assert.deepEqual(sent(), [{ type: 'set_gaze', x: 0.3, y: -0.25, z: 0.3 }, { type: 'set_gaze', x: 0.2, y: -0.25, z: 0.3 }]);
});

test('the sliders offer what the server takes', async () => {
  await start();
  const ends = (id) => [$(id).min, $(id).max].map(Number);
  assert.deepEqual([ends('speed-slider'), ends('battery-slider')], [[0, 1000], [0, 100]]);
  assert.deepEqual([ends('kp-slider')[0], ends('kv-slider')[0]], [0, 0]);
});

test('the links to what can be saved', async () => {
  await start();
  const links = page.querySelectorAll('a').map((a) => a.getAttribute('href'));
  for (const path of ['/api/recording.csv', '/api/traffic.json']) assert.ok(links.includes(path), path);
});

test('a click on the floor is a point to look at, in that mode', async () => {
  await start();
  const canvas = scene.renderer.domElement;
  canvas.rect = { left: 10, top: 20, width: 200, height: 100 };
  let point = { x: 0.2, y: 9, z: 0 };
  scene.pickGround = (...at) => { calls.push(['pickGround', ...at]); return point; };
  const click = (x, y, from = [x, y]) => {
    canvas.fire('pointerdown', { clientX: from[0], clientY: from[1] });
    canvas.fire('click', { clientX: x, clientY: y });
  };
  click(60, 45);
  assert.equal(count('pickGround'), 0);
  state({ mode: 'gaze' });
  click(60, 45);
  assert.deepEqual(last('pickGround'), [-0.5, 0.5]);
  assert.deepEqual(sent(), [{ type: 'set_gaze', x: 0.2, y: 0.5, z: 0 }]); // within the slider
  assert.equal($('gaze-y-value').textContent, '0.500 m');
  click(60, 45, [66, 45]); // turned the view
  click(60, 45, [60, 39]);
  assert.equal(count('pickGround'), 1);
  click(60, 45, [63, 49]);
  assert.equal(count('pickGround'), 2);
  sent();
  point = null; // the sky
  click(60, 45);
  assert.deepEqual(sent(), []);
});

test('the gains', async () => {
  await start();
  $('kp-slider').enter(4.5);
  $('kv-slider').enter(0.1);
  assert.deepEqual(sent().map(({ kp, kv }) => [kp, kv]), [[4.5, 0.05], [4.5, 0.1]]);
  assert.deepEqual([$('kp-value').textContent, $('kv-value').textContent], ['4.50', '0.100']);
  state({ kp: 7, kv: 0.02 });
  assert.deepEqual([$('kp-value').textContent, $('kv-value').textContent, $('kp-slider').value, $('kv-slider').value], ['7.00', '0.020', '7', '0.02']);
});

test('a servo or profile that another page chose', async () => {
  await start();
  const [, other] = Object.keys(model.servos);
  $('servo-select').enter(other);
  assert.deepEqual(sent(), [{ type: 'set_servo', servo: other }]);
  state();
  assert.equal($('servo-select').value, STATE.servo);
  state({ profile: 'rt' });
  assert.equal($('profile-select').value, 'rt');
  assert.equal(last('build')[1], 'rt');
  assert.equal($('stat-mass').textContent, '145.0 g');
  const built = count('build');
  state({ profile: 'rt' });
  assert.equal(count('build'), built);
  assert.deepEqual(sent(), []);
});

// --- the parts of each device ---------------------------------------------- //

test('the product has its own cards', async () => {
  await start();
  const cards = () => ['led-card', 'touch-card', 'remote-screen-card', 'speed-row', 'hand-row', 'screen-card', 'gaze-mode-card'].filter((id) => !$(id).hidden);
  assert.deepEqual(cards(), ['screen-card', 'gaze-mode-card']);
  state({ profile: 'm5stack' });
  assert.deepEqual(cards(), ['led-card', 'touch-card', 'remote-screen-card', 'speed-row', 'hand-row']);
  $('hand-toggle').checked = true;
  state();
  assert.deepEqual(cards(), ['screen-card', 'gaze-mode-card']);
  assert.equal($('hand-toggle').checked, false);
});

test('a stroke over the head', async () => {
  await startProduct();
  const strip = $('touch-strip');
  strip.rect = { left: 100, width: 300 };
  const at = (type, clientX) => { strip.fire(type, { clientX, pointerId: 1 }); return sent().map((m) => m.intensity); };
  assert.deepEqual(at('pointermove', 150), []); // not pressed
  assert.deepEqual(at('pointerdown', 150), [[3, 0, 0]]);
  assert.deepEqual(at('pointermove', 200), [[2, 2, 0]]);
  assert.deepEqual(at('pointermove', 250), [[0, 3, 0]]);
  assert.deepEqual(at('pointermove', 999), [[0, 0, 3]]);
  assert.deepEqual(at('pointermove', 0), [[3, 0, 0]]);
  assert.equal(strip.children[0].style['--touch'], 1);
  assert.deepEqual(at('lostpointercapture', 0), [[0, 0, 0]]);
  assert.equal(strip.children[0].style['--touch'], 0);
});

test('every plain button sends its message', async () => {
  await startProduct();
  const pressed = (id) => { $(id).click(); return sent(); };
  const press = (area) => [{ type: 'press', area }];
  assert.deepEqual(pressed('shake-btn'), [{ type: 'shake' }]);
  assert.deepEqual(pressed('traffic-clear-btn'), [{ type: 'clear_traffic' }]);
  assert.deepEqual(pressed('talk-btn'), press('face'));
  assert.deepEqual(pressed('monologue-btn'), press('monologue'));
  assert.deepEqual(pressed('head-btn'), press('head'));
  assert.deepEqual(pressed('battery-btn'), press('battery'));
  assert.deepEqual(pressed('rec-start-btn'), [{ type: 'rec_start' }]);
  assert.deepEqual(pressed('rec-stop-btn'), [{ type: 'rec_stop' }]);
  assert.deepEqual(pressed('play-btn'), [{ type: 'play' }]);
  assert.deepEqual(pressed('pause-btn'), [{ type: 'pause' }]);
  for (const name of ['data-ex-area', 'data-remote-area']) {
    for (const button of page.querySelectorAll(`[${name}]`)) {
      button.click();
      assert.deepEqual(sent(), press(button.getAttribute(name)));
      assert.ok(facts.areas.includes(button.getAttribute(name)), button.getAttribute(name));
    }
  }
});

test('the state of the product under remote control', async () => {
  await startProduct({ laser: true, toast: 'エラー', call: { caller: 'A', accepted: false, elapsed_s: 0 }, video_shown: true, preview_shown: true, setup_id: 'A1', brightness: 40 });
  const shown = () => ['call-buttons', 'end-call-buttons', 'toast-buttons', 'laser-note'].filter((id) => !$(id).hidden);
  assert.deepEqual(shown(), ['call-buttons', 'toast-buttons', 'laser-note']);
  assert.deepEqual([face.toast, face.videoShown, face.previewShown, face.setupId], ['エラー', true, true, 'A1']);
  assert.deepEqual(last('setBrightness'), [0.4]);
  assert.deepEqual(last('setCall'), [{ caller: 'A', accepted: false, elapsed_s: 0 }]);
  state({ profile: 'm5stack', call: { caller: 'A', accepted: true, elapsed_s: 3 } });
  assert.deepEqual(shown(), ['end-call-buttons']);
  state({ profile: 'm5stack' });
  assert.deepEqual(shown(), []);
});

test('the battery', async () => {
  await start();
  state({ battery_level: 42, battery_charging: true });
  assert.deepEqual([$('battery-slider').value, $('battery-value').textContent, $('charging-toggle').checked], ['42', '42%', true]);
  $('battery-slider').fire('input');
  $('charging-toggle').checked = false;
  $('charging-toggle').fire('change');
  assert.deepEqual(sent(), [{ type: 'set_battery', level: 42, charging: true }, { type: 'set_battery', level: 42, charging: false }]);
});

const EX = { firmware: 'ai-stackchan-ex', page: 'talk' }, EX_LIVE = { firmware: 'ai-stackchan-ex-realtime', page: 'talk' };

test('only AI_StackChan_Ex shows a battery, when it runs low', async () => {
  await start();
  const shown = (more) => { state({ ...EX, ...more }); return face.battery; };
  assert.deepEqual(shown({ battery_level: 94, battery_charging: true }), { level: 94, charging: true });
  assert.equal(shown({ battery_level: 95 }), null);
  assert.equal(shown({ battery_level: 0 }), null);
  assert.deepEqual(shown({ battery_level: 1 }), { level: 1, charging: false });
  assert.equal(shown({ page: null, battery_level: 50 }), null);
});

test('the screen of AI_StackChan2 and the pages of AI_StackChan_Ex', async () => {
  await start();
  state({ monologue: true, head_fixed: true, speech_fails: true });
  assert.deepEqual([$('monologue-btn'), $('head-btn')].map((b) => b.getAttribute('aria-pressed')), ['true', 'true']);
  assert.deepEqual([$('ai2-buttons').hidden, $('ai2-hint').hidden, $('speech-fails-row').hidden, $('ex-controls').hidden], [false, false, false, true]);
  assert.equal($('speech-fails-toggle').checked, true);
  $('speech-fails-toggle').enter(false);
  $('speech-fails-toggle').enter(true);
  assert.deepEqual(sent(), [{ type: 'set_speech_fails', on: false }, { type: 'set_speech_fails', on: true }]);
  state({ ...EX, page: 'status', panel: 'IP', page_turn: -1 });
  assert.deepEqual([$('ai2-buttons').hidden, $('ai2-hint').hidden, $('speech-fails-row').hidden, $('ex-controls').hidden], [true, true, true, false]);
  assert.deepEqual([$('ex-panel').textContent, $('ex-panel').hidden, face.panel, face.page], ['IP', false, 'IP', 'status']);
  assert.deepEqual(last('setPageTurn'), [-1]);
  const pages = () => $('ex-controls').querySelectorAll('[data-ex-page]').filter((el) => !el.hidden).map((el) => el.dataset.exPage);
  assert.deepEqual(pages(), ['status']);
  state(EX);
  assert.deepEqual([pages(), $('ex-panel').hidden], [['talk'], true]);
  const firmwares = () => new Set($('ex-controls').querySelectorAll('[data-ex-firmware]').filter((el) => !el.hidden).map((el) => el.dataset.exFirmware));
  assert.deepEqual(firmwares(), new Set(['ai-stackchan-ex']));
  state(EX_LIVE);
  assert.deepEqual(firmwares(), new Set(['ai-stackchan-ex-realtime']));
  state({ profile: 'm5stack' });
  assert.equal($('speech-fails-row').hidden, true);
});

// --- talking --------------------------------------------------------------- //

test('reads aloud when asked to', async () => {
  await start();
  for (const on of [true, false]) {
    $('tts-toggle').enter(on);
    assert.deepEqual(last('setTtsEnabled'), [on]);
  }
});

test('listens, and sends what was heard', async () => {
  await start();
  $('listen-btn').click();
  assert.deepEqual(sent(), [{ type: 'press', area: 'listen' }]);
  assert.equal($('listen-btn').textContent, '聞き取り中…');
  audio.onRecorded();
  audio.onTranscript('おはよう');
  audio.onListenEnd();
  assert.deepEqual(sent(), [{ type: 'recorded' }, { type: 'user_utterance', text: 'おはよう' }]);
  assert.equal($('listen-btn').textContent, 'マイクで話す');
});

test('tells once when nothing was heard', async () => {
  await start();
  $('listen-btn').click();
  sent();
  audio.onListenEnd(); // an error,
  audio.onListenEnd(); // and the end
  assert.deepEqual(sent(), [{ type: 'user_utterance', text: '' }]);
  $('listen-btn').click();
  audio.onListenEnd();
  assert.deepEqual(sent().slice(1), [{ type: 'user_utterance', text: '' }]); // and once more the next time
});

test('a listening that is going on is not started again', async () => {
  await start();
  audio.startListening = () => false;
  $('listen-btn').click();
  assert.deepEqual(sent(), []);
  assert.equal($('listen-btn').textContent, 'マイクで話す');
});

test('the product has no button to listen, and only gets the text', async () => {
  await startProduct();
  $('listen-btn').click();
  assert.deepEqual(sent(), []);
});

test('the device ends the recording', async () => {
  await start();
  state({ listening: true, recording: true });
  state({ listening: false, recording: false });
  assert.equal(count('stopListening'), 0);
  state({ listening: true, recording: false });
  assert.equal(count('stopListening'), 1);
});

test('the talk with a server', async () => {
  await startProduct();
  assert.equal($('talk-card').hidden, true);
  for (const [conversation, label] of [['activating', '接続先を確認中'], ['idle', '待機中'], ['connecting', '接続中'], ['listening', '聞き取り中'], ['speaking', '話し中'], ['?', '']]) {
    state({ profile: 'm5stack', conversation });
    assert.deepEqual([$('talk-card').hidden, $('talk-state').textContent], [false, label]);
    voice.onPacket('AA');
    voice.onPcm('BB');
    assert.deepEqual(sent(), conversation === 'listening' ? [{ type: 'mic_audio', opus: 'AA' }, { type: 'mic_pcm', pcm: 'BB' }] : []);
  }
  for (const on of [true, false]) {
    $('talk-sound-toggle').enter(on);
    assert.deepEqual(last('setPlaying'), [on]);
  }
});

test('the realtime build of AI_StackChan_Ex uses the other microphone', async () => {
  await start();
  Object.assign(voice, { canPlay: false, canRecord: false, canCapture: true });
  state({ ...EX_LIVE, conversation: 'idle' });
  const off = () => ['listen-btn', 'talk-btn', 'talk-hint'].map((id) => $(id).hidden)
    .concat([$('talk-sound-toggle').disabled, $('talk-mic-toggle').disabled]);
  assert.deepEqual(off(), [true, true, true, false, false]);
  $('talk-mic-toggle').enter(true);
  assert.deepEqual([count('startPcmMic'), count('startMic')], [1, 0]);
  $('talk-mic-toggle').enter(false);
  assert.equal(count('stopMic'), 1);
  voice.canCapture = false;
  state({ ...EX_LIVE, profile: 'm5stack' });
  assert.deepEqual(off(), [false, true, true, false, true]);
  state({ profile: 'm5stack', conversation: 'idle' });
  assert.deepEqual(off(), [false, false, false, true, true]);
  Object.assign(voice, { canPlay: true, canRecord: true });
  state({ profile: 'm5stack', conversation: 'idle' });
  assert.deepEqual(off(), [false, false, false, false, false]);
  $('talk-mic-toggle').enter(true);
  assert.equal(count('startMic'), 1);
});

test('a microphone that may not be used is switched off again', async () => {
  await startProduct({ conversation: 'idle' });
  voice.startMic = async () => { throw new Error('denied'); };
  $('talk-mic-toggle').enter(true);
  await settle();
  assert.equal($('talk-mic-toggle').checked, false);
  assert.match($('talk-hint').textContent, /denied/);
  assert.equal(count('stopMic'), 1);
});

test('the same in the realtime build', async () => {
  await start();
  state({ ...EX_LIVE, conversation: 'idle' });
  voice.startPcmMic = async () => { throw new Error('denied'); };
  $('talk-mic-toggle').enter(true);
  await settle();
  assert.equal($('talk-mic-toggle').checked, false);
  assert.match($('talk-hint').textContent, /denied/);
});

// --- the recording --------------------------------------------------------- //

test('the state and the place of the recording', async () => {
  await start();
  const line = $('timeline');
  const shown = () => [$('rec-state').textContent, $('rec-state').getAttribute('data-state'), line.disabled, line.value, $('frame-label').textContent];
  telemetry({ rec_state: 'recording', rec_len: 0, frame_idx: 0 });
  assert.deepEqual(shown(), ['記録中', 'recording', true, '0', '0 / 0']);
  telemetry({ rec_state: 'playing', rec_len: 11, frame_idx: 4 });
  assert.deepEqual(shown(), ['再生中', 'playing', false, '4', '4 / 10']);
  telemetry({ rec_state: 'paused', rec_len: 11, frame_idx: 10 });
  assert.deepEqual(shown(), ['一時停止', 'paused', false, '10', '10 / 10']);
  telemetry({ rec_state: 'idle', rec_len: 11, frame_idx: 11 });
  assert.deepEqual(shown(), ['待機中', 'idle', false, '10', '10 / 10']);
  state({ rec_state: 'paused', rec_len: 5 });
  assert.deepEqual([$('rec-state').textContent, line.max], ['一時停止', '4']);
  line.enter(3);
  assert.deepEqual(sent(), [{ type: 'seek', index: 3 }]);
});

for (const end of ['pointerup', 'pointercancel']) {
  test(`the place is not moved under a finger, until ${end}`, async () => {
    await start();
    const line = $('timeline');
    const at = (frame_idx) => { telemetry({ rec_state: 'playing', rec_len: 11, frame_idx }); return line.value; };
    assert.equal(at(2), '2');
    line.fire('pointerdown');
    assert.equal(at(5), '2');
    line.fire(end);
    windowEvents[end]?.();
    assert.equal(at(6), '6');
  });
}

// --- the log ---------------------------------------------------------------- //

const entry = (id, more = {}) => ({ id, time: 0, channel: 'http', title: `GET /${id}`, result: '200', ok: true, request: '', response: '', ...more });
const titles = () => $('traffic').children.map((el) => el.querySelector('summary').childNodes[0]);

test('the log has the newest on top, and each only once', async () => {
  await start();
  assert.equal($('traffic-hint').hidden, false);
  tell({ type: 'traffic', all: true, entries: [entry(1), entry(2)] });
  tell({ type: 'traffic', all: false, entries: [entry(2), entry(3)] });
  assert.deepEqual(titles(), ['GET /3', 'GET /2', 'GET /1']);
  assert.equal($('traffic-hint').hidden, true);
  tell({ type: 'traffic', all: true, entries: [entry(1)] }); // the server started again
  assert.deepEqual(titles(), ['GET /1']);
  tell({ type: 'traffic', all: true, entries: [] });
  assert.deepEqual([titles(), $('traffic-hint').hidden], [[], false]);
});

test('the log keeps as many as the server', async () => {
  await start();
  tell({ type: 'traffic', all: true, entries: Array.from({ length: CAPACITY }, (_, i) => entry(i + 1)) });
  assert.equal(titles().length, CAPACITY);
  tell({ type: 'traffic', all: false, entries: [entry(CAPACITY + 1)] });
  assert.equal(titles().length, CAPACITY);
  assert.deepEqual([titles()[0], titles().at(-1)], [`GET /${CAPACITY + 1}`, 'GET /2']);
});

test('an entry shows what was asked and answered, as plain text', async () => {
  await start();
  tell({ type: 'traffic', all: true, entries: [entry(1, { time: 12345.678, ok: false, title: '<b>', request: '<i>a', response: 'b', channel: 'mcp' }), entry(2, { channel: '?', result: '' })] });
  const [plain, full] = $('traffic').children;
  assert.equal(full.dataset.ok, false);
  assert.equal(full.querySelectorAll('b').length, 0);
  assert.match(full.querySelector('div').textContent, /^\d+:\d\d:\d\d、MCP、200$/);
  assert.ok(full.querySelector('div').textContent.startsWith(new Date(12345678).toLocaleTimeString('ja-JP')));
  assert.deepEqual(full.children.slice(1).map((el) => [el.tagName, el.textContent]), [['DIV', '受信'], ['PRE', '<i>a'], ['DIV', '応答'], ['PRE', 'b']]);
  assert.match(plain.querySelector('div').textContent, /^\d+:\d\d:\d\d$/);
  assert.equal(plain.children.length, 1);
  assert.equal(plain.className, 'traffic__entry');
});

test('every channel of the log has a name', async () => {
  await start();
  for (const [i, channel] of facts.channels.entries()) {
    tell({ type: 'traffic', all: false, entries: [entry(i + 1, { channel, result: '' })] });
    assert.match($('traffic').children[0].querySelector('div').textContent, /、.+$/, channel);
  }
});

// --- the menu and the language -------------------------------------------- //

const JAPANESE = /[ぁ-んァ-ヶ一-龠]/;
const tab = (language) => $('language-tabs').querySelector(`[data-language="${language}"]`);
const english = () => { $('menu-btn').click(); tab('en').click(); };

/** The Japanese that is on the page, apart from what is not to be translated. */
const japanese = () => [...page._all()].filter((el) => el.getAttribute('translate') !== 'no').flatMap((el) => [
  ...(el.children.length ? [] : [el.textContent]), el.getAttribute('title') ?? '', el.getAttribute('aria-label') ?? '',
]).filter((text) => JAPANESE.test(text));

test('the menu opens and closes', async () => {
  await start();
  $('menu-btn').click();
  assert.equal($('menu').open, true);
  $('menu').fire('click', { clientX: 50, clientY: 50 }); // on its edge
  assert.equal($('menu').open, true);
  $('menu').fire('click', { clientX: 150, clientY: 50 });
  assert.equal($('menu').open, false);
  $('menu-btn').click();
  $('menu-close-btn').click();
  assert.equal($('menu').open, false);
});

test('the page is Japanese until English is chosen, and remembers it', async () => {
  await start();
  const before = japanese();
  assert.ok(before.length > 100);
  assert.equal(page.documentElement.getAttribute('lang'), 'ja');
  assert.deepEqual(['ja', 'en'].map((l) => tab(l).getAttribute('aria-selected')), ['true', 'false']);
  english();
  assert.deepEqual(japanese(), []);
  assert.equal(page.documentElement.getAttribute('lang'), 'en');
  assert.deepEqual(['ja', 'en'].map((l) => tab(l).getAttribute('aria-selected')), ['false', 'true']);
  assert.ok(tab('en').classList.contains('is-active'));
  assert.equal(audio.lang, 'en-US');
  assert.deepEqual(sent(), []); // it is a matter of this browser only
  sockets = [];
  page = new Document(HTML);
  setGlobal('document', page);
  await start();
  assert.deepEqual(japanese(), []);
  tab('ja').click();
  assert.deepEqual(japanese(), before);
  assert.equal(audio.lang, 'ja-JP');
});

test('the arrow keys change the tab', async () => {
  await start();
  tab('ja').fire('keydown', { key: 'a' });
  assert.equal(page.documentElement.getAttribute('lang'), 'ja');
  tab('ja').fire('keydown', { key: 'ArrowRight' });
  assert.equal(page.documentElement.getAttribute('lang'), 'en');
  assert.ok(tab('en').focused);
  tab('en').fire('keydown', { key: 'ArrowLeft' });
  assert.equal(page.documentElement.getAttribute('lang'), 'ja');
});

test('works in a browser that keeps nothing, and with an unknown language', async () => {
  stored['stackchan.language'] = 'fr';
  await start();
  assert.equal(page.documentElement.getAttribute('lang'), 'ja');
  const refuse = () => { throw new Error('SecurityError'); };
  setGlobal('localStorage', { getItem: refuse, setItem: refuse });
  sockets = [];
  page = new Document(HTML);
  setGlobal('document', page);
  await start();
  english();
  assert.deepEqual(japanese(), []);
});

test('the language can be chosen while the server is away', async () => {
  answer = null;
  await start();
  english();
  assert.equal($('conn-label').textContent, 'Disconnected — reconnecting…');
});

test('what the script writes follows the language, in every state', async () => {
  await start();
  english();
  for (const rec_state of ['idle', 'recording', 'playing', 'paused']) {
    telemetry({ rec_state });
    assert.deepEqual(japanese(), [], rec_state);
  }
  for (const conversation of facts.conversations) {
    state({ profile: 'm5stack', conversation });
    assert.notEqual($('talk-state').textContent, '');
    assert.deepEqual(japanese(), [], conversation);
  }
  voice.startMic = async () => { throw new Error('$& denied'); };
  $('talk-mic-toggle').enter(true);
  await settle();
  assert.equal($('talk-hint').textContent, 'The microphone cannot be used ($& denied).');
  state({ profile: model.default_profile });
  $('listen-btn').click();
  assert.equal($('listen-btn').textContent, 'Listening…');
  tab('ja').click();
  assert.equal($('listen-btn').textContent, '聞き取り中…');
  assert.equal($('talk-hint').textContent, 'マイクを使えません（$& denied）。');
});

test('the log changes its own words, and not what was sent', async () => {
  await start();
  const kept = { request: '再生', response: 'エラー' };
  tell({ type: 'traffic', all: true, entries: [
    entry(1, { channel: 'http', title: 'GET /speech?say=受信 ', result: '200、5 ms', ...kept }),
    entry(2, { channel: 'agent', title: '受信 hello', result: '', request: '（API キーかパスワードを含むことがあるため記録しません）', response: '本体から送信' }),
  ] });
  const texts = () => $('traffic').children.map((el) => el.children.map((c) => c.textContent));
  const before = texts();
  $('traffic').children[1].open = true;
  english();
  const [newer, older] = texts();
  assert.match(older[0], /^GET \/speech\?say=受信 \d+:\d\d:\d\d [AP]M, Compatible API, 200, 5 ms$/);
  assert.deepEqual(older.slice(1), ['Received', '再生', 'Reply', 'エラー']);
  assert.match(newer[0], /^Received hello.*, Conversation$/);
  assert.deepEqual(newer.slice(1), ['Received', '(Not logged: may contain an API key or password)', 'Reply', 'Sent by the device']);
  assert.deepEqual($('traffic').children.map((el) => Boolean(el.open)), [false, true]);
  tab('ja').click();
  assert.deepEqual(texts(), before);
});

test('every channel of the log has an English name', async () => {
  await start();
  english();
  tell({ type: 'traffic', all: true, entries: facts.channels.map((channel, i) => entry(i + 1, { channel })) });
  assert.deepEqual(japanese(), []);
});

test('every translation is of a text that the page has', () => {
  const source = HTML + model.profiles.m5stack.name + read('static/js/app.js') + read('static/js/telemetry.js');
  const [, table] = read('static/js/i18n.js').match(/const EN = \{([\s\S]*?)\n\};/);
  const texts = [...table.matchAll(/^ {2}'(.+?)':/gm)].map(([, ja]) => ja);
  assert.ok(texts.length > 100);
  assert.deepEqual(texts.filter((ja) => !source.includes(ja)), []);
});

test('the log knows the words of the server', async () => {
  const { logText, logBody, setLanguage } = await load('i18n.js');
  setLanguage('en');
  const python = ['traffic', 'm5stack_remote', 'm5stack_radio', 'm5stack_agent', 'ai_stackchan_ex/live', 'ai_stackchan_ex/app'].map((name) => read(`${name}.py`)).join('');
  for (const [ja, en] of [
    ['送信 hello', 'Sent hello'], ['エラー', 'Error'], ['エラー 0x0d', 'Error 0x0d'], ['異常終了', 'Crash'],
    ['設定サーバー', 'Configuration server'], ['サーバーに接続しました', 'Connected to the server'],
    ['サーバーとの接続が切れています', 'Not connected to the server'], ['0x99 不明な種類 (LAN)', '0x99 Unknown type (LAN)'],
    ['BLE motion の通知', 'BLE motion notification'], ['処理できませんでした', 'Could not be processed'],
    ['応答の前に相手が切断、12 ms', 'The client left before the reply, 12 ms'],
    ['読めない要求のため、実機と同じく応答せずに切断、3 ms', 'Unreadable request; disconnected without a reply, like the device, 3 ms'],
    ['8 バイトより短いので無視しました', 'Ignored: shorter than 8 bytes'],
    ['7 番に宛てたものなので無視しました', 'Ignored: addressed to number 7'],
  ]) {
    assert.equal(logText(ja), en);
    const [words] = ja.match(/[ぁ-んァ-ヶー一-龠、]{2,}/g).sort((a, b) => b.length - a.length);
    assert.ok(python.includes(words.replace(/、$/, '')), words);
  }
  assert.ok(python.includes('本体から送信'));
  assert.ok(python.includes('（API キーかパスワードを含むことがあるため記録しません）'));
  assert.equal(logBody('constructor'), 'constructor');
});
