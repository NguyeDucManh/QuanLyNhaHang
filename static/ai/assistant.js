(() => {
  'use strict';

  function sameOriginPath(value) {
    try {
      const url = new URL(value, location.origin);
      return url.origin === location.origin ? url.href : '';
    } catch { return ''; }
  }

  async function readJSON(url, options) {
    const response = await fetch(url, {credentials: 'same-origin', ...options});
    if (!response.headers.get('Content-Type')?.includes('application/json')) {
      throw new Error('Máy chủ chưa trả lời được. Vui lòng thử lại.');
    }
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Chưa gửi được tin nhắn.');
    return result;
  }

  function dishCards(target, dishes, csrf) {
    if (!dishes?.length) return;
    const list = document.createElement('div');
    list.className = 'assistant-dishes';
    for (const dish of dishes) {
      const url = sameOriginPath(dish.url);
      if (!url) continue;
      const card = document.createElement('article');
      card.className = 'assistant-dish';
      const image = sameOriginPath(dish.image);
      if (image) {
        const thumbnail = document.createElement('img');
        thumbnail.src = image;
        thumbnail.alt = '';
        thumbnail.loading = 'lazy';
        card.append(thumbnail);
      }
      const text = document.createElement('span');
      const title = document.createElement('strong');
      title.textContent = dish.name;
      const price = document.createElement('b');
      price.textContent = dish.price_display;
      text.append(title, price);
      if (dish.quantity) {
        const quantity = document.createElement('small');
        quantity.textContent = dish.quantity + ' phần';
        text.append(quantity);
      }
      const stock = document.createElement('small');
      stock.textContent = dish.stock_label || '';
      text.append(stock);
      if (dish.reason || dish.description) {
        const description = document.createElement('small');
        description.textContent = dish.reason || dish.description;
        text.append(description);
      }
      card.append(text);
      const detail = document.createElement('a');
      detail.href = url;
      detail.textContent = 'Xem chi tiết';
      text.append(detail);
      const addURL = sameOriginPath(dish.add_url);
      if (addURL && csrf) {
        const add = document.createElement('form');
        add.action = addURL;
        add.method = 'post';
        const token = document.createElement('input');
        token.type = 'hidden';
        token.name = 'csrfmiddlewaretoken';
        token.value = csrf;
        const button = document.createElement('button');
        button.type = 'submit';
        button.textContent = 'Thêm 1 phần';
        add.append(token, button);
        text.append(add);
      }
      list.append(card);
    }
    if (list.childElementCount) target.append(list);
  }

  document.querySelectorAll('[data-assistant]').forEach(shell => {
    const form = shell.querySelector('[data-ai-chat]');
    const input = form.querySelector('textarea');
    const log = shell.querySelector('.assistant-messages');
    const send = form.querySelector('[type=submit]');
    const stop = form.querySelector('[data-assistant-stop]');
    const feedback = shell.querySelector('.assistant-feedback');
    const retry = feedback.querySelector('[data-assistant-retry]');
    let controller;
    let failedRequest;

    function bubble(role, text, {pending = false, createdAt, dishes, sources} = {}) {
      const article = document.createElement('article');
      article.className = 'chat-message ' + role;
      const avatar = document.createElement('span');
      avatar.className = 'message-avatar';
      avatar.textContent = role === 'user' ? 'Bạn' : '✦';
      const content = document.createElement('div');
      content.className = 'message-bubble';
      content.textContent = String(text);
      dishCards(content, dishes, form.elements.csrfmiddlewaretoken?.value);
      if (sources?.length) {
        const source = document.createElement('small');
        source.className = 'message-sources';
        source.textContent = 'Nguồn: ' + [...new Set(sources.map(row => row.title || (row.source_type === 'MENU_ITEM' ? 'Thực đơn' : row.source_type)))].join(', ');
        content.append(source);
      }
      const time = document.createElement('time');
      time.textContent = new Intl.DateTimeFormat('vi-VN', {hour: '2-digit', minute: '2-digit'}).format(new Date(createdAt || Date.now()));
      content.append(time);
      article.append(avatar, content);
      if (pending) article.setAttribute('aria-busy', 'true');
      log.append(article);
      log.scrollTop = log.scrollHeight;
      return article;
    }

    const historyAbort = new AbortController();
    const historyTimer = setTimeout(() => historyAbort.abort(), 3500);
    const historyReady = readJSON(shell.dataset.historyUrl, {signal: historyAbort.signal})
      .then(data => {
        if (!data.messages?.length) return;
        log.replaceChildren();
        for (const message of data.messages) {
          bubble('user', message.question, {createdAt: message.created_at});
          bubble('assistant', message.answer, {createdAt: message.created_at, dishes: message.dishes});
        }
      }).catch(() => {}).finally(() => clearTimeout(historyTimer));

    async function submit(question) {
      if (!question || controller) return;
      const request = failedRequest?.question === question
        ? failedRequest
        : {question, id: crypto.randomUUID?.() || [...crypto.getRandomValues(new Uint8Array(16))]
          .map(byte => byte.toString(16).padStart(2, '0')).join('')};
      controller = new AbortController();
      send.disabled = true;
      stop.hidden = false;
      feedback.hidden = true;
      input.value = '';
      await historyReady;
      const userMessage = bubble('user', question);
      const pending = bubble('assistant', 'Trợ lý đang trả lời…', {pending: true});
      let timedOut = false;
      const timer = setTimeout(() => {
        timedOut = true;
        controller.abort();
      }, 20000);
      try {
        const result = await readJSON(form.action, {
          method: 'POST',
          signal: controller.signal,
          headers: {'Content-Type': 'application/json', 'X-CSRFToken': form.querySelector('[name=csrfmiddlewaretoken]').value},
          body: JSON.stringify({message: question, request_id: request.id}),
        });
        if (typeof result.answer !== 'string') throw new Error('Phản hồi chưa đầy đủ. Vui lòng thử lại.');
        failedRequest = null;
        pending.remove();
        bubble('assistant', result.answer, {dishes: result.dishes, sources: result.sources});
      } catch (error) {
        userMessage.remove();
        failedRequest = request;
        if (!input.value.trim()) input.value = question;
        feedback.querySelector('span').textContent = timedOut ? 'Trợ lý chưa phản hồi kịp. Bấm Thử lại để kiểm tra kết quả.' :
          controller.signal.aborted ? 'Đã dừng chờ phản hồi.' :
          error instanceof TypeError ? 'Mất kết nối. Hãy kiểm tra mạng.' : error.message;
        feedback.hidden = false;
      } finally {
        clearTimeout(timer);
        pending.remove();
        controller = null;
        stop.hidden = true;
        send.disabled = false;
        input.focus();
      }
    }

    stop.addEventListener('click', () => controller?.abort());
    retry.addEventListener('click', () => submit(input.value.trim() || failedRequest?.question));
    form.addEventListener('submit', event => {
      event.preventDefault();
      submit(input.value.trim());
    });
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        if (!send.disabled) form.requestSubmit();
      }
    });
    for (const chip of shell.querySelectorAll('[data-question]')) {
      chip.addEventListener('click', () => submit(chip.dataset.question));
    }
  });
})();
