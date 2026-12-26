/* 轻量折线图（无外部依赖）：多序列、自动坐标、对数 x 轴、悬停十字线读数、随主题变色。 */
(function () {
  function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || '#888'; }
  function niceStep(span, n) {
    const raw = span / Math.max(n, 1), mag = Math.pow(10, Math.floor(Math.log10(raw))), r = raw / mag;
    return (r < 1.5 ? 1 : r < 3 ? 2 : r < 7 ? 5 : 10) * mag;
  }
  function fmt(v) {
    if (v === null || v === undefined || !isFinite(v)) return '—';
    const a = Math.abs(v);
    if (a !== 0 && (a >= 1e5 || a < 1e-3)) return v.toExponential(2);
    return +v.toPrecision(4) + '';
  }
  class LineChart {
    constructor(canvas, opts) {
      this.c = canvas; this.ctx = canvas.getContext('2d'); this.o = Object.assign({ xLabel: '', yLabel: '', logX: false }, opts || {});
      this.series = []; this.hoverX = null;
      new ResizeObserver(() => this.draw()).observe(canvas);
      canvas.addEventListener('mousemove', e => { const r = canvas.getBoundingClientRect(); this.hoverPx = e.clientX - r.left; this.draw(); });
      canvas.addEventListener('mouseleave', () => { this.hoverPx = null; this.draw(); });
      new MutationObserver(() => this.draw()).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    }
    set(series, opts) { this.series = (series || []).filter(s => s && s.x && s.x.length); if (opts) Object.assign(this.o, opts); this.draw(); }
    draw() {
      const c = this.c, dpr = window.devicePixelRatio || 1, W = c.clientWidth, H = c.clientHeight;
      if (!W || !H) return;
      if (c.width !== Math.round(W * dpr) || c.height !== Math.round(H * dpr)) { c.width = Math.round(W * dpr); c.height = Math.round(H * dpr); }
      const g = this.ctx; g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
      const ink = cssVar('--muted'), grid = cssVar('--grid');
      const L = 58, R = 12, T = 10, B = this.o.xLabel ? 30 : 22, pw = W - L - R, ph = H - T - B;
      g.font = '11px "Microsoft YaHei UI", system-ui, sans-serif';
      if (!this.series.length) { g.fillStyle = ink; g.fillText(this.o.empty || '暂无数据', L + 8, T + 20); return; }
      const tx = v => this.o.logX ? Math.log10(Math.max(v, 1e-300)) : v;
      let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      for (const s of this.series) {
        for (let i = 0; i < s.x.length; i++) {
          const x = tx(s.x[i]), y = s.y[i];
          if (!isFinite(x) || y === null || !isFinite(y)) continue;
          if (x < x0) x0 = x; if (x > x1) x1 = x; if (!s.noScale) { if (y < y0) y0 = y; if (y > y1) y1 = y; }
        }
      }
      if (this.o.yMin !== undefined) y0 = this.o.yMin; if (this.o.yMax !== undefined) y1 = this.o.yMax;
      if (!isFinite(y0)) { y0 = 0; y1 = 1; }
      if (y1 - y0 < 1e-12) { y0 -= 1; y1 += 1; }
      const pad = (y1 - y0) * 0.06; y0 -= pad; y1 += pad;
      if (x1 - x0 < 1e-12) x1 = x0 + 1;
      const X = v => L + (tx(v) - x0) / (x1 - x0) * pw, Y = v => T + (1 - (v - y0) / (y1 - y0)) * ph;
      // 网格
      g.strokeStyle = grid; g.lineWidth = 1; g.fillStyle = ink; g.textAlign = 'right'; g.textBaseline = 'middle';
      const ys = niceStep(y1 - y0, Math.max(3, Math.floor(ph / 42)));
      for (let v = Math.ceil(y0 / ys) * ys; v <= y1; v += ys) { const py = Math.round(Y(v)) + .5; g.beginPath(); g.moveTo(L, py); g.lineTo(L + pw, py); g.stroke(); g.fillText(fmt(+v.toPrecision(10)), L - 6, py); }
      g.textAlign = 'center'; g.textBaseline = 'top';
      if (this.o.logX) {
        for (let d = Math.ceil(x0); d <= x1; d++) { const px = L + (d - x0) / (x1 - x0) * pw; g.beginPath(); g.moveTo(px, T); g.lineTo(px, T + ph); g.stroke(); g.fillText('1e' + d, px, T + ph + 4); }
      } else {
        const xs = niceStep(x1 - x0, Math.max(3, Math.floor(pw / 80)));
        for (let v = Math.ceil(x0 / xs) * xs; v <= x1; v += xs) { const px = Math.round(X(v)) + .5; g.beginPath(); g.moveTo(px, T); g.lineTo(px, T + ph); g.stroke(); g.fillText(fmt(+v.toPrecision(10)), px, T + ph + 4); }
      }
      if (this.o.xLabel) { g.fillText(this.o.xLabel, L + pw / 2, T + ph + 16); }
      if (this.o.yLabel) { g.save(); g.translate(12, T + ph / 2); g.rotate(-Math.PI / 2); g.textBaseline = 'top'; g.fillText(this.o.yLabel, 0, -6); g.restore(); }
      for (const h of (this.o.hlines || [])) { g.strokeStyle = cssVar(h.color || '--ghost'); g.setLineDash([4, 4]); g.beginPath(); g.moveTo(L, Y(h.y)); g.lineTo(L + pw, Y(h.y)); g.stroke(); g.setLineDash([]); }
      // 序列
      g.save(); g.beginPath(); g.rect(L, T, pw, ph); g.clip();
      for (const s of this.series) {
        g.strokeStyle = s.color && s.color.startsWith('--') ? cssVar(s.color) : (s.color || cssVar('--c1'));
        g.lineWidth = s.width || 1.6; g.setLineDash(s.dash || []); g.globalAlpha = s.alpha || 1;
        g.beginPath(); let started = false;
        for (let i = 0; i < s.x.length; i++) {
          const y = s.y[i]; if (y === null || !isFinite(y)) { started = false; continue; }
          const px = X(s.x[i]), py = Y(y);
          if (!started) { g.moveTo(px, py); started = true; }
          else if (s.step) { g.lineTo(px, Y(s.y[i - 1])); g.lineTo(px, py); } else g.lineTo(px, py);
        }
        g.stroke(); g.globalAlpha = 1; g.setLineDash([]);
      }
      g.restore();
      g.strokeStyle = cssVar('--line'); g.strokeRect(L + .5, T + .5, pw, ph);
      // 悬停读数
      if (this.hoverPx !== null && this.hoverPx !== undefined && this.hoverPx >= L && this.hoverPx <= L + pw) {
        const xv = x0 + (this.hoverPx - L) / pw * (x1 - x0);
        g.strokeStyle = ink; g.setLineDash([3, 3]); g.beginPath(); g.moveTo(this.hoverPx, T); g.lineTo(this.hoverPx, T + ph); g.stroke(); g.setLineDash([]);
        const lines = [(this.o.xLabel || 'x') + ' = ' + fmt(this.o.logX ? Math.pow(10, xv) : xv)];
        for (const s of this.series) {
          if (s.noHover) continue;
          let best = 0, bd = Infinity;
          for (let i = 0; i < s.x.length; i++) { const d = Math.abs(tx(s.x[i]) - xv); if (d < bd) { bd = d; best = i; } }
          lines.push((s.label || '') + ': ' + fmt(s.y[best]));
        }
        g.font = '11.5px "Microsoft YaHei UI", system-ui'; const tw = Math.max(...lines.map(l => g.measureText(l).width)) + 14;
        let bx = this.hoverPx + 10; if (bx + tw > W - 4) bx = this.hoverPx - tw - 10;
        g.fillStyle = cssVar('--panel'); g.globalAlpha = .94; g.fillRect(bx, T + 6, tw, lines.length * 16 + 8); g.globalAlpha = 1;
        g.strokeStyle = cssVar('--line'); g.strokeRect(bx, T + 6, tw, lines.length * 16 + 8);
        g.fillStyle = cssVar('--ink'); g.textAlign = 'left'; g.textBaseline = 'top';
        lines.forEach((l, i) => g.fillText(l, bx + 7, T + 11 + i * 16));
      }
    }
  }
  window.LineChart = LineChart; window.fmtNum = fmt;
})();
