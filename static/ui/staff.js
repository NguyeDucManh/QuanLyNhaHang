(() => {'use strict';const open=value=>{document.body.classList.toggle('staff-nav-open',value);document.querySelector('[data-staff-toggle]')?.setAttribute('aria-expanded',String(value));const backdrop=document.querySelector('[data-staff-close]');if(backdrop)backdrop.hidden=!value;};document.querySelector('[data-staff-toggle]')?.addEventListener('click',()=>open(!document.body.classList.contains('staff-nav-open')));document.querySelector('[data-staff-close]')?.addEventListener('click',()=>open(false));document.addEventListener('keydown',event=>{if(event.key==='Escape')open(false);});document.querySelectorAll('.staff-sidebar nav a').forEach(link=>link.addEventListener('click',()=>open(false)));})();

const legacyFloorLink = document.querySelector('.staff-pos-bookmark');
if (legacyFloorLink && location.hash === '#pos-floor') {
  location.replace(legacyFloorLink.href);
}
