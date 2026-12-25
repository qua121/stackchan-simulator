// telemetry.js — SVG円形ゲージ / 数値表示 / トルク履歴ミニグラフ
const SVGNS = 'http://www.w3.org/2000/svg';

function el(tag, attrs = {}) {
  const node = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

// 負荷率 (0..1.2+) に応じて緑->黄->赤に色を補間する。
function ratioColor(r) {
  if (r >= 1.0) return '#ff5d5d';
  if (r >= 0.8) return '#f5a623';
  if (r >= 0.5) return '#e6d24a';
  return '#38d39f';
}

/** 円形ゲージ (SVGアーク)。負荷率 = |torque| / stall を 0..100%+ で表示。 */
export class CircularGauge {
  constructor(host) {
    const size = 120;
    const cx = size / 2, cy = size / 2;
    const radius = 48;
    this.circ = 2 * Math.PI * radius;
    // 円の3/4 (270°) を使うゲージ
    this.arcFraction = 0.75;

    const svg = el('svg', { viewBox: `0 0 ${size} ${size}` });
    const g = el('g', { transform: `rotate(135 ${cx} ${cy})` }); // 開始位置を左下に

    const arc = (stroke, len) => el('circle', {
      cx, cy, r: radius, fill: 'none',
      stroke, 'stroke-width': 10,
      'stroke-dasharray': `${len} ${this.circ}`,
      'stroke-linecap': 'round',
    });
    this.bar = arc('#38d39f', 0);
    g.append(arc('#232b37', this.circ * this.arcFraction), this.bar);
    svg.appendChild(g);

    this.pct = el('text', {
      x: cx, y: cy - 2, 'text-anchor': 'middle',
      'dominant-baseline': 'middle', fill: '#e6ebf2',
      'font-size': 20, 'font-weight': 700,
    });
    this.pct.textContent = '0%';
    const sub = el('text', {
      x: cx, y: cy + 18, 'text-anchor': 'middle',
      fill: '#9aa6b6', 'font-size': 10,
    });
    sub.textContent = '負荷率';
    svg.append(this.pct, sub);

    host.insertBefore(svg, host.firstChild);
  }

  // ratio: 0..1.2+ (|torque|/stall)
  set(ratio) {
    const clamped = Math.max(0, Math.min(ratio, 1.0));
    const len = this.circ * this.arcFraction * clamped;
    this.bar.setAttribute('stroke-dasharray', `${len} ${this.circ}`);
    this.bar.setAttribute('stroke', ratioColor(ratio));
    this.pct.textContent = `${Math.round(ratio * 100)}%`;
    this.pct.setAttribute('fill', ratio >= 1.0 ? '#ff5d5d' : '#e6ebf2');
  }
}

/** チルトトルク履歴のミニ折れ線グラフ (ストール限界に破線)。 */
export class TorqueGraph {
  constructor(host, capacity = 240) {
    this.capacity = capacity;
    this.data = [];
    this.stall = 0.225;

    this.W = 300;
    this.H = 120;
    this.pad = 4;

    const svg = el('svg', { viewBox: `0 0 ${this.W} ${this.H}` });
    const hline = (attrs) => el('line', {
      x1: this.pad, x2: this.W - this.pad, 'stroke-width': 1, ...attrs,
    });
    const limit = { stroke: '#ff5d5d', 'stroke-dasharray': '4 3', opacity: 0.7 };

    this.zeroLine = hline({ stroke: '#2c3543' });  // ゼロ基準線
    this.limitPos = hline(limit);                  // ストール限界 (±) 破線
    this.limitNeg = hline(limit);

    this.path = el('path', { fill: 'none', stroke: '#4ea1ff', 'stroke-width': 1.5 });

    svg.append(this.zeroLine, this.limitPos, this.limitNeg, this.path);
    host.appendChild(svg);

    this._layout();
  }

  setStall(stall) {
    if (stall && stall > 0) {
      this.stall = stall;
      this._layout();
    }
  }

  _yScale(v) {
    // -1.2*stall .. +1.2*stall を H にマップ (上が正)
    const span = this.stall * 1.2;
    const t = (v + span) / (2 * span); // 0..1
    return this.H - this.pad - t * (this.H - 2 * this.pad);
  }

  _layout() {
    for (const [ln, torque] of [
      [this.zeroLine, 0], [this.limitPos, this.stall], [this.limitNeg, -this.stall],
    ]) {
      const y = this._yScale(torque);
      ln.setAttribute('y1', y);
      ln.setAttribute('y2', y);
    }
  }

  push(torque) {
    this.data.push(torque);
    if (this.data.length > this.capacity) this.data.shift();
    this._render();
  }

  _render() {
    const n = this.data.length;
    if (n < 2) { this.path.setAttribute('d', ''); return; }
    const innerW = this.W - 2 * this.pad;
    let d = '';
    for (let i = 0; i < n; i++) {
      const x = this.pad + (i / (this.capacity - 1)) * innerW;
      const y = this._yScale(this.data[i]);
      d += (i === 0 ? 'M' : 'L') + x.toFixed(1) + ' ' + y.toFixed(1) + ' ';
    }
    this.path.setAttribute('d', d.trim());
  }
}
