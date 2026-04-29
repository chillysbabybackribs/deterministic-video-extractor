# Video Extraction Session Evidence Extension

Phase 3 proof extension for YouTube watch pages.

## What It Collects

The extension collects only visible YouTube watch-page evidence:

- video title
- channel name and channel URL
- visible view/date/duration text when available
- expanded visible description text
- visible description links
- capability flags such as whether transcript or description controls are visible

It sends sanitized evidence to the local FastAPI backend at:

`http://127.0.0.1:8000/api/session-evidence`

## What It Does Not Collect

It does not collect cookies, auth headers, request bodies, localStorage,
sessionStorage, raw DOM, full HTML, browser history, Google account email,
profile name, or avatar.

## Loading Locally

1. Open Chromium/Chrome extension settings.
2. Enable developer mode.
3. Choose "Load unpacked".
4. Select this `extension/` directory.
5. Visit a YouTube watch page while the FastAPI backend is running.
6. Click the extension toolbar button to confirm whether the current tab is supported.

The main React app and yt-dlp extraction flows are unchanged.
