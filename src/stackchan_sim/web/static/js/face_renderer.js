// face_renderer.js — 本家 m5stack-avatar 既定フェイスに忠実な顔描画。
//
// 320x240 のオフスクリーン Canvas に「白パーツ / 黒背景」で描画し、three.js の
// CanvasTexture として 3D ヘッドのスクリーン面に貼り付ける（scene.js）。
// 本家ロジック準拠: 塗り円の目＋自動瞬き、矩形の口（開口で高さ増・幅減）、
// 矩形の眉（Angry/Sad 傾斜・Happy 上げ）、呼吸 sin、表情オーバーレイ
// （Angry/Sad=三角の瞼、Happy/Sleepy=背景色で欠く）、ランダムサッケード。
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

// 本家 BoundingRect (top,left) を (x,y) に読み替えた既定座標。
const LAYOUT = {
  rightEye: { x: 90, y: 93 },
  leftEye: { x: 230, y: 96 },
  mouth: { x: 163, y: 148 },
  rightBrow: { x: 96, y: 67 },
  leftBrow: { x: 230, y: 72 },
};
const EYE_R = 24;            // 目の半径（疑似: 本家比率に合わせ調整可）
const GAZE_PX = 10;          // 視線オフセットの最大px（本家は ×3 px 相当）
const BROW_W = 42, BROW_H = 8;
const MOUTH = { minW: 48, maxW: 90, minH: 8, maxH: 56 };

// M5Stack 製品版の既定の顔。画面中央からの座標（公式ファームウェアの値）。
const PRODUCT = {
  eyeX: 70, eyeY: -16,
  mouthY: 26,
  offset: 16,                    // x, y の ±100 に対応する px
  cheekX: 108, cheekY: 28, cheekColor: '#f7a59e',
  heartX: 108, heartY: -70, heartColor: '#e13232',
  eyeMin: 8, eyeMax: 32,         // size の -100 と 100 に対応する直径
};

// M5Stack 製品版の通話の画面（左上からの座標と色は公式ファームウェアの値）。
// 受話器の絵は写さず、× と ✓ で表す。
const CALL = {
  left: 87, right: 233, y: 150,
  textX: 13, endX: 276, endY: 214,
  red: '#eb5545', green: '#67ce67',
};

