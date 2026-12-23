(() => {
    const formatter = new Intl.NumberFormat('vi-VN', {maximumFractionDigits: 2});
    const money = value => formatter.format(value) + ' VND';
    document.addEventListener('input', event => {
        const quick = event.target.closest('[data-quick-receipt]');
        if (!quick) return;
        quick.querySelector('[data-quick-total]').value = money(
            Number(quick.elements.quantity.value) * Number(quick.elements.unit_price.value));
    });
    document.addEventListener('change', event => {
        const quick = event.target.closest('[data-quick-receipt]');
        if (!quick || event.target !== quick.elements.ingredient) return;
        const catalog = JSON.parse(quick.querySelector('#quick-receipt-catalog').textContent);
        const item = catalog[event.target.value];
        quick.querySelector('[data-quick-unit]').textContent = item?.unit ?? '';
        quick.elements.unit_price.value = item?.price ?? '';
        quick.elements.unit_price.dispatchEvent(new Event('input', {bubbles: true}));
    });
    const form = document.querySelector('#receipt-entry');
    if (!form) return;
    const body = form.querySelector('#receipt-lines');
    const catalog = JSON.parse(document.querySelector('#receipt-catalog').textContent);
    const totalForms = form.elements['items-TOTAL_FORMS'];
    function refresh() {
        let total = 0;
        let number = 0;
        for (const row of body.rows) {
            row.hidden = row.querySelector('[name$="-DELETE"]').checked;
            if (row.hidden) continue;
            row.querySelector('[data-line-no]').textContent = ++number;
            const item = catalog[row.querySelector('select').value];
            const price = row.querySelector('[name$="-unit_price"]');
            const quantity = row.querySelector('[name$="-quantity"]');
            row.querySelector('[data-unit]').textContent = item?.unit || '—';
            row.querySelector('[data-price-note]').textContent = item && item.price === null && !price.value ? (item.reference ? 'Tham khảo '+money(Number(item.reference))+' · Cần xác nhận.' : 'Chưa có đơn giá mặc định. Nhập giá thực tế.') : '';
            const subtotal = quantity.value && price.value ? Math.round(Number(quantity.value) * Number(price.value) * 100) / 100 : 0;
            row.querySelector('[data-line-total]').textContent = money(subtotal);
            total += subtotal;
        }
        form.querySelector('[data-receipt-total]').textContent = money(total);
    }
    body.addEventListener('input', refresh);
    body.addEventListener('change', event => {
        if (event.target.matches('select')) {
            const item = catalog[event.target.value];
            event.target.closest('tr').querySelector('[name$="-unit_price"]').value = item?.price ?? '';
        }
        refresh();
    });
    body.addEventListener('click', event => {
        if (event.target.matches('[data-receipt-remove]')) {
            event.target.closest('tr').querySelector('[name$="-DELETE"]').checked = true;
            refresh();
        }
    });
    form.querySelector('[data-receipt-add]').addEventListener('click', () => {
        const index = Number(totalForms.value);
        if (index >= 100) return;
        body.insertAdjacentHTML('beforeend', form.querySelector('#receipt-empty').innerHTML.replaceAll('__prefix__', String(index)));
        totalForms.value = index + 1;
        refresh();
    });
    refresh();
})();
