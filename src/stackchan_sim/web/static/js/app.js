// app.js — エントリ: /api/model 取得, WS接続, シーン/テレメトリ構築, DOMバインド
import { RobotScene } from './scene.js';
import { CircularGauge, TorqueGraph } from './telemetry.js';
import { FaceRenderer } from './face_renderer.js';
import { SpeechIO } from './audio.js';

const RAD2DEG = 180 / Math.PI;
const DEG2RAD = Math.PI / 180;

// --- DOM 参照 ---
const $ = (id) => document.getElementById(id);
const dom = {
  profileSelect: $('profile-select'),
  servoSelect: $('servo-select'),
  statMass: $('stat-mass'),
  statHeadFrac: $('stat-headfrac'),
  conn: $('conn-indicator'),
  connLabel: $('conn-label'),

  modeToggle: $('mode-toggle'),
  gazeModeToggle: $('gaze-mode-toggle'),
  manualPanel: $('manual-panel'),
  gazePanel: $('gaze-panel'),

  panSlider: $('pan-slider'), panValue: $('pan-value'),
  tiltSlider: $('tilt-slider'), tiltValue: $('tilt-value'),
  gazeX: $('gaze-x'), gazeXValue: $('gaze-x-value'),
  gazeY: $('gaze-y'), gazeYValue: $('gaze-y-value'),
  gazeZ: $('gaze-z'), gazeZValue: $('gaze-z-value'),
  kpSlider: $('kp-slider'), kpValue: $('kp-value'),
  kvSlider: $('kv-slider'), kvValue: $('kv-value'),
  resetBtn: $('reset-btn'),

  canvasHost: $('canvas-host'),
  speechBubble: $('speech-bubble'),
  ttsToggle: $('tts-toggle'),
  listenBtn: $('listen-btn'),
  audioHint: $('audio-hint'),
  gaugePanHost: $('gauge-pan-host'),
  gaugeTiltHost: $('gauge-tilt-host'),
  graphHost: $('graph-host'),

  roPan: $('ro-pan'), roTilt: $('ro-tilt'),
  roPanVel: $('ro-panvel'), roTiltVel: $('ro-tiltvel'),
  roGazeErr: $('ro-gazeerr'), roTime: $('ro-time'),

  recState: $('rec-state'),
  recStartBtn: $('rec-start-btn'), recStopBtn: $('rec-stop-btn'),
  playBtn: $('play-btn'), pauseBtn: $('pause-btn'),
  timeline: $('timeline'), frameLabel: $('frame-label'),
};

// --- アプリ状態 ---
const state = {
  model: null,
  mode: 'manual',
  ws: null,
  scene: null,
  face: null,
  audio: null,
  gazeMode: 'follow',
  gaugePan: null,
  gaugeTilt: null,
  graph: null,
  stall: 0.225,
  timelineDragging: false,
  reconnectDelay: 500,
};

// =====================================================================
// WebSocket
// =====================================================================
function wsSend(obj) {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify(obj));
  }
}

function setConn(status, label) {
  dom.conn.setAttribute('data-state', status);
  dom.connLabel.textContent = label;
}

function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const url = `${proto}//${location.host}/ws`;
  setConn('connecting', '接続中…');
  const ws = new WebSocket(url);
  state.ws = ws;

  ws.addEventListener('open', () => {
    setConn('open', '接続済み');
    state.reconnectDelay = 500;
  });
  ws.addEventListener('message', (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }
    handleMessage(msg);
  });
  ws.addEventListener('close', () => {
    setConn('closed', '切断 — 再接続中…');
    scheduleReconnect();
  });
  ws.addEventListener('error', () => { try { ws.close(); } catch {} });
}

function scheduleReconnect() {
  const delay = state.reconnectDelay;
  state.reconnectDelay = Math.min(delay * 2, 8000); // 指数バックオフ
  setTimeout(connectWS, delay);
}

// =====================================================================
// サーバ -> クライアント メッセージ処理
// =====================================================================
function handleMessage(msg) {
  switch (msg.type) {
    case 'telemetry': onTelemetry(msg); break;
    case 'state': onState(msg); break;
    case 'error': console.warn('[server error]', msg.message); break;
  }
}

