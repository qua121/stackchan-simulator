// sound_effects.js — M5Stack 製品版の効果音の代わり。
//
// 公式の音は写さず、近い長さの音をその場で作る。ブラウザは、ページが一度操作されるまで
// 音を鳴らさせないので、それまでの音は捨てる。
let context = null;

// [高さ (Hz), 始まり (秒), 長さ (秒)] の並び
const tones = (notes) => (out, t) => notes.forEach(([frequency, delay, duration]) => {
  const tone = context.createOscillator();
  tone.frequency.value = frequency;
  tone.connect(envelope(out, t + delay, duration, 0.45));
  tone.start(t + delay);
  tone.stop(t + delay + duration);
});

const SOUNDS = {
  notification: tones([[880, 0, 0.5], [1318.5, 0.16, 0.5]]),
  alert: tones([[660, 0, 0.15], [660, 0.2, 0.15]]),
  error: tones([[440, 0, 0.25], [330, 0.2, 0.4]]),
  upgrade: tones([[523.3, 0, 0.2], [659.3, 0.15, 0.2], [784, 0.3, 0.4]]),
  shutter(out, t) {
    const noise = context.createBuffer(1, context.sampleRate * 0.05, context.sampleRate);
    const samples = noise.getChannelData(0);
    for (let i = 0; i < samples.length; i++) samples[i] = Math.random() * 2 - 1;
    for (const delay of [0, 0.09]) {
      const click = context.createBufferSource();
      click.buffer = noise;
      click.connect(envelope(out, t + delay, 0.05, 0.5));
      click.start(t + delay);
    }
  },
};

function envelope(out, t, duration, peak) {
  const gain = context.createGain();
  gain.gain.setValueAtTime(peak, t);
  gain.gain.exponentialRampToValueAtTime(0.001, t + duration);
  gain.connect(out);
  return gain;
}

export async function playSound(name, volume) {
  if (!SOUNDS[name] || navigator.userActivation?.hasBeenActive === false) return;
  context ??= new AudioContext();
  if (context.state !== 'running') await context.resume();
  const out = context.createGain();
  out.gain.value = volume / 100;
  out.connect(context.destination);
  SOUNDS[name](out, context.currentTime + 0.02);
}
