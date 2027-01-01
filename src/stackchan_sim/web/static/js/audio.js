// audio.js — ブラウザ音声 I/O（差し替え可能な既定実装）。
//
// TTS: Web Speech `SpeechSynthesis` で発話テキストを読み上げ（口パクと連動）。
// STT: `SpeechRecognition`（webkit 接頭辞含む）でマイク入力を文字起こし。
// ブラウザ依存・ユーザ操作（自動再生制限）前提のため、UI のトグル/ボタンで有効化する。
// 将来サーバ側 TTS/STT に差し替える場合も、この公開メソッドの形を保てばよい。

const JAPANESE = /[ぁ-んァ-ヶ一-龠]/;

export class SpeechIO {
  constructor() {
    this.ttsEnabled = false;
    this.lang = 'ja-JP'; // 聞き取る言語。日本語の文は、いつも日本語の声で読む
    this._lastSpoken = '';
    this._recognition = null;
    this._listening = false;
    this.onTranscript = null; // (text) => void
    this.onListenEnd = null;  // () => void
  }

  get ttsSupported() { return 'speechSynthesis' in window; }
  get sttSupported() {
    return 'SpeechRecognition' in window || 'webkitSpeechRecognition' in window;
  }

  setTtsEnabled(on) {
    this.ttsEnabled = !!on && this.ttsSupported;
    if (this.ttsEnabled) return;
    this._lastSpoken = ''; // 切っている間に発話が終わると、同じ文が次の発話かどうか分からない
    if (this.ttsSupported) window.speechSynthesis.cancel();
  }

  // テレメトリの spoken_text を受け取り、新規発話のみ読み上げる（毎フレーム重複回避）。
  syncSpeech(text) {
    if (!this.ttsEnabled || !this.ttsSupported) return;
    if (!text) { this._lastSpoken = ''; return; }   // 発話終了でリセット
    if (text === this._lastSpoken) return;
    this._lastSpoken = text;
    const u = new SpeechSynthesisUtterance(text);
    u.lang = JAPANESE.test(text) ? 'ja-JP' : this.lang;
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(u);
  }

  startListening() {
    if (!this.sttSupported || this._listening) return false;
    const Rec = window.SpeechRecognition || window.webkitSpeechRecognition;
    const rec = new Rec();
    rec.lang = this.lang;
    rec.interimResults = false;
    rec.maxAlternatives = 1;
    rec.onresult = (ev) => {
      const text = ev.results[0][0].transcript;
      if (this.onTranscript) this.onTranscript(text);
    };
    rec.onaudioend = () => { if (this.onRecorded) this.onRecorded(); };
    rec.onend = () => {
      this._listening = false;
      if (this.onListenEnd) this.onListenEnd();
    };
    rec.onerror = () => { this._listening = false; if (this.onListenEnd) this.onListenEnd(); };
    this._recognition = rec;
    this._listening = true;
    rec.start();
    return true;
  }

  stopListening() {
    if (this._recognition && this._listening) this._recognition.stop();
  }
}
