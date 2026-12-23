(() => {
'use strict';
const navButton = document.getElementById('nav-toggle');
navButton?.addEventListener('click', () => {
  const open = document.getElementById('main-nav').classList.toggle('is-open');
  navButton.setAttribute('aria-expanded', String(open));
});
const helpButton = document.getElementById('help-toggle');
const helpPanel = document.getElementById('help-panel');
function toggleHelp(open) {
  if (!helpPanel || !helpButton || (open && document.querySelector('dialog[open]'))) return;
  helpPanel.hidden = !open;
  helpButton.setAttribute('aria-expanded', String(open));
}
helpButton?.addEventListener('click', () => toggleHelp(helpPanel.hidden));
document.getElementById('help-close')?.addEventListener('click', () => toggleHelp(false));
document.addEventListener('keydown', event => {
  if(event.key === 'Escape') {
    toggleHelp(false);
    document.getElementById('main-nav')?.classList.remove('is-open');
    navButton?.setAttribute('aria-expanded', 'false');
  }
});
const overlays = new MutationObserver(records => {
  for (const {target} of records) {
    if (!target.matches('dialog[open]')) continue;
    document.querySelectorAll('dialog[open]').forEach(dialog => {
      if (dialog !== target) dialog.close();
    });
    toggleHelp(false);
    document.querySelector('.account-menu')?.removeAttribute('open');
  }
  document.documentElement.classList.toggle('customer-dialog-open', !!document.querySelector('dialog[open]'));
});
if (document.body.matches('.customer-shell')) {
  overlays.observe(document.body, {subtree: true, attributes: true, attributeFilter: ['open']});
  document.addEventListener('click', event => {
    const menu = document.querySelector('.account-menu[open]');
    if (menu && !menu.contains(event.target)) menu.removeAttribute('open');
  });
}
let cartRequests = Promise.resolve();
function toast(message) {
  window.restaurantToast?.(message);
}
document.querySelectorAll('.add-form').forEach(form => {
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const button = form.querySelector('button');
    button.disabled = true;
    try {
      const body = new FormData(form);
      const request = cartRequests.then(async () => {
        const response = await fetch(form.action, {method:'POST', body, headers:{Accept:'application/json'}, credentials:'same-origin'});
        if(!response.ok) throw new Error('Không thể thêm món. Vui lòng tải lại trang và thử lại.');
        return response.json();
      });
      cartRequests = request.catch(() => {});
      const data = await request;
      document.querySelectorAll('.cart-count').forEach(el => el.textContent = data.count);
      document.querySelectorAll("[data-booking-cart-count]").forEach(el => el.textContent = data.food_count);
      document.querySelectorAll("[data-booking-cart-total]").forEach(el => el.textContent = data.food_total + " \u20ab");
      document.querySelectorAll('[data-qr-cart-count]').forEach(el => el.textContent = data.food_count);
      document.querySelectorAll('[data-qr-cart-total]').forEach(el => el.textContent = data.food_total + ' VND');
      toast(data.message);
    } catch(error) {
      toast(error.message || 'Không thể kết nối. Vui lòng thử lại.');
    } finally {
      button.disabled = false;
    }
  });
});
})();
document.querySelector('[data-qr-submit]')?.addEventListener('submit', event => {
  const button = event.submitter;
  if (button) {
    button.textContent = 'Đang gửi món…';
    button.setAttribute('aria-busy', 'true');
  }
});


const experienceComment = document.querySelector('#experience-comment');
experienceComment?.addEventListener('input', () => {
  document.querySelector('[data-comment-count]').value = experienceComment.value.length + ' / 2000';
});

const filterDrawer = document.querySelector('#dining-filter-drawer');
const filterHome = document.querySelector('[data-filter-home]');
const filterButton = document.querySelector('[data-filter-open]');
if (filterDrawer && filterHome && filterButton && typeof filterDrawer.showModal === 'function') {
  const mobileFilters = matchMedia('(max-width: 767px)');
  document.documentElement.classList.add('dining-filters-enhanced');
  filterButton.addEventListener('click', () => {
    filterDrawer.append(filterHome);
    filterDrawer.showModal();
  });
  filterDrawer.addEventListener('close', () => {
    filterDrawer.after(filterHome);
    if (mobileFilters.matches) filterButton.focus();
  });
  mobileFilters.addEventListener('change', event => {
    if (!event.matches && filterDrawer.open) filterDrawer.close();
  });
}

const experienceForm = document.querySelector('#write-review form:has(#experience-order)');
if (experienceForm) {
  const order = experienceForm.elements.order;
  const ratings = [...experienceForm.querySelectorAll('[name=rating]')];
  const feedback = experienceForm.querySelector('[data-star-feedback]');
  const date = experienceForm.querySelector('[data-review-date]');
  const submit = experienceForm.querySelector('.review-submit');
  function updateRatingFeedback() {
    feedback.value = ratings.find(rating => rating.checked)?.getAttribute('aria-label') ?? 'Chọn từ 1 đến 5 sao';
  }
  function loadExperience() {
    const {rating, comment, date: reviewedOn} = order.selectedOptions[0].dataset;
    ratings.forEach(input => { input.checked = input.value === rating; });
    experienceComment.value = comment ?? '';
    experienceComment.dispatchEvent(new Event('input'));
    date.hidden = !reviewedOn;
    date.textContent = reviewedOn ? 'Đã đánh giá ngày ' + reviewedOn : '';
    submit.textContent = rating ? 'Cập nhật đánh giá' : 'Gửi đánh giá';
    updateRatingFeedback();
  }
  ratings.forEach(input => input.addEventListener('change', updateRatingFeedback));
  order.addEventListener('change', loadExperience);
  document.querySelectorAll('[data-edit-experience]').forEach(link => {
    link.addEventListener('click', () => {
      if (![...order.options].some(option => option.value === link.dataset.editExperience)) return;
      order.value = link.dataset.editExperience;
      loadExperience();
      order.focus({preventScroll:true});
    });
  });
  loadExperience();
}