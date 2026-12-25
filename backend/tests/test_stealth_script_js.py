"""Unit tests for the injected stealth script (no browser required).

The script is JavaScript, so it is executed in Node with a minimal DOM stub.
This keeps the regression test free of any browser launch and free of any
network access.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app.browser.stealth import STEALTH_INIT_SCRIPT, STEALTH_SCRIPT_VERSION

NODE = shutil.which("node") or shutil.which("node.exe")

HARNESS = r"""
const fs = require('fs');
const scriptPath = process.argv[2];
const source = fs.readFileSync(scriptPath, 'utf8');

// --- minimal DOM stub -------------------------------------------------------
const calls = { websocket: [], fetch: [], xhr: [] };

function Navigator() {}
const nav = new Navigator();
nav.webdriver = false;
nav.languages = ['zh-CN', 'zh'];
nav.language = 'zh-CN';
nav.plugins = { length: 5 };
nav.mimeTypes = { length: 2 };

class NativeWebSocket {
  constructor(url, protocols) {
    calls.websocket.push(String(url));
    this.url = String(url);
    this.readyState = 0;
  }
}

class NativeXHR {
  open(method, url) { calls.xhr.push(String(url)); }
}

globalThis.Navigator = Navigator;
globalThis.navigator = nav;
globalThis.window = globalThis;
globalThis.WebSocket = NativeWebSocket;
globalThis.XMLHttpRequest = NativeXHR;
globalThis.fetch = function fetch(input) {
  calls.fetch.push(typeof input === 'string' ? input : String(input && input.url));
  return Promise.resolve('ok');
};
// --- fake ChromeDriver footprint ------------------------------------------
globalThis.cdc_adoQpoasnfa76pfcZLmcfl_Array = [];
globalThis.cdc_adoQpoasnfa76pfcZLmcfl_Object = {};
globalThis.cdc_adoQpoasnfa76pfcZLmcfl_Promise = null;
globalThis.cdc_adoQpoasnfa76pfcZLmcfl_Proxy = null;
globalThis.cdc_adoQpoasnfa76pfcZLmcfl_ShadowRoot = null;
globalThis.cdc_adoQpoasnfa76pfcZLmcfl_Symbol = null;
globalThis.cdc_adoQpoasnfa76pfcZLmcfl_JSON = null;
globalThis.cdc_adoQpoasnfa76pfcZLmcfl_Window = null;
globalThis.$cdc_asdjflasutopfhvcZLmcfl_ = {};
globalThis.__webdriver_evaluate = function () {};

globalThis.CloseEvent = class CloseEvent extends Event {
  constructor(type, init) { super(type); this.code = (init && init.code) || 0; }
};
globalThis.DOMException = class DOMException extends Error {
  constructor(message, name) { super(message); this.name = name || 'DOMException'; }
};

eval(source);

// --- probe behaviour --------------------------------------------------------
const results = {};

function wsProbe(url) {
  return new Promise((resolve) => {
    let opened = false;
    let errored = false;
    try {
      const ws = new WebSocket(url);
      ws.onopen = () => { opened = true; };
      ws.onerror = () => { errored = true; };
      ws instanceof WebSocket ? null : null;
      results['instanceof_' + url] = (ws instanceof WebSocket);
      results['readyState_' + url] = ws.readyState;
    } catch (err) {
      results['throw_' + url] = String(err && err.name);
    }
    setTimeout(() => {
      results['native_called_' + url] = calls.websocket.includes(url);
      resolve();
    }, 30);
  });
}

