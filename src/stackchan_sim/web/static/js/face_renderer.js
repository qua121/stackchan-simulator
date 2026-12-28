// face_renderer.js — AI_StackChan2 と AI_StackChan_Ex が使う m5stack-avatar の既定の顔を描く。
//
// 320x240 のオフスクリーン Canvas に「白パーツ / 黒背景」で描画し、three.js の
// CanvasTexture として 3D ヘッドのスクリーン面に貼り付ける（scene.js）。
// 位置、大きさ、動く量は m5stack-avatar の値（Face.cpp、Eye.cpp、Mouth.cpp、Effect.h）。
// 既定の眉は高さが 0 で、見えない。
//
// M5Stack 製品版の構成では、サーバから届く部品の状態で製品版の顔を描く。
//
// 表情インデックス（AI_StackChan2 /face 準拠）:
//   0=neutral 1=happy 2=sleepy 3=doubt 4=sad 5=angry
const EXPRESSIONS = ['neutral', 'happy', 'sleepy', 'doubt', 'sad', 'angry'];

const W = 320;
const H = 240;
const FG = '#ffffff';
const BG = '#000000';

const LAYOUT = {
  rightEye: { x: 90, y: 93 },
  leftEye: { x: 230, y: 96 },
  mouth: { x: 163, y: 148 },
};
const EYE_R = 8;
const GAZE_PX = 3;           // 視線で目が動く最大
const BREATH_PX = 3;         // 呼吸で顔が上下する最大
const BREATH_MS = 5000;
const MOUTH = { minW: 50, maxW: 90, minH: 4, maxH: 60 };

// M5Stack 製品版の既定の顔。画面中央からの座標（公式ファームウェアの値）。
const PRODUCT = {
  eyeX: 70, eyeY: -16,
  mouthY: 26,
  offset: 16,                    // x, y の ±100 に対応する px
  cheekX: 108, cheekY: 28, cheekColor: '#f7a59e',
  heartX: 108, heartY: -70, heartColor: '#e13232',
  bubbleArrow: [[191, 183], [210, 197], [193, 206]], // 公式の画像と同じ位置の三角
  eyeMin: 8, eyeMax: 32,         // size の -100 と 100 に対応する直径
};

const BUBBLE_TEXT_W = 280;
const BUBBLE_PX_S = 40; // 流れる速さ。実機の速さは部品の既定値で、確かめていない

// M5Stack 製品版の通話の画面（左上からの座標と色は公式ファームウェアの値）。
// 受話器の絵は写さず、× と ✓ で表す。
const CALL = {
  left: 87, right: 233, y: 150,
  textX: 13, endX: 276, endY: 214,
  red: '#eb5545', green: '#67ce67',
};

// 製品版の初期設定の色
const SETUP = { background: '#edf4ff', button: '#b8d3fd', text: '#26206a' };

// AI_StackChan_Ex の状態のページの色
const STATUS = { back: '#080808', line: '#bdbebd', tab: '#e6e3e6', active: '#008e8c' };

export class FaceRenderer {
  constructor() {
    this.canvas = document.createElement('canvas');
    this.canvas.width = W;
    this.canvas.height = H;
    this.ctx = this.canvas.getContext('2d');

    this.expression = 0;
    this.mouthOpen = 0;
    this.gazeMode = 'follow';       // follow | saccade | both
    this.videoShown = false;        // 遠隔操作アプリの映像を顔の上に出すか
    this._video = null;             // 届いた最新の映像 (Image)
    this._videoSent = 0;            // 届いた映像の数
    this._videoNumber = 0;          // そのうち、今出しているものの番号
    this.previewShown = false;      // MCP ツールの画像を顔の上に出すか
    this._preview = null;           // その画像 (Image)
    this.toast = '';                // 画面の上に出すエラーの文
    this.setupId = null;            // 製品版の初期設定が、顔の代わりに出す本体の番号
    this._speech = '';              // 吹き出しの文
    this._speechStart = 0;          // それが出た時刻 (performance.now)
    this.panel = '';                // AI_StackChan_Ex が顔に重ねる窓の文
    this.page = null;               // その今のページ
    this.battery = null;            // その電池の印 ({level, charging})
    this._pageTurn = 0;             // ページを変える間、1 か -1
    this._pageTurnStart = 0;
    this._call = null;              // 通話の相手と状態
    this._callStart = 0;            // 出た時刻 (performance.now)
    this.avatar = null;             // 製品版の顔の部品（null なら本家風の顔）
    this._followX = 0;              // pan/tilt 由来 (-1..1)
    this._followY = 0;
    this._saccadeX = 0;             // ランダム (-1..1)
    this._saccadeY = 0;

    // 呼吸 / 瞬き / サッケード タイマ
    const start = performance.now();
    this._blinkOpen = 1;            // 1=開 0=閉
    this._nextBlink = start + 2500 + Math.random() * 2000;
    this._blinkCloseUntil = 0;
    this._nextSaccade = start + 500 + Math.random() * 2000;

    this._onChange = null;          // texture.needsUpdate 通知用
    this._raf = this._loop.bind(this);
    requestAnimationFrame(this._raf);
  }

