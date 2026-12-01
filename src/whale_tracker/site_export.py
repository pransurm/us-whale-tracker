"""Export the dashboard as a static site (HTML + JSON snapshots) for GitHub Pages.

The page is the same dashboard as ``whale serve``; its API calls are pointed at ``api/<name>.json``
files written next to it, so it works on any static host.

With a passcode, every JSON file is encrypted (AES-256-GCM, key from PBKDF2-SHA256 over the passcode
with a random salt) and the page asks for the passcode, then decrypts in the browser with WebCrypto.
The files stay public, but they are unreadable without the passcode. The passcode itself is never
written anywhere: it comes from the ``DASHBOARD_CODE`` environment variable (a GitHub Secret).
A short numeric code can still be brute-forced offline from the public files; a longer phrase can't.
"""

import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from whale_tracker import dashboard
from whale_tracker.db import Database
from whale_tracker.dashboard_ui import DASHBOARD_HTML

ENDPOINTS = {
    "overview": dashboard.get_overview,
    "feeds": dashboard.get_feeds,
    "sports": dashboard.get_sports,
    "weather": dashboard.get_weather,
    "paper": dashboard.get_paper,
    "strategies": dashboard.get_strategies,
    "noise-desk": dashboard.get_noise_desk,
}
LIVE_FETCH = ".map(u => fetch(u))"
STATIC_FETCH = ".map(u => fetch('.' + u + '.json', { cache: 'no-store' }))"
LOCKED_FETCH = ".map(u => lockedFetch('.' + u + '.json'))"
PBKDF2_ITERATIONS = 600_000

LOCK_SNIPPET = """
<div id="lock" style="position:fixed;inset:0;z-index:50;display:none;align-items:center;justify-content:center;background:var(--paper);padding:16px">
  <form id="lockForm" style="max-width:320px;width:100%;font-family:var(--sans);color:var(--ink)">
    <h2 style="font-family:var(--serif);margin:0 0 8px">Enter passcode</h2>
    <p style="color:var(--ink-2);margin:0 0 12px">This dashboard's data is encrypted.</p>
    <input id="lockCode" class="search" type="password" inputmode="numeric" autocomplete="current-password" aria-label="Passcode" style="width:100%;box-sizing:border-box">
    <p id="lockErr" role="alert" style="color:var(--buoy);min-height:1.2em;margin:8px 0"></p>
    <button class="btn" type="submit">Unlock</button>
  </form>
</div>
<script>
let LOCK_KEY = null, LOCK_SALT = null, LOCK_WAIT = null;
const b64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
async function deriveKey(code, salt, iter) {
  const base = await crypto.subtle.importKey('raw', new TextEncoder().encode(code), 'PBKDF2', false, ['deriveKey']);
  return crypto.subtle.deriveKey({ name: 'PBKDF2', salt: b64(salt), iterations: iter, hash: 'SHA-256' }, base,
    { name: 'AES-GCM', length: 256 }, false, ['decrypt']);
}
async function decryptBox(box) {
  return JSON.parse(new TextDecoder().decode(
    await crypto.subtle.decrypt({ name: 'AES-GCM', iv: b64(box.iv) }, LOCK_KEY, b64(box.ct))));
}
function askCode(msg) {
  const lock = document.getElementById('lock');
  lock.style.display = 'flex';
  document.getElementById('lockErr').textContent = msg || '';
  document.getElementById('lockCode').value = '';
  document.getElementById('lockCode').focus();
  return new Promise(res => { LOCK_WAIT = res; });
}
document.getElementById('lockForm').addEventListener('submit', e => {
  e.preventDefault();
  if (LOCK_WAIT) { const r = LOCK_WAIT; LOCK_WAIT = null; r(document.getElementById('lockCode').value); }
});
async function unlock(box) {
  let code = null;
  try { code = localStorage.getItem('whaleCode'); } catch (e) {}
  for (let msg = ''; ; msg = 'Wrong passcode. Try again.') {
    if (code == null) code = await askCode(msg);
    try {
      LOCK_KEY = await deriveKey(code, box.salt, box.iter); LOCK_SALT = box.salt;
      const data = await decryptBox(box);
      try { localStorage.setItem('whaleCode', code); } catch (e) {}
      document.getElementById('lock').style.display = 'none';
      return data;
    } catch (e) {
      LOCK_KEY = null; code = null;
      try { localStorage.removeItem('whaleCode'); } catch (e2) {}
    }
  }
}
let UNLOCKING = null;
async function lockedFetch(url) {
  const resp = await fetch(url, { cache: 'no-store' });
  if (!resp.ok) return resp;
  const box = await resp.json();
  let data;
  if (!box.enc) data = box;
  else if (LOCK_KEY && LOCK_SALT === box.salt) data = await decryptBox(box);
  else { UNLOCKING = UNLOCKING || unlock(box); await UNLOCKING; UNLOCKING = null; data = await decryptBox(box); }
  return { ok: true, status: 200, json: async () => data };
}
</script>
"""


def static_html(locked: bool = False) -> str:
    if LIVE_FETCH not in DASHBOARD_HTML or "<script>" not in DASHBOARD_HTML:
        raise RuntimeError("dashboard fetch call changed; update site_export.LIVE_FETCH")
    html = DASHBOARD_HTML.replace(LIVE_FETCH, LOCKED_FETCH if locked else STATIC_FETCH).replace(
        "Could not reach the tracker API. Is whale serve running?", "Could not load the latest snapshot."
    )
    if locked:
        i = html.index("<script>")
        html = html[:i] + LOCK_SNIPPET + html[i:]
    return html


def encrypt_json(body: str, key: bytes, salt: bytes) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    iv = os.urandom(12)
    ct = AESGCM(key).encrypt(iv, body.encode("utf-8"), None)
    enc = lambda b: base64.b64encode(b).decode("ascii")  # noqa: E731
    return json.dumps({"enc": "v1", "iter": PBKDF2_ITERATIONS, "salt": enc(salt), "iv": enc(iv), "ct": enc(ct)})


def derive_key(code: str, salt: bytes) -> bytes:
    import hashlib

    return hashlib.pbkdf2_hmac("sha256", code.encode("utf-8"), salt, PBKDF2_ITERATIONS, dklen=32)


def export_site(db: Database, out_dir: Path, code: str | None = None) -> dict[str, int]:
    """Write ``index.html`` and ``api/*.json`` (encrypted when ``code`` is given); returns bytes per file."""
    salt = os.urandom(16)
    key = derive_key(code, salt) if code else None
    dashboard.db = db
    api = out_dir / "api"
    api.mkdir(parents=True, exist_ok=True)
    sizes: dict[str, int] = {}
    for name, fn in ENDPOINTS.items():
        body = json.dumps(fn(), default=str, separators=(",", ":"))
        if key:
            body = encrypt_json(body, key, salt)
        (api / f"{name}.json").write_text(body, encoding="utf-8")
        sizes[f"api/{name}.json"] = len(body)
    html = static_html(locked=bool(code))
    (out_dir / "index.html").write_text(html, encoding="utf-8")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    (out_dir / "snapshot.txt").write_text(stamp + "\n", encoding="utf-8")
    sizes["index.html"] = len(html)
    return sizes
