/**
 * The proxy inserts this into <head> of every app page, before the app bundle.
 * Preview only: it never gets into an app build.
 */
(function () {
  // The default server is production (DEFAULT_BASE_URL in src/lib/api.ts). In
  // the preview all data goes through the proxy, so set it on every load, even
  // if another address was typed on the login screen.
  try {
    localStorage.setItem("roobico.baseUrl", location.origin);
  } catch (e) {
    console.error("[preview] localStorage is not available", e);
  }

  // Text does not shrink by itself in React Native (flexShrink: 0), but it does
  // in a browser: tab labels would be cut off only in the preview. The style
  // comes first in head, so an explicit flexShrink in the app code still wins.
  var style = document.createElement("style");
  style.textContent = '[dir="auto"] { flex-shrink: 0; }';
  document.head.appendChild(style);

  // shell.html names the frame "roobico-preview:<device>:<light|dark>". The name
  // survives navigation and reloads inside the frame.
  var match = /^roobico-preview:\w+:(light|dark)$/.exec(window.name);
  if (!match) return;
  var theme = match[1];

  // On the web useColorScheme reads prefers-color-scheme: override only that.
  var realMatchMedia = window.matchMedia.bind(window);
  window.matchMedia = function (query) {
    var scheme = /prefers-color-scheme:\s*(light|dark)/.exec(query);
    if (!scheme) return realMatchMedia(query);
    var noop = function () {};
    return {
      matches: scheme[1] === theme,
      media: query,
      onchange: null,
      addListener: noop,
      removeListener: noop,
      addEventListener: noop,
      removeEventListener: noop,
      dispatchEvent: function () { return false; },
    };
  };
  document.documentElement.style.colorScheme = theme;

  // All windows share one session. After sign-in, sign-out or a shop switch in
  // one of them, tell the preview page, and it reloads the others.
  var SESSION_PATHS = ["/api/mobile/login", "/api/mobile/logout", "/api/mobile/active-shop"];
  var realFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    var url = typeof input === "string" ? input : (input && input.url) || String(input);
    var result = realFetch(input, init);
    if (SESSION_PATHS.indexOf(new URL(url, location.href).pathname) >= 0) {
      result.then(function (res) {
        if (res.ok) window.parent.postMessage({ type: "roobico-preview:session" }, location.origin);
      }, function () {});
    }
    return result;
  };
})();
