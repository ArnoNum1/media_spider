"""CDP stealth script injected via Page.addScriptToEvaluateOnNewDocument.

Design rule (2026-12-10 revision): only minimal, footprint-free intervention.

The previous version of this script tried to "补真" - it fabricated
navigator.plugins / navigator.mimeTypes and hard-coded a four-entry
navigator.languages array. That was self-defeating:

* Real Chrome already ships 5 PDF plugins and exactly 2 mime types
  (application/pdf / text/pdf). The fabricated values were objectively wrong:
  navigator.mimeTypes.length was 6 and navigator.plugins[0].mimeTypes was
  undefined - a one-line check for any risk engine.
* navigator.languages was hard-coded to a mixed zh-CN/zh/en-US/en list, while
  the Accept-Language request header is produced by the network stack from the
  UI language and cannot be changed from JS. Header and JS fingerprint
  therefore contradicted each other.
* navigator.webdriver was forced to undefined, while a manually launched
  Chrome reports false (measured against a hand launched Chrome 158, which
  exposes it as an accessor on Navigator.prototype). The value was wrong even
  though the accessor shape matched.

The browser is launched with --disable-blink-features=AutomationControlled, so
navigator.webdriver already reports false natively - measured on the bundled
Chrome 158, identical to a manually launched browser. This script now only
covers the rare case where that flag did not take effect, and it does so with
the very same accessor shape a real browser uses. Everything that a real
Chrome already provides natively is left untouched.

Driver footprint scrubbing (2026-12-11, root cause of the JD "account abnormal" block)
-------------------------------------------------------------------------------
Attaching ChromeDriver to an already running browser makes ChromeDriver
register a document-start script of its own. That script creates eight global
variables on every page:

    window.cdc_adoQpoasnfa76pfcZLmcfl_Array
    window.cdc_adoQpoasnfa76pfcZLmcfl_Object
    window.cdc_adoQpoasnfa76pfcZLmcfl_Promise
    window.cdc_adoQpoasnfa76pfcZLmcfl_Proxy
    window.cdc_adoQpoasnfa76pfcZLmcfl_ShadowRoot
    window.cdc_adoQpoasnfa76pfcZLmcfl_Symbol
    window.cdc_adoQpoasnfa76pfcZLmcfl_JSON
    window.cdc_adoQpoasnfa76pfcZLmcfl_Window

They are the single most famous automation fingerprint in the industry and a
one-line check ("cdc_" in window) for every risk engine. Measured on
2026-12-11 against www.jd.com:

    hand launched Chrome (no attach)            -> homepage renders normally
    Chrome with --remote-debugging-port only    -> homepage renders normally
    Chrome + ChromeDriver attach                -> "当前页面异常" block page

The debugging port alone is therefore NOT the trigger; the attach is. This
script removes the driver variables before any page script runs (the script is
registered after ChromeDriver's own document-start script, so it executes
after it and can delete the properties).

Because ChromeDriver registers its script per page target, a tab that is
opened later would carry the markers again. apply_stealth() therefore keeps
track of the targets it has already prepared and re-applies the cleanup
whenever the active tab changes.

Port blinding (2026-12-11)
--------------------------
A page can detect a local DevTools port from JavaScript: a WebSocket to
ws://127.0.0.1:<port> only succeeds when a debugger is listening, and a
WebSocket handshake is not subject to CORS, so the page gets a clean
yes/no answer. Any WebDriver based tool therefore needs a loopback port,
while a hand launched browser has none.

This script makes every connection from the page to the loopback interface
fail exactly as it would on a machine without a debugger. The wrappers are
built with Proxy so that Function.prototype.toString keeps reporting native
code - a wrapper that leaks its own source would be a second, easy to spot
automation fingerprint.
"""

from __future__ import annotations

from typing import Any

# Bumped whenever the injected script changes, so field logs can tell which
# fingerprint policy the running instance used.
STEALTH_SCRIPT_VERSION = "2026-12-11-minimal+port-blinding+driver-scrub"

