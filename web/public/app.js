'use strict';
const $ = selector => document.querySelector(selector);
const paths = {
  play: '<path fill="currentColor" d="M6 4l13 8L6 20z"/>',
  download: '<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>',
  database: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0"/>',
  network: '<rect x="2" y="15" width="6" height="6" rx="1"/><rect x="16" y="15" width="6" height="6" rx="1"/><rect x="9" y="2" width="6" height="6" rx="1"/><path d="M12 8v3H5v4m7-4h7v4"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.3"/>',
  checkout:'<path d="M2 3h3l3 12h11l3-9H6"/><circle cx="10" cy="20" r="1"/><circle cx="18" cy="20" r="1"/>',
  migration:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M10 9v11"/>',
  reader:'<circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/>',
  guard:'<path d="m12 2 8 3v6q0 7-8 11-8-4-8-11V5zM8 11l3 3 5-5"/>',
  fork:'<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="5" r="2"/><path d="M6 7v10M6 16c1-7 12-1 12-9"/>',
  close:'<path d="M5 5l14 14M19 5 5 19"/>',
  stop:'<circle cx="12" cy="12" r="9"/><path d="m6 6 12 12"/>',
  cancel:'<rect x="3" y="3" width="18" height="18" rx="4"/><path d="M8 12h8"/>',
  external:'<path d="M6 18 18 6m-10 0h10v10"/>',
  terminal:'<path d="m4 6 6 6-6 6m9 0h7"/>',
};
const icon = name => '<i aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'+paths[name]+'</svg></i>';
document.querySelectorAll('[data-icon]').forEach(el => {el.outerHTML=icon(el.dataset.icon)});
const esc = value => String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const branches = [
 ['disk-only','Disk-only boot','database'], ['guarded','Guarded fork','guard'], ['ordinary','Ordinary fork','fork'],
 ['terminate-checkout','Terminate checkout','stop'], ['cancel-migration','Cancel migration','cancel']
];
const names = Object.fromEntries(branches.map(([key,title])=>[key,title]));
const descriptions = {
  checkout:'Checkout holds a table lock while it works on order 1. This lock allows ordinary reads.',
  migration:'ALTER TABLE needs exclusive access to orders. It waits for the checkout transaction to finish.',
  reader:'The read of order 2 queues behind the waiting migration, even though checkout locked order 1.'
};
let state, view, previous=false, point='b', selected=null, connected=false, submitting=false;
let offset=0, rateLimit=0, lastKey='', graphKey='', lastSnapshot=0;
const now=()=>Date.now()/1000+offset;
const eventOf = kind => view?.events.find(e=>e.kind===kind);
const label = (v,cls='') => '<span class="tag '+cls+'">'+esc(v)+'</span>';
const ms = v => v==null?'—':v>=10000?(v/1000).toFixed(2)+' s':v.toFixed(1)+' ms';
function graphData() {
  const ordinary=view?.report?.branches[2];
  return {a:ordinary?.source_graph || eventOf('captured-a')?.data.graph,
          b:ordinary?.outage_graph || eventOf('blocked')?.data.outage_graph};
}
function drawGraph(){
  const data=graphData();
  $('#a').disabled=!data.a;$('#b').disabled=!data.b;
  for(const p of ['a','b'])$('#'+p).setAttribute('aria-pressed',String(p===point&&!!data[p]));
  const rows=data[point]||[];
  const key=JSON.stringify([point,rows]);
  if(key!==graphKey){
    graphKey=key;
    const ordered=['checkout','migration','reader'].map(name=>rows.find(r=>r.application_name==='forklab-'+name)).filter(Boolean);
    $('#graph').innerHTML=ordered.map((row,i)=>{
      const name=row.application_name.slice(8);
      const prev=ordered[i-1];
      const edge=prev&&row.blockers.includes(prev.pid)?'<div class="edge">waits for</div>':'';
      return edge+'<button class="node '+esc(name)+'" data-session="'+esc(name)+'">'+
        '<span class="between"><span class="name">'+icon(name)+esc(name[0].toUpperCase()+name.slice(1))+'</span><span class="pid">PID '+esc(row.pid)+'</span></span>'+
        '<span class="mode">'+esc(row.mode)+'</span><span class="status">'+
        (row.granted?'Granted':'Waiting on PID '+esc(row.blockers.join(', ')))+'</span></button>';
    }).join('') || '<p class="empty">'+(state.run?'Waiting for the first lock observation…':'The first run will populate this graph.')+'</p>';
    document.querySelectorAll('.node').forEach(button=>button.onclick=()=>{
      selected=selected===button.dataset.session?null:button.dataset.session;drawGraph();
    });
  }
  document.querySelectorAll('.node').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.session===selected)));
  $('#explain').textContent=selected?descriptions[selected]:!rows.length?'The graph shows PostgreSQL locks measured inside the VM.':
    point==='a'?'Checkout is active. No migration has started, and no session is waiting.':
    'Two sessions are waiting. PostgreSQL confirms the chain with pg_blocking_pids(). Select a session to inspect it.';
  if(selected){
    const statement=document.createElement('code');
    statement.textContent={
      checkout:'SELECT * FROM orders WHERE id = 1 FOR UPDATE;',
      reader:'SELECT * FROM orders WHERE id = 2;',
      migration:$('.sql').textContent
    }[selected];
    $('#explain').append(statement);
  }
}
for(const p of ['a','b'])$('#'+p).onclick=()=>{point=p;selected=null;drawGraph()};
function drawTable(recovery){
  const body=recovery?$('#recoveries'):$('#strategies');
  const headers=[...body.closest('table').querySelectorAll('thead th')].map(th=>th.textContent);
  const completed=view?.report;
  const rows=completed?(recovery?completed.stage2_branches:completed.branches):
      (view?.events||[]).filter(e=>['migration','recovery','blocked'].includes(e.kind)).map(e=>e.data);
  const started=(view?.events||[]).filter(e=>e.kind==='starting').map(e=>e.data.name);
  body.innerHTML=branches.slice(recovery?3:0,recovery?5:3).map(([key,title,symbol])=>{
    const row=rows.find(b=>b.name===key),result=row?.result;
    const waiting=row?.outage_graph?.filter(l=>!l.granted).length;
    const lock=row?(row.lock_graph_preserved?'Preserved':row.fork_graph.length?'Changed':'Lost'):'—';
    const pending=started.includes(key)?label('Running'):'—';
    const reader=result?.reader??(waiting?'BLOCKED':null);
    const status=result?.status??(waiting?'BLOCKED':null);
    const migration=status?label({APPLIED:'Applied',DEFERRED:'Deferred',BLOCKED:'Blocked'}[status]||status,
      {APPLIED:'good',DEFERRED:'warn',BLOCKED:'bad'}[status]||''):pending;
    const cells=recovery?[lock, result?result.checkout_status==='preserved'?label('Preserved','good'):label('Aborted','bad'):'—',
      result?.blocked_sessions??'—',ms(result?.recovery_time_ms),result?label(result.status==='RECOVERED'?'Recovered':result.status,result.status==='RECOVERED'?'good':'bad'):pending]:
      [lock,migration,reader?reader==='OK'?'OK':label('Blocked','bad'):'—',result?.blocked_sessions??waiting??'—',
        ms(result?.duration_ms),'<code>'+esc(result?.sqlstate||'—')+'</code>'];
    return '<tr><th scope="row">'+icon(symbol)+title+'</th>'+cells.map((c,i)=>
      '<td data-label="'+headers[i+1]+'" class="'+(i===(recovery?3:4)?'num':'')+'">'+c+'</td>').join('')+'</tr>';
  }).join('');
}
function describe(event){
  const d=event.data;
  switch(event.kind){
    case 'captured-a':return 'Captured Point A · '+d.point;
    case 'captured-b':return 'Captured Point B · '+d.point;
    case 'starting':return 'Starting '+names[d.name].toLowerCase();
    case 'migration':return names[d.name]+' · '+d.result.status+' in '+ms(d.result.duration_ms);
    case 'blocked':return 'Confirmed reader → migration → checkout blocking chain';
    case 'recovery':return names[d.name]+' · '+d.result.status+' in '+ms(d.result.recovery_time_ms);
    case 'observing':return 'Waiting for the original migration to time out';
    case 'cleanup':return 'Removing experiment machines and capture points';
    default:return 'Preparing the experiment';
  }
}
function draw(){
  const next=previous?state.latest:state.run||state.latest;
  const changed=next?.id!==view?.id;
  const before=!!eventOf('blocked');
  view=next;
  if(changed||!before&&eventOf('blocked')){point=graphData().b?'b':'a';selected=null}
  const live=state.run;
  $('#live').hidden=!live;
  if(live){
    const event=live.events.at(-1);
    $('#activity').textContent=event?describe(event):live.claimed?'Preparing checkout on the source VM':'Requesting an experiment';
    $('#activityDetail').textContent=event?.kind==='observing'?'Both recovery forks have reported. The ordinary fork has a 60-second timeout.':'One shared run · Anyone on this page can follow along.';
    $('#switch').hidden=!state.latest;
    $('#switch').textContent=previous?'Back to live run':'View previous result';
  }
  $('#snapshot').textContent=view?.report?'Latest verified run':live?'Live observations':'No completed runs';
  $('#stamp').textContent=view?'#'+view.id.slice(0,8)+'  ·  '+new Date(view.started*1000).toLocaleString('en-GB',{
    timeZone:'UTC',day:'numeric',month:'short',hour:'2-digit',minute:'2-digit',second:'2-digit'
  })+' UTC':'';
  $('#column').textContent=view?.report?.column||eventOf('captured-a')?.data.column||state.latest?.report.column||'priority_shipping';
  $('#download').disabled=!view?.report;
  drawGraph();drawTable(false);drawTable(true);
  const entries=(view?.events||[]).map(e=>[e.elapsed,describe(e)]);
  if(view?.report)entries.push([view.finished-view.started,'Verified report saved · Cleanup complete']);
  $('#timeline').innerHTML=entries.map(([time,msg])=>'<li><span>+'+time.toFixed(2)+' s</span>'+esc(msg)+'</li>').join('');
  $('#logMeta').textContent=view?.report?'Cleanup complete':live?'Live':'';
}
function tick(){
  if(!state)return;
  const run=state.run,seconds=Math.max(0,Math.ceil(Math.max(rateLimit,state.availableAt)-now()));
  const online=connected&&state.online;
  $('#health').classList.toggle('on',online);
  $('#health').textContent=!connected?'Reconnecting':!online?'Runner offline':run?'Running':'Runner online';
  $('#run').disabled=!!(submitting||run||!online||seconds);
  $('#run span').textContent=submitting?'Starting…':run?'Experiment running':!online?'Runner unavailable':seconds?'Run again in '+seconds+'s':'Run live experiment';
  $('#estimate').textContent=run?'Shared live session':'About 70 seconds · 6 VMs';
  if(run){
    const elapsed=Math.max(0,now()-run.started);
    $('#timer').textContent=Math.floor(elapsed/60)+':'+String(Math.floor(elapsed%60)).padStart(2,'0');
    const blocked=run.events.find(e=>e.kind==='blocked');
    if(blocked)$('progress').value=Math.min(60,Math.max(0,elapsed-blocked.elapsed));
    else $('progress').removeAttribute('value');
  }
  const msg=rateLimit>now()?'Too many starts from this connection. Please wait a minute and try again.':
    !connected?'Connection interrupted. Reconnecting to the live feed…':
    state.issue||(!online?'Waiting for the experiment worker. You can still inspect the last verified run.':'');
  $('#alert').hidden=!msg;$('#alert').textContent=msg;
}
function update(data){
  if(data.now<lastSnapshot)return;
  lastSnapshot=data.now;state=data;connected=true;offset=state.now-Date.now()/1000;
  if(!state.run)previous=false;
  const key=[state.latest?.id,state.run?.id,state.run?.claimed,state.run?.events.length,previous].join('/');
  if(key!==lastKey){lastKey=key;draw()}
  tick();
}
$('#switch').onclick=()=>{previous=!previous;update(state)};
$('#download').onclick=()=>{
  const a=document.createElement('a');
  a.href=URL.createObjectURL(new Blob([JSON.stringify(view.report,null,2)],{type:'application/json'}));
  a.download='forklab-'+view.id+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),3000);
};
$('#help').onclick=()=>$('#guide').showModal();
$('#close').onclick=()=>$('#guide').close();
$('#run').onclick=async()=>{
  submitting=true;previous=false;tick();
  try{
    const response=await fetch('/api/run',{method:'POST',headers:{'X-ForkLab':'run'}});
    if(response.headers.get('Content-Type')?.includes('application/json'))update(await response.json());
    else if(response.status===429)rateLimit=now()+60;
    else throw Error('Run rejected');
  }catch{refresh()}
  finally{submitting=false;tick()}
};
async function refresh(){
  try{
    const response=await fetch('/api/state');
    if(!response.ok)throw Error('Offline');
    update(await response.json());
  }catch{connected=false;tick()}
}
const feed=new EventSource('/api/events');
feed.onmessage=event=>update(JSON.parse(event.data));
feed.onerror=()=>{connected=false;tick();refresh()};
setInterval(tick,500);
setInterval(()=>{if(feed.readyState!==EventSource.OPEN)refresh()},5000);
refresh();
$('#openlog').onclick=()=>{$('#log').open=true};
