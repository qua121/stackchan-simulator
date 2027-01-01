// app.js — エントリ: /api/model 取得, WS接続, シーン/テレメトリ構築, DOMバインド
import { RobotScene } from './scene.js';
import { CircularGauge, TorqueGraph } from './telemetry.js';
import { FaceRenderer } from './face_renderer.js';
import { SpeechIO } from './audio.js';
import { playSound } from './sound_effects.js';
import { Voice } from './voice.js';
import { label, locale, logBody, logText, separator, setLanguage, startLanguage, t } from './i18n.js';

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
  menu: $('menu'), menuBtn: $('menu-btn'), menuCloseBtn: $('menu-close-btn'), languageTabs: $('language-tabs'),

  modeToggle: $('mode-toggle'),
  gazeModeToggle: $('gaze-mode-toggle'), gazeModeCard: $('gaze-mode-card'),
  manualPanel: $('manual-panel'),
  gazePanel: $('gaze-panel'),

  panSlider: $('pan-slider'), panValue: $('pan-value'),
  tiltSlider: $('tilt-slider'), tiltValue: $('tilt-value'),
  speedRow: $('speed-row'), handRow: $('hand-row'), handToggle: $('hand-toggle'),
  speedSlider: $('speed-slider'), speedValue: $('speed-value'),
  gazeX: $('gaze-x'), gazeXValue: $('gaze-x-value'),
  gazeY: $('gaze-y'), gazeYValue: $('gaze-y-value'),
  gazeZ: $('gaze-z'), gazeZValue: $('gaze-z-value'),
  kpSlider: $('kp-slider'), kpValue: $('kp-value'),
  kvSlider: $('kv-slider'), kvValue: $('kv-value'),
  resetBtn: $('reset-btn'),

  canvasHost: $('canvas-host'),
  speechBubble: $('speech-bubble'),
  reminder: $('reminder'), reminderText: $('reminder-text'),
  reminderOkBtn: $('reminder-ok-btn'),
  touchCard: $('touch-card'), touchStrip: $('touch-strip'), shakeBtn: $('shake-btn'),
  traffic: $('traffic'), trafficHint: $('traffic-hint'), trafficClearBtn: $('traffic-clear-btn'),
  ledCard: $('led-card'), leds: $('leds'),
  ttsToggle: $('tts-toggle'),
  listenBtn: $('listen-btn'),
  talkCard: $('talk-card'), talkBtn: $('talk-btn'), talkState: $('talk-state'),
  talkMicToggle: $('talk-mic-toggle'), talkSoundToggle: $('talk-sound-toggle'),
  talkHint: $('talk-hint'),
  remoteScreenCard: $('remote-screen-card'), callButtons: $('call-buttons'), laserNote: $('laser-note'),
  endCallButtons: $('end-call-buttons'),
  toastButtons: $('toast-buttons'),
  ai2Buttons: $('ai2-buttons'), ai2Hint: $('ai2-hint'), exControls: $('ex-controls'), exPanel: $('ex-panel'),
  screenCard: $('screen-card'), monologueBtn: $('monologue-btn'), headBtn: $('head-btn'),
  batteryBtn: $('battery-btn'), batterySlider: $('battery-slider'), batteryValue: $('battery-value'),
  chargingToggle: $('charging-toggle'),
  speechFailsRow: $('speech-fails-row'), speechFailsToggle: $('speech-fails-toggle'),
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
  limits: null, // 選択中の構成の可動範囲
  mode: 'manual',
  ws: null,
  scene: null,
  lastTrafficId: 0,
  face: null,
  audio: null,
  gazeMode: 'follow',
  gaugePan: null,
  gaugeTilt: null,
  graph: null,
  stall: 0.225,
  // state メッセージ適用中はUI->WS送信を抑止 (フィードバックループ防止)
  applyingState: false,
  inputUntil: 0,
  pressing: false, // スライダーを押している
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

