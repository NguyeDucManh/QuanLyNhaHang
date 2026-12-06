(() => {
  const canvas = document.querySelector('[data-demand-chart]');
  const metric = document.querySelector('[data-demand-metric]');
  const data = document.getElementById('demand-daily-data');
  if (!canvas || !metric || !data) return;
  const rows = JSON.parse(data.textContent);
  const context = canvas.getContext('2d');
  if (!context || !rows.length) return;

  function draw() {
    const width = canvas.clientWidth;
    const height = 240;
    if (width < 100) return;
    const scale = window.devicePixelRatio || 1;
    canvas.width = width * scale;
    canvas.height = height * scale;
    context.scale(scale, scale);
    const values = rows.map(row => Number(row[metric.value]));
    const ceiling = Math.max(...values) || 1;
    const format = new Intl.NumberFormat('vi-VN', { notation: 'compact', maximumFractionDigits: 1 });
    const bottom = height - 30;
    const left = 50;
    const step = (width - left - 12) / rows.length;
    context.font = '12px sans-serif';
    for (let level = 0; level <= 4; level++) {
      const y = bottom - (bottom - 12) * level / 4;
      context.fillStyle = '#17382e';
      context.textAlign = 'right';
      context.fillText(format.format(ceiling * level / 4), left - 6, y + 3);
      context.fillStyle = '#dde6dd';
      context.fillRect(left, y, width - left - 8, 1);
    }
    const stride = Math.max(1, Math.ceil(42 / step));
    values.forEach((value, index) => {
      const x = left + index * step;
      const barHeight = (bottom - 12) * value / ceiling;
      context.fillStyle = value === ceiling ? '#c5a46d' : '#287557';
      context.fillRect(x + step * .15, bottom - barHeight, step * .7, barHeight);
      if (index % stride === 0) {
        context.fillStyle = '#17382e';
        context.textAlign = 'center';
        context.fillText(rows[index].date.slice(5).split('-').reverse().join('/'), x + step / 2, bottom + 18);
      }
    });
    canvas.setAttribute('aria-label', 'Biểu đồ theo ngày · ' + metric.selectedOptions[0].textContent);
  }

  metric.addEventListener('change', draw);
  if ('ResizeObserver' in window) new ResizeObserver(draw).observe(canvas);
  draw();
})();
