/* Read-only invalidation over existing Channels groups, plus bounded polling. */
(()=>{'use strict';
 const root=document.querySelector('[data-control-center]');if(!root)return;
 const form = root.querySelector('#report-period');
 if (form) {
  const select = form.elements.period;
  const fields = [...form.querySelectorAll('[data-period-field]')];
  function updateFields() {
   for (const field of fields) {
    const input = field.querySelector('input');
    const visible = input.name === 'report_date' ? select.value === 'day' : select.value === 'custom';
    field.hidden = input.disabled = !visible;
    input.required = visible;
   }
  }
  for (const field of fields) {
   const input = field.querySelector('input');
   const display = field.querySelector('[data-date-display]');
   input.addEventListener('input', () => {
    display.textContent = input.value ? input.value.split('-').reverse().join('/') : 'dd/mm/yyyy';
   });
   input.addEventListener('click', () => { if (input.showPicker) input.showPicker(); });
  }
  select.addEventListener('change', updateFields);
  updateFields();
 }
 const content=root.querySelector('[data-control-content]'),status=root.querySelector('[data-connection]'),stamp=root.querySelector('[data-update-time]');
 let busy=false,socket=null,retry=null,closed=false;
 const format=new Intl.NumberFormat('vi-VN',{notation:'compact',maximumFractionDigits:1});
 function chart(el,points){
  if(!points?.length){el.textContent='Chưa có dữ liệu để vẽ biểu đồ.';return;}
  const values=points.map(p=>Number(p.value??p.predicted));if(values.some(v=>!Number.isFinite(v)))return;
  const W=720,H=220,L=55,R=12,T=15,B=35,max=Math.max(...values,1),x=i=>L+i*(W-L-R)/Math.max(1,points.length-1),y=v=>H-B-(v/max)*(H-T-B);
  const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');svg.setAttribute('viewBox',`0 0 ${W} ${H}`);
  function node(name,attrs,text){const n=document.createElementNS(ns,name);for(const[k,v]of Object.entries(attrs))n.setAttribute(k,String(v));if(text!==undefined)n.textContent=text;svg.append(n);return n;}
  for(let i=0;i<4;i++){const v=max*i/3;node('line',{x1:L,y1:y(v),x2:W-R,y2:y(v),stroke:'#e6e9de','stroke-dasharray':'4 4'});node('text',{x:L-9,y:y(v)+4,'text-anchor':'end'},format.format(v));}
  const d=values.map((v,i)=>`${i?'L':'M'}${x(i)},${y(v)}`).join(' ');
  node('path',{d:`${d} L${x(values.length-1)},${H-B} L${L},${H-B} Z`,fill:'#23674a0d'});
  node('path',{d,fill:'none',stroke:el.dataset.chart==='forecast'?'#b99b55':'#34765a','stroke-width':2.5,'stroke-linejoin':'round'});
  values.forEach((v,i)=>{const dot=node('circle',{cx:x(i),cy:y(v),r:3,fill:'#fffdf6',stroke:'#487759','stroke-width':1.5});const title=document.createElementNS(ns,'title');title.textContent=`${points[i].date}: ${new Intl.NumberFormat('vi-VN').format(v)} VNĐ`;dot.append(title);if(i===0||i===values.length-1||i%Math.ceil(values.length/4)===0)node('text',{x:x(i),y:H-9,'text-anchor':'middle'},points[i].date.slice(5).split('-').reverse().join('/'));});
  el.replaceChildren(svg);
 }
 function draw(){const script=content.querySelector('#control-center-data');if(!script)return;let d;try{d=JSON.parse(script.textContent);}catch{return;}
  content.querySelectorAll('[data-chart]').forEach(el=>chart(el,el.dataset.chart==='revenue'?d.finance?.series:d.forecast?.points));
  stamp.textContent='Cập nhật '+new Date(d.updated_at).toLocaleTimeString('vi-VN',{timeZone:'Asia/Ho_Chi_Minh'})+' · giờ Việt Nam';
 }
 function mode(text,value){status.textContent=text;status.dataset.mode=value;}
 async function refresh(){if(busy||document.hidden||closed)return;busy=true;const button=root.querySelector('[data-refresh]');button.disabled=true;
  try{const r=await fetch(root.dataset.endpoint,{credentials:'same-origin',cache:'no-store',headers:{'Accept':'application/json'},signal:AbortSignal.timeout(12000)});
   if(r.status===403||r.redirected){content.replaceChildren();mode('Phiên hoặc quyền truy cập đã thay đổi','poll');closed=true;socket?.close();return;}
   if(!r.ok)throw Error('http');const d=await r.json();if(typeof d.fragment!=='string')throw Error('format');
   // Preserve keyboard location and chart-details expansion during updates.
   const focused=document.activeElement,open=!!content.querySelector('.cc-chart-details[open]');
   if(content.contains(focused))return;
   const scroll=content.querySelector('.cc-booking-monitor .cc-table-wrap')?.scrollLeft||0;
   content.innerHTML=d.fragment;draw();const details=content.querySelector('.cc-chart-details');if(details)details.open=open;
   const table=content.querySelector('.cc-booking-monitor .cc-table-wrap');if(table)table.scrollLeft=scroll;
   if(!socket||socket.readyState!==WebSocket.OPEN)mode('Định kỳ mỗi 15 giây','poll');
  }catch{mode('Mất kết nối · giữ dữ liệu lần cuối','poll');stamp.textContent='Chưa làm mới được; số liệu có thể đã cũ.';}
  finally{busy=false;button.disabled=false;}
 }
 function connect(){if(closed)return;try{socket=new WebSocket(`${location.protocol==='https:'?'wss:':'ws:'}//${location.host}${document.body.dataset.workspacePrefix || ''}/ws/management/control/`);
  socket.onopen=()=>{mode('Đã kết nối trực tiếp','ws');refresh();};socket.onmessage=e=>{try{if(JSON.parse(e.data).type==='control.updated')refresh();}catch{}};
  socket.onclose=e=>{mode('Định kỳ mỗi 15 giây','poll');if(e.code===4403){content.replaceChildren();closed=true;mode('Quyền truy cập đã thay đổi','poll');return;}if(!closed)retry=setTimeout(connect,10000);};socket.onerror=()=>socket.close();
 }catch{mode('Định kỳ mỗi 15 giây','poll');retry=setTimeout(connect,10000);}}
 draw();if(root.dataset.preview==='true'){mode('Bản render dữ liệu thật · chỉ đọc','poll');return;}
 root.querySelector('[data-refresh]').addEventListener('click',refresh);connect();const interval=setInterval(refresh,15000);
 document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
 window.addEventListener('pagehide',()=>{closed=true;clearInterval(interval);clearTimeout(retry);socket?.close();});
})();
