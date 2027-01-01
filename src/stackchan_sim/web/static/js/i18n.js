// i18n.js — 画面の言語。文言の元は日本語で、英語は EN に対訳を持つ。
//
// 新しい文言は、日本語で書いて label() か t() に渡し、EN に英語を足す（抜けと余りはテストで分かる）。
// 本体の画面の文、発話、送受信した内容は、実機やアプリのものなので訳さない。

const KEY = 'stackchan.language';
const JAPANESE = /[ぁ-んァ-ヶ一-龠]/;
const ATTRIBUTES = ['title', 'aria-label'];

const EN = {
  // ヘッダーとメニュー
  'スタックチャン ダイナミクスシミュレーター': 'Stack-chan Dynamics Simulator',
  '2自由度 パン / チルト デスクトップロボット': 'Desktop robot with a pan and tilt head',
  'メニュー (Menu)': 'Menu',
  'メニュー': 'Menu',
  '閉じる': 'Close',
  '正式に対応する言語は日本語です。英語は参考訳で、本体の画面の文、発話、一部のエラーの説明は日本語のままです。':
    'Japanese is the officially supported language; English is provided for reference. Text on the device’s own screen, speech and some error details stay in Japanese.',
  '機体構成': 'Robot profile',
  'M5Stack 製品版': 'M5Stack product',
  'サーボ': 'Servo',
  '総質量': 'Total mass',
  '頭部質量比率': 'Head mass share',
  '接続中…': 'Connecting…',
  '接続済み': 'Connected',
  '切断 — 再接続中…': 'Disconnected — reconnecting…',

  // 制御
  'モード切替': 'Mode',
  '手動': 'Manual',
  '注視': 'Gaze',
  '待機': 'Idle',
  '視線（顔の瞳）': 'Eye movement',
  '追従': 'Follow',
  'サッケード': 'Saccade',
  '両立': 'Both',
  '頭部の向き(pan/tilt)への追従と、本家風のランダムサッケードを切替えます。':
    'Choose whether the eyes follow the head (pan/tilt), make random quick movements (saccades) like the original, or both.',
  '手動制御': 'Manual control',
  'パン (Pan)': 'Pan',
  'チルト (Tilt)': 'Tilt',
  '速度（製品版の指定値）': 'Speed (the product’s own scale)',
  '首を手で持つ': 'Hold the head by hand',
  '持っている間は、上のつまみの角度に首を止めます。止まっている首は、放してもその角度に残ります。上下に動いている間に止めると、その角度より先へは動かなくなります（リセットで戻ります）。':
    'While held, the head stays at the slider angles above. A head at rest stays there when you let go. If you stop it while it is tilting, it can no longer move past that angle until you reset.',
  '注視ターゲット (ワールド座標)': 'Gaze target (world coordinates)',
  '3Dビューをクリックして床面上のターゲットを指定することもできます。': 'You can also click in the 3D view to place the target on the floor.',
  'PDゲイン': 'PD gains',
  'Kp (比例)': 'Kp (proportional)',
  'Kv (微分)': 'Kv (derivative)',
  'リセット': 'Reset',

  // 音声と本体の画面
  '音声対話': 'Voice conversation',
  '音声を再生（TTS）': 'Play speech (TTS)',
  'マイクで話す': 'Talk through the microphone',
  '聞き取り中…': 'Listening…',
  'ブラウザの音声合成・音声認識を使用します（対応ブラウザのみ）。': 'Uses the browser’s speech synthesis and recognition, where supported.',
  'このブラウザは音声認識に未対応です（TTSのみ利用可の場合があります）。': 'This browser does not support speech recognition. Speech output may still work.',
  '本体の画面': 'Device screen',
  '音声合成を失敗させる': 'Make speech synthesis fail',
  '独り言': 'Monologue',
  '首を正面に固定': 'Keep the head facing forward',
  '電池残量を話す': 'Say the battery level',
  'ウェイクワードの切り替え': 'Turn the wake word on or off',
  'ウェイクワードを登録': 'Register a wake word',
  'ウェイクワードを話す': 'Say the wake word',
  '独り言は 40〜69 秒おきに LLM を呼び出します。首の固定は待機モードで効きます。声は聞き分けません。「ウェイクワードを話す」が、登録した言葉を話したことになります。':
    'Monologue calls the LLM every 40 to 69 seconds. Keeping the head forward works in idle mode. Your voice is not recognized as a wake word; “Say the wake word” counts as saying the registered word.',
  '前のページ（右へはじく）': 'Previous page (flick right)',
  '次のページ（左へはじく）': 'Next page (flick left)',
  'QR コード': 'QR code',
  '会話を始める・終える': 'Start or end the conversation',
  '首を動かす・止める': 'Move or stop the head',
  '音量を下げる': 'Volume down',
  '試しに話す': 'Test the voice',
  '音量を上げる': 'Volume up',
  '本体の画面の文字': 'Text on the device screen',
  '声は聞き分けません。「ウェイクワードを話す」が、登録した言葉を話したことになります。':
    'Your voice is not recognized as a wake word; “Say the wake word” counts as saying the registered word.',
  '会話には、環境変数 STACKCHAN_LIVE_URL で指定したサーバーが要ります。マイクと声は「会話サーバーとの会話」で有効にします。首は待機モードで動きます。':
    'A conversation needs the server set in the STACKCHAN_LIVE_URL environment variable. Turn on the microphone and voice under “Conversation server”. The head moves in idle mode.',
  'QR コードの代わりに、本体の URL を文字で出します。': 'The device’s URL is shown as text instead of a QR code.',
  '電池': 'Battery',
  '電池残量': 'Battery level',
  '充電中': 'Charging',
  '製品版は、充電していないとき、会話のない状態が5分続くと眠ります。': 'The M5Stack product falls asleep after 5 minutes without conversation when it is not charging.',

  // 3Dビューとテレメトリ
  '組み立てビュー（顔は本体モニターに表示）': 'Assembled view (the face is on the robot’s screen)',
  'リマインダー': 'Reminder',
  'トルク負荷率': 'Torque load',
  '負荷率': 'Load',
  'パン': 'Pan',
  'チルト': 'Tilt',
  'ストール限界 (100%) に近づくと赤く表示されます。': 'Turns red near the stall limit (100%).',
  '数値テレメトリ': 'Telemetry',
  '関節角 パン': 'Pan angle',
  '関節角 チルト': 'Tilt angle',
  '角速度 パン': 'Pan velocity',
  '角速度 チルト': 'Tilt velocity',
  '追従誤差': 'Gaze error',
  'シミュレーション時間': 'Simulated time',
  'チルトトルク履歴': 'Tilt torque history',

  // M5Stack 製品版
  '頭のタッチと振る動作': 'Head touch and shaking',
  '頭のタッチセンサー3か所': 'Three touch sensors on the head',
  '押したまま左右になぞると、頭をなでたことになります。': 'Press and slide left or right to stroke the head.',
  '本体を振る': 'Shake the robot',
  '会話サーバーとの会話': 'Conversation server',
  '顔を押す': 'Press the face',
  'マイクの音を送る': 'Send microphone sound',
  '声を鳴らす': 'Play the voice',
  '顔を押すと会話を始めます。話している間は話を止め、聞き取り中は会話を終えます。':
    'Press the face to start a conversation. Press it while the robot speaks to interrupt it, or while it listens to end the conversation.',
  'マイクを使えません（{}）。': 'The microphone cannot be used ({}).',
  '接続先を確認中': 'Looking up the server',
  '待機中': 'Idle',
  '接続中': 'Connecting',
  '聞き取り中': 'Listening',
  '話し中': 'Speaking',
  '本体の画面（遠隔操作）': 'Device screen (remote control)',
  '電話に出る': 'Answer the call',
  '断る': 'Decline',
  '電話を切る': 'Hang up',
  'エラーの文を押して閉じる': 'Press the error text to close it',
  '顔を押す（ダンスを止める）': 'Press the face (stops a dance)',
  '遠隔操作サーバーにつないでいるときに使えます。': 'Available while connected to a remote control server.',
  'レーザーの端子（GPIO 2）がオンです。': 'The laser pin (GPIO 2) is on.',
  '本体の LED': 'Body LEDs',
  '上の段が本体の左側、下の段が右側の6個です。': 'The top row is the robot’s left side, the bottom row its right side, 6 LEDs each.',

  // 通信ログ
  '通信ログ': 'Traffic log',
  '互換 API、MCP ツール（/mcp）、遠隔操作サーバーとの通信が、新しい順にここに並びます。':
    'Traffic with the compatible API, the MCP tools (/mcp) and the remote control server appears here, newest first.',
  '消去': 'Clear',
  'JSON書き出し': 'Export JSON',
  '互換 API': 'Compatible API',
  '遠隔操作': 'Remote control',
  '会話': 'Conversation',
  '無線': 'Radio',
  '受信': 'Received',
  '応答': 'Reply',

  // 記録・再生
  '記録・再生': 'Recording',
  '一時停止中は、記録した首の動きを表示します。「記録停止」を押すか首を操作すると、今の姿勢に戻ります。':
    'While paused, the recorded head motion is shown. Press “Stop recording” or move the head to return to the present pose.',
  '記録中': 'Recording',
  '再生中': 'Playing',
  '記録開始': 'Start recording',
  '記録停止': 'Stop recording',
  '再生': 'Play',
  '一時停止': 'Pause',
  'CSV書き出し': 'Export CSV',
};

