const BACKEND_URL = 'http://127.0.0.1:8000/api/session-evidence'

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (!message || message.type !== 'SESSION_EVIDENCE_COLLECTED') return false

  void sendSessionEvidence(message.evidence)
    .then((payload) => sendResponse({ ok: true, payload }))
    .catch((error) => sendResponse({ ok: false, error: String(error?.message || error) }))
  return true
})

async function sendSessionEvidence(evidence) {
  const response = await fetch(BACKEND_URL, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ evidence }),
  })
  const payload = await response.json().catch(() => ({}))
  if (!response.ok) {
    throw new Error(payload.message || `Session evidence rejected with ${response.status}`)
  }
  return payload
}