  // 描画更新を購読（scene.js が texture.needsUpdate=true に使う）
  onChange(cb) { this._onChange = cb; }

  // app.js のテレメトリから呼ばれる
  update({ expression, mouthOpen, pan, tilt, panRange, tiltRange, eyes, gazeMode, avatar, speech }) {
    this.avatar = avatar ?? null;
    this._setSpeech(speech ?? '');
    if (typeof expression === 'number') this.expression = expression;
    if (typeof mouthOpen === 'number') this.mouthOpen = mouthOpen;
    if (gazeMode) this.gazeMode = gazeMode;
    if (typeof pan === 'number' && panRange) {
      this._followX = Math.max(-1, Math.min(1, pan / panRange));
    }
    if (typeof tilt === 'number' && tiltRange) {
      const mid = (tiltRange.min + tiltRange.max) / 2;
      const half = (tiltRange.max - tiltRange.min) / 2 || 1;
      this._followY = Math.max(-1, Math.min(1, (mid - tilt) / half)); // 上を向くと上を見る
    }
    if (eyes) [this._followX, this._followY] = eyes; // 待機中は、首と同じ視線から動く
  }

  // 通話の状態。null で通話なし
  setCall(call) {
    this._call = call;
    if (call) this._callStart = performance.now() - call.elapsed_s * 1000;
  }

  // 着信中は顔を隠して、断るボタンと出るボタンを出す。通話中は顔の下に相手と時間を出す
  _drawCall(now) {
    const { caller, accepted } = this._call;
    const text = (value, x, y, size, color, align = 'center') => {
      this.ctx.font = `${size}px sans-serif`;
      this.ctx.textAlign = align;
      this.ctx.textBaseline = 'middle';
      this.ctx.fillStyle = color;
      this.ctx.fillText(value, x, y);
    };
    const button = (x, y, w, h, r, color) => {
      this.ctx.fillStyle = color;
      this.ctx.beginPath();
      this.ctx.roundRect(x - w / 2, y - h / 2, w, h, r);
      this.ctx.fill();
    };
    const { left, right, y, red, green } = CALL;
    if (accepted) {
      const s = Math.floor((now - this._callStart) / 1000);
      const time = [Math.floor(s / 60), s % 60].map((n) => String(n).padStart(2, '0')).join(':');
      text(caller, CALL.textX, 205, 16, FG, 'left');
      text(time, CALL.textX, 224, 14, green, 'left');
      button(CALL.endX, CALL.endY, 72, 36, 10, red);
      text('End', CALL.endX, CALL.endY, 14, FG);
      return;
    }
    this.ctx.fillStyle = BG;
    this.ctx.fillRect(0, 0, W, H);
    text(caller, W / 2, 57, 24, FG);
    for (const [x, color, label, mark] of [[left, red, 'Decline', '×'], [right, green, 'Accept', '✓']]) {
      button(x, y, 64, 64, 32, color);
      text(mark, x, y, 30, FG);
      text(label, x, 197, 14, FG);
    }
  }

  setPageTurn(step) {
    if (step && !this._pageTurn) this._pageTurnStart = performance.now();
    this._pageTurn = step;
  }

  // ページが変わる前に、顔が 50 ms ごとに 60 px ずつ外へ動く
  _slide(now) {
    return -this._pageTurn * 60 * Math.floor((now - this._pageTurnStart) / 50);
  }