// サーバーが通信ログに書く文。文の一部だけが変わるものは、形で見分ける
const LOG = [
  [/^受信(?= )/, 'Received'],
  [/^送信(?= )/, 'Sent'],
  [/^エラー$/, 'Error'],
  [/^エラー(?= 0x)/, 'Error'],
  [/^異常終了$/, 'Crash'],
  [/^設定サーバー$/, 'Configuration server'],
  [/^サーバーに接続しました$/, 'Connected to the server'],
  [/^サーバーとの接続が切れています$/, 'Not connected to the server'],
  [/^(0x[0-9a-f]{2}) 不明な種類/, '$1 Unknown type'],
  [/^(BLE .+) の通知$/, '$1 notification'],
  [/^処理できませんでした$/, 'Could not be processed'],
  [/^応答の前に相手が切断/, 'The client left before the reply'],
  [/^読めない要求のため、実機と同じく応答せずに切断/, 'Unreadable request; disconnected without a reply, like the device'],
  [/^8 バイトより短いので無視しました$/, 'Ignored: shorter than 8 bytes'],
  [/^(\d+) 番に宛てたものなので無視しました$/, 'Ignored: addressed to number $1'],
  [/、(?=\d+ ms$)/, ', '],
];

// 内容の代わりにサーバーが書く文
const LOG_BODY = {
  '（API キーかパスワードを含むことがあるため記録しません）': '(Not logged: may contain an API key or password)',
  '本体から送信': 'Sent by the device',
};

