import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { FakeAudioContext, load, setGlobal } from './browser.mjs';

let voice, decoders, encoders, tracks, nodes, permit, warnings;

class Decoder {
  constructor(callbacks) { Object.assign(this, callbacks, { state: 'unconfigured', chunks: [] }); decoders.push(this); }
  configure(config) { this.config = config; this.state = 'configured'; }
  decode(chunk) { this.chunks.push(chunk); }
  close() { this.state = 'closed'; }
}

class Encoder {
  constructor(callbacks) { Object.assign(this, callbacks, { state: 'unconfigured', frames: [] }); encoders.push(this); }
  configure(config) { this.config = config; this.state = 'configured'; }
  encode(audio) { this.frames.push(audio); }
  close() { this.state = 'closed'; }
}

beforeEach(async () => {
  decoders = [];
  encoders = [];
  tracks = [];
  nodes = [];
  warnings = [];
  FakeAudioContext.all = [];
  permit = async () => {};
  setGlobal('AudioContext', FakeAudioContext);
  setGlobal('AudioDecoder', Decoder);
  setGlobal('AudioEncoder', Encoder);
  setGlobal('EncodedAudioChunk', class { constructor(chunk) { Object.assign(this, chunk); } });
  setGlobal('AudioData', class {
    constructor(data) { Object.assign(this, data); }
    close() { this.closed = true; }
  });
  setGlobal('AudioWorkletNode', class {
    constructor(context, name, options) {
      Object.assign(this, { context, name, options, port: {} });
      nodes.push(this);
    }
  });
  setGlobal('navigator', { mediaDevices: { getUserMedia: async (wanted) => {
    await permit(wanted);
    const track = { stop() { this.stopped = true; } };
    tracks.push(track);
    return { getTracks: () => [track] };
  } } });
  setGlobal('window', { AudioDecoder: Decoder, AudioEncoder: Encoder, AudioWorkletNode });
  voice = new (await load('voice.js')).Voice();
});

const base64 = (bytes) => Buffer.from(bytes).toString('base64');
const pcm = (...samples) => base64(new Uint8Array(Int16Array.from(samples).buffer));
const opus = (more = {}) => ({ opus: base64([1, 2, 200]), sample_rate: 24000, volume: 60, ...more });
const decoded = (frames, rate) => ({
  numberOfFrames: frames, sampleRate: rate,
  copyTo(to, options) { to.fill(0.5); this.options = options; },
  close() { this.closed = true; },
});
const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-6, `${a} is not ${b}`);

test('tells what the browser can do', () => {
  assert.deepEqual([voice.canPlay, voice.canRecord, voice.canCapture], [true, true, true]);
  setGlobal('navigator', {}); // a page that is not https
  assert.deepEqual([voice.canPlay, voice.canRecord, voice.canCapture], [true, false, false]);
  setGlobal('navigator', { mediaDevices: {} });
  setGlobal('window', {});
  assert.deepEqual([voice.canPlay, voice.canRecord, voice.canCapture], [false, false, false]);
});

test('drops the voice until it is turned on', () => {
  voice.play(opus());
  voice.playPcm({ pcm: pcm(1), sample_rate: 24000, gain: 1 });
  voice.setGain(0.5);
  voice.stopPlaying();
  assert.deepEqual([decoders.length, FakeAudioContext.all.length], [0, 0]);
});

test('plays Opus packets at the volume of the device', () => {
  voice.setPlaying(true);
  voice.play(opus());
  voice.play(opus({ volume: 30 }));
  assert.equal(decoders.length, 1);
  assert.deepEqual(decoders[0].config, { codec: 'opus', sampleRate: 24000, numberOfChannels: 1 });
  const { chunks } = decoders[0];
  assert.deepEqual(chunks.map((c) => [c.type, c.timestamp, [...c.data]]), [['key', 0, [1, 2, 200]], ['key', 1, [1, 2, 200]]]);
  const [context] = FakeAudioContext.all;
  const data = decoded(480, 24000);
  decoders[0].output(data);
  const [source] = context.started;
  assert.deepEqual([...source.buffer.getChannelData(0).slice(0, 2)], [0.5, 0.5]);
  assert.deepEqual([source.buffer.sampleRate, source.buffer.numberOfChannels], [24000, 1]);
  assert.deepEqual(data.options, { planeIndex: 0, format: 'f32-planar' });
  assert.equal(data.closed, true);
  assert.equal(source.to.gain.value, 0.3);
  assert.equal(source.to.to, context.destination);
});