  // AI_StackChan_Ex が顔に重ねる窓
  _drawPanel() {
    const ctx = this.ctx;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    // QR コードは描かず、その下に出る住所だけを出す。めくった先のページにも残る
    const isAddress = this.panel.startsWith('http');
    if (this.page === 'status' && !isAddress) {
      this._drawStatus();
      return;
    }
    const [y, w, h] = isAddress ? [210, W, 30] : [0, this.page === 'volume' ? 150 : 200, 50];
    ctx.fillStyle = BG;
    ctx.fillRect(0, y, w, h);
    ctx.font = '20px sans-serif';
    ctx.fillStyle = FG;
    ctx.fillText(this.panel, 0, y + 11, w);
  }

  _drawStatus() {
    const ctx = this.ctx;
    const box = (x, y, w, h, r, fill, line) => {
      ctx.beginPath();
      ctx.roundRect(x + 0.5, y + 0.5, w - 1, h - 1, r);
      ctx.fillStyle = fill;
      ctx.fill();
      ctx.strokeStyle = line;
      ctx.lineWidth = 1;
      ctx.stroke();
    };
    ctx.fillStyle = STATUS.back;
    ctx.fillRect(0, 0, W, H);
    box(2, 2, W - 4, H - 4, 6, FG, STATUS.line);
    ctx.font = '15px monospace';
    const active = this.panel.startsWith('Service:') ? 1 : 0;
    ['System', 'AI Service'].forEach((name, i) => {
      const on = i === active;
      box(6 + 156 * i, 6, 152, 28, 5, on ? STATUS.active : STATUS.tab, on ? STATUS.active : STATUS.line);
      ctx.textAlign = 'center';
      ctx.fillStyle = on ? FG : BG;
      ctx.fillText(name, 6 + 156 * i + 76, 21);
    });
    ctx.textAlign = 'left';
    ctx.fillStyle = BG;
    this.panel.split('\n').forEach((line, i) => ctx.fillText(line, 10, 48 + i * 20));
  }

  // 右上の電池。残りは右から塗る
  _drawBattery({ level, charging }) {
    const ctx = this.ctx;
    const [x, y] = [285, 5];
    ctx.strokeStyle = ctx.fillStyle = FG;
    ctx.lineWidth = 1;
    ctx.strokeRect(x + 0.5, y + 5.5, 4, 4);
    ctx.strokeRect(x + 5.5, y + 0.5, 29, 14);
    const width = Math.trunc((30 * level) / 100);
    ctx.fillRect(x + 35 - width, y, width, 15);
    if (!charging) return;
    // 稲妻
    ctx.beginPath();
    for (const [dx, dy] of [[20, 0], [15, 8], [18, 8], [18, 15], [23, 7], [20, 7]]) {
      ctx.lineTo(x + dx + 0.5, y + dy + 0.5);
    }
    ctx.fillStyle = BG;
    ctx.fill();
    ctx.beginPath(); // 縁のうち、横の2本は描かない
    for (const [x1, y1, x2, y2] of [[20, 0, 15, 8], [20, 0, 20, 7], [18, 15, 23, 7], [18, 8, 18, 15]]) {
      ctx.moveTo(x + x1 + 0.5, y + y1 + 0.5);
      ctx.lineTo(x + x2 + 0.5, y + y2 + 0.5);
    }
    ctx.stroke();
  }

  _drawToast() {
    const ctx = this.ctx;
    ctx.fillStyle = CALL.red;
    ctx.fillRect(0, 0, W, 32);
    ctx.font = '16px sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = FG;
    ctx.fillText(this.toast, W / 2, 16);
  }

  // 遠隔操作アプリから届いた映像 (base64 の JPEG、空なら映像なし)。読めない映像は無視する
  setVideoFrame(jpeg) {
    const number = ++this._videoSent;
    if (!jpeg) {
      this._video = null;
      this._videoNumber = number;
      return;
    }
    const image = new Image();
    image.onload = () => {
      if (number < this._videoNumber) return; // 読み込む間に、映像が終わったか、新しい映像が出た
      this._video = image;
      this._videoNumber = number;
    };
    image.src = `data:image/jpeg;base64,${jpeg}`;
  }

