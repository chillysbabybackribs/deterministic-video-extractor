const statusEl = document.getElementById('status')
const dotEl = document.getElementById('dot')

chrome.tabs.query({ active: true, currentWindow: true }, ([tab]) => {
  const url = tab?.url || ''
  if (/^https:\/\/(www\.)?youtube\.com\/watch\?/.test(url)) {
    dotEl.classList.add('active')
    statusEl.textContent = 'Active on this YouTube watch page.'
    return
  }
  statusEl.textContent = 'Open a YouTube video page to collect evidence.'
})
