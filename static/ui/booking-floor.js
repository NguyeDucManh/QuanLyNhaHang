(() => {
  const floor = document.querySelector('[data-booking-floor]');
  if (!floor) return;
  const form = floor.closest('form');
  const selected = form.elements.selected_table;
  const groups = floor.querySelector('[data-floor-groups]');
  const template = floor.querySelector('[data-floor-table]');
  const selection = floor.querySelector('[data-floor-selection]');
  const contact = form.querySelector('[data-booking-contact]');
  const confirm = document.querySelector('button[form="booking-form"][value="confirm"]');
  const login = document.querySelector('[data-booking-login]');
  const loginUrl = login ? new URL(login.href) : null;
  const loginNext = loginUrl?.searchParams.get('next');
  const status = floor.querySelector('[data-booking-availability]');
  const summaryStatus = document.querySelector('[data-booking-availability-summary]');
  const labels = {available: 'Bàn trống', reserved: 'Đã đặt', serving: 'Đang phục vụ', maintenance: 'Tạm ngừng'};
  let request;
  let timer;
  let revision = 0;
  const chosen = new Map();

  function updateSelection() {
    const rows = Array.from(chosen.values());
    const capacity = rows.reduce((total, row) => total + row.capacity, 0);
    const guests = Number(form.elements.guests.value);
    const codes = rows.map(row => row.code).join(', ');
    selected.value = Array.from(chosen.keys()).join(',');
    for (const button of groups.querySelectorAll('.floor-table')) {
      const pressed = chosen.has(Number(button.dataset.id));
      button.setAttribute('aria-pressed', String(pressed));
      button.querySelector('[data-slot]').textContent = pressed ? 'Đang chọn' : labels[button.dataset.state];
    }
    selection.textContent = rows.length
      ? `${rows.length} bàn: ${codes} · ${capacity} ghế / ${guests} khách${capacity < guests ? ' · Cần chọn thêm bàn' : ''}`
      : '';
    contact.hidden = !rows.length;
    if (confirm) confirm.disabled = !rows.length || guests < 1 || capacity < guests;
    const deposit = form.querySelector('[data-group-deposit]');
    if (deposit && floor.dataset.depositBase) {
      const minimum = Number(floor.dataset.depositPerTable) * rows.length;
      const amount = floor.dataset.depositPolicy === 'FIXED' ? minimum : Math.max(minimum, Number(floor.dataset.depositBase));
      deposit.textContent = `Tiền cọc dự kiến: ${amount.toLocaleString('vi-VN')} VND.`;
    }
    for (const field of ['date', 'time', 'guests', 'table']) {
      const target = document.querySelector(`[data-booking-selection="${field}"]`);
      const value = field === 'table' ? codes : form.elements[field].value;
      if (target) target.textContent = value ? (field === 'date' ? value.split('-').reverse().join('/') : value) : 'Chưa chọn';
    }
    if (login) {
      const next = new URL(loginNext, location.origin);
      for (const field of ['date', 'time', 'duration', 'guests', 'preferred_area', 'selected_table']) {
        if (form.elements[field].value) next.searchParams.set(field, form.elements[field].value);
      }
      loginUrl.searchParams.set('next', next.pathname + next.search);
      login.href = loginUrl.href;
    }
  }

  function setStatus(message) {
    status.textContent = message;
    if (summaryStatus) summaryStatus.textContent = message;
  }

  function render(rows, hasSlot) {
    const areas = new Map();
    for (const row of rows) {
      if (!areas.has(row.area)) {
        const section = document.createElement('section');
        const title = document.createElement('h3');
        title.textContent = row.area;
        const grid = document.createElement('div');
        grid.className = 'floor-table-grid';
        section.append(title, grid);
        groups.append(section);
        areas.set(row.area, grid);
      }
      const card = template.content.firstElementChild.cloneNode(true);
      const button = card.querySelector('.floor-table');
      button.dataset.id = row.id;
      button.dataset.state = row.slot;
      button.disabled = !row.selectable;
      button.querySelector('[data-code]').textContent = row.code;
      button.querySelector('[data-capacity]').textContent = `${row.capacity} ghế`;
      button.querySelector('[data-slot]').textContent = labels[row.slot];
      const current = button.querySelector('[data-current]');
      current.textContent = !hasSlot ? '' : row.slot === 'available' && !row.selectable ? 'Không đủ ghế' : `Hiện tại: ${labels[row.current]}`;
      current.dataset.state = row.current;
      button.addEventListener('click', () => {
        if (chosen.has(row.id)) chosen.delete(row.id);
        else chosen.set(row.id, row);
        updateSelection();
      });
      areas.get(row.area).append(card);
    }
  }

  function refresh(preserve = false) {
    const previous = new Set(preserve ? selected.value.split(',').map(Number) : []);
    clearTimeout(timer);
    request?.abort();
    const current = ++revision;
    groups.replaceChildren();
    chosen.clear();
    updateSelection();
    const params = new URLSearchParams({group: '1'});
    for (const field of ['date', 'time', 'duration', 'guests', 'preferred_area']) params.set(field, form.elements[field].value);
    const hasSlot = ['date', 'time', 'guests'].every(field => params.get(field));
    setStatus('Đang tải sơ đồ bàn…');
    timer = setTimeout(async () => {
      request = new AbortController();
      try {
        const response = await fetch(`${floor.dataset.availabilityUrl}?${params}`, {signal: request.signal});
        const data = await response.json();
        if (current !== revision) return;
        setStatus(data.message);
        const rows = data.tables || [];
        render(rows, hasSlot);
        for (const row of rows) {
          if (row.selectable && previous.has(row.id)) chosen.set(row.id, row);
        }
        updateSelection();
      } catch (error) {
        if (current === revision && error.name !== 'AbortError') setStatus('Chưa tải được sơ đồ. Hãy đổi giờ hoặc tải lại trang.');
      }
    }, 250);
  }

  for (const field of ['date', 'time', 'duration', 'guests', 'preferred_area']) {
    form.elements[field].addEventListener('input', () => refresh(true));
  }
  refresh(true);
})();