  setPreviewImage(url) {
    const image = new Image();
    this._preview = image; // 読み込みが終わるまで幅は0で、描かれない
    this._previewReady = new Promise((done) => { image.onload = image.onerror = done; });
    image.src = url;
  }

  // 今の画面の JPEG (base64)。quality は 1〜100
  async snapshot(quality) {
    await this._previewReady;
    this._paint(); // 裏のタブでは _loop が止まり、古い画面が残っている
    return this.canvas.toDataURL('image/jpeg', quality / 100).split(',')[1];
  }

  _gaze() {
    if (this.gazeMode === 'saccade') {
      return { x: this._saccadeX, y: this._saccadeY };
    }
    if (this.gazeMode === 'both') {
      return {
        x: clamp(this._followX + this._saccadeX * 0.35),
        y: clamp(this._followY + this._saccadeY * 0.35),
      };
    }
    return { x: this._followX, y: this._followY }; // follow
  }

  _loop() {
    requestAnimationFrame(this._raf);
    this._paint();
  }

  _paint() {
    const now = performance.now();

    const breath = Math.sin((now / BREATH_MS) * 2 * Math.PI);

    // 自動瞬き
    if (now >= this._blinkCloseUntil && this._blinkOpen === 0) {
      this._blinkOpen = 1;
      this._nextBlink = now + 2500 + Math.random() * 2000;
    } else if (now >= this._nextBlink && this._blinkOpen === 1) {
      this._blinkOpen = 0;
      this._blinkCloseUntil = now + 300 + Math.random() * 190;
    }

    // サッケード
    if (now >= this._nextSaccade) {
      this._saccadeX = Math.random() * 2 - 1;
      this._saccadeY = Math.random() * 2 - 1;
      this._nextSaccade = now + 500 + Math.random() * 2000;
    }

    // AI_StackChan_Ex は、どの機体構成でも自分の顔、窓、電池の印を描く
    if (this.avatar && this.page === null) this._drawProduct(this.avatar);
    else {
      const { ctx } = this;
      ctx.fillStyle = BG;
      ctx.fillRect(0, 0, W, H);
      ctx.save();
      if (this._pageTurn) ctx.translate(this._slide(now), 0);
      this._draw(breath);
      if (this.battery) this._drawBattery(this.battery);
      // QR コードの住所だけは、めくる間も動かない
      const isAddress = this.panel?.startsWith('http');
      if (this.panel && !isAddress) this._drawPanel();
      ctx.restore();
      if (isAddress) this._drawPanel();
    }
    if (this.videoShown && this._video) {
      // 実機と同じく、拡大縮小せずに画面の中央へ置く
      const { width, height } = this._video;
      this.ctx.drawImage(this._video, Math.round((W - width) / 2), Math.round((H - height) / 2));
    }
    // 通話の画面は映像より後に作られるので、上に重なる
    if (this.avatar && this._call) this._drawCall(now);
    if (this.previewShown && this._preview?.width) {
      // 実機と同じく、幅を画面に合わせて中央へ置く。縦にはみ出す分は見えない
      const h = (this._preview.height * W) / this._preview.width;
      this.ctx.drawImage(this._preview, 0, (H - h) / 2, W, h);
    }
    if (this.toast) this._drawToast();
    if (this._onChange) this._onChange();
  }

