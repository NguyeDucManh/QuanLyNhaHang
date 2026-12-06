const dineIn = document.querySelector('[data-dine-in]');
if (dineIn) {
    const connection = dineIn.querySelector('[data-qr-connection]');
    if (connection) {
        let checking = false;
        const checkConnection = async () => {
            if (document.hidden || checking) return;
            checking = true;
            let connected = false;
            try {
                const response = await fetch(connection.dataset.qrConnection, {
                    cache: 'no-store', signal: AbortSignal.timeout(6500),
                });
                connected = response.ok && (await response.json()).connected === true;
            } catch {
                // The status message also handles a failed connection.
            } finally {
                checking = false;
            }
            const message = connected ? 'Địa chỉ QR công khai đang kết nối.'
                : 'Chưa kết nối được địa chỉ QR công khai. Hãy kiểm tra ngrok. Mã QR vẫn dùng địa chỉ cố định.';
            if (connection.textContent !== message) connection.textContent = message;
        };
        checkConnection();
        const timer = setInterval(checkConnection, 20000);
        window.addEventListener('pagehide', () => clearInterval(timer), { once: true });
    }
    const filters = dineIn.querySelector('[data-floor-filters]');
    filters.hidden = false;
    filters.addEventListener('click', (event) => {
        const selected = event.target.closest('[data-area-filter]');
        if (!selected) return;
        for (const button of filters.querySelectorAll('button')) {
            button.setAttribute('aria-pressed', String(button === selected));
        }
        for (const section of dineIn.querySelectorAll('[data-floor-area]')) {
            section.hidden = selected.dataset.areaFilter !== 'all' && section.dataset.floorArea !== selected.dataset.areaFilter;
        }
    });

    const dialog = dineIn.querySelector('[data-table-qr-dialog]');
    if (typeof dialog?.showModal === 'function') {
        const image = dialog.querySelector('[data-qr-modal-image]');
        let trigger;
        dineIn.addEventListener('click', (event) => {
            const link = event.target.closest('[data-table-qr]');
            if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            trigger = link;
            const { code, area, seats } = link.dataset;
            dialog.querySelector('[data-qr-modal-title]').textContent = `Bàn ${code}`;
            dialog.querySelector('[data-qr-modal-details]').textContent = `${area} · ${seats} ghế`;
            image.alt = `Mã QR bàn ${code}`;
            image.src = link.href;
            dialog.showModal();
        });
        dialog.addEventListener('close', () => { trigger?.focus(); });
    }

}
