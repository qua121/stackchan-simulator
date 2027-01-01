import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { load, setGlobal } from './browser.mjs';

let spoken, io, recognitions;

class Recognition {
  constructor() { recognitions.push(this); }
  start() { this.started = true; }
  stop() { this.stopped = true; }
}

beforeEach(async () => {
  spoken = [];
  recognitions = [];
  setGlobal('SpeechSynthesisUtterance', class { constructor(text) { this.text = text; } });
  setGlobal('window', {
    speechSynthesis: {
      cancel: () => spoken.push('cancel'),
      speak: ({ text, lang }) => spoken.push([text, lang]),
    },
    webkitSpeechRecognition: Recognition,
  });
  io = new (await load('audio.js')).SpeechIO();
});

const said = () => spoken.filter((s) => s !== 'cancel').map(([text]) => text);

test('says nothing until it is turned on', () => {
  io.syncSpeech('こんにちは');
  assert.deepEqual(spoken, []);
});

test('says a text once, although every telemetry message repeats it', () => {
  io.setTtsEnabled(true);
  io.syncSpeech('こんにちは');
  io.syncSpeech('こんにちは');
  assert.deepEqual(spoken, ['cancel', ['こんにちは', 'ja-JP']]);
});

test('a new text cuts off the one before', () => {
  io.setTtsEnabled(true);
  io.syncSpeech('一');
  io.syncSpeech('二');
  assert.deepEqual(spoken.slice(2), ['cancel', ['二', 'ja-JP']]);
});

test('a Japanese text has a Japanese voice in any language, and the rest that of the screen', () => {
  io.lang = 'en-US';
  io.setTtsEnabled(true);
  io.syncSpeech('こんにちは');
  io.syncSpeech('Hello');
  assert.deepEqual(spoken.filter((s) => s !== 'cancel'), [['こんにちは', 'ja-JP'], ['Hello', 'en-US']]);
  io.startListening();
  assert.equal(recognitions[0].lang, 'en-US');
});

for (const nothing of ['', null, undefined]) {
  test(`says the same text again after ${JSON.stringify(nothing)}`, () => {
    io.setTtsEnabled(true);
    for (const text of ['はい', nothing, 'はい']) io.syncSpeech(text);
    assert.deepEqual(said(), ['はい', 'はい']);
  });
}

test('says the same text again when the first ended while the sound was off', () => {
  io.setTtsEnabled(true);
  io.syncSpeech('はい');
  io.setTtsEnabled(false);
  io.syncSpeech(null);
  io.setTtsEnabled(true);
  io.syncSpeech('はい');
  assert.deepEqual(said(), ['はい', 'はい']);
});

test('turning it off stops the voice', () => {
  io.setTtsEnabled(true);
  io.setTtsEnabled(false);
  assert.deepEqual(spoken, ['cancel']);
});

test('a browser without speech stays silent', () => {
  delete window.speechSynthesis;
  io.setTtsEnabled(true);
  io.syncSpeech('はい');
  assert.equal(io.ttsEnabled, false);
  assert.equal(io.ttsSupported, false);
});

test('hands over what was heard', () => {
  const heard = [];
  io.onTranscript = (text) => heard.push(text);
  assert.equal(io.startListening(), true);
  const [rec] = recognitions;
  assert.deepEqual([rec.lang, rec.interimResults, rec.maxAlternatives, rec.started], ['ja-JP', false, 1, true]);
  rec.onresult({ results: [[{ transcript: 'おはよう' }]] });
  assert.deepEqual(heard, ['おはよう']);
});

test('listens once at a time, and again after the end', () => {
  let recorded = 0, ended = 0;
  io.onRecorded = () => recorded++;
  io.onListenEnd = () => ended++;
  io.startListening();
  assert.equal(io.startListening(), false);
  recognitions[0].onaudioend();
  assert.deepEqual([recorded, ended], [1, 0]);
  recognitions[0].onend();
  assert.equal(ended, 1);
  assert.equal(io.startListening(), true);
  assert.equal(recognitions.length, 2);
});

test('an error ends the listening', () => {
  let ended = 0;
  io.onListenEnd = () => ended++;
  io.startListening();
  recognitions[0].onerror();
  assert.equal(ended, 1);
  assert.equal(io.startListening(), true);
});

test('works without anyone waiting for the events', () => {
  io.startListening();
  const [rec] = recognitions;
  rec.onresult({ results: [[{ transcript: 'あ' }]] });
  rec.onaudioend();
  rec.onerror();
  rec.onend();
});

test('stops only while listening', () => {
  io.stopListening();
  io.startListening();
  io.stopListening();
  assert.equal(recognitions[0].stopped, true);
  recognitions[0].onend();
  recognitions[0].stopped = false;
  io.stopListening();
  assert.equal(recognitions[0].stopped, false);
});

test('prefers the standard name of the recognition', () => {
  assert.equal(io.sttSupported, true);
  let standard = 0;
  window.SpeechRecognition = class extends Recognition { constructor() { super(); standard++; } };
  io.startListening();
  assert.equal(standard, 1);
});

test('a browser without recognition does not listen', () => {
  delete window.webkitSpeechRecognition;
  assert.equal(io.sttSupported, false);
  assert.equal(io.startListening(), false);
});
