(() => {
  'use strict';
  const root = document.querySelector('.order-detail-page');
  const region = root?.querySelector('[data-realtime-region]');
  if (!region) return;

  const pageSize = 12;
  const filters = {query: '', category: '', page: 0};
  const normalize = value => value.toLocaleLowerCase('vi').normalize('NFD')
    .replace(/\p{Diacritic}/gu, '').replaceAll('đ', 'd');

  function renderCatalog() {
    const catalog = region.querySelector('.order-catalog');
    if (!catalog) return;
    const search = catalog.querySelector('[data-picker-search]');
    const category = catalog.querySelector('[data-picker-category]');
    search.value = filters.query;
    category.value = filters.category;
    if (category.selectedIndex < 0) filters.category = category.value = '';
    const query = normalize(filters.query.trim());
    const cards = [...catalog.querySelectorAll('[data-picker-card]')];
    const matches = cards.filter(card => (!filters.category || card.dataset.category === filters.category)
      && normalize(card.dataset.name).includes(query));
    const pages = Math.max(1, Math.ceil(matches.length / pageSize));
    filters.page = Math.min(Math.max(0, filters.page), pages - 1);
    const shown = new Set(matches.slice(filters.page * pageSize, (filters.page + 1) * pageSize));
    cards.forEach(card => { card.hidden = !shown.has(card); });
    catalog.querySelector('[data-picker-empty]').hidden = matches.length > 0;
    catalog.querySelector('.order-catalog-pagination').hidden = pages < 2;
    catalog.querySelector('[data-picker-page="-1"]').disabled = filters.page === 0;
    catalog.querySelector('[data-picker-page="1"]').disabled = filters.page === pages - 1;
    catalog.querySelector('[data-picker-page-status]').textContent = `Trang ${filters.page + 1}/${pages} · ${matches.length} món`;
  }

  region.addEventListener('input', event => {
    if (!event.target.matches('[data-picker-search]')) return;
    filters.query = event.target.value;
    filters.page = 0;
    renderCatalog();
  });
  region.addEventListener('change', event => {
    if (!event.target.matches('[data-picker-category]')) return;
    filters.category = event.target.value;
    filters.page = 0;
    renderCatalog();
  });
  region.addEventListener('click', event => {
    const page = event.target.closest('[data-picker-page]');
    if (page) {
      filters.page += Number(page.dataset.pickerPage);
      renderCatalog();
      return;
    }
    const step = event.target.closest('.order-catalog [data-picker-step]');
    if (step) {
      const quantity = step.form.elements.quantity;
      quantity.stepUp(Number(step.dataset.pickerStep));
      quantity.dispatchEvent(new Event('input', {bubbles:true}));
    }
  });
  new MutationObserver(renderCatalog).observe(region, {childList:true});
  renderCatalog();
})();
