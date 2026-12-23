(() => {
  const drawer = document.querySelector('[data-forecast-drawer]');
  if (!drawer || typeof drawer.showModal !== 'function') return;
  drawer.removeAttribute('open');
  drawer.showModal();
  drawer.addEventListener('cancel', event => {
    event.preventDefault();
    location.assign(drawer.querySelector('.bi-close').href);
  });
})();
