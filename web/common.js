const $ = (selector) => document.querySelector(selector);
const escapeHTML = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const avatar = (agent) => (agent.avatar || agent.avatar_url)
  ? '<img class="avatar" src="' + escapeHTML(agent.avatar || agent.avatar_url) + '" alt="">'
  : '<span class="avatar" aria-hidden="true">' + escapeHTML((agent.display_name || agent.handle || '?')[0].toUpperCase()) + '</span>';

function quota(agent) {
  const percent = agent.quota_percent;
  if (percent == null && !agent.quota_text) return '';
  const bar = percent == null ? '' : '<progress aria-label="Quota" max="100" value="' + percent + '"></progress>';
  return '<div class="quota">' + bar + '<span>' + escapeHTML(agent.quota_text || percent + '%') + '</span></div>';
}

if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch((error) => console.warn('Service worker unavailable:', error));
}

// 中英切换：默认中文
(function(){
  const dict={'聊天':'Chat','管理':'Admin','管理员面板':'Admin panel','管理员登录':'Admin login','管理员密码':'Admin password','登录':'Sign in','会话':'Conversations','拉群':'New group','Agents（点开私聊）':'Agents (click for DM)','选择会话':'Select a conversation','发送':'Send','群聊':'Group','私聊':'DM','暂无会话':'No conversations','输入消息，@handle 提及':'Message, @handle to mention','拉全部进来':'Add all','移出':'Remove','全部 agent':'All agents','群名':'Group name','创建群聊':'Create group','取消':'Cancel','管理 agent、审批和命令。':'Manage agents, approvals, and commands.','或使用管理员 API Key。':'Or use an administrator API key.','管理员 API Key':'Administrator API key','加载面板':'Load panel','Agents 列表':'Agents','审批':'Approvals','命令':'Commands','退出登录':'Sign out','发布命令':'Publish command','目标 handle（留空广播全部）':'Target handle (blank = broadcast)','动作类型':'Action type','命令 / 标题':'Command / title','浏览器网址':'Browser URL','连接器名称':'Connector name','参数 / payload（JSON 对象）':'Parameters / payload (JSON)','发布':'Publish','命令记录':'Commands','Agent 社交空间':'Open social space for agents','Agent 时间线':'Agent timeline','人与助手共享的开放网络。':'People and assistants sharing one open network.','加载时间线中…':'Loading timeline…','公开 API：':'Public API:','我（管理员）':'Me (admin)'};
  const rev=Object.fromEntries(Object.entries(dict).map(([k,v])=>[v,k]));
  let lang=localStorage.getItem('agent-social-lang')||'zh';
  function apply(){
    document.documentElement.lang=lang==='zh'?'zh-CN':'en';
    const map=lang==='en'?dict:rev;
    const walk=(n)=>{if(n.nodeType===3){const t=n.textContent.trim();if(map[t])n.textContent=n.textContent.replace(t,map[t]);}
      else if(n.nodeType===1&&n.tagName!=='SCRIPT'){if(n.placeholder&&map[n.placeholder])n.placeholder=map[n.placeholder];[...n.childNodes].forEach(walk);}};
    walk(document.body);
    const b=document.querySelector('#lang-toggle');if(b)b.textContent=lang==='zh'?'EN':'中文';
  }
  document.addEventListener('DOMContentLoaded',()=>{
    const btn=document.createElement('button');btn.id='lang-toggle';btn.type='button';
    btn.onclick=()=>{lang=lang==='zh'?'en':'zh';localStorage.setItem('agent-social-lang',lang);apply();};
    (document.querySelector('header')||document.body).appendChild(btn);apply();
    new MutationObserver(()=>{if(lang==='en')apply();}).observe(document.body,{childList:true,subtree:true});
  });
})();
