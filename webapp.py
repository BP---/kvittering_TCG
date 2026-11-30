"""
TCG Receipt Generator - Web Server

FastAPI server intended to run on a Raspberry Pi on a closed local network.
Laptops connected via ethernet can open the Pi's IP in a browser to:
  - print arbitrary text on the thermal printer
  - trigger the TCG receipt flow (random person + photo + print + DB record)
  - toggle a live camera preview

The Pi's own screen runs a browser in kiosk mode on /screen (see kiosk.sh),
which shows the camera preview and what the printer is doing.

Usage:
    uvicorn webapp:app --host 0.0.0.0 --port 80
    # or simply:
    python webapp.py
"""

import subprocess
import time
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

import receipt_core
from camera_manager import camera
from screen_state import screen


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    camera.shutdown()


app = FastAPI(title="TCG Receipt Generator", lifespan=lifespan)


class PrintTextRequest(BaseModel):
    text: str


class ReceiptRequest(BaseModel):
    testing: bool = False
    # Browser's local time as ISO 8601 with UTC offset, e.g.
    # "2026-11-30T14:05:12+01:00". The Pi has no internet, so its clock
    # can't be trusted; the receipt uses this instead when provided.
    client_time: Optional[datetime] = None


class PreviewRequest(BaseModel):
    enabled: bool


INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TCG Receipt Generator</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body {
    font-family: system-ui, sans-serif;
    background: #1a1a2e;
    color: #eee;
    margin: 0;
    min-height: 100vh;
    display: flex;
    justify-content: center;
    align-items: flex-start;
    padding: 2rem 1rem;
  }
  .card {
    background: #16213e;
    border-radius: 12px;
    padding: 2rem;
    width: 100%;
    max-width: 480px;
    box-shadow: 0 4px 24px rgba(0,0,0,.4);
  }
  h1 { margin-top: 0; font-size: 1.4rem; text-align: center; }
  h2 { font-size: 1rem; margin: 1.5rem 0 .5rem; border-top: 1px solid #2a3b5e; padding-top: 1.5rem; }
  textarea {
    width: 100%;
    min-height: 110px;
    border-radius: 8px;
    border: 1px solid #2a3b5e;
    background: #0f1729;
    color: #eee;
    padding: .75rem;
    font-size: 1rem;
    resize: vertical;
  }
  button {
    width: 100%;
    margin-top: .75rem;
    padding: .9rem;
    font-size: 1.05rem;
    font-weight: 600;
    border: none;
    border-radius: 8px;
    cursor: pointer;
    color: #fff;
  }
  button:disabled { opacity: .5; cursor: wait; }
  #print-btn { background: #0f6e4f; }
  #print-btn:hover:not(:disabled) { background: #12835e; }
  #receipt-btn { background: #7b2cbf; }
  #receipt-btn:hover:not(:disabled) { background: #9143d6; }
  #preview-btn { background: #2a3b5e; }
  #preview-btn:hover:not(:disabled) { background: #344a75; }
  #preview-btn.on { background: #b5432f; }
  #preview-btn.on:hover:not(:disabled) { background: #cc5440; }
  #preview-img {
    display: none;
    width: 100%;
    margin-top: .75rem;
    border-radius: 8px;
    background: #000;
  }
  .hint { font-size: .85rem; color: #8a96b3; margin: .25rem 0 0; }
  #status {
    margin-top: 1.25rem;
    padding: .75rem;
    border-radius: 8px;
    text-align: center;
    min-height: 1.2em;
    white-space: pre-wrap;
  }
  #status.ok { background: #103b2a; color: #7be0b0; }
  #status.err { background: #3b1020; color: #ff8fa3; }
  #status.busy { background: #2a2a45; color: #b8b8e0; }