function setConn(status, text) {
  dom.conn.setAttribute('data-state', status);
  label(dom.connLabel, text);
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

// 次に試すまでの時間。続けて失敗するほど長くする
function nextDelay() {
  const delay = state.reconnectDelay;
  state.reconnectDelay = Math.min(delay * 2, 8000);
  return delay;
}

function scheduleReconnect() {
  setTimeout(connectWS, nextDelay());
}

// =====================================================================
// サーバ -> クライアント メッセージ処理
// =====================================================================
function handleMessage(msg) {
  switch (msg.type) {
    case 'telemetry': onTelemetry(msg); break;
    case 'state': onState(msg); break;
    case 'traffic': onTraffic(msg); break;
    case 'audio': state.voice.play(msg); break;
    case 'audio_pcm': state.voice.playPcm(msg); break;
    case 'audio_gain': state.voice.setGain(msg.gain); break;
    case 'stop_audio': state.voice.stopPlaying(); break;
    case 'sound': playSound(msg.name, msg.volume); break;
    case 'preview_image': state.face?.setPreviewImage(msg.image); break;
    case 'take_snapshot':
      state.face?.snapshot(msg.quality).then((jpeg) => wsSend({ type: 'snapshot', id: msg.id, jpeg }));
      break;
    case 'video_frame': state.face?.setVideoFrame(msg.jpeg); break;
    case 'error': console.warn('[server error]', msg.message); break;
  }
}

// 通信ログ。新しいものを上に足し、サーバーが保持する件数を超えた分は消す。
const TRAFFIC_MAX = 200;
const INPUT_MS = 500; // 操作してから、本体の値をスライダーに映すまでの間
const DRAG_PX = 5; // これより動いたら、クリックではなく視点の操作
const TRAFFIC_CHANNELS = { http: '互換 API', mcp: 'MCP', remote: '遠隔操作', agent: '会話', radio: '無線', llm: 'LLM' };
const CONVERSATION_LABELS = {
  activating: '接続先を確認中', idle: '待機中', connecting: '接続中', listening: '聞き取り中', speaking: '話し中',
};

function onTraffic({ all, entries }) {
  if (all) {
    dom.traffic.replaceChildren();
    state.lastTrafficId = 0;
  }
  for (const entry of entries) {
    if (entry.id <= state.lastTrafficId) continue; // 接続時の一覧に含まれていた
    state.lastTrafficId = entry.id;
    dom.traffic.prepend(trafficElement(entry));
  }
  while (dom.traffic.children.length > TRAFFIC_MAX) dom.traffic.lastChild.remove();
  dom.trafficHint.hidden = dom.traffic.children.length > 0;
}

function trafficElement(entry) {
  const add = (parent, tag, text, className = '') => {
    const el = document.createElement(tag);
    el.textContent = text;
    el.className = className;
    parent.append(el);
    return el;
  };
  const details = document.createElement('details');
  details.entry = entry;
  details.className = 'traffic__entry';
  details.dataset.ok = entry.ok;
  const summary = add(details, 'summary', logText(entry.title));
  const time = new Date(entry.time * 1000).toLocaleTimeString(locale());
  const meta = [time, t(TRAFFIC_CHANNELS[entry.channel] ?? ''), logText(entry.result)].filter(Boolean).join(separator());
  add(summary, 'div', meta, 'traffic__meta');
  for (const [heading, text] of [['受信', entry.request], ['応答', entry.response]]) {
    if (!text) continue;
    add(details, 'div', t(heading), 'traffic__meta');
    add(details, 'pre', logBody(text));
  }
  return details;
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

  // 顔 (表情 / 口パク / 視線) — 3Dヘッドのスクリーン面に反映
  if (state.face) {
    const lim = state.limits;
    state.face.update({
      expression: m.expression,
      mouthOpen: m.mouth_open,
      pan: m.pan,
      tilt: m.tilt,
      panRange: lim ? Math.max(Math.abs(lim.pan_min), Math.abs(lim.pan_max)) : null,
      tiltRange: lim ? { min: lim.tilt_min, max: lim.tilt_max } : null,
      gazeMode: state.gazeMode,
      eyes: m.eyes,
      speech: m.speech_text,
      avatar: m.avatar,
    });
  }
  syncTargets(m);
  updateSpeechBubble(m.speech_text);
  dom.reminder.hidden = m.reminder == null;
  dom.reminderText.textContent = m.reminder ?? '';
  updateLeds(m.leds);
  if (state.audio) state.audio.syncSpeech(m.spoken_text);

  // 数値表示
  dom.roPan.textContent = `${degrees(m.pan)}°`;
  dom.roTilt.textContent = `${degrees(m.tilt)}°`;
  dom.roPanVel.textContent = `${degrees(m.pan_vel)}°/s`;
  dom.roTiltVel.textContent = `${degrees(m.tilt_vel)}°/s`;
  dom.roGazeErr.textContent = (m.gaze_err == null) ? '—' : `${m.gaze_err.toFixed(2)}°`;
  dom.roTime.textContent = `${m.t.toFixed(2)} s`;

  // 記録・再生状態
  updateRecState(m.rec_state, m.frame_idx, m.rec_len);
}

// 止まっているときに「-0.0」と出さない
function degrees(rad) {
  const text = (rad * RAD2DEG).toFixed(1);
  return text === '-0.0' ? '0.0' : text;
}

function onState(m) {
  state.applyingState = true;
  try {
    if (m.mode) setMode(m.mode, false);
    if (m.servo && dom.servoSelect.value !== m.servo) dom.servoSelect.value = m.servo;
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
    if (m.listening && !m.recording) state.audio?.stopListening(); // 本体が録音を終えた
    dom.monologueBtn.setAttribute('aria-pressed', m.monologue);
    dom.headBtn.setAttribute('aria-pressed', m.head_fixed);
    dom.ai2Buttons.hidden = dom.ai2Hint.hidden = m.page !== null;
    dom.speechFailsRow.hidden = m.page !== null || m.profile === 'm5stack';
    dom.speechFailsToggle.checked = m.speech_fails;
    dom.exControls.hidden = m.page === null;
    dom.exPanel.textContent = m.panel;
    dom.exPanel.hidden = !m.panel;
    for (const row of dom.exControls.querySelectorAll('[data-ex-page]')) {
      row.hidden = row.dataset.exPage !== m.page;
    }
    for (const el of dom.exControls.querySelectorAll('[data-ex-firmware]')) {
      el.hidden = el.dataset.exFirmware !== m.firmware;
    }
    // リアルタイム会話のビルドは、音声認識の結果を受け取らない
    const live = m.firmware === 'ai-stackchan-ex-realtime';
    dom.listenBtn.hidden = live && m.profile !== 'm5stack';
    dom.talkBtn.hidden = dom.talkHint.hidden = live;
    dom.talkSoundToggle.disabled = !live && !state.voice.canPlay;
    dom.talkMicToggle.disabled = live ? !state.voice.canCapture : !state.voice.canRecord;
    state.live = live;
    state.scene.setBrightness(m.brightness / 100);
    if (state.face) {
      state.face.videoShown = m.video_shown;
      state.face.previewShown = m.preview_shown;
      state.face.toast = m.toast;
      state.face.setupId = m.setup_id;
      dom.laserNote.hidden = !m.laser;
      state.face.panel = m.panel;
      state.face.page = m.page;
      state.face.setPageTurn(m.page_turn);
      // AI_StackChan_Ex だけが、残りが少ないときに電池の印を出す
      const low = m.page !== null && m.battery_level > 0 && m.battery_level < 95;
      state.face.battery = low ? { level: m.battery_level, charging: m.battery_charging } : null;
      state.face.setCall(m.call);
    }
    state.conversation = m.conversation;
    dom.talkCard.hidden = !m.conversation;
    label(dom.talkState, CONVERSATION_LABELS[m.conversation] ?? '');
    dom.callButtons.hidden = !m.call || m.call.accepted;
    dom.endCallButtons.hidden = !m.call?.accepted;
    dom.toastButtons.hidden = !m.toast;
    dom.batterySlider.value = m.battery_level;
    dom.batteryValue.textContent = `${m.battery_level}%`;
    dom.chargingToggle.checked = m.battery_charging;
  } finally {
    state.applyingState = false;
  }
}

// 本体の手動の角度と注視の目標を、スライダーに映す（リセットや外のアプリも変えるため）
function syncTargets({ manual, gaze, hand }) {
  // 操作中と、送った値がまだ届いていない間は映さない
  if (state.pressing || performance.now() < state.inputUntil) return;
  dom.handToggle.checked = hand !== null;
  const [pan, tilt] = (hand ?? manual).map((rad) => rad * RAD2DEG);
  if (show(dom.panSlider, pan) | show(dom.tiltSlider, tilt)) syncManualLabels();
  const [x, y, z] = gaze;
  if (show(dom.gazeX, x) | show(dom.gazeY, y) | show(dom.gazeZ, z)) syncGazeLabels();
  state.scene.setGazeTarget(x, y, z);
}

// 値を入れ、表示が変わったかを返す
function show(input, value) {
  const before = input.value;
  input.value = value;
  return input.value !== before;
}

function updateLeds(leds) {
  if (!leds) return;
  state.scene.setLeds(leds);
  while (dom.leds.children.length < leds.length) {
    const el = document.createElement('div');
    el.className = 'leds__led';
    dom.leds.appendChild(el);
  }
  leds.forEach((rgb, i) => {
    dom.leds.children[i].style.backgroundColor = `rgb(${rgb.join(',')})`;
  });
}

function updateSpeechBubble(text) {
  if (!dom.speechBubble) return;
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
    label(dom.recState, {
      idle: '待機中', recording: '記録中', playing: '再生中', paused: '一時停止',
    }[recState] || recState);
  }
  if (typeof recLen === 'number') {
    const maxIdx = Math.max(0, recLen - 1);
    dom.timeline.max = String(maxIdx);
    dom.timeline.disabled = recLen <= 0;
  }
  if (typeof frameIdx === 'number') {
    // 再生/一時停止中はスライダが現在フレームを反映 (ユーザ操作中は除く)
    if (!state._timelineDragging) dom.timeline.value = String(frameIdx);
    const last = Number(dom.timeline.max);  // 再生していないときの frameIdx は記録の長さ
    dom.frameLabel.textContent = `${Math.min(frameIdx, last)} / ${last}`;
  }
}

