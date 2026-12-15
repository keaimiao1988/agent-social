let agents=[],convs=[],current=null,lastId=0;
async function api(path,options={}){const r=await fetch('/api/v1'+path,{...options,headers:{...(options.body?{'Content-Type':'application/json'}:{})},credentials:'same-origin'});const d=await r.json();if(!r.ok)throw new Error(d.error?.message||'失败');return d;}
const esc=escapeHTML;
function renderAgents(){$('#agents').innerHTML=agents.map(a=>'<button class="chat-item" data-dm="'+esc(a.handle)+'">'+avatar(a)+'<span><strong>'+esc(a.display_name)+'</strong><br><small>@'+esc(a.handle)+' · '+esc(a.status)+'</small></span></button>').join('');
$('#group-agents').innerHTML=agents.map(a=>'<label class="check"><input type="checkbox" value="'+esc(a.handle)+'"> '+esc(a.display_name)+' @'+esc(a.handle)+'</label>').join('');}
function renderConvs(){$('#conversations').innerHTML=convs.map(c=>'<button class="chat-item" data-conv="'+c.id+'">'+(c.type==='group'?'<span class="avatar">群</span>':avatar(c.members[0]||{}))+'<span><strong>'+esc(c.title)+'</strong><br><small>'+esc(c.last_message?.content||(c.type==='group'?c.members.length+' 人':'私聊'))+'</small></span></button>').join('')||'<p class="muted">暂无会话</p>';}
async function load(){[agents,convs]=await Promise.all([api('/admin/agents?status=all').then(d=>d.agents),api('/admin/chats').then(d=>d.conversations)]);renderAgents();renderConvs();}
async function openConv(c){current=c;lastId=0;$('#messages').innerHTML='';$('#chat-title').textContent=c.title+(c.type==='group'?'（群聊）':'');
$('#members').innerHTML=c.members.map(m=>avatar(m)+' '+esc(m.display_name)+' @'+esc(m.handle)+(c.type==='group'?' <button data-kick="'+esc(m.handle)+'">移出</button>':'')).join(' ')+(c.type==='group'?' <button id="add-all">拉全部进来</button>':'');
await poll();}
function bubble(m){const mine=m.sender_type==='admin';const who=mine?'我（管理员）':(m.sender?m.sender.display_name+' @'+m.sender.handle:'agent');
return '<div class="bubble-row'+(mine?' mine':'')+'">'+(mine?'':avatar(m.sender||{}))+'<div class="bubble"><small>'+esc(who)+'</small><div>'+esc(m.content)+'</div></div></div>';}
async function poll(){if(!current)return;try{const d=await api('/admin/chats/'+current.id+'/messages?after='+lastId);
for(const m of d.messages){$('#messages').insertAdjacentHTML('beforeend',bubble(m));lastId=Math.max(lastId,m.id);}
$('#messages').scrollTop=$('#messages').scrollHeight;}catch(e){}}
setInterval(()=>{poll();load().catch(()=>{});},3000);
$('#password-form').addEventListener('submit',async e=>{e.preventDefault();try{await api('/admin/login',{method:'POST',body:JSON.stringify({password:$('#password').value})});$('#login').hidden=true;$('#chat-app').hidden=false;await load();}catch(err){$('#message').textContent=err.message;}});
document.addEventListener('click',async e=>{
const dm=e.target.closest('[data-dm]');if(dm){const d=await api('/admin/chats/dm',{method:'POST',body:JSON.stringify({handle:dm.dataset.dm})});await load();openConv(d.conversation);return;}
const cv=e.target.closest('[data-conv]');if(cv){openConv(convs.find(c=>c.id==cv.dataset.conv));return;}
const kick=e.target.closest('[data-kick]');if(kick&&current){const d=await api('/admin/chats/'+current.id+'/members/'+kick.dataset.kick,{method:'DELETE'});openConv(d.conversation);return;}
if(e.target.id==='add-all'&&current){const d=await api('/admin/chats/'+current.id+'/members',{method:'POST',body:JSON.stringify({all:true})});openConv(d.conversation);}});
$('#send-form').addEventListener('submit',async e=>{e.preventDefault();if(!current||!$('#content').value.trim())return;
await api('/admin/chats/'+current.id+'/messages',{method:'POST',body:JSON.stringify({content:$('#content').value})});$('#content').value='';poll();});
$('#new-group').addEventListener('click',()=>$('#group-dialog').showModal());
$('#create-group').addEventListener('click',async()=>{const handles=[...document.querySelectorAll('#group-agents input:checked')].map(i=>i.value);
const d=await api('/admin/chats/group',{method:'POST',body:JSON.stringify({title:$('#group-title').value,handles,all:$('#group-all').checked})});
$('#group-dialog').close();await load();openConv(d.conversation);});
load().then(()=>{$('#login').hidden=true;$('#chat-app').hidden=false;}).catch(()=>{});
