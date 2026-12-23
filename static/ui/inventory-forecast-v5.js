(() => {
  'use strict';
  const line = document.querySelector('[data-v5-stock-line]');
  const source = document.getElementById('v5-stock-points');
  if (!line || !source) return;
  const points = JSON.parse(source.textContent);
  const ctx = line.getContext('2d');
  const format = new Intl.NumberFormat('vi-VN', {maximumFractionDigits: 1});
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
    const reserve = Number(points[0].safety || 0);
    const max = Math.max(reserve, ...values) || 1;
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
      ctx.fillText(value > 0 && value < 0.05 ? 'Dưới 0,1' : format.format(value), left - 6, py + 4);
    }
    ctx.textAlign = 'center';
    const step = Math.max(1, Math.ceil((values.length - 1) / (width < 450 ? 4 : 8)));
    points.forEach((point, i) => {
      if (i % step === 0 || i === values.length - 1) ctx.fillText(point.date, x(i), bottom + 19);
    });
    ctx.strokeStyle = '#287557';
    ctx.lineWidth = 3;
    ctx.beginPath();
    values.forEach((value, i) => i ? ctx.lineTo(x(i), y(value)) : ctx.moveTo(x(i), y(value)));
    ctx.stroke();
    if (values.length === 1) {
      ctx.fillStyle = '#287557';
      ctx.beginPath();
      ctx.arc(x(0), y(values[0]), 4, 0, 2 * Math.PI);
      ctx.fill();
    }
    ctx.strokeStyle = '#9b712f';
    ctx.setLineDash([5, 4]);
    ctx.beginPath();
    ctx.moveTo(left, y(reserve));
    ctx.lineTo(right, y(reserve));
    ctx.stroke();
  }
  if ('ResizeObserver' in window) new ResizeObserver(draw).observe(line);
  draw();
})();