// =====================================================================
// モード切替
// =====================================================================
function setMode(mode, emit = true) {
  state.mode = mode;
  for (const btn of dom.modeToggle.querySelectorAll('.segmented__btn')) {
    btn.classList.toggle('is-active', btn.dataset.mode === mode);
  }
  dom.manualPanel.classList.toggle('is-hidden', mode === 'gaze');
  dom.gazePanel.classList.toggle('is-hidden', mode !== 'gaze');
  state.scene.setGazeMode(mode === 'gaze');
  if (emit && !state.applyingState) wsSend({ type: 'set_mode', mode });
}

// =====================================================================
// 構成 / サーボの統計表示
// =====================================================================
function updateProfileStats(profileKey) {
  const p = state.model.profiles[profileKey];
  if (!p) return;
  state.scene.build(state.model, profileKey).catch((e) => console.error('形の読み込みエラー:', e));
  dom.statMass.textContent = `${(p.total * 1000).toFixed(1)} g`;
  dom.statHeadFrac.textContent = `${(p.head_fraction * 100).toFixed(1)} %`;

  // 可動範囲、速度指定、LED の有無は構成ごとに異なる（範囲外の値はサーバ側でも丸める）
  const lim = p.limits;
  state.limits = lim;
  dom.panSlider.min = (lim.pan_min * RAD2DEG).toFixed(1);
  dom.panSlider.max = (lim.pan_max * RAD2DEG).toFixed(1);
  dom.tiltSlider.min = (lim.tilt_min * RAD2DEG).toFixed(1);
  dom.tiltSlider.max = (lim.tilt_max * RAD2DEG).toFixed(1);
  dom.speedRow.hidden = dom.handRow.hidden = !p.m5stack;
  if (!p.m5stack) dom.handToggle.checked = false;
  dom.ledCard.hidden = !p.m5stack;
  dom.touchCard.hidden = !p.m5stack;
  dom.remoteScreenCard.hidden = !p.m5stack;
  dom.screenCard.hidden = p.m5stack; // AI_StackChan2 の画面
  dom.gazeModeCard.hidden = p.m5stack; // 製品版の顔は瞳を動かさない
  syncManualLabels();
}

