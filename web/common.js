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
