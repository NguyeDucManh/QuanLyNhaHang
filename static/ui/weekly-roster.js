document.querySelectorAll('[data-roster-form]').forEach(form => {
    const choices = [...form.querySelectorAll('[data-kind]')];
    const rest = Number(form.dataset.restHours) * 3600;
    const options = choices.map(input => {
        const cell = input.closest('[data-roster-cell]');
        const label = cell.querySelector('[data-roster-label]');
        return {input, label, original: label.textContent, start: Number(input.dataset.start),
            end: Number(input.dataset.end), blocked: cell.querySelector('[data-roster-blocked]')};
    });
    const summary = form.querySelector('[data-roster-summary]');
    const format = new Intl.NumberFormat('vi-VN', {maximumFractionDigits: 2});
    function refresh() {
        const selected = choices.filter(input => input.checked);
        const selectedShifts = options.filter(option => option.input.checked && option.input.dataset.kind === 'join');
        for (const option of options) {
            const {input, label, original, start, end, blocked} = option;
            let reason = '';
            if (input.dataset.kind === 'join' && !input.checked) {
                if (selectedShifts.some(other => start < other.end && end > other.start)) {
                    reason = 'Trùng giờ với ca đang chọn.';
                } else if (selectedShifts.some(other => start < other.end + rest && end > other.start - rest)) {
                    reason = 'Không đủ ' + form.dataset.restHours + ' giờ nghỉ giữa hai ca.';
                }
            }
            input.disabled = Boolean(reason);
            input.closest('label').hidden = Boolean(reason);
            blocked.hidden = !reason;
            if (!reason) blocked.open = false;
            blocked.querySelector('[data-roster-reason]').textContent = reason;
            label.textContent = input.checked ? 'Đã chọn' : original;
        }
        summary.value = selected.length + ' ca · ' +
            format.format(selected.reduce((sum, item) => sum + Number(item.dataset.hours), 0)) + ' giờ';
    }
    form.addEventListener('change', refresh);
    form.addEventListener('reset', () => setTimeout(refresh));
    window.addEventListener('pageshow', refresh);
    form.addEventListener('submit', event => {
        const suitable = choices.filter(input => input.checked && input.dataset.kind === event.submitter?.value);
        if (!suitable.length) {
            event.preventDefault();
            summary.value = 'Chọn ca phù hợp với thao tác.';
            return;
        }
        choices.filter(input => !suitable.includes(input)).forEach(input => { input.disabled = true; });
    });
});