// 製品版の初期設定の色
const SETUP = { background: '#edf4ff', button: '#b8d3fd', text: '#26206a' };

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
    this.previewShown = false;      // MCP ツールの画像を顔の上に出すか
    this._preview = null;           // その画像 (Image)
    this.toast = '';                // 画面の上に出すエラーの文
    this.setupId = null;            // 製品版の初期設定が、顔の代わりに出す本体の番号
    this.panel = '';                // AI_StackChan_Ex が顔に重ねる小さな画面の文
    this._call = null;              // 通話の相手と状態
    this._callStart = 0;            // 出た時刻 (performance.now)
    this.avatar = null;             // 製品版の顔の部品（null なら本家風の顔）
    this._followX = 0;              // pan/tilt 由来 (-1..1)
    this._followY = 0;
    this._saccadeX = 0;             // ランダム (-1..1)
    this._saccadeY = 0;

    // 呼吸 / 瞬き / サッケード タイマ
    this._t0 = performance.now();
    this._breathCount = 0;
    this._blinkOpen = 1;            // 1=開 0=閉
    this._nextBlink = this._t0 + 2500 + Math.random() * 2000;
    this._blinkCloseUntil = 0;
    this._nextSaccade = this._t0 + 500 + Math.random() * 2000;

    this._onChange = null;          // texture.needsUpdate 通知用
    this._raf = this._loop.bind(this);
    requestAnimationFrame(this._raf);
  }

  // 描画更新を購読（scene.js が texture.needsUpdate=true に使う）
  onChange(cb) { this._onChange = cb; }

  // app.js のテレメトリから呼ばれる
  update({ expression, mouthOpen, pan, tilt, panRange, tiltRange, gazeMode, avatar }) {
    this.avatar = avatar ?? null;
    if (typeof expression === 'number') this.expression = expression;
    if (typeof mouthOpen === 'number') this.mouthOpen = mouthOpen;
    if (gazeMode) this.gazeMode = gazeMode;
    if (typeof pan === 'number' && panRange) {
      this._followX = Math.max(-1, Math.min(1, pan / panRange));
    }
    if (typeof tilt === 'number' && tiltRange) {
      const mid = (tiltRange.min + tiltRange.max) / 2;
      const half = (tiltRange.max - tiltRange.min) / 2 || 1;
      this._followY = Math.max(-1, Math.min(1, (tilt - mid) / half));
    }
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

  // 1行なら左上の小さな枠に、それより長ければ画面いっぱいに出す
  _drawPanel() {
    const ctx = this.ctx;
    const lines = this.panel.trimEnd().split('\n');
    ctx.font = '16px sans-serif';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    const [w, h] = lines.length > 1 ? [W, H] : [ctx.measureText(lines[0]).width + 20, 40];
    ctx.fillStyle = '#fff';
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = '#000';
    lines.forEach((line, i) => ctx.fillText(line, 10, 20 + i * 20));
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
    if (!jpeg) { this._video = null; return; }
    const image = new Image();
    image.onload = () => { this._video = image; };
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

    // 呼吸: sin(count*2π/100) @ ~30fps
    this._breathCount = ((now - this._t0) / 33.3) % 100;
    const breath = Math.sin(this._breathCount * 2 * Math.PI / 100);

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

    if (this.avatar) this._drawProduct(this.avatar);
    else this._draw(breath);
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
    if (this.panel) this._drawPanel();
    if (this._onChange) this._onChange();
  }

  // 製品版の顔: 円い目をまぶた（背景色の四角）で隠し、口は開くほど縦長になる
  _drawProduct({ left_eye: left, right_eye: right, mouth, decorations }) {
    const ctx = this.ctx;
    ctx.fillStyle = BG;
    ctx.fillRect(0, 0, W, H);

    // pivot は、部品の中心から見た、回る中心の位置
    const place = (part, x, y, draw, pivot = [0, 0]) => {
      ctx.save();
      ctx.translate(
        W / 2 + x + (part.x / 100) * PRODUCT.offset,
        H / 2 + y + (part.y / 100) * PRODUCT.offset,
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
        const d = PRODUCT.eyeMin + ((eye.size + 100) / 200) * (PRODUCT.eyeMax - PRODUCT.eyeMin);
        ctx.fillStyle = FG;
        ctx.beginPath();
        ctx.arc(0, 0, d / 2, 0, Math.PI * 2);
        ctx.fill();
        // 縁のにじみが残らないよう、外側へ 1px 広げる
        ctx.fillStyle = BG;
        ctx.fillRect(-d / 2 - 1, -d / 2 - 1 - d, d + 2, d + 1 + d * (1 - eye.weight / 100));
      });
    }
    const mouthSize = (weight) => [90 - 0.3 * weight, 6 + 0.44 * weight];
    const [w, h] = mouthSize(mouth.weight);
    const [turnedW, turnedH] = mouthSize(mouth.pivot); // 傾けた時の大きさ
    place(mouth, 0, PRODUCT.mouthY, () => {
      ctx.fillStyle = FG;
      ctx.beginPath();
      ctx.roundRect(-w / 2, -h / 2, w, h, 0.16 * mouth.weight);
      ctx.fill();
    }, [(turnedW - w) / 2, (turnedH - h) / 2]);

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

    const eyeDY = breath * 3;
    const browDY = breath * 3;
    const gx = g.x * GAZE_PX;
    const gy = g.y * GAZE_PX;

    // 実機と同じく、視線の左右に合わせて顔全体が最大5度傾く
    ctx.save();
    ctx.translate(W / 2, H / 2);
    ctx.rotate((g.x * 5 * Math.PI) / 180);
    ctx.translate(-W / 2, -H / 2);
    this._eye(LAYOUT.rightEye.x + gx, LAYOUT.rightEye.y + gy + eyeDY, name, false);
    this._eye(LAYOUT.leftEye.x + gx, LAYOUT.leftEye.y + gy + eyeDY, name, true);
    this._brow(LAYOUT.rightBrow.x, LAYOUT.rightBrow.y + browDY, name, false);
    this._brow(LAYOUT.leftBrow.x, LAYOUT.leftBrow.y + browDY, name, true);
    this._mouth(LAYOUT.mouth.x, LAYOUT.mouth.y + breath * 2, name);
    ctx.restore();
  }

  _eye(x, y, expr, isLeft) {
    const ctx = this.ctx;
    if (this._blinkOpen === 0) {
      // 閉眼: 細い横線
      ctx.fillStyle = FG;
      ctx.fillRect(x - EYE_R, y - 2, EYE_R * 2, 4);
      return;
    }
    // 塗り円
    ctx.fillStyle = FG;
    ctx.beginPath();
    ctx.arc(x, y, EYE_R, 0, Math.PI * 2);
    ctx.fill();

    // 表情オーバーレイ（背景色で欠く / 三角の瞼）
    ctx.fillStyle = BG;
    if (expr === 'happy') {
      // 下半分を欠いて三日月（笑み目）
      ctx.fillRect(x - EYE_R, y, EYE_R * 2, EYE_R + 2);
    } else if (expr === 'sleepy') {
      // 上半分を欠いて半目
      ctx.fillRect(x - EYE_R, y - EYE_R - 2, EYE_R * 2, EYE_R);
    } else if (expr === 'angry' || expr === 'sad') {
      // 三角の瞼。angry は内側、sad は外側が下がる
      const lowersFirst = isLeft !== (expr === 'sad');
      ctx.beginPath();
      ctx.moveTo(x - EYE_R, y - EYE_R);
      ctx.lineTo(x + EYE_R, y - EYE_R);
      ctx.lineTo(lowersFirst ? x - EYE_R : x + EYE_R, y + 2);
      ctx.closePath();
      ctx.fill();
    }
  }

  _brow(x, y, expr, isLeft) {
    const ctx = this.ctx;
    ctx.fillStyle = FG;
    if (expr === 'angry' || expr === 'sad') {
      // 傾斜（平行四辺形）: dx,dy を本家流に
      const a = (isLeft ^ (expr === 'sad')) ? -1 : 1;
      const dx = a * 6, dy = a * 10;
      const x0 = x - BROW_W / 2, x1 = x + BROW_W / 2;
      ctx.beginPath();
      ctx.moveTo(x0, y - dy / 2);
      ctx.lineTo(x1, y + dy / 2);
      ctx.lineTo(x1, y + dy / 2 + BROW_H);
      ctx.lineTo(x0, y - dy / 2 + BROW_H);
      ctx.closePath();
      ctx.fill();
      void dx;
    } else {
      const yy = expr === 'happy' ? y - 8 : y; // happy は上げ
      ctx.fillRect(x - BROW_W / 2, yy, BROW_W, BROW_H);
    }
  }

  _mouth(x, y, expr) {
    const ctx = this.ctx;
    const open = Math.max(0, Math.min(1, this.mouthOpen));
    const h = MOUTH.minH + (MOUTH.maxH - MOUTH.minH) * open;
    const w = MOUTH.minW + (MOUTH.maxW - MOUTH.minW) * (1 - open);
    ctx.fillStyle = FG;
    ctx.fillRect(x - w / 2, y - h / 2, w, h);
    void expr;
  }
}

function clamp(v) { return Math.max(-1, Math.min(1, v)); }