  // 製品版の顔: 円い目をまぶた（背景色の四角）で隠し、口は開くほど縦長になる
  _drawProduct({ left_eye: left, right_eye: right, mouth, decorations }) {
    const ctx = this.ctx;
    ctx.fillStyle = BG;
    ctx.fillRect(0, 0, W, H);

    // 公式と同じく、整数で計算する
    const between = (percent, from, to) => from + Math.trunc((percent * (to - from)) / 100);
    const offset = (value) => between((value + 100) / 2, -PRODUCT.offset, PRODUCT.offset);
    // pivot は、部品の中心から見た、回る中心の位置
    const place = (part, x, y, draw, pivot = [0, 0]) => {
      ctx.save();
      ctx.translate(
        W / 2 + x + offset(part.x),
        H / 2 + y + offset(part.y),
      );
      ctx.translate(pivot[0], pivot[1]);
      ctx.rotate((part.rotation / 1800) * Math.PI);
      ctx.translate(-pivot[0], -pivot[1]);
      draw();
      ctx.restore();
    };
    const { heart, blush, dizzy } = decorations;
    for (const [eye, side] of dizzy === null ? [[left, -1], [right, 1]] : []) {
      place(eye, side * PRODUCT.eyeX, PRODUCT.eyeY, () => {
        const d = between((eye.size + 100) / 2, PRODUCT.eyeMin, PRODUCT.eyeMax);
        ctx.fillStyle = FG;
        ctx.beginPath();
        ctx.arc(0, 0, d / 2, 0, Math.PI * 2);
        ctx.fill();
        // 縁のにじみが残らないよう、外側へ 1px 広げる
        ctx.fillStyle = BG;
        ctx.fillRect(-d / 2 - 1, -d / 2 - 1 - d, d + 2, 2 * d + 1 - between(eye.weight, 0, d));
      });
    }
    const mouthSize = (weight) => [between(weight, 90, 60), between(weight, 6, 50)];
    const [w, h] = mouthSize(mouth.weight);
    const [turnedW, turnedH] = mouthSize(mouth.pivot); // 傾けた時の大きさ
    place(mouth, 0, PRODUCT.mouthY, () => {
      ctx.fillStyle = FG;
      ctx.beginPath();
      ctx.roundRect(-w / 2, -h / 2, w, h, between(mouth.weight, 0, 16));
      ctx.fill();
    }, [(turnedW - w) / 2, (turnedH - h) / 2]);

    if (this._speech) this._productBubble();
    if (this.setupId) this._drawSetup(); // ハートだけは、この上に重なる

    // 飾り。形は公式の画像を写さず、同じ位置と色、近い大きさで描き起こしたもの
    const decorate = (x, y, rotation, draw) => place({ x: 0, y: 0, rotation }, x, y, draw);
    if (dizzy !== null) {
      decorate(-PRODUCT.eyeX, PRODUCT.eyeY, dizzy, () => this._spiral());
      decorate(PRODUCT.eyeX, PRODUCT.eyeY, dizzy + 450, () => this._spiral());
    }
    if (blush) {
      ctx.fillStyle = PRODUCT.cheekColor;
      for (const side of [-1, 1]) {
        decorate(side * PRODUCT.cheekX, PRODUCT.cheekY, 0, () => {
          ctx.beginPath();
          ctx.ellipse(0, 0, 19, 9, 0, 0, Math.PI * 2);
          ctx.fill();
        });
      }
    }
    if (heart !== null) {
      ctx.fillStyle = PRODUCT.heartColor;
      decorate(PRODUCT.heartX, PRODUCT.heartY, heart, () => {
        ctx.beginPath();
        ctx.moveTo(0, 17);
        ctx.bezierCurveTo(-34, -6, -14, -28, 0, -9);
        ctx.bezierCurveTo(14, -28, 34, -6, 0, 17);
        ctx.fill();
      });
    }
  }

  // 初期設定で、スマートフォンのアプリを待つ画面
  _drawSetup() {
    const ctx = this.ctx;
    ctx.fillStyle = SETUP.background;
    ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = SETUP.button;
    ctx.beginPath();
    ctx.roundRect(W / 2 - 131, H / 2 - 46, 262, 52, 18);
    ctx.fill();
    ctx.fillStyle = SETUP.text;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.font = '22px sans-serif';
    ctx.fillText(`ID: ${this.setupId}`, W / 2, H / 2 - 20);
    ctx.fillText('Look for me in the app', W / 2, 174);
    ctx.fillText('to start setup.', W / 2, 201);
  }

  _spiral() {
    const ctx = this.ctx;
    ctx.strokeStyle = FG;
    ctx.lineWidth = 3;
    ctx.beginPath();
    for (let a = 0; a <= Math.PI * 5; a += 0.2) {
      ctx.lineTo(a * Math.cos(a), a * Math.sin(a));
    }
    ctx.stroke();
  }

