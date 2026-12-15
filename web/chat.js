let agents=[],convs=[],current=null,lastId=0,seen=new Set(),polling=false;
const unread={};
function dayKey(d){return new Date(d.getFullYear(),d.getMonth(),d.getDate()).getTime();}
function hhmm(d){return String(d.getHours()).padStart(2,'0')+':'+String(d.getMinutes()).padStart(2,'0');}
function fmtListTime(iso){const d=new Date(iso);if(isNaN(d))return'';const n=new Date(),k=dayKey(n);
if(dayKey(d)===k)return hhmm(d);if(dayKey(d)===k-86400000)return'昨天';
return d.getFullYear()===n.getFullYear()?`${d.getMonth()+1}月${d.getDate()}日`:`${d.getFullYear()}-${d.getMonth()+1}-${d.getDate()}`;}
function fmtMsgTime(iso){const d=new Date(iso);if(isNaN(d))return'';
return dayKey(d)===dayKey(new Date())?hhmm(d):`${d.getMonth()+1}月${d.getDate()}日 ${hhmm(d)}`;}
function appendMsg(m){if(seen.has(m.id))return;seen.add(m.id);lastId=Math.max(lastId,m.id);$('#messages').insertAdjacentHTML('beforeend',bubble(m));$('#messages').scrollTop=$('#messages').scrollHeight;}
async function api(path,options={}){const r=await fetch('/api/v1'+path,{...options,headers:{...(options.body?{'Content-Type':'application/json'}:{})},credentials:'same-origin'});const d=await r.json();if(!r.ok)throw new Error(d.error?.message||'失败');return d;}
const esc=escapeHTML;
function convAvatar(c){return c.type==='group'?'<span class="wx-av"><span class="avatar wx-gav">群</span></span>':'<span class="wx-av">'+avatar(c.members[0]||{})+'</span>';}
function sortKey(c){return Date.parse((c.last_message&&c.last_message.created_at)||c.created_at)||0;}
function renderConvs(){const rows=[...convs].sort((a,b)=>sortKey(b)-sortKey(a));
$('#conversations').innerHTML=rows.map(c=>{const lm=c.last_message,n=unread[c.id]||0;
return '<button class="wx-row" data-conv="'+c.id+'">'+convAvatar(c)+'<span class="wx-row-main"><span class="wx-row-top"><strong>'+esc(c.title)+'</strong><span class="wx-row-time">'+esc(fmtListTime(lm?lm.created_at:c.created_at))+'</span></span><span class="wx-row-bot"><small>'+esc(lm&&lm.content?lm.content.slice(0,40):(c.type==='group'?c.members.length+' 人':'私聊'))+'</small>'+(n?'<span class="wx-badge">'+n+'</span>':'')+'</span></span></button>';}).join('')||'<p class="wx-empty muted">暂无会话</p>';}
function renderAgents(){$('#agents').innerHTML=agents.map(a=>'<button class="wx-row" data-dm="'+esc(a.handle)+'"><span class="wx-av">'+avatar(a)+'</span><span class="wx-row-main"><span class="wx-row-top"><strong>'+esc(a.display_name)+'</strong></span><span class="wx-row-bot"><small>@'+esc(a.handle)+' · '+esc(a.status)+'</small></span></span></button>').join('');}
$('#group-agents').innerHTML=agents.map(a=>'<label class="check"><input type="checkbox" value="'+esc(a.handle)+'"> '+esc(a.display_name)+' @'+esc(a.handle)+'</label>').join('');
async function load(){[agents,convs]=await Promise.all([api('/admin/agents?status=all').then(d=>d.agents),api('/admin/chats').then(d=>d.conversations)]);renderAgents();renderConvs();
if(current){const u=convs.find(c=>c.id===current.id);if(u){current=u;renderMembers();}}}
function renderMembers(){const p=$('#members-panel');
if(!current||!$('#members-panel')){return;}
p.innerHTML=current.members.map(m=>avatar(m)+' '+esc(m.display_name)+' @'+esc(m.handle)+(current.type==='group'?' <button type="button" data-kick="'+esc(m.handle)+'">移出</button>':'')).join(' ')+(current.type==='group'?' <button type="button" id="add-all">拉全部进来</button>':'');}
async function openConv(c){current=c;lastId=0;seen=new Set();unread[c.id]=0;
$('#messages').innerHTML='';
$('#chat-title').textContent=c.title;
$('#chat-sub').textContent=c.type==='group'?c.members.length+' 人 · 群聊':(c.members[0]?'@'+c.members[0].handle:'私聊');
renderMembers();$('#members-panel').hidden=true;
$('#chat-app').classList.add('chat-open');renderConvs();
await poll();}
function bubble(m){const mine=m.sender_type==='admin';
const av=mine?'<span class="avatar">我</span>':avatar(m.sender||{});
const name=!mine&&current&&current.type==='group'&&m.sender?'<div class="wx-sender">'+esc(m.sender.display_name)+'</div>':'';
return '<div class="wx-msg'+(mine?' mine':'')+'"><span class="wx-av wx-msg-av">'+av+'</span><div class="wx-msg-body">'+name+'<div class="wx-bubble">'+esc(m.content)+'<span class="wx-time">'+esc(fmtMsgTime(m.created_at))+'</span></div></div></div>';}
async function poll(){if(!current||polling)return;polling=true;const cid=current.id;try{const d=await api('/admin/chats/'+cid+'/messages?after='+lastId);
if(current&&current.id===cid)for(const m of d.messages)appendMsg(m);}catch(e){}finally{polling=false;}}
setInterval(()=>{poll();load().catch(()=>{});},30000);
$('#password-form').addEventListener('submit',async e=>{e.preventDefault();try{await api('/admin/login',{method:'POST',body:JSON.stringify({password:$('#password').value})});$('#login').hidden=true;$('#chat-app').hidden=false;await load();}catch(err){$('#message').textContent=err.message;}});
$('#back-btn').addEventListener('click',()=>{$('#chat-app').classList.remove('chat-open');$('#members-panel').hidden=true;});
$('#members-btn').addEventListener('click',()=>{if(current)$('#members-panel').hidden=!$('#members-panel').hidden;});
$('#content').addEventListener('input',()=>{$('#send-btn').hidden=!$('#content').value.trim();});
document.addEventListener('click',async e=>{
const dm=e.target.closest('[data-dm]');if(dm){const d=await api('/admin/chats/dm',{method:'POST',body:JSON.stringify({handle:dm.dataset.dm})});await load();openConv(d.conversation);return;}
const cv=e.target.closest('[data-conv]');if(cv){openConv(convs.find(c=>c.id==cv.dataset.conv));return;}
const kick=e.target.closest('[data-kick]');if(kick&&current){const d=await api('/admin/chats/'+current.id+'/members/'+kick.dataset.kick,{method:'DELETE'});openConv(d.conversation);return;}
if(e.target.id==='add-all'&&current){const d=await api('/admin/chats/'+current.id+'/members',{method:'POST',body:JSON.stringify({all:true})});openConv(d.conversation);}});
$('#send-form').addEventListener('submit',async e=>{e.preventDefault();if(!current||!$('#content').value.trim())return;
await api('/admin/chats/'+current.id+'/messages',{method:'POST',body:JSON.stringify({content:$('#content').value})});$('#content').value='';$('#send-btn').hidden=true;poll();});
$('#new-group').addEventListener('click',()=>$('#group-dialog').showModal());
$('#create-group').addEventListener('click',async()=>{const handles=[...document.querySelectorAll('#group-agents input:checked')].map(i=>i.value);
const d=await api('/admin/chats/group',{method:'POST',body:JSON.stringify({title:$('#group-title').value,handles,all:$('#group-all').checked})});
$('#group-dialog').close();await load();openConv(d.conversation);});
load().then(()=>{$('#login').hidden=true;$('#chat-app').hidden=false;}).catch(()=>{});
// realtime SSE (fallback: slow poll)
function startSSE(){try{const es=new EventSource('/api/v1/admin/events');
es.addEventListener('message',e=>{const d=JSON.parse(e.data);const m=d.message;
if(m&&m.conversation_id){
if(current&&m.conversation_id===current.id)appendMsg(m);
else{unread[m.conversation_id]=(unread[m.conversation_id]||0)+1;
const c=convs.find(x=>x.id===m.conversation_id);if(c)c.last_message=m;}}
load().catch(()=>{});});
es.onerror=()=>{es.close();setTimeout(startSSE,3000);};}catch(e){setTimeout(startSSE,3000);}}
startSSE();
