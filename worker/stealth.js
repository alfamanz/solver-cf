// solver-cf · worker/stealth.js · Node 24 · Termux/Android
// Launch args, UA derivation and the init script that hides headless markers.

const os = require('os');

const CHROME_CANDIDATES = [
  '/data/data/com.termux/files/usr/bin/chromium-browser',
  '/data/data/com.termux/files/usr/bin/chromium',
  '/usr/bin/chromium',
  '/usr/bin/chromium-browser',
  '/usr/bin/google-chrome',
  '/usr/bin/google-chrome-stable',
];

function find_chrome(explicit) {
  if (explicit && require('fs').existsSync(explicit)) return explicit;
  for (const p of CHROME_CANDIDATES) {
    if (require('fs').existsSync(p)) return p;
  }
  throw new Error('chromium not found; set CHROME_PATH');
}

// Chromium build args. --use-gl=swiftshader keeps WebGL alive on Mali GPUs
// (a missing WebGL context is a louder signal than a software renderer).
function launch_args() {
  return [
    '--no-sandbox',
    '--disable-setuid-sandbox',
    '--disable-dev-shm-usage',
    '--disable-gpu-sandbox',
    '--use-gl=swiftshader',
    '--disable-blink-features=AutomationControlled',
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-features=Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider',
    '--disable-background-networking',
    '--disable-sync',
    '--metrics-recording-only',
    '--mute-audio',
    '--window-size=1366,800',
  ];
}

// The device renders as a desktop Linux Chrome with the *real* build version:
// a version mismatch between UA and JS engine is itself a detection signal.
function user_agent(version, platform_override) {
  const major = version || '141';
  const plat = platform_override || 'Windows NT 10.0; Win64; x64';
  return `Mozilla/5.0 (${plat}) AppleWebKit/537.36 (KHTML, like Gecko) ` +
    `Chrome/${major}.0.0.0 Safari/537.36`;
}

// Runs before any page script. Removes the markers CF actually checks.
function init_script(skip = []) {
  return `(() => {
  const SKIP = new Set(${JSON.stringify(skip)});
  const def = (obj, prop, value) => {
    try { Object.defineProperty(obj, prop, { get: () => value, configurable: true }); } catch (e) {}
  };

  // 1. navigator.webdriver — the single most-checked headless marker.
  // The honest value is false, not undefined: navigator.webdriver returns a
  // boolean in every real browser, and a non-boolean is itself the tell.
  if (!SKIP.has('webdriver')) {
    try { delete Navigator.prototype.webdriver; } catch (e) {}
    def(Navigator.prototype, 'webdriver', false);
  }

  // 2. plugins / mimeTypes: headless exposes empty arrays.
  try {
    if (SKIP.has('plugins')) throw 0;
    const mk = (name, filename, desc) => {
      const p = Object.create(Plugin.prototype);
      def(p, 'name', name); def(p, 'filename', filename);
      def(p, 'description', desc); def(p, 'length', 1);
      return p;
    };
    const list = [mk('PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format'),
                  mk('Chrome PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format'),
                  mk('Chromium PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format')];
    list.item = (i) => list[i]; list.namedItem = (n) => list.find(p => p.name === n);
    def(Navigator.prototype, 'plugins', list);
    def(Navigator.prototype, 'mimeTypes', Object.assign([], { item: (i) => undefined, namedItem: () => null }));
  } catch (e) {}

  // 3. languages: Termux reports en-US only; a normal desktop has a set.
  if (!SKIP.has('languages')) def(Navigator.prototype, 'languages', ['en-US', 'en']);

  // 4. hardware: 8GB device, report a plausible desktop.
  if (!SKIP.has('hardware')) {
    def(Navigator.prototype, 'hardwareConcurrency', 8);
    def(Navigator.prototype, 'deviceMemory', 8);
    def(Navigator.prototype, 'platform', '__PLATFORM__');
    def(Navigator.prototype, 'vendor', 'Google Inc.');
  }

  // 5. WebGL renderer: swiftshader string is a known bot tell.
  try {
    if (SKIP.has('webgl')) throw 0;
    const patch = (proto) => {
      if (!proto) return;
      const orig = proto.getParameter;
      proto.getParameter = function (p) {
        if (p === 37445) return 'Intel Inc.';
        if (p === 37446) return 'Intel Iris OpenGL Engine';
        return orig.apply(this, arguments);
      };
    };
    patch(WebGLRenderingContext && WebGLRenderingContext.prototype);
    patch(WebGL2RenderingContext && WebGL2RenderingContext.prototype);
  } catch (e) {}

  // 6. permissions.query(notification) throws on headless; normalize it.
  try {
    if (SKIP.has('permissions')) throw 0;
    const q = Permissions.prototype.query;
    Permissions.prototype.query = function (params) {
      if (params && params.name === 'notifications') return Promise.resolve({ state: Notification.permission, onchange: null });
      return q.apply(this, arguments);
    };
  } catch (e) {}

  // 7. userAgentData: leave the engine's own values alone. Faking brands or
  // getHighEntropyValues here contradicts the sec-ch-ua* headers that same
  // engine sends — Cloudflare compares the two and rejects on a mismatch.
  try {
    if (navigator.userAgentData && /Headless/i.test(navigator.userAgent || '')) {
      def(NavigatorUAData.prototype, 'brands',
        navigator.userAgentData.brands.filter(b => !/Headless/i.test(b.brand)));
    }
  } catch (e) {}

  // 8. chrome.runtime presence (plain chromium lacks it, real Chrome has it).
  if (!SKIP.has('chrome')) {
    if (!window.chrome) window.chrome = {};
    if (!window.chrome.runtime) window.chrome.runtime = { id: undefined };
  }

  // 9. Notifications permission default.
  if (!SKIP.has('notification')) { try { def(Notification, 'permission', 'default'); } catch (e) {} }
})();`;
}

module.exports = { find_chrome, launch_args, user_agent, init_script, CHROME_CANDIDATES };