  _draw(breath) {
    const ctx = this.ctx;
    const name = EXPRESSIONS[this.expression] || 'neutral';
    const g = this._gaze();

    ctx.fillStyle = BG;
    ctx.fillRect(0, 0, W, H);

    // 実機と同じく、画素の単位で動く
    const dy = Math.floor(breath * BREATH_PX);
    const gx = Math.trunc(g.x * GAZE_PX);
    const gy = Math.trunc(g.y * GAZE_PX);

    // 実機と同じく、視線の左右に合わせて顔全体が最大5度傾く
    ctx.save();
    ctx.translate(W / 2, H / 2);
    ctx.rotate((g.x * 5 * Math.PI) / 180);
    ctx.translate(-W / 2, -H / 2);
    this._eye(LAYOUT.rightEye.x + gx, LAYOUT.rightEye.y + dy + gy, name, false);
    this._eye(LAYOUT.leftEye.x + gx, LAYOUT.leftEye.y + dy + gy, name, true);
    this._mouth(LAYOUT.mouth.x, LAYOUT.mouth.y + dy, breath);
    if (this._speech) this._balloon();
    this._effect(name, breath);
    ctx.restore();
  }

  _setSpeech(text) {
    if (text === this._speech) return;
    this._speech = text;
    this._speechStart = performance.now();
  }

  // m5stack-avatar の吹き出し (Balloon.h)。長い文は、実機でも画面の外へ出る
  _balloon() {
    const ctx = this.ctx;
    let width = 0; // 実機の文字の幅: 半角は 16 px、全角は 32 px
    for (const c of this._speech) width += /[\u0020-\u007e\uff61-\uff9f]/.test(c) ? 16 : 32;
    const ellipse = (color, rx, ry) => {
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.ellipse(220, 220, rx, ry, 0, 0, Math.PI * 2);
      ctx.fill();
    };
    ellipse(BG, width + 2, 34);
    this._polygon(BG, [178, 178], [232, 210], [199, 212]);
    ellipse(FG, width, 32);
    this._polygon(FG, [180, 180], [230, 210], [200, 210]);
    ctx.fillStyle = BG;
    ctx.font = '32px sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(this._speech, 225 - Math.trunc(width / 6), 220, width);
  }

  // 製品版の吹き出し。入りきらない文は、横に流れて繰り返す
  _productBubble() {
    const ctx = this.ctx;
    const text = this._speech.replace(/\s+/g, ' ');
    ctx.font = '20px sans-serif';
    const textWidth = ctx.measureText(text).width;
    const w = Math.trunc(Math.max(90, Math.min(340, textWidth + 40)));
    const x = W / 2 + 66 - Math.trunc(((w - 90) * 66) / 250);
    ctx.fillStyle = FG;
    ctx.beginPath();
    ctx.roundRect(x - w / 2, 194, w, 52, 26);
    ctx.fill();
    this._polygon(FG, ...PRODUCT.bubbleArrow);
    ctx.fillStyle = BG;
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'center';
    if (textWidth <= BUBBLE_TEXT_W) {
      ctx.fillText(text, x, 221);
      return;
    }
    const loop = textWidth + ctx.measureText('   ').width;
    const moved = (((performance.now() - this._speechStart) / 1000) * BUBBLE_PX_S) % loop;
    ctx.save();
    ctx.beginPath();
    ctx.rect(x - BUBBLE_TEXT_W / 2, 194, BUBBLE_TEXT_W, 52);
    ctx.clip();
    ctx.textAlign = 'left';
    for (const start of [0, loop]) ctx.fillText(text, x - BUBBLE_TEXT_W / 2 - moved + start, 221);
    ctx.restore();
  }

  // 中心の画素から r 画素までの円
  _dot(x, y, r, color = FG) {
    this.ctx.fillStyle = color;
    this.ctx.beginPath();
    this.ctx.arc(x + 0.5, y + 0.5, r + 0.5, 0, Math.PI * 2);
    this.ctx.fill();
  }

  _polygon(color, ...points) {
    this.ctx.fillStyle = color;
    this.ctx.beginPath();
    for (const [x, y] of points) this.ctx.lineTo(x + 0.5, y + 0.5);
    this.ctx.fill();
  }

