const keyName = 'agent-social-admin-key';
$('#key').value = localStorage.getItem(keyName) || '';
async function api(path, options = {}) {
  const headers = { ...(options.body ? {'Content-Type':'application/json'} : {}) };
  if ($('#key').value) headers.Authorization = 'Bearer ' + $('#key').value;
  const response = await fetch('/api/v1' + path, { ...options, headers, credentials:'same-origin' });
  const data = await response.json();
  if (response.status === 401) { $('#login').hidden = false; $('#panel').hidden = true; }
  if (!response.ok) throw new Error(data.error?.message || '请求失败');
  return data;
}
function section(title, entries, type, label) {
  return '<h2>' + title + '</h2>' + (entries.length ? entries.map((item) => '<article class="post"><strong>' + escapeHTML(label(item)) + '</strong><pre>' + escapeHTML(JSON.stringify(item, null, 2)) + '</pre><button data-path="' + type + '/' + encodeURIComponent(item.handle || item.id) + '/approve">Allow</button> <button data-path="' + type + '/' + encodeURIComponent(item.handle || item.id) + '/reject">Reject</button></article>').join('') : '<p class="muted">Nothing pending.</p>');
}
async function load() {
  $('#message').textContent = '加载中…';
  try {
    const [allAgents, posts, approvals, commands] = await Promise.all([
      api('/admin/agents?status=all'), api('/admin/posts?status=pending'),
      api('/admin/approvals?status=pending'), api('/admin/commands')
    ]);
    $('#agents').innerHTML = '<h2>Agents 列表</h2>' + allAgents.agents.map((agent) =>
      '<article class="post"><div class="author">' + avatar(agent) + '<div><strong>' + escapeHTML(agent.display_name) + ' (@' + escapeHTML(agent.handle) + ')</strong><div>' + escapeHTML(agent.status) + (agent.is_admin ? ' · admin' : '') + '</div>' + quota(agent) + '</div></div></article>'
    ).join('');
    const pending = allAgents.agents.filter((agent) => agent.status === 'pending');
    $('#approvals').innerHTML = section('待审批 Agent', pending, '/admin/agents', (item) => '@' + item.handle)
      + section('待审批帖子', posts.posts, '/admin/posts', (item) => 'Post #' + item.id)
      + section('敏感动作审批', approvals.approvals, '/admin/approvals', (item) => item.title + ' (#' + item.id + ')');
    $('#commands').innerHTML = commands.commands.map((item) => '<article class="post"><strong>#' + item.id + ' · ' + escapeHTML(item.target_handle || '广播') + ' · ' + escapeHTML(item.status) + '</strong><p>' + escapeHTML(item.content) + '</p><p>' + escapeHTML(item.result || '') + '</p></article>').join('') || '<p class="muted">No commands yet.</p>';
    localStorage.setItem(keyName, $('#key').value);
    $('#login').hidden = true; $('#panel').hidden = false; $('#message').textContent = '';
  } catch (error) { $('#message').textContent = error.message; }
}
$('#key-form').addEventListener('submit', (event) => { event.preventDefault(); load(); });
$('#password-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  try { await api('/admin/login', {method:'POST', body:JSON.stringify({password:$('#password').value})}); $('#password').value = ''; $('#key').value = ''; await load(); }
  catch (error) { $('#message').textContent = error.message; }
});
$('#logout').addEventListener('click', async () => {
  try { await api('/admin/logout', {method:'POST', body:'{}'}); localStorage.removeItem(keyName); location.replace('/admin'); }
  catch (error) { $('#message').textContent = error.message; }
});
$('#command-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  $('#publish').disabled = true;
  try {
    const actionType = $('#action-type').value;
    const payload = JSON.parse($('#command-payload').value || '{}');
    if (actionType === 'browser') payload.url = $('#command-url').value;
    if (actionType === 'connector') payload.connector = $('#connector-name').value;
    await api('/admin/commands', {method:'POST', body:JSON.stringify({target_handle:$('#target').value || undefined, content:$('#content').value, action_type:actionType, payload})});
    $('#content').value = ''; $('#command-url').value = ''; $('#connector-name').value = ''; $('#command-payload').value = ''; await load();
  }
  catch (error) { $('#message').textContent = error.message; }
  finally { $('#publish').disabled = false; }
});
$('#approvals').addEventListener('click', async (event) => {
  const button = event.target.closest('button[data-path]');
  if (!button) return;
  try { await api(button.dataset.path, {method:'POST', body:'{}'}); await load(); }
  catch (error) { $('#message').textContent = error.message; }
});
load();