</style>
</head>
<body>
<div class="card">
  <h1>🖨️ TCG Receipt Generator</h1>

  <h2 style="border:none;padding-top:0;margin-top:0">Print text</h2>
  <textarea id="text-input" placeholder="Write something to print..."></textarea>
  <button id="print-btn">Print</button>

  <h2>Receipt TCG</h2>
  <button id="preview-btn">📷 Show camera preview</button>
  <p class="hint">Shows the camera on the Pi's screen so you can frame the photo first.</p>
  <img id="preview-img" alt="Camera preview">
  <button id="receipt-btn">🎴 Generate TCG Receipt</button>

  <div id="status"></div>
</div>

<script>
const statusEl = document.getElementById('status');
const printBtn = document.getElementById('print-btn');
const receiptBtn = document.getElementById('receipt-btn');
const textInput = document.getElementById('text-input');
const previewBtn = document.getElementById('preview-btn');
const previewImg = document.getElementById('preview-img');
let previewOn = false;

function setStatus(msg, cls) {
  statusEl.textContent = msg;
  statusEl.className = cls || '';
}

function setBusy(busy) {
  printBtn.disabled = busy;
  receiptBtn.disabled = busy;
}

// Local time as ISO 8601 with the browser's UTC offset, e.g. 2026-11-30T14:05:12+01:00
function localIsoString(d = new Date()) {
  const pad = n => String(n).padStart(2, '0');
  const offset = -d.getTimezoneOffset();
  const sign = offset >= 0 ? '+' : '-';
  const abs = Math.abs(offset);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}` +
         `T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}` +
         `${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
}

async function post(url, body) {
  setBusy(true);
  try {
    const res = await fetch(url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body || {})
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Request failed');
    return data;
  } finally {
    setBusy(false);
  }
}

printBtn.addEventListener('click', async () => {
  const text = textInput.value.trim();
  if (!text) { setStatus('Write some text first.', 'err'); return; }
  setStatus('Printing...', 'busy');
  try {
    await post('/api/print-text', {text});
    setStatus('Printed! ✓', 'ok');
    textInput.value = '';
  } catch (e) {
    setStatus('Error: ' + e.message, 'err');
  }
});

receiptBtn.addEventListener('click', async () => {
  setStatus('Generating receipt (taking photo + printing)...', 'busy');
  try {
    const data = await post('/api/receipt', {client_time: localIsoString()});
    setStatus(`Receipt printed! ✓\\n${data.name} (Rarity: ${data.rarity})`, 'ok');
  } catch (e) {
    setStatus('Error: ' + e.message, 'err');
  }
});

function renderPreview(on, available) {
  if (on !== previewOn) {
    previewOn = on;
    // Re-request the stream each time so it starts fresh
    if (on) { previewImg.src = '/api/camera/stream?t=' + Date.now(); previewImg.style.display = 'block'; }
    else { previewImg.removeAttribute('src'); previewImg.style.display = 'none'; }
  }
  previewBtn.classList.toggle('on', on);
  previewBtn.textContent = on ? '📷 Hide camera preview' : '📷 Show camera preview';
  if (available === false) {
    previewBtn.disabled = true;
    previewBtn.textContent = '📷 Camera not available';
  }
}