function onTelemetry(m) {
  if (typeof m.stall === 'number' && m.stall > 0) {
    state.stall = m.stall;
    state.graph.setStall(m.stall);
  }
  // 3D更新
  state.scene.setAngles(m.pan, m.tilt);

  // ゲージ (負荷率)
  state.gaugePan.set(Math.abs(m.pan_torque) / state.stall);
  state.gaugeTilt.set(Math.abs(m.tilt_torque) / state.stall);
  state.graph.push(m.tilt_torque);

  updateFace(m);
  updateSpeechBubble(m.speech_text);
  state.audio.syncSpeech(m.speech_text);
  updateReadouts(m);
  updateRecState(m.rec_state, m.frame_idx, m.rec_len);
}

// 顔 (表情 / 口パク / 視線) — 3Dヘッドのスクリーン面に反映
function updateFace(m) {
  const lim = state.model.limits;
  state.face.update({
    expression: m.expression,
    mouthOpen: m.mouth_open,
    pan: m.pan,
    tilt: m.tilt,
    panRange: Math.max(Math.abs(lim.pan_min), Math.abs(lim.pan_max)),
    tiltRange: { min: lim.tilt_min, max: lim.tilt_max },
    gazeMode: state.gazeMode,
  });
}

// 数値表示
function updateReadouts(m) {
  const deg = (rad) => `${(rad * RAD2DEG).toFixed(1)}°`;
  dom.roPan.textContent = deg(m.pan);
  dom.roTilt.textContent = deg(m.tilt);
  dom.roPanVel.textContent = `${deg(m.pan_vel)}/s`;
  dom.roTiltVel.textContent = `${deg(m.tilt_vel)}/s`;
  dom.roGazeErr.textContent = (m.gaze_err == null) ? '—' : `${m.gaze_err.toFixed(2)}°`;
  dom.roTime.textContent = `${m.t.toFixed(2)} s`;
}

// サーバの状態をUIへ反映する。value の代入では input/change は発火しないので、
// setMode に emit=false を渡せばサーバへ送り返すことはない。
function onState(m) {
  if (m.mode) setMode(m.mode, false);
  if (m.servo) dom.servoSelect.value = m.servo;
  if (m.profile && dom.profileSelect.value !== m.profile) {
    dom.profileSelect.value = m.profile;
    updateProfileStats(m.profile);
  }
  if (typeof m.kp === 'number') {
    dom.kpSlider.value = m.kp;
    dom.kpValue.textContent = m.kp.toFixed(2);
  }
  if (typeof m.kv === 'number') {
    dom.kvSlider.value = m.kv;
    dom.kvValue.textContent = m.kv.toFixed(3);
  }
  if (m.rec_state) updateRecState(m.rec_state, null, m.rec_len);
}

function updateSpeechBubble(text) {
  if (text) {
    dom.speechBubble.textContent = text;
    dom.speechBubble.classList.remove('is-hidden');
  } else {
    dom.speechBubble.classList.add('is-hidden');
  }
}

function updateRecState(recState, frameIdx, recLen) {
  if (recState) {
    dom.recState.setAttribute('data-state', recState);
    dom.recState.textContent = ({
      idle: '待機中', recording: '記録中', playing: '再生中', paused: '一時停止',
    })[recState] || recState;
  }
  if (typeof recLen === 'number') {
    const maxIdx = Math.max(0, recLen - 1);
    dom.timeline.max = String(maxIdx);
    dom.timeline.disabled = recLen <= 0;
  }
  if (typeof frameIdx === 'number') {
    // 再生/一時停止中はスライダが現在フレームを反映 (ユーザ操作中は除く)
    if (!state.timelineDragging) dom.timeline.value = String(frameIdx);
    dom.frameLabel.textContent = `${frameIdx} / ${dom.timeline.max}`;
  }
}

// =====================================================================
// モード切替
// =====================================================================
const segmentButtons = (toggle) => toggle.querySelectorAll('.segmented__btn');

// 切替ボタン群のうち isActive(btn) が真のものだけを選択表示にする。
function markActive(toggle, isActive) {
  for (const btn of segmentButtons(toggle)) {
    btn.classList.toggle('is-active', isActive(btn));
  }
}

// emit=false は表示だけを切り替え、サーバへは何も送らない。
function setMode(mode, emit = true) {
  state.mode = mode;
  markActive(dom.modeToggle, (btn) => btn.dataset.mode === mode);
  dom.manualPanel.classList.toggle('is-hidden', mode !== 'manual');
  dom.gazePanel.classList.toggle('is-hidden', mode !== 'gaze');
  state.scene.setGazeMode(mode === 'gaze');
  if (mode === 'gaze') sendGaze(emit);
  if (emit) wsSend({ type: 'set_mode', mode });
}

