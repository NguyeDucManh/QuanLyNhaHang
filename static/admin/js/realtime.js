(() => {
  'use strict';
  document.addEventListener('click', event => {
    if (event.target.closest('[data-v5-print]')) window.print();
  });
  const root = document.querySelector('main [data-realtime-root]');
  if (!root || !root.dataset.realtimeSocket) return;
  const region = root.querySelector('[data-realtime-region]');
  const label = root.querySelector('[data-realtime-status]');
  let socket, timer, stopped = false, retry = 0, refreshing = false, pending = false, posting = false;
  const status = text => { label.textContent = text; };
  const partialURL = () => root.dataset.realtimePartial + location.search;
  const formURL = form => new URL(form.getAttribute('action') || location.href, document.baseURI);
  const formKey = form => form.id || formURL(form).href;
  function showMonitorMessages(popup) {
    if (!popup?.id.startsWith('monitor-table-')) return;
    const detail = popup.querySelector('.booking-monitor-detail');
    if (detail) detail.prepend(...region.querySelectorAll(':scope > .resource-message'));
  }
  if (/^#monitor-table-\d+$/.test(location.hash)) {
    const popup = document.getElementById(location.hash.slice(1));
    if (popup instanceof HTMLDialogElement && region.contains(popup)) {
      popup.showModal();
      showMonitorMessages(popup);
    }
  }

  function drafts() {
    return [...region.querySelectorAll('form[data-realtime-dirty]')].map(form => ({
      action: formKey(form),
      fields: [...form.elements].filter(e => e.name && e.type !== 'hidden' && !['submit','button'].includes(e.type))
        .map(e => ({name:e.name, value:e.value, checked:e.checked}))
    }));
  }
  function patch(html) {
    const saved = drafts();
    const openDetails = new Set([...region.querySelectorAll('details[open][data-realtime-key]')]
      .map(details => details.dataset.realtimeKey));
    const openPopup = region.querySelector('dialog.management-popup:modal')?.id;
    const focus = document.activeElement;
    const focused = focus?.closest('form') && region.contains(focus)
      ? {action:formKey(focus.closest('form')), name:focus.name, start:focus.selectionStart, end:focus.selectionEnd} : null;
    region.innerHTML = html; // Same-origin Django HTML, escaped and authorized by the existing views.
    for (const details of region.querySelectorAll('details[data-realtime-key]')) {
      if (openDetails.has(details.dataset.realtimeKey)) details.open = true;
    }
    if (openPopup) {
      const trigger = [...region.querySelectorAll('[data-popup-open]')].find(button => button.dataset.popupOpen === openPopup);
      if (trigger) { trigger.focus({preventScroll:true}); trigger.click(); }
      showMonitorMessages(document.getElementById(openPopup));
    }
    for (const draft of saved) {
      const form = [...region.querySelectorAll('form')].find(f => formKey(f) === draft.action);
      if (!form) continue;
      form.dataset.realtimeDirty = 'true';
      for (const field of draft.fields) {
        for (const input of form.elements) {
          if (input.name !== field.name) continue;
          if (input.type === 'checkbox' || input.type === 'radio') {
            if (input.value === field.value) input.checked = field.checked;
          } else {
            input.value = field.value;
          }
        }
      }
    }
    if (focused) {
      const form = [...region.querySelectorAll('form')].find(f => formKey(f) === focused.action);
      const input = form?.elements.namedItem(focused.name);
      if (input) { input.focus({preventScroll:true}); try { input.setSelectionRange(focused.start, focused.end); } catch {} }
    }
  }
  async function refresh() {
    pending = true;
    if (refreshing || posting || stopped) return;
    refreshing = true;
    try {
      while (pending && !posting && !stopped) {
        pending = false;
        const response = await fetch(partialURL(), {headers:{'X-Realtime-Partial':'1'}, credentials:'same-origin', cache:'no-store'});
        if (!response.ok || response.redirected) throw new Error('Không thể cập nhật giao diện');
        const html=await response.text();
        if (posting) { pending=true; break; }
        patch(html);
      }
    } catch { status('Chưa cập nhật được · có thể làm mới thủ công'); }
    finally { refreshing = false; }
  }
  function connect() {
    if (stopped) return;
    status('Đang kết nối cập nhật trực tiếp…');
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    socket = new WebSocket(protocol + '//' + location.host + (document.body.dataset.workspacePrefix || '') + root.dataset.realtimeSocket);
    socket.onopen = () => { retry = 0; status('Đã kết nối cập nhật trực tiếp'); refresh(); };
    socket.onmessage = event => {
      try {
        const message = JSON.parse(event.data);
        if (['order.updated','orders.updated','kitchen.queue_changed','table.updated','invoice.updated','payment.updated','control.updated'].includes(message.type)) refresh();
      } catch { /* Ignore malformed notifications. HTTP remains the source of truth. */ }
    };
    socket.onclose = event => {
      if (stopped) return;
      if ([4403,4400,1008].includes(event.code)) { stopped = true; status('Không còn quyền cập nhật trực tiếp · hãy đăng nhập lại'); return; }
      status('Mất kết nối · HTTP vẫn hoạt động');
      const delay = Math.min(30000, 1000 * 2 ** Math.min(retry++, 5)) + Math.random() * 300;
      timer = setTimeout(connect, delay); // Reconnect only; never poll HTTP.
    };
    socket.onerror = () => status('Mất kết nối · HTTP vẫn hoạt động');
  }
  root.addEventListener('input', event => { const form=event.target.closest('form'); if(form) form.dataset.realtimeDirty='true'; });
  root.addEventListener('change', event => { const form=event.target.closest('form'); if(form) form.dataset.realtimeDirty='true'; });
  root.addEventListener('submit', async event => {
    const form=event.target;
    const endpoint = formURL(form);
    if (form.method.toLowerCase()!=='post' || (!form.hasAttribute('data-booking-monitor-arrival') && !form.hasAttribute('data-order-detail-post') &&
        !endpoint.pathname.match(/\/(status|send-kitchen|confirm|payments\/add|items\/add|items\/\d+\/(quantity|remove|kitchen))\/$/))) return;
    if (posting) { event.preventDefault(); return; }
    event.preventDefault(); posting=true;
    const data=new FormData(form,event.submitter);
    const buttons=[...form.querySelectorAll('button')]; buttons.forEach(button=>button.disabled=true);
    try {
      const response=await fetch(endpoint,{method:'POST',body:data,headers:{'X-Realtime-Partial':'1'},credentials:'same-origin',cache:'no-store'});
      const responsePath = new URL(response.url).pathname;
      if (!response.ok || responsePath!==new URL(partialURL(),document.baseURI).pathname) {
        let reason = 'Máy chủ chưa trả về kết quả xác nhận. Hãy làm mới để kiểm tra trạng thái bàn.';
        if (responsePath.endsWith('/login/')) reason = 'Phiên đăng nhập đã hết. Vui lòng đăng nhập lại.';
        else if (response.status === 403) reason = 'Yêu cầu bị từ chối. Hãy làm mới trang để lấy mã bảo mật mới và kiểm tra quyền của bạn.';
        else if (response.status === 404) reason = 'Không tìm thấy lượt đặt bàn hoặc địa chỉ thao tác.';
        else if (response.status >= 500) reason = 'Máy chủ gặp lỗi. Hãy làm mới để kiểm tra trạng thái bàn trước khi thử lại.';
        if (response.headers.get('Content-Type')?.includes('application/json')) {
          const body = await response.json();
          if (typeof body.error === 'string' && body.error) reason = body.error;
        }
        const popup = form.closest('dialog');
        const detail = popup?.querySelector('.booking-monitor-detail');
        if (detail && form.hasAttribute('data-booking-monitor-arrival')) {
          let notice = detail.querySelector('[data-monitor-action-error]');
          if (!notice) {
            notice = document.createElement('p');
            notice.className = 'resource-message error';
            notice.setAttribute('role', 'alert');
            notice.setAttribute('data-monitor-action-error', '');
            detail.prepend(notice);
          }
          notice.textContent = reason;
        }
        status(reason);
        return;
      }
      delete form.dataset.realtimeDirty;
      patch(await response.text());
    } catch { status('Chưa xác nhận thao tác · hãy kiểm tra/làm mới trước khi thử lại'); }
    finally { posting=false; buttons.forEach(button=>button.disabled=false); if(pending) refresh(); }
  });
  window.addEventListener('pagehide',()=>{ stopped=true; clearTimeout(timer); socket?.close(); });
  window.addEventListener('pageshow',event=>{ if(event.persisted) { stopped=false; retry=0; connect(); } });
  if (root.dataset.realtimeSocket === '/ws/management/kitchen/' || root.dataset.realtimeSocket.startsWith('/ws/management/orders/')) {
    setInterval(() => { if (!document.hidden && !region.contains(document.activeElement)) refresh(); }, 4000);
  }
  if (root.dataset.realtimeSocket === '/ws/management/kitchen/') {
    setInterval(() => {
      for (const clock of root.querySelectorAll('[data-kitchen-due]')) {
        const remaining = (Date.parse(clock.dataset.kitchenDue) - Date.now()) / 1000;
        if (Number.isFinite(remaining)) clock.value = Math.max(0, clock.max - remaining);
      }
    }, 300);
  }
  if (root.dataset.realtimeSocket === '/ws/management/orders/' && root.dataset.realtimePartial.includes('table-assignments')) {
    setInterval(() => { if (!document.hidden && !region.contains(document.activeElement)) refresh(); }, 30000);
  }
  connect();
})();
