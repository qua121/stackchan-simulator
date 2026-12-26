// mic_worklet.js — マイクの音を 60 ms ずつまとめて voice.js に渡す。
class Mic extends AudioWorkletProcessor {
  constructor() {
    super();
    this._samples = new Float32Array(sampleRate * 0.06);
    this._length = 0;
  }

  process([input]) {
    for (const sample of input[0] ?? []) {
      this._samples[this._length++] = sample;
      if (this._length === this._samples.length) {
        this.port.postMessage(this._samples.slice());
        this._length = 0;
      }
    }
    return true;
  }
}

registerProcessor('mic', Mic);
