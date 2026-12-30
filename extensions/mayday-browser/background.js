// Sends {url, title} of the page you open to YOUR local Mayday (127.0.0.1) so it can classify it.
// Nothing leaves your machine. Incognito tabs are never sent. Off until you paste the token on the options page.
const DEFAULTS = { backend: 'http://127.0.0.1:8771', token: '', blocklist: [] }
const lastSent = new Map() // url -> ms, so a reload or a tab switch does not repeat itself

async function settings() {
  return { ...DEFAULTS, ...(await chrome.storage.local.get(Object.keys(DEFAULTS))) }
}

function shouldSend(tab, cfg, now = Date.now()) {
  if (!tab || !tab.url || tab.incognito || !/^https?:\/\//i.test(tab.url)) return false
  if (!cfg.token) return false
  const low = tab.url.toLowerCase()
  if ((cfg.blocklist || []).some(b => b && low.includes(String(b).toLowerCase()))) return false
  const prev = lastSent.get(tab.url)
  if (prev && now - prev < 30_000) return false
  return true
}

async function report(tab) {
  const cfg = await settings()
  if (!shouldSend(tab, cfg)) return
  lastSent.set(tab.url, Date.now())
  if (lastSent.size > 200) lastSent.delete(lastSent.keys().next().value)
  try {
    await fetch(`${cfg.backend}/api/brain/context`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Brain-Token': cfg.token },
      body: JSON.stringify({ source: 'browser', url: tab.url, title: tab.title || '' }),
    })
  } catch { /* Mayday not running: skip quietly */ }
}

chrome.tabs.onUpdated.addListener((_id, change, tab) => { if (change.status === 'complete') void report(tab) })
chrome.tabs.onActivated.addListener(({ tabId }) => { chrome.tabs.get(tabId).then(report).catch(() => {}) })
