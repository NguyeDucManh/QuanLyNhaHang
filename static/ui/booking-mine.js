document.querySelector('.booking-mine')?.addEventListener('click', event => {
  const trigger = event.target.closest('[data-booking-dialog]');
  if (!trigger) return;
  const dialog = document.getElementById(trigger.dataset.bookingDialog);
  if (dialog instanceof HTMLDialogElement && !dialog.open) dialog.showModal();
});
