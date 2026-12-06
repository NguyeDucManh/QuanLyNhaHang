(() => {
  'use strict';
  const line = document.querySelector('[data-v5-stock-line]');
  const source = document.getElementById('v5-stock-points');
  if (!line || !source) return;
  const points = JSON.parse(source.textContent);
  const ctx = line.getContext('2d');
  const format = new Intl.NumberFormat('vi-VN', {maximumFractionDigits: 3});
  function draw() {
    const width = line.clientWidth;
    if (!width || !ctx || !points.length) return;
    const height = 230;
    const scale = window.devicePixelRatio || 1;
    line.width = width * scale;
    line.height = height * scale;
    ctx.scale(scale, scale);
    const left = 56, right = width - 14, top = 12, bottom = height - 32;
    const values = points.map(point => Number(point.stock));
    const max = Math.max(...values) || 1;
    const x = i => left + (right - left) * i / (values.length - 1 || 1);
    const y = value => bottom - (bottom - top) * value / max;
    ctx.font = '12px sans-serif';
    ctx.fillStyle = '#17382e';
    ctx.textAlign = 'right';
    ctx.strokeStyle = '#dde6dd';
    for (let i = 0; i <= 4; i++) {
      const value = max * i / 4;
      const py = y(value);
      ctx.beginPath();
      ctx.moveTo(left, py);
      ctx.lineTo(right, py);
      ctx.stroke();
      ctx.fillText(format.format(value), left - 6, py + 4);
    }
    ctx.textAlign = 'center';
    const step = Math.ceil((values.length - 1) / (width < 450 ? 4 : 8));
    points.forEach((point, i) => {
      if (i % step === 0 || i === values.length - 1) ctx.fillText(String(point.day), x(i), bottom + 19);
    });
    ctx.strokeStyle = '#287557';
    ctx.lineWidth = 3;
    ctx.beginPath();
    values.forEach((value, i) => i ? ctx.lineTo(x(i), y(value)) : ctx.moveTo(x(i), y(value)));
    ctx.stroke();
  }
  new ResizeObserver(draw).observe(line);
  draw();
})();
