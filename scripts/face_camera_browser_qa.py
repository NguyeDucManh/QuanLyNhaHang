"""Local Chrome regression plus an honest physical-camera probe. No database writes.

Mocked camera/API cases are labelled separately. The physical probe never sends
frames to a server and does not save images, recordings, cookies or credentials.
"""
import json
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import subprocess,tempfile,threading,time,urllib.request,socket,sys
import websocket

ROOT=Path(__file__).resolve().parent.parent
HTML='''<meta name="viewport" content="width=device-width,initial-scale=1">
<div data-face-realtime="attendance" data-status-url="/status" data-challenge-url="/challenge" data-self-url="/self" data-verify-url="/verify">
<video autoplay muted playsinline></video><div class="face-status"></div><div data-face-result hidden></div>
<div data-face-hud><span data-face-state></span><span data-face-identity></span><span data-face-score></span><span data-face-threshold></span><span data-face-threshold-type></span></div>
<div data-guide></div><div class="face-guide-caption"></div><p class="face-instruction"></p>
<button data-recognize>Camera</button><button data-stop>Stop</button><input name="csrfmiddlewaretoken" value="fixture">
<select data-schedule></select><span data-schedule-reason></span><span data-next-shift></span><span data-ready></span>
<span data-attendance-in></span><span data-attendance-out></span><span data-attendance-hours></span>
<button data-punch="in" disabled>In</button><button data-punch="out" disabled>Out</button>
<div data-simulation data-simulation-url="/simulation"><select data-sim-shift><option value="16">16</option></select><button data-sim-action="in">Sim in</button><button data-sim-action="out" disabled>Sim out</button><p data-sim-result></p></div>
</div><script id="attendance-config" type="application/json">{"configured":true,"mode":"FACE_ONLY","simulation_enabled":true}</script>'''


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(HTML.encode())
    def log_message(self,*args):pass


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
    origin=f'http://127.0.0.1:{server.server_port}'
    chrome=Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
    if not chrome.exists():raise RuntimeError('Chrome not installed')
    with tempfile.TemporaryDirectory(prefix='face-camera-qa-',ignore_cleanup_errors=True) as profile:
        with socket.socket() as port_probe:
            port_probe.bind(('127.0.0.1',0));debug_port=port_probe.getsockname()[1]
        process=subprocess.Popen([str(chrome),'--headless=new','--no-first-run','--remote-debugging-port='+str(debug_port),'--user-data-dir='+profile,'about:blank'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        ws=None;serial=0
        try:
            for _ in range(80):
                try:page=next(p for p in json.load(urllib.request.urlopen(f'http://127.0.0.1:{debug_port}/json',timeout=2)) if p['type']=='page');break
                except Exception:time.sleep(.2)
            ws=websocket.create_connection(page['webSocketDebuggerUrl'],suppress_origin=True,timeout=30)
            def call(method,params=None):
                nonlocal serial
                serial+=1;ws.send(json.dumps({'id':serial,'method':method,'params':params or {}}))
                while True:
                    result=json.loads(ws.recv())
                    if result.get('id')==serial:
                        if 'error' in result:raise RuntimeError(result['error'])
                        return result.get('result',{})
            def evaluate(source):
                result=call('Runtime.evaluate',{'expression':source,'returnByValue':True,'awaitPromise':True})
                if 'exceptionDetails' in result:raise AssertionError(result['exceptionDetails'])
                return result.get('result',{}).get('value')
            call('Page.enable');call('Runtime.enable');call('Browser.grantPermissions',{'origin':origin,'permissions':['videoCapture']})
            cases=['outside','no_schedule','status_failure','NotAllowedError','NotFoundError','NotReadableError','liveness25','attendance','simulation','physical']
            for case in cases:
                call('Emulation.setDeviceMetricsOverride',{'width':1366 if case=='physical' else 390,'height':844,'deviceScaleFactor':1,'mobile':case!='physical'})
                call('Page.navigate',{'url':origin});time.sleep(.3)
                call('Page.setDocumentContent',{'frameId':call('Page.getFrameTree')['frameTree']['frame']['id'],'html':HTML})
                setup=r'''
                window.FaceUI={message:x=>String(x),timestamp:x=>x,label:x=>x};
                window.qa={cameraCalls:0,geoCalls:0,requests:[],state:0};
                const sleepOriginal=window.setTimeout.bind(window);window.setTimeout=(f,ms,...args)=>sleepOriginal(f,ms<=2000?1:ms,...args);
                Object.defineProperty(navigator,'geolocation',{get(){qa.geoCalls++;throw new Error('GPS must not be requested');},configurable:true});
                if(CASE!=='physical'){
                  Object.defineProperty(navigator,'mediaDevices',{value:{getUserMedia:async()=>{qa.cameraCalls++;if(CASE.endsWith('Error'))throw new DOMException('fixture',CASE);return {getTracks:()=>[{stop(){}}],getVideoTracks:()=>[{readyState:'live'}]};}},configurable:true});
                  const v=document.querySelector('video');v.play=async()=>{};Object.defineProperty(v,'srcObject',{get:()=>null,set:()=>{}});
                  for(const [key,value] of Object.entries({readyState:4,videoWidth:720,videoHeight:1280}))Object.defineProperty(v,key,{get:()=>value});
                  HTMLCanvasElement.prototype.getContext=function(){return {drawImage(){}}};let n=0;HTMLCanvasElement.prototype.toDataURL=()=> 'data:image/jpeg;base64,fixture'+(++n);
                }
                const face={success:true,employee:'Test fixture',employee_code:'FIXTURE',similarity:.9,threshold:.8,threshold_type:'TEST'};
                window.fetch=async(url,options)=>{
                  const data=options.body?JSON.parse(options.body):{};qa.requests.push({url,frames:data.frames?.length});
                  const response=(body,status=200)=>new Response(JSON.stringify(body),{status,headers:{'Content-Type':'application/json'}});
                  if(url==='/status')return CASE==='status_failure'?response({error:'fixture'},500):response({config:{configured:true,mode:'FACE_ONLY',simulation_enabled:true},schedules:CASE==='attendance'?[{id:1,label:'Fixture',can_check_in:qa.state===0,can_check_out:qa.state===1,worked_hours:qa.state===2?8:0}]:[],schedule_reason:'Outside fixture',schedule_status:'OUTSIDE_WINDOW',next_shift:'23/11/2026 00:00'});
                  if(CASE==='physical')return response({error:'Physical camera probe only; no frame was sent to the network or identity model'},400);
                  if(url.includes('/quality/'))return response({accepted:true,quality:{face_width:100,face_height:150}});
                  if(url==='/challenge')return response({id:'fixture',instruction:'fixture',require_liveness:CASE==='liveness25'});
                  if(url==='/verify'){qa.state++;return response({attendance_id:1,face,message:'Fixture only'});}
                  if(url==='/simulation')return response({...face,simulation:true,attendance_written:false});
                  return response(face);
                };
                '''.replace('CASE',json.dumps(case))
                evaluate('(()=>{'+setup+'\n'+(ROOT/'static/ai/face-realtime.js').read_text(encoding='utf-8')+'})()')
                time.sleep(.1)
                assert evaluate("document.querySelector('[data-recognize]').disabled") is False,case
                evaluate("document.querySelector('[data-recognize]').click()")
                if case=='physical':
                    for _ in range(80):
                        time.sleep(.2)
                        if not evaluate("document.querySelector('[data-recognize]').disabled"):break
                    details=evaluate("JSON.stringify({framesAvailable:document.querySelector('video').readyState>=2,streamLive:document.querySelector('video').srcObject?.getVideoTracks().some(t=>t.readyState==='live')||false,width:document.querySelector('video').videoWidth,status:document.querySelector('.face-status').textContent})")
                    print('PHYSICAL_CAMERA_PROBE',details,flush=True)
                else:
                    time.sleep(.4)
                    if case=='attendance':
                        assert evaluate("!document.querySelector('[data-punch=in]').disabled")
                        evaluate("document.querySelector('[data-punch=in]').click()");time.sleep(.4)
                        assert evaluate("document.querySelector('[data-punch=in]').disabled&&!document.querySelector('[data-punch=out]').disabled")
                        evaluate("document.querySelector('[data-punch=out]').click()");time.sleep(.4)
                        assert evaluate("document.querySelector('[data-punch=in]').disabled&&document.querySelector('[data-punch=out]').disabled")
                    elif case=='simulation':
                        evaluate("document.querySelector('[data-sim-action=in]').click()");time.sleep(.4)
                        evaluate("document.querySelector('[data-sim-action=out]').click()");time.sleep(.4)
                        assert evaluate("document.querySelector('[data-sim-result]').textContent.includes('8')")
                        assert evaluate("qa.requests.every(x=>x.url!=='/verify')")
                    else:assert evaluate("document.querySelector('[data-punch=in]').disabled&&document.querySelector('[data-punch=out]').disabled")
                    if case=='liveness25':assert evaluate("qa.requests.find(x=>x.url==='/self').frames===25")
                    assert evaluate('qa.cameraCalls')>=1,case
                    assert evaluate('qa.geoCalls')==0,case
                    assert evaluate("document.querySelector('[data-recognize]').disabled") is False,case
                    print('BROWSER_MOCK_CASE PASS',case,flush=True)
                evaluate("document.querySelector('[data-stop]').click()")
            print('Browser regression complete; mocked identity results do not establish real recognition.',flush=True)
        finally:
            if ws:
                try:call('Browser.close')
                except Exception:pass
                ws.close()
            try:process.wait(timeout=5)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
            server.shutdown();server.server_close()


if __name__=='__main__':main()