  _eye(x, y, expr, isLeft) {
    const ctx = this.ctx;
    const r = EYE_R;
    if (this._blinkOpen === 0) {
      ctx.fillStyle = FG;
      ctx.fillRect(x - r, y - 2, r * 2, 4);
      return;
    }
    this._dot(x, y, r);
    ctx.fillStyle = BG;
    if (expr === 'happy') {
      // 下半分と、上半分の内側を欠いた、弓の形
      this._dot(x, y, Math.trunc(r / 1.5), BG);
      ctx.fillRect(x - r, y, r * 2 + 4, r + 2);
    } else if (expr === 'sleepy') {
      ctx.fillRect(x - r, y - r, r * 2 + 4, r + 2);
    } else if (expr === 'angry' || expr === 'sad') {
      // 三角の瞼。angry は内側、sad は外側が下がる
      const lowersFirst = isLeft !== (expr === 'sad');
      // 縁のにじみが残らないよう、外側へ 1px 広げる
      this._polygon(BG, [x - r - 1, y - r - 1], [x + r + 1, y - r - 1],
        lowersFirst ? [x - r - 1, y + 1] : [x + r + 1, y + 1]);
    }
  }

  _mouth(x, y, breath) {
    const open = Math.max(0, Math.min(1, this.mouthOpen));
    const h = Math.trunc(MOUTH.minH + (MOUTH.maxH - MOUTH.minH) * open);
    const w = Math.trunc(MOUTH.minW + (MOUTH.maxW - MOUTH.minW) * (1 - open));
    this.ctx.fillStyle = FG;
    this.ctx.fillRect(x - Math.trunc(w / 2), Math.trunc(y - Math.trunc(h / 2) + breath * 2), w, h);
  }

  // 表情ごとの飾り。呼吸に合わせて大きさが変わる
  _effect(expr, breath) {
    const ctx = this.ctx;
    ctx.fillStyle = FG;
    if (expr === 'doubt') { // 汗
      const y = 110 + Math.floor(-5 * breath);
      const r = 7 + Math.floor(-1.4 * breath);
      const half = Math.trunc((Math.sqrt(3) * r) / 2);
      this._dot(290, y, r);
      this._polygon(FG, [290, y - r * 2], [290 - half, Math.trunc(y - r / 2)], [290 + half, Math.trunc(y - r / 2)]);
    } else if (expr === 'angry') { // 怒りの印: 十字の輪郭
      const r = Math.trunc(12 + Math.abs(4.8 * breath));
      const third = Math.trunc(r / 3);
      const width = Math.trunc((r * 2) / 3);
      ctx.fillRect(280 - third, 50 - r, width, r * 2);
      ctx.fillRect(280 - r, 50 - third, r * 2, width);
      ctx.fillStyle = BG;
      ctx.fillRect(280 - third + 2, 50 - r, width - 4, r * 2);
      ctx.fillRect(280 - r, 50 - third + 2, r * 2, width - 4);
    } else if (expr === 'happy') { // ハート
      const r = 12 + Math.floor(4.8 * breath);
      const half = Math.trunc(r / 2);
      const a = (Math.SQRT2 * r) / 4;
      this._dot(280 - half, 50, half);
      this._dot(280 + half, 50, half);
      const [left, right] = [280 - half - a, 280 + half + a].map(Math.trunc);
      const y = Math.trunc(50 + a);
      this._polygon(FG, [280, 50], [left, y], [280, Math.trunc(50 + half + 2 * a)], [right, y]);
    } else if (expr === 'sad') { // 縦の線
      const h = Math.trunc(30 + Math.abs(6 * breath));
      ctx.fillRect(255, 0, 3, Math.trunc(h / 2));
      ctx.fillRect(270, 0, 3, Math.trunc((h * 3) / 4));
      ctx.fillRect(285, 0, 3, h);
    } else if (expr === 'sleepy') { // 泡
      ctx.strokeStyle = FG;
      ctx.lineWidth = 1;
      const bubble = (x, y, size, change) => {
        const r = size + Math.floor(size * 0.2 * change);
        const small = Math.trunc(r / 4);
        for (const [cx, cy, radius] of [[x, y, r], [x - small, y - small, small]]) {
          ctx.beginPath();
          ctx.arc(cx + 0.5, cy + 0.5, radius, 0, Math.PI * 2);
          ctx.stroke();
        }
      };
      bubble(290, 40, 10, breath);
      bubble(270, 52, 6, -breath);
    }
  }
}

function clamp(v) { return Math.max(-1, Math.min(1, v)); }