test('another sample rate gets a new decoder, and the old one is closed', () => {
  voice.setPlaying(true);
  voice.play(opus());
  voice.play(opus({ sample_rate: 16000 }));
  assert.deepEqual(decoders.map((d) => [d.config.sampleRate, d.state]), [[24000, 'closed'], [16000, 'configured']]);
});

test('goes on with a new decoder after a broken packet', (t) => {
  t.mock.method(console, 'warn', (...words) => warnings.push(words.join(' ')));
  voice.setPlaying(true);
  voice.play(opus());
  decoders[0].error(new Error('broken'));
  decoders[0].state = 'closed';
  voice.play(opus());
  assert.deepEqual(warnings, ['[opus] broken']);
  assert.equal(decoders.length, 2);
  assert.equal(decoders[1].chunks.length, 1);
});

test('plays PCM with its gain', () => {
  voice.setPlaying(true);
  voice.playPcm({ pcm: pcm(0, 16384, -32768, 32767), sample_rate: 24000, gain: 0.4 });
  const [source] = FakeAudioContext.all[0].started;
  const samples = [...source.buffer.getChannelData(0)];
  [0, 0.5, -1, 32767 / 32768].forEach((value, i) => near(samples[i], value));
  assert.deepEqual([source.buffer.sampleRate, source.buffer.numberOfChannels], [24000, 1]);
  assert.equal(source.to.gain.value, 0.4);
  voice.setGain(0.1);
  assert.equal(source.to.gain.value, 0.1);
});

test('sounds follow each other without a gap, and start again after a pause', () => {
  voice.setPlaying(true);
  const [context] = FakeAudioContext.all;
  const second = () => voice.playPcm({ pcm: pcm(...Array(100).fill(0)), sample_rate: 100, gain: 1 });
  second();
  second();
  context.currentTime = 10;
  second();
  context.started.forEach((s, i) => near(s.at, [0.05, 1.05, 10.05][i]));
});

test('stops also what has not sounded yet, but not what has ended', () => {
  voice.setPlaying(true);
  const [context] = FakeAudioContext.all;
  const second = () => voice.playPcm({ pcm: pcm(...Array(100).fill(0)), sample_rate: 100, gain: 1 });
  second();
  second();
  context.started[0].onended();
  voice.stopPlaying();
  assert.deepEqual(context.started.map((s) => s.stoppedAt), [undefined, 'now']);
  second();
  near(context.started[2].at, 0.05);
});

test('turned off, the rest of the voice is not kept for later', () => {
  voice.setPlaying(true);
  const [context] = FakeAudioContext.all;
  assert.equal(context.state, 'running');
  voice.playPcm({ pcm: pcm(0), sample_rate: 24000, gain: 1 });
  voice.setPlaying(false);
  assert.equal(context.state, 'suspended');
  assert.equal(context.started[0].stoppedAt, 'now');
  voice.setPlaying(true);
  assert.equal(context.state, 'running');
  assert.equal(FakeAudioContext.all.length, 1);
});

test('a packet that is decoded after the voice was turned off is not kept either', () => {
  voice.setPlaying(true);
  voice.play(opus());
  voice.setPlaying(false);
  const data = decoded(480, 24000);
  decoders[0].output(data);
  assert.equal(FakeAudioContext.all[0].started.length, 0);
  assert.equal(data.closed, true);
});

test('turning off what was never on does nothing', () => {
  voice.setPlaying(false);
  assert.equal(FakeAudioContext.all.length, 0);
});