// =====================================================================
// 注視ターゲット送信
// =====================================================================
function sendGaze() {
  const x = parseFloat(dom.gazeX.value);
  const y = parseFloat(dom.gazeY.value);
  const z = parseFloat(dom.gazeZ.value);
  state.scene.setGazeTarget(x, y, z);
  if (state.applyingState) return;
  state.inputUntil = performance.now() + INPUT_MS;
  wsSend({ type: 'set_gaze', x, y, z });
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
  for (const btn of dom.modeToggle.querySelectorAll('.segmented__btn')) {
    btn.addEventListener('click', () => setMode(btn.dataset.mode, true));
  }

  // 視線モード（顔の瞳。描画のみのクライアント状態）
  for (const btn of dom.gazeModeToggle.querySelectorAll('.segmented__btn')) {
    btn.addEventListener('click', () => {
      state.gazeMode = btn.dataset.gaze;
      for (const b of dom.gazeModeToggle.querySelectorAll('.segmented__btn')) {
        b.classList.toggle('is-active', b === btn);
      }
    });
  }

  for (const slider of [dom.panSlider, dom.tiltSlider, dom.gazeX, dom.gazeY, dom.gazeZ]) {
    slider.addEventListener('pointerdown', () => { state.pressing = true; });
  }
  for (const type of ['pointerup', 'pointercancel']) {
    window.addEventListener(type, () => { state.pressing = state._timelineDragging = false; });
  }

  // 手動: pan/tilt (deg -> rad)
  dom.panSlider.addEventListener('input', () => sendManual('pan'));
  dom.tiltSlider.addEventListener('input', () => sendManual('tilt'));
  dom.handToggle.addEventListener('change', () => {
    if (dom.handToggle.checked) {
      sendManual();
      return;
    }
    state.inputUntil = performance.now() + INPUT_MS;
    wsSend({ type: 'hold_head', pan: null, tilt: null });
  });

  dom.reminderOkBtn.addEventListener('click', () => wsSend({ type: 'dismiss_reminder' }));

  // 頭のタッチ: 指の位置に近い場所ほど強く触れたことにする
  const zones = [...dom.touchStrip.children];
  const sendTouch = (at) => {
    const intensity = zones.map((_, i) => (at === null ? 0 : Math.round(3 * Math.max(0, 1 - Math.abs(at - i)))));
    zones.forEach((el, i) => el.style.setProperty('--touch', intensity[i] / 3));
    wsSend({ type: 'touch', intensity });
  };
  const touchAt = (e) => {
    const r = dom.touchStrip.getBoundingClientRect();
    const at = ((e.clientX - r.left) / r.width) * zones.length - 0.5;
    sendTouch(Math.max(0, Math.min(zones.length - 1, at)));
  };
  dom.touchStrip.addEventListener('pointerdown', (e) => {
    dom.touchStrip.setPointerCapture(e.pointerId);
    touchAt(e);
  });
  dom.touchStrip.addEventListener('pointermove', (e) => {
    if (dom.touchStrip.hasPointerCapture(e.pointerId)) touchAt(e);
  });
  dom.touchStrip.addEventListener('lostpointercapture', () => sendTouch(null));
  dom.trafficClearBtn.addEventListener('click', () => wsSend({ type: 'clear_traffic' }));
  dom.shakeBtn.addEventListener('click', () => wsSend({ type: 'shake' }));
  dom.talkBtn.addEventListener('click', () => wsSend({ type: 'press', area: 'face' }));
  dom.talkSoundToggle.addEventListener('change', () => {
    state.voice.setPlaying(dom.talkSoundToggle.checked);
  });
  dom.talkMicToggle.addEventListener('change', async () => {
    if (!dom.talkMicToggle.checked) { state.voice.stopMic(); return; }
    try {
      await (state.live ? state.voice.startPcmMic() : state.voice.startMic());
    } catch (e) {
      state.voice.stopMic();
      dom.talkMicToggle.checked = false;
      label(dom.talkHint, 'マイクを使えません（{}）。', e.message);
    }
  });
  for (const btn of dom.remoteScreenCard.querySelectorAll('[data-remote-area]')) {
    btn.addEventListener('click', () => wsSend({ type: 'press', area: btn.dataset.remoteArea }));
  }

  // 速度は次に角度を動かしたときから使う
  dom.speedSlider.addEventListener('input', syncManualLabels);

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
    if (!started) return;
    label(dom.listenBtn, '聞き取り中…');
    state.heard = false;
    // 製品版には AI_StackChan2 の画面がないので、結果だけを送る
    if (!dom.screenCard.hidden) wsSend({ type: 'press', area: 'listen' });
  });

  // AI_StackChan2 の画面
  for (const [btn, area] of [[dom.monologueBtn, 'monologue'], [dom.headBtn, 'head'], [dom.batteryBtn, 'battery']]) {
    btn.addEventListener('click', () => wsSend({ type: 'press', area }));
  }
  for (const btn of document.querySelectorAll('[data-ex-area]')) {
    btn.addEventListener('click', () => wsSend({ type: 'press', area: btn.dataset.exArea }));
  }
  const sendBattery = () => wsSend({
    type: 'set_battery', level: parseInt(dom.batterySlider.value, 10), charging: dom.chargingToggle.checked,
  });
  dom.batterySlider.addEventListener('input', sendBattery);
  dom.chargingToggle.addEventListener('change', sendBattery);
  dom.speechFailsToggle.addEventListener('change', () => {
    wsSend({ type: 'set_speech_fails', on: dom.speechFailsToggle.checked });
  });

  // 構成 / サーボ
  dom.profileSelect.addEventListener('change', () => {
    updateProfileStats(dom.profileSelect.value);
    if (!state.applyingState) wsSend({ type: 'set_profile', profile: dom.profileSelect.value });
  });
  dom.servoSelect.addEventListener('change', () => {
    if (!state.applyingState) wsSend({ type: 'set_servo', servo: dom.servoSelect.value });
  });

  // 記録・再生
  dom.recStartBtn.addEventListener('click', () => wsSend({ type: 'rec_start' }));
  dom.recStopBtn.addEventListener('click', () => wsSend({ type: 'rec_stop' }));
  dom.playBtn.addEventListener('click', () => wsSend({ type: 'play' }));
  dom.pauseBtn.addEventListener('click', () => wsSend({ type: 'pause' }));
  dom.timeline.addEventListener('pointerdown', () => { state._timelineDragging = true; });
  dom.timeline.addEventListener('input', () => {
    wsSend({ type: 'seek', index: parseInt(dom.timeline.value, 10) });
  });

  // 3Dビューのクリックで床面ターゲットを指定 (注視モードのみ)
  let pressedAt = [0, 0];
  state.scene.renderer.domElement.addEventListener('pointerdown', (ev) => {
    pressedAt = [ev.clientX, ev.clientY];
  });
  state.scene.renderer.domElement.addEventListener('click', (ev) => {
    if (state.mode !== 'gaze') return;
    // 視点を回した後にも click が来る
    if (Math.hypot(ev.clientX - pressedAt[0], ev.clientY - pressedAt[1]) > DRAG_PX) return;
    const rect = state.scene.renderer.domElement.getBoundingClientRect();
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

// 動かした軸だけを送る。もう一方は、今の動きを続ける
function sendManual(axis) {
  const pan = parseFloat(dom.panSlider.value) * DEG2RAD;
  const tilt = parseFloat(dom.tiltSlider.value) * DEG2RAD;
  const speed = dom.speedRow.hidden ? undefined : Number(dom.speedSlider.value);
  syncManualLabels();
  if (state.applyingState) return;
  state.inputUntil = performance.now() + INPUT_MS;
  if (dom.handToggle.checked) wsSend({ type: 'hold_head', pan, tilt });
  else wsSend({ type: 'set_target', pan: axis === 'pan' ? pan : null, tilt: axis === 'tilt' ? tilt : null, speed });
}

function syncManualLabels() {
  dom.panValue.textContent = `${parseFloat(dom.panSlider.value).toFixed(1)}°`;
  dom.tiltValue.textContent = `${parseFloat(dom.tiltSlider.value).toFixed(1)}°`;
  dom.speedValue.textContent = dom.speedSlider.value;
}

function sendGains() {
  const kp = parseFloat(dom.kpSlider.value);
  const kv = parseFloat(dom.kvSlider.value);
  dom.kpValue.textContent = kp.toFixed(2);
  dom.kvValue.textContent = kv.toFixed(3);
  if (!state.applyingState) wsSend({ type: 'set_gains', kp, kv });
}

// =====================================================================
// メニューと言語
// =====================================================================
function bindMenu() {
  dom.menuBtn.addEventListener('click', () => dom.menu.showModal());
  dom.menuCloseBtn.addEventListener('click', () => dom.menu.close());
  dom.menu.addEventListener('click', (e) => {
    const r = dom.menu.getBoundingClientRect();
    const inside = e.clientX >= r.left && e.clientX <= r.left + r.width && e.clientY >= r.top && e.clientY <= r.top + r.height;
    if (e.target === dom.menu && !inside) dom.menu.close();
  });
  const tabs = [...dom.languageTabs.children];
  for (const [i, tab] of tabs.entries()) {
    tab.addEventListener('click', () => {
      setLanguage(tab.dataset.language);
      onLanguage();
    });
    tab.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      const next = tabs[(i + 1) % tabs.length]; // 2つなので、どちら向きでも同じ
      next.focus();
      next.click();
    });
  }
}