export const LANGUAGES = ['ja', 'en'];
let language = 'ja';

export const locale = () => (language === 'en' ? 'en-US' : 'ja-JP');
export const separator = () => (language === 'en' ? ', ' : '、');

/** 日本語の文言を、今の言語にする。`{}` には value が入る。 */
export function t(ja, value = '') {
  const text = language === 'en' && Object.hasOwn(EN, ja) ? EN[ja] : ja;
  return text.replace('{}', () => value);
}

/** 要素に文言を出す。言語を変えると、その要素の文言も変わる。 */
export function label(el, ja, value = '') {
  el.setAttribute('data-ja', ja);
  el.setAttribute('data-ja-value', value);
  el.textContent = t(ja, value);
}

export function logText(text) {
  if (language !== 'en') return text;
  return LOG.reduce((done, [form, en]) => done.replace(form, en), text);
}

export function logBody(text) {
  return language === 'en' && Object.hasOwn(LOG_BODY, text) ? LOG_BODY[text] : text;
}

/** ページに書かれた文言を覚え、前に選んだ言語にする。 */
export function startLanguage() {
  for (const el of document.querySelectorAll('*')) {
    if (el.getAttribute('translate') === 'no') continue;
    if (!el.children.length && JAPANESE.test(el.textContent)) el.setAttribute('data-ja', el.textContent);
    for (const name of ATTRIBUTES) {
      const text = el.getAttribute(name);
      if (text && JAPANESE.test(text)) el.setAttribute(`data-ja-${name}`, text);
    }
  }
  let saved = null;
  try { saved = localStorage.getItem(KEY); } catch { /* 保存を禁じたブラウザ */ }
  show(LANGUAGES.includes(saved) ? saved : 'ja');
}

export function setLanguage(chosen) {
  try { localStorage.setItem(KEY, chosen); } catch { /* このページの間だけ変わる */ }
  show(chosen);
}

function show(chosen) {
  language = chosen;
  document.documentElement.setAttribute('lang', language);
  for (const el of document.querySelectorAll('[data-ja]')) {
    el.textContent = t(el.getAttribute('data-ja'), el.getAttribute('data-ja-value') ?? '');
  }
  for (const name of ATTRIBUTES) {
    for (const el of document.querySelectorAll(`[data-ja-${name}]`)) {
      el.setAttribute(name, t(el.getAttribute(`data-ja-${name}`)));
    }
  }
}