test('sends the microphone as Opus of 60 ms', async () => {
  const sent = [];
  voice.onPacket = (packet) => sent.push(packet);
  let wanted;
  permit = async (w) => { wanted = w; };
  await voice.startMic();
  assert.deepEqual(wanted, { audio: { channelCount: 1, echoCancellation: true } });
  const [context] = FakeAudioContext.all;
  assert.equal(context.sampleRate, 16000);
  assert.equal(context.module, '/js/mic_worklet.js');
  const [node] = nodes;
  assert.equal(context.microphone.to, node);
  assert.deepEqual([node.name, node.options], ['mic', { numberOfOutputs: 0, processorOptions: { frameSeconds: 0.06 } }]);
  const [encoder] = encoders;
  assert.deepEqual(encoder.config, {
    codec: 'opus', sampleRate: 16000, numberOfChannels: 1, bitrate: 24000,
    opus: { frameDuration: 60000, application: 'voip' },
  });
  const data = new Float32Array(960);
  node.port.onmessage({ data });
  node.port.onmessage({ data });
  assert.deepEqual(encoder.frames.map((f) => [f.timestamp, f.numberOfFrames, f.sampleRate, f.format, f.closed]), [
    [0, 960, 16000, 'f32-planar', true], [60000, 960, 16000, 'f32-planar', true],
  ]);
  encoder.output({ byteLength: 3, copyTo: (to) => to.set([7, 8, 255]) });
  assert.deepEqual(sent, [base64([7, 8, 255])]);
});

test('an encoder that broke gets no more sound', async (t) => {
  t.mock.method(console, 'warn', (...words) => warnings.push(words.join(' ')));
  await voice.startMic();
  encoders[0].error(new Error('broken'));
  encoders[0].state = 'closed';
  nodes[0].port.onmessage({ data: new Float32Array(960) });
  assert.equal(encoders[0].frames.length, 0);
  assert.deepEqual(warnings, ['[opus] broken']);
  voice.stopMic();
  assert.equal(tracks[0].stopped, true);
});

test('sends the microphone as PCM of 20 ms, and clips it', async () => {
  const sent = [];
  voice.onPcm = (samples) => sent.push(samples);
  await voice.startPcmMic();
  assert.equal(FakeAudioContext.all[0].sampleRate, 24000);
  assert.equal(nodes[0].options.processorOptions.frameSeconds, 0.02);
  nodes[0].port.onmessage({ data: Float32Array.from([0, 1, -1, 2, -2, 0.5]) });
  assert.deepEqual(sent, [pcm(0, 32767, -32767, 32767, -32767, 16383)]);
});

test('works without anyone waiting for the sound', async () => {
  await voice.startPcmMic();
  nodes[0].port.onmessage({ data: new Float32Array(2) });
  voice.stopMic();
  await voice.startMic();
  encoders[0].output({ byteLength: 1, copyTo() {} });
});

test('turning the microphone off lets go of it', async () => {
  await voice.startMic();
  voice.stopMic();
  assert.deepEqual([tracks[0].stopped, FakeAudioContext.all[0].state, encoders[0].state], [true, 'closed', 'closed']);
  voice.stopMic();
});

for (const start of ['startMic', 'startPcmMic']) {
  test(`${start}: turned off while the person is still being asked`, async () => {
    let answer;
    permit = () => new Promise((done) => { answer = done; });
    const started = voice[start]();
    voice.stopMic();
    answer();
    await started;
    assert.equal(tracks[0].stopped, true);
    assert.deepEqual([FakeAudioContext.all.length, nodes.length], [0, 0]);
  });
}

test('turned off while the worklet loads', async () => {
  let loaded;
  setGlobal('AudioContext', class extends FakeAudioContext {
    constructor(options) {
      super(options);
      this.audioWorklet.addModule = () => new Promise((done) => { loaded = done; });
    }
  });
  const started = voice.startMic();
  await new Promise(setImmediate);
  voice.stopMic();
  loaded();
  await started;
  assert.equal(nodes.length, 0);
});

test('a refusal reaches the page', async () => {
  permit = async () => { throw new Error('denied'); };
  await assert.rejects(voice.startMic(), /denied/);
});