previewBtn.addEventListener('click', async () => {
  previewBtn.disabled = true;
  try {
    const res = await fetch('/api/camera/preview', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({enabled: !previewOn})
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Request failed');
    renderPreview(data.preview);
  } catch (e) {
    setStatus('Error: ' + e.message, 'err');
  } finally {
    previewBtn.disabled = false;
  }
});

// Keep the button in sync if someone else toggles the preview
async function refreshCamera() {
  try {
    const data = await (await fetch('/api/camera')).json();
    renderPreview(data.preview, data.available);
  } catch (e) { /* server unreachable; try again later */ }
}
refreshCamera();
setInterval(refreshCamera, 3000);
</script>
</body>
</html>"""


SCREEN_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TCG Screen</title>
<style>
  * { box-sizing: border-box; margin: 0; }
  html, body {
    width: 100%; height: 100%;
    overflow: hidden;
    background: #000;
    color: #eee;
    font-family: system-ui, sans-serif;
    cursor: none;
    user-select: none;
  }
  /* Fill the screen but never overflow it, whatever its size */
  #feed {
    position: fixed; inset: 0;
    width: 100vw; height: 100vh;
    object-fit: contain;
    display: none;
  }
  #overlay {
    position: fixed; inset: 0;
    display: flex; flex-direction: column;
    align-items: center; justify-content: center;
    text-align: center;
    padding: 4vmin;
  }
  #overlay.over-feed .panel { background: rgba(0,0,0,.65); }
  .panel {
    border-radius: 3vmin;
    padding: 4vmin 6vmin;
    max-width: 92vw;
    max-height: 92vh;
    overflow: hidden;
  }
  .title { font-size: 9vmin; font-weight: 700; }
  .sub { font-size: 5vmin; color: #aab; margin-top: 2vmin; word-break: break-all; }
  .text {
    font-family: ui-monospace, monospace;
    font-size: 4.5vmin;
    margin-top: 3vmin;
    white-space: pre-wrap;
    text-align: left;
    max-height: 45vh;
    overflow: hidden;
    color: #ccd;
  }
  .countdown { font-size: 45vmin; font-weight: 800; text-shadow: 0 0 4vmin #000; }
  .spinner {
    width: 12vmin; height: 12vmin;
    margin: 0 auto 3vmin;
    border: 1.5vmin solid #445;
    border-top-color: #9b6bff;
    border-radius: 50%;
    animation: spin 1s linear infinite;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
  .ok .title { color: #7be0b0; }
  .error .title { color: #ff8fa3; font-size: 7vmin; }
  .rarity {
    display: inline-block;
    font-size: 16vmin; font-weight: 800;
    width: 24vmin; height: 24vmin; line-height: 24vmin;
    border-radius: 3vmin;
    margin-bottom: 2vmin;
    color: #111;
  }
  .r-S { background: linear-gradient(135deg,#ffd86b,#ff6bd6,#6bd8ff); }
  .r-A { background: #ffb347; }
  .r-B { background: #b388ff; }
  .r-C { background: #64b5f6; }
  .r-D { background: #81c784; }
  .r-E { background: #bdbdbd; }
  #badge {
    position: fixed; top: 2vmin; right: 2vmin;
    font-size: 3.5vmin; font-weight: 700;
    background: rgba(200,30,30,.85);
    padding: .6vmin 1.8vmin; border-radius: 1vmin;
    display: none;
  }
</style>
</head>
<body>
<img id="feed" alt="">
<div id="overlay"></div>
<div id="badge">● LIVE</div>
<script>
const feed = document.getElementById('feed');
const overlay = document.getElementById('overlay');
const badge = document.getElementById('badge');
let cameraOn = false;
let lastKey = null;

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function setCamera(on) {
  if (on === cameraOn) return;
  cameraOn = on;
  if (on) { feed.src = '/api/camera/stream?t=' + Date.now(); feed.style.display = 'block'; }
  else { feed.removeAttribute('src'); feed.style.display = 'none'; }
  badge.style.display = on ? 'block' : 'none';
}

function idleHtml(ips) {
  if (cameraOn) return '';   // just the live preview
  const port = location.port ? ':' + location.port : '';
  const urls = (ips || []).map(ip => `http://${ip}${port}`);
  return `<div class="panel"><div class="title">🎴 TCG Receipt</div>` +
    (urls.length ? `<div class="sub">Open ${urls.map(esc).join('<br>')}</div>` : '') +
    `</div>`;
}

function render(state) {
  const s = state.screen, d = s.data || {};
  switch (s.kind) {
    case 'busy':
      return `<div class="panel"><div class="spinner"></div><div class="title">${esc(s.message)}</div>` +
        (d.text ? `<div class="text">${esc(d.text)}</div>` : '') + `</div>`;
    case 'countdown':
      return `<div class="countdown">${esc(s.message)}</div>`;
    case 'ok':
      return `<div class="panel ok"><div class="title">✓ ${esc(s.message)}</div></div>`;
    case 'error':
      return `<div class="panel error"><div class="title">⚠ ${esc(s.message)}</div></div>`;
    case 'result': {
      const r = String(d.rarity || '?').toUpperCase().charAt(0);
      return `<div class="panel"><div class="rarity r-${esc(r)}">${esc(r)}</div>` +
        `<div class="title">${esc(s.message)}</div><div class="sub">Receipt printed!</div></div>`;
    }
    default:
      return idleHtml(state.ips);
  }
}

async function poll() {
  try {
    const state = await (await fetch('/api/screen/state', {cache: 'no-store'})).json();
    setCamera(state.camera_active);
    const key = JSON.stringify([state.screen.version, state.camera_active, state.ips]);
    if (key !== lastKey) {
      lastKey = key;
      overlay.innerHTML = render(state);
      overlay.classList.toggle('over-feed', cameraOn);
    }
  } catch (e) {
    setCamera(false);
    lastKey = null;
    overlay.innerHTML = '<div class="panel"><div class="spinner"></div><div class="title">Connecting...</div></div>';
  }
  setTimeout(poll, 300);
}
poll();
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def index():
    return INDEX_HTML


@app.get("/screen", response_class=HTMLResponse)
def screen_page():
    """Page shown on the Pi's own screen (kiosk browser)."""
    return SCREEN_HTML


_ip_cache = {"ips": [], "at": -1e9}


def local_ips():
    """The Pi's IPv4 addresses, so the screen can show where to connect."""
    if time.monotonic() - _ip_cache["at"] > 30:
        try:
            out = subprocess.run(["hostname", "-I"], capture_output=True,
                                 text=True, timeout=2).stdout
            _ip_cache["ips"] = [ip for ip in out.split() if ":" not in ip]
        except Exception:
            _ip_cache["ips"] = []
        _ip_cache["at"] = time.monotonic()
    return _ip_cache["ips"]


@app.get("/api/screen/state")
def screen_state():
    return {
        "screen": screen.snapshot(),
        "camera_active": camera.running,
        "ips": local_ips(),
    }


@app.get("/api/camera")
def camera_status():
    return {"available": camera.available, "preview": camera.preview_enabled,
            "running": camera.running}


@app.post("/api/camera/preview")
def set_camera_preview(req: PreviewRequest):
    """Turn the live camera preview on/off (shown on the Pi screen)."""
    if not camera.available:
        raise HTTPException(status_code=503, detail="Camera not available.")
    try:
        enabled = camera.set_preview(req.enabled)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"preview": enabled}


@app.get("/api/camera/stream")
def camera_stream():
    """MJPEG stream of the camera while it is running."""
    if not camera.running:
        raise HTTPException(status_code=409, detail="Camera is not running.")
    return StreamingResponse(camera.mjpeg_stream(),
                             media_type="multipart/x-mixed-replace; boundary=frame",
                             headers={"Cache-Control": "no-store"})


@app.post("/api/print-text")
def print_text(req: PrintTextRequest):
    """Print arbitrary text on the thermal printer."""
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Text is empty.")
    try:
        receipt_core.print_free_text(text)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"status": "printed"}


@app.post("/api/receipt")
def generate_receipt(req: ReceiptRequest = ReceiptRequest()):
    """Run the TCG receipt flow: random person + photo + print + DB record."""
    try:
        result = receipt_core.generate_receipt(testing=req.testing,
                                               timestamp=req.client_time)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"status": "printed", **result}


@app.get("/api/health")
def health():
    """Report what hardware/services are available."""
    from getRandomPerson import check_pocketbase_connection
    return {
        "printer_available": receipt_core.PRINTER_AVAILABLE,
        "camera_available": receipt_core.CAMERA_AVAILABLE,
        "database_connected": check_pocketbase_connection(),
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