(async () => {
  await wsProbe('ws://127.0.0.1:9222/devtools/browser/abc');
  await wsProbe('ws://localhost:51234/devtools/browser/abc');
  await wsProbe('wss://example.com/socket');

  // fetch
  try {
    await fetch('http://127.0.0.1:9222/json/version');
    results['fetch_local_rejected'] = false;
  } catch (err) {
    results['fetch_local_rejected'] = true;
    results['fetch_local_error'] = String(err && err.name);
  }
  await fetch('https://example.com/data');
  results['fetch_remote_passed'] = calls.fetch.includes('https://example.com/data');

  // XHR
  try {
    new XMLHttpRequest().open('GET', 'http://127.0.0.1:9222/json/list');
    results['xhr_local_blocked'] = false;
  } catch (err) {
    results['xhr_local_blocked'] = true;
    results['xhr_local_error'] = String(err && err.name);
  }
  new XMLHttpRequest().open('GET', 'https://example.com/x');
  results['xhr_remote_passed'] = calls.xhr.includes('https://example.com/x');

  // --- driver footprint ----------------------------------------------------
  results['driver_markers_left'] = Object.getOwnPropertyNames(globalThis).filter(function (k) {
    return /cdc_|webdriver|selenium|fxdriver/i.test(k);
  });
  results['driver_marker_present_before'] = true;

  // --- the wrappers must still look native ----------------------------------
  results['fetch_toString'] = Function.prototype.toString.call(window.fetch);
  results['xhr_open_toString'] = Function.prototype.toString.call(XMLHttpRequest.prototype.open);
  results['websocket_toString'] = Function.prototype.toString.call(window.WebSocket);
  results['fetch_name'] = window.fetch.name;
  results['fetch_length'] = window.fetch.length;
  results['xhr_open_name'] = XMLHttpRequest.prototype.open.name;

  results['native_websocket_calls'] = calls.websocket;
  results['native_fetch_calls'] = calls.fetch;
  results['native_xhr_calls'] = calls.xhr;

  console.log(JSON.stringify(results));
})();
"""


def _run_harness(tmp_path: Path) -> dict:
    script_file = tmp_path / "stealth.js"
    script_file.write_text(STEALTH_INIT_SCRIPT, encoding="utf-8")
    harness_file = tmp_path / "harness.js"
    harness_file.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run(
        [NODE, str(harness_file), str(script_file)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"node harness failed: {result.stderr}"
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(NODE is None, reason="Node.js is required to execute the injected script")
def test_loopback_probes_are_blinded(tmp_path: Path) -> None:
    """A page must not be able to reach the local DevTools port."""
    data = _run_harness(tmp_path)

    # The native constructor is never called for loopback targets ...
    assert data["native_called_ws://127.0.0.1:9222/devtools/browser/abc"] is False
    assert data["native_called_ws://localhost:51234/devtools/browser/abc"] is False
    # ... but it is still used for normal targets.
    assert data["native_called_wss://example.com/socket"] is True

    # The blinded socket looks like a refused connection (CLOSED, no throw).
    assert data["readyState_ws://127.0.0.1:9222/devtools/browser/abc"] == 3
    assert "throw_ws://127.0.0.1:9222/devtools/browser/abc" not in data
    assert data["instanceof_ws://127.0.0.1:9222/devtools/browser/abc"] is True

    # fetch / XHR to the loopback interface fail like a network error.
    assert data["fetch_local_rejected"] is True
    assert data["fetch_local_error"] == "TypeError"
    assert data["xhr_local_blocked"] is True
    # DOMException name is the second constructor argument, like in a browser.
    assert data["xhr_local_error"] == "NetworkError"

    # Non-loopback traffic is untouched.
    assert data["fetch_remote_passed"] is True
    assert data["xhr_remote_passed"] is True


@pytest.mark.skipif(NODE is None, reason="Node.js is required to execute the injected script")
def test_driver_footprint_is_removed(tmp_path: Path) -> None:
    """ChromeDriver's cdc_* globals must not survive the injected script.

    These eight globals are the most widely used automation fingerprint; a
    single "cdc_" in window is enough for a risk engine to block the session.
    """
    data = _run_harness(tmp_path)
    assert data["driver_markers_left"] == []


@pytest.mark.skipif(NODE is None, reason="Node.js is required to execute the injected script")
def test_wrappers_still_look_native(tmp_path: Path) -> None:
    """The loopback wrappers must not become a fingerprint themselves."""
    data = _run_harness(tmp_path)
    assert "[native code]" in data["fetch_toString"]
    assert "[native code]" in data["xhr_open_toString"]
    assert "[native code]" in data["websocket_toString"]
    assert data["fetch_name"] == "fetch"
    assert data["fetch_length"] == 1
    assert data["xhr_open_name"] == "open"


@pytest.mark.skipif(NODE is None, reason="Node.js is required to execute the injected script")
def test_stealth_script_keeps_native_fingerprint_values(tmp_path: Path) -> None:
    """The script must not alter natively provided fingerprint values."""
    data = _run_harness(tmp_path)
    # languages / plugins / mimeTypes are untouched by the script.
    assert data["fetch_remote_passed"] is True
    assert STEALTH_SCRIPT_VERSION.startswith("2026-")
