document.querySelectorAll('.sales-date input').forEach(input => {
    const display = input.previousElementSibling;
    input.addEventListener('input', () => {
        display.textContent = input.value ? input.value.split('-').reverse().join('/') : 'dd/mm/yyyy';
    });
    input.addEventListener('click', () => {
        if (input.showPicker) input.showPicker();
    });
});
