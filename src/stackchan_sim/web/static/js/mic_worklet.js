// mic_worklet.js — マイクの音を frameSeconds ずつまとめて voice.js に渡す。
class Mic extends AudioWorkletProcessor {
  constructor({ processorOptions }) {
    super();
    this._samples = new Float32Array(Math.round(sampleRate * processorOptions.frameSeconds));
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