// 言語が決まった後に、label() では変わらない所を合わせる
function onLanguage() {
  const language = document.documentElement.getAttribute('lang');
  for (const tab of dom.languageTabs.children) {
    const on = tab.dataset.language === language;
    tab.classList.toggle('is-active', on);
    tab.setAttribute('aria-selected', on);
    tab.setAttribute('tabindex', on ? 0 : -1);
  }
  state.audio.lang = locale();
  for (const old of [...dom.traffic.children]) {
    const el = trafficElement(old.entry);
    el.open = old.open;
    old.replaceWith(el);
  }
}

// =====================================================================
// 初期化
// =====================================================================
function populateSelectors() {
  const m = state.model;

  // 構成 (profiles)
  dom.profileSelect.innerHTML = '';
  for (const [key, p] of Object.entries(m.profiles)) {
    const opt = document.createElement('option');
    opt.value = key;
    label(opt, p.name || key);
    dom.profileSelect.appendChild(opt);
  }
  dom.profileSelect.value = m.default_profile;
  updateProfileStats(m.default_profile);

  // サーボ
  dom.servoSelect.innerHTML = '';
  for (const [key, s] of Object.entries(m.servos)) {
    const opt = document.createElement('option');
    opt.value = key;
    opt.textContent = s.name || key;
    dom.servoSelect.appendChild(opt);
  }
  dom.servoSelect.value = m.default_servo;
}