// =====================================================================
// 構成 / サーボの統計表示
// =====================================================================
function updateProfileStats(profileKey) {
  const p = state.model.profiles[profileKey];
  if (!p) return;
  dom.statMass.textContent = `${(p.total * 1000).toFixed(1)} g`;
  dom.statHeadFrac.textContent = `${(p.head_fraction * 100).toFixed(1)} %`;
}

// =====================================================================
// 注視ターゲット送信
// =====================================================================
function sendGaze(emit = true) {
  const x = parseFloat(dom.gazeX.value);
  const y = parseFloat(dom.gazeY.value);
  const z = parseFloat(dom.gazeZ.value);
  state.scene.setGazeTarget(x, y, z);
  if (emit) wsSend({ type: 'set_gaze', x, y, z });
}

function syncGazeLabels() {
  dom.gazeXValue.textContent = `${parseFloat(dom.gazeX.value).toFixed(3)} m`;
  dom.gazeYValue.textContent = `${parseFloat(dom.gazeY.value).toFixed(3)} m`;
  dom.gazeZValue.textContent = `${parseFloat(dom.gazeZ.value).toFixed(3)} m`;
}

// =====================================================================
// DOM バインド
// =====================================================================
function bindControls() {
  // モード
  for (const btn of segmentButtons(dom.modeToggle)) {
    btn.addEventListener('click', () => setMode(btn.dataset.mode));
  }

  // 視線モード（顔の瞳。描画のみのクライアント状態）
  for (const btn of segmentButtons(dom.gazeModeToggle)) {
    btn.addEventListener('click', () => {
      state.gazeMode = btn.dataset.gaze;
      markActive(dom.gazeModeToggle, (b) => b === btn);
    });
  }

  // 手動: pan/tilt (deg -> rad)
  dom.panSlider.addEventListener('input', sendManual);
  dom.tiltSlider.addEventListener('input', sendManual);

  // 注視: x/y/z
  for (const s of [dom.gazeX, dom.gazeY, dom.gazeZ]) {
    s.addEventListener('input', () => { syncGazeLabels(); sendGaze(); });
  }

  // PDゲイン
  dom.kpSlider.addEventListener('input', sendGains);
  dom.kvSlider.addEventListener('input', sendGains);

  // リセット
  dom.resetBtn.addEventListener('click', () => wsSend({ type: 'reset' }));

  // 音声対話（TTS トグル / マイク）
  dom.ttsToggle.addEventListener('change', () => {
    state.audio.setTtsEnabled(dom.ttsToggle.checked);
  });
  dom.listenBtn.addEventListener('click', () => {
    if (!state.audio.sttSupported) return;
    const started = state.audio.startListening();
    if (started) dom.listenBtn.textContent = '聞き取り中…';
  });

  // 構成 / サーボ
  dom.profileSelect.addEventListener('change', () => {
    updateProfileStats(dom.profileSelect.value);
    wsSend({ type: 'set_profile', profile: dom.profileSelect.value });
  });
  dom.servoSelect.addEventListener('change', () => {
    wsSend({ type: 'set_servo', servo: dom.servoSelect.value });
  });

  // 記録・再生
  dom.recStartBtn.addEventListener('click', () => wsSend({ type: 'rec_start' }));
  dom.recStopBtn.addEventListener('click', () => wsSend({ type: 'rec_stop' }));
  dom.playBtn.addEventListener('click', () => wsSend({ type: 'play' }));
  dom.pauseBtn.addEventListener('click', () => wsSend({ type: 'pause' }));
  dom.timeline.addEventListener('pointerdown', () => { state.timelineDragging = true; });
  dom.timeline.addEventListener('pointerup', () => { state.timelineDragging = false; });
  dom.timeline.addEventListener('input', () => {
    wsSend({ type: 'seek', index: parseInt(dom.timeline.value, 10) });
  });

  // 3Dビューのクリックで床面ターゲットを指定 (注視モードのみ)
  const canvas = state.scene.renderer.domElement;
  canvas.addEventListener('click', (ev) => {
    if (state.mode !== 'gaze') return;
    const rect = canvas.getBoundingClientRect();
    const ndcX = ((ev.clientX - rect.left) / rect.width) * 2 - 1;
    const ndcY = -(((ev.clientY - rect.top) / rect.height) * 2 - 1);
    const pt = state.scene.pickGround(ndcX, ndcY);
    if (!pt) return;
    dom.gazeX.value = clampInput(dom.gazeX, pt.x);
    dom.gazeY.value = clampInput(dom.gazeY, pt.y);
    dom.gazeZ.value = clampInput(dom.gazeZ, pt.z);
    syncGazeLabels();
    sendGaze();
  });
}

