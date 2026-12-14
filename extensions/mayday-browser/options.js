const $ = id => document.getElementById(id)
chrome.storage.local.get(['backend', 'token', 'blocklist']).then(s => {
  if (s.backend) $('backend').value = s.backend
  if (s.token) $('token').value = s.token
  $('block').value = (s.blocklist || []).join('\n')
})
$('save').onclick = async () => {
  await chrome.storage.local.set({
    backend: $('backend').value.trim().replace(/\/$/, ''),
    token: $('token').value.trim(),
    blocklist: $('block').value.split('\n').map(x => x.trim()).filter(Boolean),
  })
  $('msg').textContent = 'Saved'
}
