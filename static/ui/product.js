(() => {'use strict';
  const toast=(text,tone='success')=>{let host=document.querySelector('.toast-stack');if(!host){host=document.createElement('div');host.className='toast-stack';host.setAttribute('aria-live','polite');document.body.append(host);}if([...host.children].some(existing=>existing.textContent===text))return;const node=document.createElement('div');node.className='toast';node.dataset.tone=tone;node.textContent=text;host.append(node);setTimeout(()=>node.remove(),5000);};window.restaurantToast=toast;
  document.querySelectorAll('.message').forEach(node=>toast(node.textContent,node.classList.contains('error')?'error':'success'));
  document.querySelectorAll('.nav-group').forEach(group=>{group.tabIndex=0;group.setAttribute('role','button');group.setAttribute('aria-expanded','true');const toggle=()=>{const open=group.getAttribute('aria-expanded')!=='true';group.setAttribute('aria-expanded',String(open));let next=group.nextElementSibling;while(next&&!next.classList.contains('nav-group')){next.hidden=!open;next=next.nextElementSibling;}};group.onclick=toggle;group.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();toggle();}};});
  const dialog=document.createElement('dialog');dialog.innerHTML='<h2>Xác nhận thao tác</h2><p>Bạn muốn tiếp tục thao tác này?</p><div class="dialog-actions"><button type="button" class="button-secondary" data-cancel>Hủy</button><button type="button" class="button-danger" data-confirm>Tiếp tục</button></div>';document.body.append(dialog);let pending=null;dialog.querySelector('[data-cancel]').onclick=()=>{pending=null;dialog.close();};dialog.querySelector('[data-confirm]').onclick=()=>{const form=pending;pending=null;dialog.close();if(form){form.dataset.confirmed='yes';form.requestSubmit();}};
  document.addEventListener('submit',event=>{const form=event.target;if(form.method.toLowerCase()==='post'&&(/delete|remove/.test(form.action)||form.hasAttribute('data-confirm'))&&form.dataset.confirmed!=='yes'){event.preventDefault();if(dialog.open)return;pending=form;dialog.showModal();return;}if(!event.defaultPrevented&&!form.id.includes('chat')&&!form.classList.contains('add-form')){const button=event.submitter;if(button){setTimeout(()=>{if(!event.defaultPrevented){button.disabled=true;button.setAttribute('aria-busy','true');}},0);}}});
  document.querySelectorAll('.table-scroll table').forEach(table=>{if(table.closest('[data-realtime-root], [data-server-table-controls]')||table.tBodies[0]?.rows.length<8)return;const body=table.tBodies[0],rows=[...body.rows];let page=0,size=15,term='',order=-1,ascending=true;const controls=document.createElement('div');controls.className='table-controls';const input=document.createElement('input');input.type='search';input.placeholder='Tìm trong trang bảng…';input.setAttribute('aria-label','Tìm trong bảng');const select=document.createElement('select');select.setAttribute('aria-label','Số dòng mỗi trang');[15,30,50].forEach(n=>{const option=document.createElement('option');option.value=n;option.textContent=n+' dòng';select.append(option);});controls.append(input,select);table.closest('.table-scroll').before(controls);const footer=document.createElement('div');footer.className='table-pagination';const previous=document.createElement('button'),next=document.createElement('button'),label=document.createElement('span');previous.textContent='← Trước';next.textContent='Sau →';previous.type=next.type='button';footer.append(previous,label,next);table.closest('.table-scroll').after(footer);function render(){const filtered=rows.filter(r=>r.textContent.toLocaleLowerCase('vi').includes(term));if(order>=0)filtered.sort((a,b)=>a.cells[order].textContent.localeCompare(b.cells[order].textContent,'vi',{numeric:true})*(ascending?1:-1));rows.forEach(r=>r.hidden=true);filtered.slice(page*size,(page+1)*size).forEach(r=>{r.hidden=false;body.append(r);});label.textContent=`${filtered.length} kết quả · Trang ${page+1}/${Math.max(1,Math.ceil(filtered.length/size))}`;previous.disabled=page===0;next.disabled=(page+1)*size>=filtered.length;}input.oninput=()=>{term=input.value.toLocaleLowerCase('vi');page=0;render();};select.onchange=()=>{size=Number(select.value);page=0;render();};previous.onclick=()=>{page--;render();};next.onclick=()=>{page++;render();};[...table.tHead?.rows[0]?.cells||[]].forEach((th,i)=>{th.tabIndex=0;th.title='Sắp xếp';const sort=()=>{ascending=order===i?!ascending:true;order=i;page=0;th.setAttribute('aria-sort',ascending?'ascending':'descending');render();};th.onclick=sort;th.onkeydown=e=>{if(e.key==='Enter')sort();};});render();});
})();
document.addEventListener('submit', (event) => {
  if (event.target.matches('form[data-confirm-delete]') && !window.confirm('Bạn có chắc muốn xóa mục này?')) {
    event.preventDefault();
  }
});
document.addEventListener('click', async (event) => {
  const trigger = event.target.closest('[data-popup-open]');
  if (trigger) {
    const dialog = document.getElementById(trigger.dataset.popupOpen);
    if (dialog instanceof HTMLDialogElement) {
      event.preventDefault();
      if (!dialog.open) dialog.showModal();
      if (trigger.dataset.popupUrl) {
        const region = dialog.querySelector('[data-popup-content]');
        region.replaceChildren();
        await loadPopupPage(region, trigger.dataset.popupUrl);
      }
    }
    return;
  }
  const link = event.target.closest('dialog a[data-popup-page]');
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const region = link.closest('[data-popup-content]');
  if (!region) return;
  event.preventDefault();
  await loadPopupPage(region, link.href);
});

async function loadPopupPage(region, url) {
  if (region.getAttribute('aria-busy') === 'true') return;
  region.setAttribute('aria-busy', 'true');
  const status = region.parentElement.querySelector('[data-popup-status]');
  try {
    const response = await fetch(url, {headers: {'X-Popup-Fragment': '1'}});
    if (!response.ok || response.headers.get('X-Popup-Fragment') !== '1') throw new Error();
    const page = new DOMParser().parseFromString(await response.text(), 'text/html');
    const fragment = page.querySelector('[data-popup-content]');
    if (!fragment) throw new Error();
    region.replaceChildren(...fragment.childNodes);
    region.focus();
    if (status) status.textContent = '';
  } catch {
    if (status) status.textContent = 'Chưa tải được dữ liệu. Vui lòng thử lại.';
  } finally {
    region.removeAttribute('aria-busy');
  }
}
document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('dialog.management-popup[open]').forEach((dialog) => {
    if (!dialog.matches(':modal')) {
      dialog.close();
      dialog.showModal();
    }
  });
});
