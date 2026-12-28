// voice.js — 会話サーバーの声を鳴らし、マイクの音を渡す。
//
// M5Stack 製品版は Opus（web/m5stack_agent.py）、AI_StackChan_Ex のリアルタイム会話は PCM
// （web/ai_stackchan_ex/live.py）。サーバとの手順は Python が持ち、ここは音の入出力だけを行う。
// Opus は WebCodecs のあるブラウザ（Chrome、Edge など）で動く。
const MIC_RATE = 16000;
const MIC_FRAME_US = 60000;
const PCM_MIC_RATE = 24000;
const PCM_FRAME_S = 0.02;

const toBytes = (base64) => Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
const toBase64 = (bytes) => btoa(String.fromCharCode(...bytes));

export class Voice {
  constructor() {
    this.playing = false;      // 声を鳴らすか（利用者の操作で有効にする）
    this.onPacket = null;      // Opus: (base64) => void
    this.onPcm = null;         // PCM: (base64) => void
    this._context = null;
    this._decoder = null;
    this._rate = 0;
    this._gain = null;
    this._next = 0;            // 次の音を鳴らし始める時刻
    this._time = 0;
    this._mic = null;
    this._micWanted = null;    // 許可を待つ間に切られることがある
    this._sources = new Set();
  }

  get canPlay() { return 'AudioDecoder' in window; }
  get canRecord() { return 'AudioEncoder' in window && !!navigator.mediaDevices; }

  get canCapture() { return !!navigator.mediaDevices && 'AudioWorkletNode' in window; }

  setPlaying(on) {
    this.playing = on;
    if (this.playing && !this._context) {
      this._context = new AudioContext();
      this._gain = this._context.createGain();
      this._gain.connect(this._context.destination);
    }
    if (!this._context) return;
    if (this.playing) {
      this._context.resume();
    } else {
      this.stopPlaying(); // 止めておくと、次に有効にしたときに続きが鳴る
      this._context.suspend();
    }
  }

  play({ opus, sample_rate: rate, volume }) {
    if (!this.playing) return;
    if (!this._decoder || this._decoder.state === 'closed' || rate !== this._rate) {
      if (this._decoder && this._decoder.state !== 'closed') this._decoder.close();
      this._rate = rate;
      this._decoder = new AudioDecoder({
        output: (data) => this._schedule(data),
        error: (e) => console.warn('[opus]', e.message),
      });
      this._decoder.configure({ codec: 'opus', sampleRate: rate, numberOfChannels: 1 });
    }
    this._gain.gain.value = volume / 100;
    this._decoder.decode(new EncodedAudioChunk({
      type: 'key', timestamp: this._time++, data: toBytes(opus),
    }));
  }

  _schedule(data) {
    if (!this.playing) { // 復号を待つ間に切られた
      data.close();
      return;
    }
    const buffer = this._context.createBuffer(1, data.numberOfFrames, data.sampleRate);
    data.copyTo(buffer.getChannelData(0), { planeIndex: 0, format: 'f32-planar' });
    data.close();
    this._start(buffer);
  }

  setGain(gain) {
    if (this._gain) this._gain.gain.value = gain;
  }

  playPcm({ pcm, sample_rate: rate, gain }) {
    if (!this.playing) return;
    const samples = new Int16Array(toBytes(pcm).buffer);
    const buffer = this._context.createBuffer(1, samples.length, rate);
    buffer.getChannelData(0).set(Float32Array.from(samples, (s) => s / 32768));
    this.setGain(gain);
    this._start(buffer);
  }

  _start(buffer) {
    const source = this._context.createBufferSource();
    source.buffer = buffer;
    source.connect(this._gain);
    this._next = Math.max(this._next, this._context.currentTime + 0.05);
    this._sources.add(source);
    source.onended = () => this._sources.delete(source);
    source.start(this._next);
    this._next += buffer.duration;
  }

  // まだ鳴っていない声も止める。会話が終わっただけなら、実機と同じく最後まで鳴らす
  stopPlaying() {
    this._sources.forEach((source) => source.stop());
    this._next = 0;
  }

  async startMic() {
    const mic = await this._openMic(MIC_RATE);
    if (!mic) return;
    const encoder = new AudioEncoder({
      output: (chunk) => {
        const bytes = new Uint8Array(chunk.byteLength);
        chunk.copyTo(bytes);
        if (this.onPacket) this.onPacket(toBase64(bytes));
      },
      error: (e) => console.warn('[opus]', e.message),
    });
    mic.encoder = encoder;
    encoder.configure({
      codec: 'opus', sampleRate: MIC_RATE, numberOfChannels: 1, bitrate: 24000,
      opus: { frameDuration: MIC_FRAME_US, application: 'voip' },
    });
    let frames = 0;
    await this._listen(mic, MIC_FRAME_US / 1e6, (data) => {
      if (encoder.state !== 'configured') return;
      const audio = new AudioData({
        format: 'f32-planar', sampleRate: MIC_RATE, numberOfChannels: 1,
        numberOfFrames: data.length, timestamp: (frames / MIC_RATE) * 1e6, data,
      });
      frames += data.length;
      encoder.encode(audio);
      audio.close();
    });
  }

  async startPcmMic() {
    const mic = await this._openMic(PCM_MIC_RATE);
    if (!mic) return;
    await this._listen(mic, PCM_FRAME_S, (data) => {
      const samples = Int16Array.from(data, (s) => Math.max(-1, Math.min(1, s)) * 32767);
      if (this.onPcm) this.onPcm(toBase64(new Uint8Array(samples.buffer)));
    });
  }

  // 許可を待つ間に切られたら null
  async _openMic(sampleRate) {
    const request = this._micWanted = {};
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true },
    });
    if (this._micWanted !== request) {
      stream.getTracks().forEach((track) => track.stop());
      return null;
    }
    this._mic = { stream, context: new AudioContext({ sampleRate }), encoder: null };
    return this._mic;
  }

  async _listen(mic, frameSeconds, onFrame) {
    await mic.context.audioWorklet.addModule('/js/mic_worklet.js');
    if (this._mic !== mic) return;
    const node = new AudioWorkletNode(mic.context, 'mic', {
      numberOfOutputs: 0, processorOptions: { frameSeconds },
    });
    node.port.onmessage = ({ data }) => onFrame(data);
    mic.context.createMediaStreamSource(mic.stream).connect(node);
  }

  stopMic() {
    this._micWanted = null;
    if (!this._mic) return;
    const { stream, context, encoder } = this._mic;
    this._mic = null;
    stream.getTracks().forEach((track) => track.stop());
    context.close();
    if (encoder && encoder.state !== 'closed') encoder.close();
  }
}
