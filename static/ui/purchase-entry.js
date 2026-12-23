(() => {
    const form = document.getElementById('purchase-entry');
    const data = document.getElementById('purchase-price-catalog');
    if (!form || !data) return;
    const catalog = JSON.parse(data.textContent);
    const anchor = form.querySelector('[data-add-purchase-line]');
    const total = form.elements['form-TOTAL_FORMS'];
    function refresh(row, replacePrice) {
        const item = catalog[row.querySelector('select[name$="-ingredient"]').value];
        row.querySelector('[data-purchase-unit]').textContent = item
            ? item.unit + (item.price === null ? ' · Chưa có đơn giá mặc định' : '') : '';
        if (replacePrice) row.querySelector('input[name$="-unit_price"]').value = item?.price ?? '';
    }
    form.querySelectorAll('[data-purchase-row]').forEach(row => refresh(row, false));
    form.addEventListener('change', event => {
        if (event.target.matches('select[name$="-ingredient"]')) {
            refresh(event.target.closest('[data-purchase-row]'), true);
        }
    });
    anchor.addEventListener('click', () => {
        const index = Number(total.value);
        if (index >= 50) return;
        anchor.insertAdjacentHTML('beforebegin',
            document.getElementById('purchase-empty').innerHTML.replaceAll('__prefix__', String(index)));
        total.value = index + 1;
    });
})();