function clampInput(input, v) {
  const min = parseFloat(input.min), max = parseFloat(input.max);
  return String(Math.max(min, Math.min(max, v)));
}

function sendManual() {
  const pan = parseFloat(dom.panSlider.value) * DEG2RAD;
  const tilt = parseFloat(dom.tiltSlider.value) * DEG2RAD;
  dom.panValue.textContent = `${parseFloat(dom.panSlider.value).toFixed(1)}°`;
  dom.tiltValue.textContent = `${parseFloat(dom.tiltSlider.value).toFixed(1)}°`;
  wsSend({ type: 'set_target', pan, tilt });
}

function sendGains() {
  const kp = parseFloat(dom.kpSlider.value);
  const kv = parseFloat(dom.kvSlider.value);
  dom.kpValue.textContent = kp.toFixed(2);
  dom.kvValue.textContent = kv.toFixed(3);
  wsSend({ type: 'set_gains', kp, kv });
}

// =====================================================================
// 初期化
// =====================================================================
// items ({ key: { name } }) を選択肢にし、selected を選ぶ。
function fillSelect(select, items, selected) {
  select.replaceChildren(
    ...Object.entries(items).map(([key, item]) => new Option(item.name || key, key))
  );
  select.value = selected;
}

function populateSelectors() {
  const m = state.model;
  fillSelect(dom.profileSelect, m.profiles, m.default_profile);
  updateProfileStats(m.default_profile);
  fillSelect(dom.servoSelect, m.servos, m.default_servo);
}

function applyLimits() {
  const lim = state.model.limits;
  dom.panSlider.min = (lim.pan_min * RAD2DEG).toFixed(1);
  dom.panSlider.max = (lim.pan_max * RAD2DEG).toFixed(1);
  dom.tiltSlider.min = (lim.tilt_min * RAD2DEG).toFixed(1);
  dom.tiltSlider.max = (lim.tilt_max * RAD2DEG).toFixed(1);
  dom.tiltSlider.value = (lim.tilt_neutral * RAD2DEG).toFixed(1);
  dom.panSlider.value = '0';
  sendManual();
}

async function init() {
  // テレメトリウィジェット
  state.gaugePan = new CircularGauge(dom.gaugePanHost);
  state.gaugeTilt = new CircularGauge(dom.gaugeTiltHost);
  state.graph = new TorqueGraph(dom.graphHost);

  // 3Dシーン
  state.scene = new RobotScene(dom.canvasHost);

  // 顔 (本家準拠) — オフスクリーン描画
  state.face = new FaceRenderer();

  // 音声 I/O（ブラウザ TTS / STT）
  state.audio = new SpeechIO();
  state.audio.onTranscript = (text) => wsSend({ type: 'user_utterance', text });
  state.audio.onListenEnd = () => { dom.listenBtn.textContent = 'マイクで話す'; };
  if (!state.audio.ttsSupported) dom.ttsToggle.disabled = true;
  if (!state.audio.sttSupported) {
    dom.listenBtn.disabled = true;
    dom.audioHint.textContent = 'このブラウザは音声認識に未対応です（TTSのみ利用可の場合があります）。';
  }

  // モデル取得
  const res = await fetch('/api/model');
  state.model = await res.json();
  state.stall = state.model.servos[state.model.default_servo].stall_torque_Nm;
  state.graph.setStall(state.stall);

  populateSelectors();
  applyLimits();
  syncGazeLabels();

  await state.scene.build(state.model);

  // 顔を 3D ヘッドのスクリーン面に貼り付け（組み立て後の実機のように一体表示）
  state.scene.attachFaceCanvas(state.face.canvas);

  bindControls();
  setMode('manual', false);

  connectWS();
}

init().catch((e) => console.error('初期化エラー:', e));
