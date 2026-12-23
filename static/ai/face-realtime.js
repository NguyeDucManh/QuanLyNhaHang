(() => {
  'use strict';
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  document.querySelectorAll('[data-face-realtime]').forEach(host=>{
    const mode=host.dataset.faceRealtime, attendance=mode==='attendance';
    const configNode=document.getElementById('attendance-config');
    const config=configNode?JSON.parse(configNode.textContent):{};
    const ui=window.FaceUI;
    const video=host.querySelector('video'), status=host.querySelector('.face-status'), result=host.querySelector('[data-face-result]');
    let stream=null,faceOK=false,generation=0,busy=false,simulatedIn=null,simulatedOut=null;
    const text=(selector,value)=>{const node=host.querySelector(selector);if(node)node.textContent=value;};
    const post=async(url,data,method='POST')=>{
      const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),60000);
      try {
        const response=await fetch(url,{method,credentials:'same-origin',redirect:'follow',signal:controller.signal,headers:{'Content-Type':'application/json','X-CSRFToken':host.querySelector('[name=csrfmiddlewaretoken]').value},body:method==='GET'?undefined:JSON.stringify(data)});
        const type=response.headers.get('Content-Type')||'';
        const body=type.includes('application/json')?await response.json():null;
        const detail=body?.error;
        if(response.redirected||response.status===401)throw new Error('Phi\u00ean \u0111\u0103ng nh\u1eadp h\u1ebft h\u1ea1n. Vui l\u00f2ng \u0111\u0103ng nh\u1eadp l\u1ea1i.');
        if(!response.ok||!body||typeof body!=='object'||Array.isArray(body)){
          const hint=response.status===403?'Quy\u1ec1n truy c\u1eadp ho\u1eb7c CSRF kh\u00f4ng h\u1ee3p l\u1ec7.':[502,504].includes(response.status)?'Render gateway l\u1ed7i ho\u1eb7c h\u1ebft th\u1eddi gian ch\u1edd.':response.status>=500?'D\u1ecbch v\u1ee5 FaceID tr\u00ean m\u00e1y ch\u1ee7 g\u1eb7p l\u1ed7i. C\u1ea7n ki\u1ec3m tra Render Logs.':'Ph\u1ea3n h\u1ed3i FaceID kh\u00f4ng h\u1ee3p l\u1ec7.';
          const message=response.status===400&&typeof detail==='string'&&detail
            ? detail
            : `${detail||hint} [HTTP ${response.status}; ${type||'unknown'}; ${url}]`;
          const error=new Error(message);error.body=body;throw error;
        }
        return body;
      } catch(error) {
        if(error.name==='AbortError')throw new Error('FaceID timeout (60s). Chưa xác định kết quả; kiểm tra lịch sử chấm công trước khi thử lại. Cần kiểm tra model, RAM và Render Logs.');
        throw error;
      } finally {clearTimeout(timer);}
    };
    const phase=value=>host.querySelector('.face-camera')?.setAttribute('data-phase',value);
    function fitCamera(){
      const viewport=host.querySelector('.face-camera-viewport'),guide=host.querySelector('[data-guide]');
      if(!viewport||!guide||!video.videoWidth||!video.videoHeight)return;
      const height=Math.min(attendance?340:innerWidth<600?520:600,viewport.clientWidth*video.videoHeight/video.videoWidth);
      viewport.style.height=height+'px';video.style.height=height+'px';
      const scale=Math.min(viewport.clientWidth/video.videoWidth,height/video.videoHeight);
      const width=Math.min(video.videoWidth*scale*.76,video.videoHeight*scale*.62);
      guide.style.width=width+'px';guide.style.height=Math.min(width*1.35,video.videoHeight*scale*.85)+'px';
    }
    let policyFresh=!host.dataset.statusUrl;let scheduleStates=new Map();
    function progress(value,total){const p=host.querySelector('[data-sample-progress]');if(p){p.max=total;p.value=value;}text('[data-sample-label]',value?`Đã thu ${value}/${total} frame`:'Chưa thu mẫu');}
    function qualityFeedback(q){
      if(!q||!Number.isFinite(q.face_width)||!Number.isFinite(q.face_height))throw new Error('API chất lượng chưa trả số đo khuôn mặt hợp lệ.');
      let hint='Đã phát hiện khuôn mặt trong frame vừa kiểm tra';
      if(Number.isFinite(q.center_x)&&Number.isFinite(q.center_y)&&(Math.abs(q.center_x-.5)>.2||Math.abs(q.center_y-.47)>.23))hint='Đưa khuôn mặt vào giữa khung';
      else if(q.face_width/q.frame_width>.8||q.face_height/q.frame_height>.8)hint='Lùi xa camera một chút';
      else if(q.face_width/q.frame_width<.22)hint='Tiến gần camera một chút';
      text('.face-guide-caption',hint);
      const box=host.querySelector('[data-detection-box]'),viewport=host.querySelector('.face-camera-viewport');
      if(box&&viewport&&[q.frame_width,q.frame_height,q.face_x,q.face_y].every(Number.isFinite)){
        const scale=Math.min(viewport.clientWidth/q.frame_width,viewport.clientHeight/q.frame_height);
        Object.assign(box.style,{left:((viewport.clientWidth-q.frame_width*scale)/2+q.face_x*scale)+'px',top:((viewport.clientHeight-q.frame_height*scale)/2+q.face_y*scale)+'px',width:(q.face_width*scale)+'px',height:(q.face_height*scale)+'px'});box.hidden=false;setTimeout(()=>box.hidden=true,3000);
      }
    }
    async function syncStatus(){
      if(!attendance||!host.dataset.statusUrl)return;
      try{
        const body=await post(host.dataset.statusUrl,undefined,'GET');
        if(!body.config||!Array.isArray(body.schedules))throw new Error('Không đọc được chính sách và ca làm hiện tại.');
        Object.assign(config,body.config);policyFresh=true;
        text('[data-policy-message]','Xác minh khuôn mặt và ca làm đã duyệt.');
        const select=host.querySelector('[data-schedule]'),selected=select.value;select.replaceChildren();
        scheduleStates=new Map(body.schedules.map(item=>[String(item.id),item]));
        for(const item of body.schedules){const option=document.createElement('option');option.value=item.id;option.textContent=item.label;select.append(option);}
        if(!body.schedules.length){const option=document.createElement('option');option.value='';option.textContent=body.schedule_status==='OUTSIDE_WINDOW'?'Chưa tới giờ / đã ngoài giờ ca':body.schedule_reason||'Chưa có ca đã duyệt';select.append(option);}
        if([...select.options].some(o=>o.value===selected))select.value=selected;
        text('[data-next-shift]',body.next_shift?'Ca đã duyệt gần nhất: '+body.next_shift:'');text('[data-schedule-reason]',body.schedule_reason);const reason=host.querySelector('[data-schedule-reason]');if(reason)reason.dataset.code=body.schedule_status;
        host.querySelector('[data-recognize]').disabled=busy;
      }catch(error){policyFresh=false;text('[data-schedule-reason]','Không đồng bộ được chính sách/ca làm: '+ui.message(error.message));throw error;}
      finally{ready();}
    }
    const clock=()=>text('[data-live-time]',new Intl.DateTimeFormat('vi-VN',{timeZone:'Asia/Ho_Chi_Minh',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(new Date()));
    clock();let ticker=setInterval(()=>{clock();ready();},1000);
    const faceState=(label,state='pending')=>{text('[data-face-state]',label);host.querySelector('[data-face-hud]')?.setAttribute('data-state',state);host.querySelector('[data-guide]')?.classList.toggle('detected',state==='success');};
    const guidance=message=>{const value=ui.message(message).toLocaleLowerCase('vi');text('.face-guide-caption',value.includes('quá nhỏ')?'Tiến gần và đặt mặt vào giữa khung':value.includes('mờ')?'Giữ điện thoại ổn định và chờ camera lấy nét':value.includes('thiếu sáng')?'Hướng mặt về phía nguồn sáng':value.includes('quá sáng')?'Tránh ánh sáng chiếu trực tiếp vào mặt':value.includes('ánh sáng')?'Điều chỉnh ánh sáng trên khuôn mặt':value.includes('hướng mặt')||value.includes('quay đầu')?'Giữ khuôn mặt thẳng':value.includes('không phát hiện')?'Đưa khuôn mặt vào giữa':'Xem thông báo lỗi bên dưới');};
    const show=(body,error=false)=>{
      result.hidden=false;result.classList.toggle('error',error);result.replaceChildren();
      const title=document.createElement('h3');title.textContent=error?'XÁC THỰC CHƯA HOÀN TẤT':body.attendance_id?'CHẤM CÔNG THÀNH CÔNG':'NHẬN DIỆN THÀNH CÔNG';result.append(title);
      for(const [key,label] of Object.entries({employee:'Nhân viên',employee_code:'Mã nhân viên',position:'Chức vụ',similarity:'Độ tương đồng',threshold:'Ngưỡng nhận diện',threshold_type:'Loại ngưỡng',timestamp:'Thời gian',message:'Thông báo',error:'Lý do'}))if(body[key]!==undefined){const row=document.createElement('p');const value=key==='timestamp'?ui.timestamp(body[key]):key==='threshold_type'?ui.label(body[key]):['error','message'].includes(key)?ui.message(body[key]):body[key];row.textContent=label+': '+value;result.append(row);}
    };
    const updateFace=body=>{if(!body.success||typeof body.employee!=='string'||!body.employee_code||typeof body.similarity!=='number'||!Number.isFinite(body.similarity)||typeof body.threshold!=='number'||!Number.isFinite(body.threshold))throw new Error('Ph\u1ea3n h\u1ed3i nh\u1eadn di\u1ec7n thi\u1ebfu th\u00f4ng tin h\u1ee3p l\u1ec7. Ch\u01b0a x\u00e1c th\u1ef1c khu\u00f4n m\u1eb7t.');faceOK=true;faceState('ĐÃ NHẬN DIỆN','success');text('[data-face-identity]','Nhân viên: '+body.employee+' · '+body.employee_code);text('[data-face-score]','Độ tương đồng: '+Number(body.similarity).toFixed(3));text('[data-face-threshold]','Ngưỡng nhận diện: '+Number(body.threshold).toFixed(3));text('[data-face-threshold-type]','Loại ngưỡng: '+ui.label(body.threshold_type));};
    function ready(){
      if(!attendance)return;
      host.querySelectorAll('[data-sim-action]').forEach(button=>button.disabled=!config.simulation_enabled||busy||(button.dataset.simAction==='in'?!!simulatedIn:!simulatedIn||!!simulatedOut));
      const reason=!policyFresh?'Ch\u01b0a \u0111\u1ed3ng b\u1ed9 ch\u00ednh s\u00e1ch':!config.configured?'Chưa cấu hình chính sách':!host.querySelector('[data-schedule]').value?(host.querySelector('[data-schedule-reason]')?.textContent||'Chưa có ca đã duyệt'):busy?'Đang xử lý':'Sẵn sàng chấm công';
      // Camera/self-verification is independent of attendance eligibility.
      host.querySelector('[data-recognize]').disabled=busy;
      const selected=scheduleStates.get(host.querySelector('[data-schedule]').value)||{};
      const clockTime = value => new Intl.DateTimeFormat('vi-VN',{timeZone:'Asia/Ho_Chi_Minh',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(value));
      text('[data-shift-name]',selected.shift || 'Chưa có ca khả dụng');
      text('[data-shift-window]',selected.window || '—');
      text('[data-attendance-in]',selected.check_in_time?clockTime(selected.check_in_time):'Chưa vào ca');
      text('[data-attendance-out]',selected.check_out_time?clockTime(selected.check_out_time):'Chưa ra ca');
      text('[data-attendance-hours]',selected.worked_time || '0 giờ');
      text('[data-ready]',selected.check_out_time?'Đã chấm công xong ca này.':reason);
      host.querySelectorAll('[data-punch]').forEach(button=>button.disabled=reason!=='Sẵn sàng chấm công'||!(button.dataset.punch==='in'?selected.can_check_in:selected.can_check_out));
    }
    function stop(){generation++;phase('idle');progress(0,5);const box=host.querySelector('[data-detection-box]');if(box)box.hidden=true;stream?.getTracks().forEach(track=>track.stop());stream=null;video.srcObject=null;faceOK=false;text('[data-camera-label]','CAMERA ĐÃ DỪNG');faceState('CHƯA PHÁT HIỆN');ready();}
    const camera=async()=>{
      if(!navigator.mediaDevices?.getUserMedia)throw new Error('Camera cần HTTPS hoặc localhost.');
      status.textContent='Đang mở camera...';
      const token=generation;
      if(stream&&!stream.getVideoTracks().some(track=>track.readyState==='live')){stream.getTracks().forEach(track=>track.stop());stream=null;}
      if(!stream){try{const opened=await navigator.mediaDevices.getUserMedia({video:{width:{ideal:1280},height:{ideal:720},facingMode:{ideal:'user'}},audio:false});if(token!==generation){opened.getTracks().forEach(track=>track.stop());throw new Error('Đã hủy mở camera.');}stream=opened;}catch(error){
        const messages={NotAllowedError:'Quyền camera bị từ chối. Cho phép camera tại biểu tượng cạnh địa chỉ Edge/Chrome và trong Windows Settings > Privacy & security > Camera (cho phép desktop apps).',NotFoundError:'Không tìm thấy camera. Kiểm tra kết nối và camera trong Windows.',NotReadableError:'Camera đang bị ứng dụng khác chiếm dụng hoặc Windows chặn. Đóng Teams/Zoom/các tab camera rồi thử lại.',AbortError:'Camera bị ngắt khi khởi động. Kiểm tra thiết bị rồi thử lại.',OverconstrainedError:'Camera không hỗ trợ cấu hình video yêu cầu.',SecurityError:'Trình duyệt chặn camera. Mở bằng localhost hoặc HTTPS và kiểm tra quyền camera.'};
        throw new Error(messages[error.name]||ui.message(error.message));
      }}
      video.muted=true;
      video.playsInline=true;
      video.controls=false;
      if(video.srcObject!==stream)video.srcObject=stream;
      try{
        await Promise.race([video.play(),sleep(10000).then(()=>{throw new Error('Video không phát được sau 10 giây. Kiểm tra quyền camera và thiết bị.');})]);
        const deadline=Date.now()+10000;
        while(video.readyState<2||!video.videoWidth||!video.videoHeight){if(token!==generation)throw new Error('Đã hủy mở camera.');if(Date.now()>deadline)throw new Error('Camera chưa cung cấp khung hình. Kiểm tra thiết bị hoặc ứng dụng đang dùng camera.');await sleep(100);}
        if(token!==generation)throw new Error('Đã hủy mở camera.');
        fitCamera();text('[data-camera-label]','● CAMERA TRỰC TIẾP');
      }catch(error){if(token===generation)stop();throw error;}
    };
    function frameSelector(token){
      const track=stream.getVideoTracks()[0];
      const candidate=document.createElement('canvas'), best=document.createElement('canvas');
      const candidateContext=candidate.getContext('2d'), bestContext=best.getContext('2d');
      const preview=document.createElement('canvas');
      preview.width=preview.height=160;
      const previewContext=preview.getContext('2d',{willReadFrequently:true});
      const gray=new Float32Array(preview.width*preview.height);
      let lastTime=-1;
      return async(count,interval)=>{
        let bestScore=-1;
        for(let index=0;index<count;index++){
          if(index)await sleep(interval);
          if(token!==generation)throw new Error('Đã hủy thu mẫu.');
          if(video.paused||track.muted||track.readyState!=='live'){
            throw new Error('Camera đang tạm dừng. Hãy bật lại camera. Nếu đang mở trong ứng dụng trên iPhone, hãy thử mở trang bằng Safari.');
          }
          const width=video.videoWidth,height=video.videoHeight;
          if(video.readyState<2||!width||!height)throw new Error('Camera chưa có hình. Vui lòng thử lại.');
          if(video.currentTime===lastTime)continue;
          lastTime=video.currentTime;
          const scale=Math.min(1,960/Math.max(width,height));
          const w=Math.round(width*scale),h=Math.round(height*scale);
          if(candidate.width!==w||candidate.height!==h){
            candidate.width=w;
            candidate.height=h;
          }
          candidateContext.drawImage(video,0,0,w,h);
          // Rank a central crop around the guide. The server measures the detected face.
          const side=Math.min(w,h)*.65;
          const size=preview.width;
          previewContext.drawImage(candidate,(w-side)/2,(h-side)/2,side,side,0,0,size,size);
          const pixels=previewContext.getImageData(0,0,size,size).data;
          for(let i=0;i<gray.length;i++){
            gray[i]=.299*pixels[4*i]+.587*pixels[4*i+1]+.114*pixels[4*i+2];
          }
          let sum=0,squares=0;
          for(let y=1;y<size-1;y++){
            for(let x=1;x<size-1;x++){
              const i=y*size+x;
              const edge=4*gray[i]-gray[i-1]-gray[i+1]-gray[i-size]-gray[i+size];
              sum+=edge;
              squares+=edge*edge;
            }
          }
          const area=(size-2)**2;
          const score=squares/area-(sum/area)**2;
          if(score>bestScore){
            bestScore=score;
            if(best.width!==w||best.height!==h){
              best.width=w;
              best.height=h;
            }
            bestContext.drawImage(candidate,0,0);
          }
        }
        if(bestScore<0)throw new Error('Camera chưa cập nhật hình. Vui lòng giữ camera ổn định rồi thử lại.');
        return best.toDataURL('image/jpeg',.9);
      };
    }
    async function recognize(){
      phase('quality');progress(0,5);await camera();const token=generation;
      status.textContent='Đang kiểm tra vị trí khuôn mặt, ánh sáng và độ nét...';faceState('ĐANG KIỂM TRA FRAME');
      const selectFrame=frameSelector(token);
      await sleep(350);
      const preview=await selectFrame(5,100);
      const checked=await post(host.dataset.qualityUrl,{frame:preview});
      if(token!==generation)throw new Error('Đã hủy xác thực.');
      if(checked.accepted!==true)throw new Error('Chất lượng frame chưa được máy chủ chấp nhận.');
      qualityFeedback(checked.quality);faceState('ĐÃ PHÁT HIỆN · CHƯA XÁC THỰC');
      const challenge=await post(host.dataset.challengeUrl,{});
      if(token!==generation)throw new Error('Đã hủy xác thực.');
      text('.face-instruction',challenge.instruction);
      const batch=[],count=challenge.require_liveness?25:5;progress(0,count);phase('capturing');
      for(let index=0;index<count;index++){
        if(token!==generation)throw new Error('Đã hủy thu mẫu.');
        // Keep each sample in its own time window and preserve the challenge order.
        batch.push(await selectFrame(3,80));
        progress(batch.length,count);status.textContent=`Đang thu mẫu ${batch.length}/${count}...`;await sleep(80);
      }
      if(token!==generation)throw new Error('Đã hủy xác thực.');
      phase('verifying');status.textContent='Đã thu đủ frame. Đang chờ máy chủ xác thực...';faceState('ĐANG XÁC THỰC');
      return {challenge:challenge.id,frames:batch};
    }
    host.querySelector('[data-stop]')?.addEventListener('click',()=>{stop();status.textContent='Đã dừng camera và xóa mẫu tạm.';});
    host.querySelector('[data-recognize]')?.addEventListener('click',async event=>{
      if(busy)return;busy=true;faceOK=false;event.target.disabled=true;
      text('[data-face-identity]','Nhân viên: —');text('[data-face-score]','Độ tương đồng: —');text('[data-face-threshold]','Ngưỡng nhận diện: —');text('[data-face-threshold-type]','Loại ngưỡng: —');ready();
      try{const batch=await recognize();const attempt=generation;const body=await post(attendance?host.dataset.selfUrl:host.dataset.verifyUrl,batch);if(attempt!==generation)throw new Error('Camera \u0111\u00e3 d\u1eebng; kh\u00f4ng d\u00f9ng k\u1ebft qu\u1ea3 c\u0169.');updateFace(body);phase('success');show(body);status.textContent='Nhận diện thành công.';if(attendance)await syncStatus().catch(()=>{});}
      catch(error){faceOK=false;faceState('XÁC THỰC CHƯA HOÀN TẤT','error');guidance(error.message);show({...error.body,error:ui.message(error.message)},true);status.textContent=ui.message(error.message);}
      finally{busy=false;phase(faceOK?'success':'idle');event.target.disabled=false;ready();}
    });
    host.querySelectorAll('[data-punch]').forEach(button=>button.addEventListener('click',async()=>{
      if(busy||button.disabled)return;
      const schedule=host.querySelector('[data-schedule]').value, action=button.dataset.punch;
      busy=true;ready();
      try{
        await syncStatus();
        const current=scheduleStates.get(schedule);
        if(!(action==='in'?current?.can_check_in:current?.can_check_out)){
          throw new Error('Ca đã chọn không còn đủ điều kiện cho thao tác này. Hãy kiểm tra lại lịch chấm công.');
        }
        const batch=await recognize();
        const body=await post(host.dataset.verifyUrl,{...batch,schedule,action});
        if(!Number.isInteger(body.attendance_id)||body.attendance_id<=0)throw new Error('Ph\u1ea3n h\u1ed3i ch\u1ea5m c\u00f4ng thi\u1ebfu m\u00e3 k\u1ebft qu\u1ea3; ki\u1ec3m tra l\u1ecbch s\u1eed tr\u01b0\u1edbc khi th\u1eed l\u1ea1i.');
        if(!body.face)throw new Error('Máy chủ đã trả mã chấm công nhưng thiếu bằng chứng xác minh; kiểm tra lịch sử trước khi thử lại.');
        updateFace({success:true,...body.face});
        show({...body,...body.face});status.textContent=body.message;await syncStatus();
      }catch(error){faceState('XÁC THỰC CHƯA HOÀN TẤT','error');guidance(error.message);show({...error.body,error:ui.message(error.message)},true);status.textContent=ui.message(error.message);faceOK=false;}
      finally{busy=false;phase('idle');ready();}
    }));
    host.querySelector('[data-schedule]')?.addEventListener('change',ready);
    host.querySelector('[data-sim-shift]')?.addEventListener('change',()=>{simulatedIn=null;simulatedOut=null;text('[data-sim-result]','Đã xóa lượt mô phỏng; không có Attendance nào được ghi.');ready();});
    host.querySelectorAll('[data-sim-action]').forEach(button=>button.addEventListener('click',async()=>{
      if(!config.simulation_enabled||busy||button.disabled)return;
      busy=true;ready();
      try{
        const batch=await recognize(),attempt=generation;
        const body=await post(host.querySelector('[data-simulation]').dataset.simulationUrl,batch);
        if(attempt!==generation)throw new Error('Camera đã dừng; không sử dụng kết quả cũ.');
        if(body.simulation!==true||body.attendance_written!==false)throw new Error('Phản hồi mô phỏng không hợp lệ.');
        updateFace(body);
        const parts=Object.fromEntries(new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Ho_Chi_Minh',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date()).map(p=>[p.type,p.value]));
        if(button.dataset.simAction==='in')simulatedIn=new Date(`${parts.year}-${parts.month}-${parts.day}T${String(host.querySelector('[data-sim-shift]').value).padStart(2,'0')}:00:00+07:00`);
        else simulatedOut=new Date(simulatedIn.getTime()+8*3600000);
        text('[data-sim-result]',`MÔ PHỎNG — vào: ${ui.timestamp(simulatedIn.toISOString())}; ra: ${simulatedOut?ui.timestamp(simulatedOut.toISOString()):'chưa ra'}; ${simulatedOut?'8':'0'} giờ. Không lưu chấm công, không tính lương.`);
        status.textContent='Đã xác minh khuôn mặt thật cho lượt mô phỏng, không ghi Attendance.';
      }catch(error){faceOK=false;text('[data-sim-result]','MÔ PHỎNG chưa hoàn tất: '+ui.message(error.message));status.textContent=ui.message(error.message);}
      finally{busy=false;ready();}
    }));
    window.addEventListener('resize',()=>{if(stream)fitCamera();});
    window.addEventListener('pageshow',event=>{if(event.persisted){clearInterval(ticker);ticker=setInterval(()=>{clock();ready();},1000);syncStatus().catch(()=>{});}});
    window.addEventListener('focus',()=>{if(!busy)syncStatus().catch(()=>{});});
    if(attendance)syncStatus().catch(()=>{});
    window.addEventListener('pagehide',()=>{stop();clearInterval(ticker);});ready();
  });
})();
