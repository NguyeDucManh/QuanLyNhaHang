(() => {
    const status = document.querySelector('[data-service-status]');
    const queue = document.querySelector('[data-service-queue]');
    const root = status || queue;
    if (!root) return;
    const useNgrokHeader = status && /iPhone|iPod/i.test(navigator.userAgent) &&
        location.protocol === 'https:' && /^[a-z0-9-]+\.ngrok-free\.(dev|app)$/.test(location.hostname);
    let busy = false;
    let submitting = false;
    root.addEventListener('submit', (event) => {
        if (submitting && !event.defaultPrevented) {
            event.preventDefault();
        } else if (!event.defaultPrevented) {
            submitting = true;
            if (event.submitter) {
                event.submitter.textContent = event.target.matches('[data-qr-submit]') ? 'Đang gửi đơn hàng…' : 'Đang gửi…';
                if (event.target.matches('[data-qr-submit]')) event.submitter.disabled = true;
            }
        }
    });
    async function refresh() {
        if (busy || submitting) return;
        busy = true;
        try {
            const target = new URL(status?.dataset.serviceStatus || location.href, location.origin);
            if (target.origin !== location.origin) return;
            const headers = useNgrokHeader ? {'ngrok-skip-browser-warning': '1'} : {};
            const response = await fetch(target, {cache: 'no-store', headers});
            if (response.headers.get('ngrok-error-code') === 'ERR_NGROK_6024') return;
            if (!response.ok || response.redirected || submitting) return;
            const fragment = new DOMParser().parseFromString(await response.text(), 'text/html');
            if (submitting) return;
            if (status) {
                const next = fragment.querySelector('[data-service-state]');
                const current = status.querySelector('[data-service-state]');
                if (next && next.dataset.serviceState !== current?.dataset.serviceState) status.replaceChildren(next);
            } else {
                const next = fragment.querySelector('[data-service-queue]');
                if (next && !root.contains(document.activeElement) && next.innerHTML !== root.innerHTML) {
                    root.replaceChildren(...next.childNodes);
                }
            }
        } catch {
            // Keep the cart and retry after a temporary network failure.
        } finally {
            busy = false;
        }
    }
    let timer = setInterval(refresh, 6000);
    const socketPath = root.dataset.serviceSocket;
    let socket;
    let retry;
    let stopped = false;
    function connect() {
        socket = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + (document.body.dataset.workspacePrefix || '') + socketPath);
        socket.addEventListener('open', refresh);
        socket.addEventListener('message', refresh);
        socket.addEventListener('close', (event) => {
            if (!stopped && event.code !== 4403) retry = setTimeout(connect, 4000);
        });
    }
    if (socketPath) connect();
    window.addEventListener('pagehide', () => {
        stopped = true;
        clearInterval(timer);
        clearTimeout(retry);
        socket?.close();
    });
    window.addEventListener('pageshow', (event) => {
        if (!event.persisted) return;
        stopped = false;
        submitting = false;
        timer = setInterval(refresh, 6000);
        if (socketPath) connect();
        refresh();
    });
})();