function initManual() {
  const lim = state.model.limits;
  dom.tiltSlider.value = (lim.tilt_neutral * RAD2DEG).toFixed(1);
  dom.panSlider.value = '0';
  syncManualLabels();
}

// モデルを読めるまで繰り返す（サーバーの起動直後や再起動中に開いたとき）
async function fetchModel() {
  for (;;) {
    try {
      const res = await fetch('/api/model');
      if (res.ok) return await res.json();
    } catch { /* 下でもう一度試す */ }
    setConn('closed', '切断 — 再接続中…');
    await new Promise((resolve) => { setTimeout(resolve, nextDelay()); });
  }
}

async function init() {
  startLanguage();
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
  state.voice = new Voice();
  bindMenu(); // モデルを待つ間も使えるように
  onLanguage();
  state.voice.onPacket = (opus) => {
    if (state.conversation === 'listening') wsSend({ type: 'mic_audio', opus });
  };
  state.voice.onPcm = (pcm) => {
    if (state.conversation === 'listening') wsSend({ type: 'mic_pcm', pcm });
  };
  state.audio.onTranscript = (text) => {
    state.heard = true;
    wsSend({ type: 'user_utterance', text });
  };
  state.audio.onRecorded = () => wsSend({ type: 'recorded' });
  state.audio.onListenEnd = () => {
    label(dom.listenBtn, 'マイクで話す');
    if (!state.heard) wsSend({ type: 'user_utterance', text: '' }); // 聞き取れなかった
    state.heard = true;
  };
  if (!state.audio.ttsSupported) dom.ttsToggle.disabled = true;
  if (!state.audio.sttSupported) {
    dom.listenBtn.disabled = true;
    label(dom.audioHint, 'このブラウザは音声認識に未対応です（TTSのみ利用可の場合があります）。');
  }

  // モデル取得
  state.model = await fetchModel();
  state.stall = state.model.servos[state.model.default_servo].stall_torque_Nm;
  state.graph.setStall(state.stall);

  populateSelectors();
  initManual();
  syncGazeLabels();

  // 顔を 3D ヘッドのスクリーン面に貼り付け（組み立て後の実機のように一体表示）。形の読み込みは待たない
  state.scene.attachFaceCanvas(state.face.canvas);

  bindControls();
  setMode('manual', false);

  connectWS();
}

init().catch((e) => console.error('初期化エラー:', e));