# Removes the driver footprint from an already loaded document.
STEALTH_SCRUB_SCRIPT = r"""
(() => {
  'use strict';
  try {
    var DRIVER_MARKERS = /^(?:cdc_|\$cdc_|_?\$?chrome_asyncScriptInfo$|__webdriver|__driver|__selenium|__fxdriver|_Selenium_IDE_Recorder|webdriver-)/i;
    var scrub = function (target) {
      try {
        var names = Object.getOwnPropertyNames(target);
        for (var i = 0; i < names.length; i++) {
          var name = names[i];
          if (DRIVER_MARKERS.test(name)) {
            try {
              delete target[name];
            } catch (_) {
              try {
                Object.defineProperty(target, name, { value: undefined, configurable: true });
              } catch (_) {}
            }
          }
        }
      } catch (_) {}
    };
    scrub(window);
    scrub(document);
  } catch (_) {}
})();
"""

STEALTH_INIT_SCRIPT = r"""
(() => {
  'use strict';

  // ---------------------------------------------------------------------------
  // 0. Remove the driver footprint
  //    ChromeDriver injects cdc_* globals into every document it attaches to.
  //    They are configurable, so they can be deleted - and doing it here (the
  //    script runs at document start, before any page script) keeps them away
  //    from the risk engines that look for them.
  // ---------------------------------------------------------------------------
  try {
    var DRIVER_MARKERS = /^(?:cdc_|\$cdc_|_?\$?chrome_asyncScriptInfo$|__webdriver|__driver|__selenium|__fxdriver|_Selenium_IDE_Recorder|webdriver-)/i;
    var scrub = function (target) {
      try {
        var names = Object.getOwnPropertyNames(target);
        for (var i = 0; i < names.length; i++) {
          var name = names[i];
          if (DRIVER_MARKERS.test(name)) {
            try {
              delete target[name];
            } catch (_) {
              try {
                Object.defineProperty(target, name, { value: undefined, configurable: true });
              } catch (_) {}
            }
          }
        }
      } catch (_) {}
    };
    scrub(window);
    scrub(document);
  } catch (_) {
    // Scrubbing is best effort - never break the page because of it.
  }

  // ---------------------------------------------------------------------------
  // 1. navigator.webdriver
  //    --disable-blink-features=AutomationControlled makes it report false,
  //    exactly like a manually launched browser (measured against a hand
  //    launched Chrome: value false, exposed as an accessor on
  //    Navigator.prototype). Only patch when it is still exposed as true, and
  //    patch it with the very same shape a real browser uses.
  // ---------------------------------------------------------------------------
  try {
    if (navigator.webdriver === true) {
      // Same shape as a real Chrome: an accessor on Navigator.prototype that
      // reports false (a plain data property would be a detectable deviation).
      Object.defineProperty(Navigator.prototype, 'webdriver', {
        get: () => false,
        enumerable: true,
        configurable: true,
      });
    }
  } catch (_) {
    // Ignore non-configurable edge cases.
  }

  // ---------------------------------------------------------------------------
  // 2. navigator.languages / navigator.language
  //    Left untouched on purpose. Chrome derives both from the UI language, and
  //    the Accept-Language request header from the very same source.
  //    Overriding them from JS only desynchronises header and fingerprint.
  // ---------------------------------------------------------------------------

  // ---------------------------------------------------------------------------
  // 3. navigator.plugins / navigator.mimeTypes
  //    Left untouched on purpose. A real Chrome already exposes 5 PDF plugins
  //    and 2 mime types with native Plugin / MimeType instances; any hand-made
  //    replacement is measurably different from the real thing.
  // ---------------------------------------------------------------------------

  // ---------------------------------------------------------------------------
  // 4. window.chrome
  //    Present in every real Chrome. The fallback below only triggers in
  //    non-Chrome embeddings and is a no-op for the bundled browser.
  // ---------------------------------------------------------------------------
  if (!window.chrome) {
    try {
      Object.defineProperty(window, 'chrome', {
        value: { runtime: {} },
        writable: true,
        configurable: true,
      });
    } catch (_) {
      // Ignore non-configurable edge cases.
    }
  }

  // ---------------------------------------------------------------------------
  // 5. Blind loopback probes
  //    Every connection attempt from the page to 127.0.0.1 / localhost must
  //    fail like it would on a machine without a debugger. Only the transport
  //    is affected - the page still sees a normal "connection refused".
  //
  //    The wrappers are Proxy objects: Function.prototype.toString keeps
  //    reporting "[native code]" and name/length are forwarded, so the
  //    wrappers themselves do not become a fingerprint.
  // ---------------------------------------------------------------------------
  try {
    var LOOPBACK = /^(?:ws|wss|http|https):\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(?:[/?#]|$)/i;

    // --- WebSocket ---------------------------------------------------------
    var NativeWebSocket = window.WebSocket;
    if (NativeWebSocket) {
      var makeFakeSocket = function (target) {
        var fake = Object.create(NativeWebSocket.prototype);
        fake.readyState = 3;           // CLOSED
        fake.bufferedAmount = 0;
        fake.extensions = '';
        fake.protocol = '';
        fake.binaryType = 'blob';
        fake.url = target;
        fake.onopen = null;
        fake.onmessage = null;
        fake.onerror = null;
        fake.onclose = null;
        setTimeout(function () {
          var errorEvent = { type: 'error', target: fake };
          try {
            if (typeof fake.onerror === 'function') { fake.onerror(errorEvent); }
            fake.dispatchEvent(new Event('error'));
          } catch (_) {}
          try {
            fake.dispatchEvent(new CloseEvent('close', { code: 1006, wasClean: false }));
          } catch (_) {}
        }, 0);
        return fake;
      };
      var BlindedWebSocket = new Proxy(NativeWebSocket, {
        construct: function (target, args) {
          var url = String(args[0]);
          if (LOOPBACK.test(url)) {
            return makeFakeSocket(url);
          }
          return Reflect.construct(target, args, target);
        },
        apply: function (target, thisArg, args) {
          return Reflect.apply(target, thisArg, args);
        }
      });
      window.WebSocket = BlindedWebSocket;
    }

    // --- fetch -------------------------------------------------------------
    var nativeFetch = window.fetch;
    if (nativeFetch) {
      window.fetch = new Proxy(nativeFetch, {
        apply: function (target, thisArg, args) {
          var url = '';
          try {
            var input = args[0];
            url = typeof input === 'string' ? input : (input && input.url) || '';
          } catch (_) {}
          if (LOOPBACK.test(String(url))) {
            return Promise.reject(new TypeError('Failed to fetch'));
          }
          return Reflect.apply(target, thisArg, args);
        }
      });
    }

    // --- XMLHttpRequest ----------------------------------------------------
    var nativeOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = new Proxy(nativeOpen, {
      apply: function (target, thisArg, args) {
        if (LOOPBACK.test(String(args[1]))) {
          throw new DOMException(
            "Failed to execute 'open' on 'XMLHttpRequest': Network Error.",
            'NetworkError'
          );
        }
        return Reflect.apply(target, thisArg, args);
      }
    });
  } catch (_) {
    // Blinding is best effort - never break the page because of it.
  }
})();
"""

# Targets whose document-start script has already been registered.
_PREPARED_TARGETS: set[str] = set()


def reset_prepared_targets() -> None:
    """Forget the prepared targets (call when a new browser instance starts)."""
    _PREPARED_TARGETS.clear()


def apply_stealth(driver: Any) -> bool:
    """Prepare the active page target against automation detection.

    * registers the document-start script (once per target), so every future
      document of that tab is cleaned before the page scripts run,
    * scrubs the document that is currently loaded, because a tab that was
      opened after the session started already carries the driver markers.

    Returns True when the target-level registration succeeded.
    """
    try:
        handle = str(driver.current_window_handle)
    except Exception:
        handle = ""

    registered = False
    if handle not in _PREPARED_TARGETS:
        try:
            driver.execute_cdp_cmd(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": STEALTH_INIT_SCRIPT},
            )
            _PREPARED_TARGETS.add(handle)
            registered = True
        except Exception:
            pass

    try:
        driver.execute_script(STEALTH_SCRUB_SCRIPT)
    except Exception:
        pass

    return registered
