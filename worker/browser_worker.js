// solver-cf · worker/browser_worker.js · Node 24 + playwright-core · Termux/Android
// Local HTTP worker around one Chromium. Requests serialize on the browser;
// parallelism scales by running more worker processes, not more pages.

// playwright-core refuses to start when process.platform === 'android';
// everything under it is plain Linux, so the spoof is accurate here.
Object.defineProperty(process, 'platform', { value: 'linux' });

const http = require('http');
const path = require('path');
const { execFileSync } = require('child_process');
const { find_chrome, launch_args, user_agent, init_script } = require('./stealth');

const PW = process.env.PLAYWRIGHT_CORE_PATH
  || path.join(process.env.HOME || '', 'playwright-mcp/node_modules/playwright-core');
const { chromium } = require(PW);

const PORT = Number(process.env.WORKER_PORT || process.argv[2] || 0);
const HEADLESS = process.env.WORKER_HEADLESS !== '0';
const IDLE_CLOSE_MS = Number(process.env.WORKER_IDLE_CLOSE_MS || 180000);

const EXECUTABLE = find_chrome(process.env.CHROME_PATH);
// Warm profile: cf_clearance and __cf_bm survive between requests, so a
// repeat attempt on the same host often needs no challenge at all.
const PROFILE_DIR = process.env.WORKER_PROFILE
  || path.join(process.env.HOME || '/tmp', '.solver-cf', 'profile');
const USE_PROFILE = process.env.WORKER_PROFILE !== '0';

function chrome_major() {
  try {
    const out = execFileSync(EXECUTABLE, ['--version'], { encoding: 'utf8', timeout: 8000 });
    const m = out.match(/(\d+)\.\d+\.\d+\.\d+/);
    return m ? m[1] : '141';
  } catch (e) {
    return '141';
  }
}

const CHROME_VERSION = chrome_major();
const UA_PLATFORM = process.env.UA_PLATFORM || 'X11; Linux x86_64';
const UA = user_agent(CHROME_VERSION, UA_PLATFORM);
// sec-ch-ua-platform must agree with the UA string, or every request carries
// a contradiction Cloudflare reads for free.
const SEC_PLATFORM = /Linux/i.test(UA_PLATFORM) ? 'Linux' : /Mac/i.test(UA_PLATFORM) ? 'macOS' : 'Windows';
// The init script is opt-in. Measured on this build: Chromium already reports
// webdriver=false, languages=['en-US','en'] (frozen) and platform='Linux
// x86_64' natively, while the overrides replace them with arrow-function
// getters and unfrozen arrays — a fingerprint Cloudflare rejects outright.
// Every patched property is a new tell, so only patch on request.
const USE_INIT = process.env.WORKER_INIT === '1';
const INIT_SKIP = (process.env.WORKER_INIT_SKIP || '').split(',').filter(Boolean);
const INIT = init_script(INIT_SKIP);
const MIN_ARGS = ['--no-sandbox', '--disable-dev-shm-usage', '--use-gl=swiftshader',
  '--disable-blink-features=AutomationControlled'];

// Captures the sitekey of widgets the *page* renders, at document start.
// api.js assigns window.turnstile and the page may call render() in the same
// tick, so the interception is a property setter — an interval alone races.
const RENDER_HOOK = `(() => {
  window.__tsSites = [];
  const record = (opts) => {
    try {
      if (!opts || !opts.sitekey) return;
      window.__tsSites.push({ sitekey: opts.sitekey, action: opts.action || null, cdata: opts.cdata || null });
    } catch (e) {}
  };
  const wrap = (obj) => {
    if (!obj || typeof obj.render !== 'function' || obj.__hooked) return obj;
    const orig = obj.render;
    obj.render = function (el, opts) { record(opts); return orig.apply(this, arguments); };
    obj.__hooked = true;
    return obj;
  };
  let real = undefined;
  try {
    Object.defineProperty(window, 'turnstile', {
      configurable: true,
      get() { return real; },
      set(v) { real = wrap(v); },
    });
  } catch (e) {}
  const t = setInterval(() => {
    if (window.turnstile && !window.turnstile.__hooked) real = wrap(window.turnstile);
    if (window.__tsSites.length) clearInterval(t);
  }, 25);
  setTimeout(() => clearInterval(t), 60000);
})();`;

let browser = null;
let launch_lock = Promise.resolve();
let idle_timer = null;

function parse_proxy(proxy) {
  if (!proxy) return undefined;
  try {
    const u = new URL(proxy);
    const cfg = { server: `${u.protocol}//${u.hostname}:${u.port}` };
    if (u.username) cfg.username = decodeURIComponent(u.username);
    if (u.password) cfg.password = decodeURIComponent(u.password);
    return cfg;
  } catch (e) {
    return { server: proxy };
  }
}

let persistent = null;

async function get_browser() {
  const prev = launch_lock;
  let release;
  launch_lock = new Promise(r => { release = r; });
  await prev;
  try {
    if (browser && browser.isConnected()) return browser;
    browser = await chromium.launch({
      executablePath: EXECUTABLE,
      headless: HEADLESS,
      args: process.env.WORKER_ARGS_MIN === '1' ? MIN_ARGS : launch_args(),
      timeout: 60000,
    });
    browser.on('disconnected', () => { browser = null; });
    return browser;
  } finally {
    release();
  }
}

// Persistent context when there is no per-request proxy: Playwright fixes the
// proxy at launch, so proxied solves keep using a throwaway context.
async function get_profile() {
  if (persistent && persistent.pages) return persistent;
  const prev = launch_lock;
  let release;
  launch_lock = new Promise(r => { release = r; });
  await prev;
  try {
    if (persistent && persistent.pages) return persistent;
    require('fs').mkdirSync(PROFILE_DIR, { recursive: true });
    persistent = await chromium.launchPersistentContext(PROFILE_DIR, {
      executablePath: EXECUTABLE,
      headless: HEADLESS,
      args: process.env.WORKER_ARGS_MIN === '1' ? MIN_ARGS : launch_args(),
      timeout: 60000,
      userAgent: UA,
      viewport: { width: 1366, height: 900 },
      locale: 'en-US',
      timezoneId: process.env.WORKER_TZ || 'Asia/Jakarta',
      bypassCSP: process.env.WORKER_CSP === '1',
      ignoreHTTPSErrors: true,
      extraHTTPHeaders: {
        // sec-ch-ua* is generated by the engine and must stay generated: a
        // hand-written header contradicts navigator.userAgentData and starves
        // the high-entropy hints Cloudflare requests via critical-ch.
        'accept-language': 'en-US,en;q=0.9',
      },
    });
    if (USE_INIT) {
      await persistent.addInitScript(INIT.replace('__PLATFORM__', SEC_PLATFORM === 'Windows' ? 'Win32' : SEC_PLATFORM === 'macOS' ? 'MacIntel' : 'Linux x86_64'));
    }
    persistent.on('close', () => { persistent = null; });
    return persistent;
  } finally {
    release();
  }
}

function touch_idle() {
  if (idle_timer) clearTimeout(idle_timer);
  idle_timer = setTimeout(async () => {
    if (browser) {
      try { await browser.close(); } catch (e) {}
      browser = null;
    }
    // The persistent context is a second browser process with its own lifetime;
    // closing only `browser` leaves ~700MB resident forever. On a metered host
    // (Railway bills RAM per minute) that is the difference between paying for
    // an idle Chromium 24/7 and paying only while a solve is running.
    if (persistent) {
      try { await persistent.close(); } catch (e) {}
      persistent = null;
    }
  }, IDLE_CLOSE_MS);
  if (idle_timer.unref) idle_timer.unref();
}

async function new_context(opts = {}) {
  if (USE_PROFILE && !opts.proxy) {
    const ctx = await get_profile();
    ctx.setDefaultTimeout(opts.timeout_ms || 60000);
    ctx.setDefaultNavigationTimeout(opts.timeout_ms || 60000);
    ctx.__persistent = true;
    return ctx;
  }
  const b = await get_browser();
  const ctx = await b.newContext({
    userAgent: opts.user_agent || UA,
    viewport: { width: 1366, height: 900 },
    screen: { width: 1366, height: 900 },
    locale: 'en-US',
    timezoneId: opts.timezone || 'Asia/Jakarta',
    deviceScaleFactor: 1,
    isMobile: false,
    hasTouch: false,
    bypassCSP: process.env.WORKER_CSP === '1',
    ignoreHTTPSErrors: true,
    proxy: parse_proxy(opts.proxy),
    extraHTTPHeaders: {
      'accept-language': 'en-US,en;q=0.9',
    },
  });
  ctx.setDefaultTimeout(opts.timeout_ms || 60000);
  ctx.setDefaultNavigationTimeout(opts.timeout_ms || 60000);
  if (USE_INIT) {
    await ctx.addInitScript(INIT.replace('__PLATFORM__', SEC_PLATFORM === 'Windows' ? 'Win32' : SEC_PLATFORM === 'macOS' ? 'MacIntel' : 'Linux x86_64'));
  }
  if (opts.hook_render) await ctx.addInitScript(RENDER_HOOK);
  return ctx;
}

// With a warm profile the jar holds cf_clearance for every site ever visited.
// Sending all of them puts a foreign domain's clearance in front of the one
// that matters, and Cloudflare challenges on the mismatch. Always scope the
// dump to the URL being solved.
async function dump_cookies(ctx, url) {
  try {
    const list = url ? await ctx.cookies(url) : await ctx.cookies();
    return list.map(c => ({
      name: c.name, value: c.value, domain: c.domain, path: c.path,
      expires: c.expires, httpOnly: c.httpOnly, secure: c.secure, sameSite: c.sameSite,
    }));
  } catch (e) {
    return [];
  }
}

function cookie_header(cookies) {
  return cookies.map(c => `${c.name}=${c.value}`).join('; ');
}

function netscape_jar(cookies) {
  const lines = ['# Netscape HTTP Cookie File', '# generated by solver-cf', ''];
  for (const c of cookies) {
    const domain = c.domain.startsWith('.') ? c.domain : '.' + c.domain.replace(/^\.*/, '');
    const include_sub = domain.startsWith('.') ? 'TRUE' : 'FALSE';
    const secure = c.secure ? 'TRUE' : 'FALSE';
    const exp = c.expires && c.expires > 0 ? Math.floor(c.expires) : 0;
    lines.push([domain, include_sub, c.path || '/', secure, exp, c.name, c.value].join('\t'));
  }
  return lines.join('\n') + '\n';
}

const CHALLENGE_TITLE = /just a moment|attention required|checking your browser|verifying you are human|performing security verification|please wait|verify you are human|^loading https?:/i;
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
// A page that is mid-challenge can leave any Playwright call pending forever,
// including teardown. Nothing here is awaited unbounded.
const bounded = (p, ms) => Promise.race([Promise.resolve(p).catch(() => {}), sleep(ms)]);

// Turnstile mounts its iframe inside a closed shadow root, so
// document.querySelector('iframe') finds nothing; frames() still does.
async function widget_frames(page) {
  const out = [];
  for (const f of page.frames()) {
    if (!/challenges\.cloudflare\.com|\/cdn-cgi\/challenge-platform\//.test(f.url())) continue;
    let box = null;
    try {
      const el = await f.frameElement();
      box = el ? await el.boundingBox() : null;
    } catch (e) {}
    out.push({ frame: f, box });
  }
  return out;
}

// Playwright resolves coordinates inside the frame itself, which beats any
// arithmetic against an iframe bounding box. Force-click bypasses the
// "Verifying…" overlay that intercepts pointer events.
async function click_widget(page) {
  const frames = await widget_frames(page);
  for (const { frame, box } of frames) {
    for (const sel of ['input[type="checkbox"]', 'label', '[role="checkbox"]', 'body']) {
      try {
        const loc = frame.locator(sel).first();
        if ((await loc.count()) === 0) continue;
        await loc.click({ force: true, timeout: 4000 });
        return true;
      } catch (e) {
        // fall through to the next selector
      }
    }
    if (box && box.width > 10) {
      for (const [fx, fy] of [[0.165, 0.77], [0.5, 0.5], [0.165, 0.5]]) {
        try {
          await page.mouse.click(box.x + box.width * fx, box.y + box.height * fy);
          return true;
        } catch (e) {}
      }
    }
  }
  return false;
}

// The widget mounts late and sometimes not at all; a reload usually fixes it.
async function ensure_widget(page, budget_ms, log, allow_reload = true) {
  const deadline = Date.now() + budget_ms;
  let reloads = 0;
  while (Date.now() < deadline) {
    const frames = await widget_frames(page);
    if (frames.length) return frames;
    if (allow_reload && Date.now() > deadline - budget_ms * 0.4 && reloads < 2) {
      reloads += 1;
      log.push('reload#' + reloads + ' (no widget)');
      try { await page.reload({ waitUntil: 'domcontentloaded', timeout: 30000 }); } catch (e) {}
      await sleep(2500);
      continue;
    }
    await sleep(500);
  }
  return [];
}

function sitekeys_in_frames(page) {
  const out = [];
  for (const f of page.frames()) {
    const m = f.url().match(/\/(0x4A{4,}[A-Za-z0-9_-]{6,})\//);
    if (m && !out.includes(m[1])) out.push(m[1]);
  }
  return out;
}

// Turnstile writes its token here whichever widget produced it.
async function read_token(page) {
  return page.evaluate(() => {
    const sel = 'input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"], [id^="cf-chl-widget-"][id$="_response"]';
    for (const el of document.querySelectorAll(sel)) {
      if (el.value) return el.value;
    }
    if (window.__tsToken) return window.__tsToken;
    // Callback-only widgets never write a hidden input; the token lives in
    // turnstile's own state and is only reachable through getResponse().
    try {
      if (window.turnstile && typeof window.turnstile.getResponse === 'function') {
        const t = window.turnstile.getResponse();
        if (t) return t;
        if (window.__tsWidget) {
          const t2 = window.turnstile.getResponse(window.__tsWidget);
          if (t2) return t2;
        }
      }
    } catch (e) {}
    return null;
  }).catch(() => null);
}

// Execution-mode widgets (invisible, interaction-only, execute) produce no
// token until execute() runs. Returns false when there is no such widget.
async function execute_widget(page, widget_id = null) {
  return page.evaluate((id) => {
    if (!window.turnstile || typeof window.turnstile.execute !== 'function') return false;
    try {
      if (id) window.turnstile.execute(id);
      else window.turnstile.execute();
      return true;
    } catch (e) { return false; }
  }, widget_id).catch(() => false);
}

// ---------------------------------------------------------------- turnstile
// Two paths, tried in order:
//   native  — the page already renders a widget: click it, read the token.
//   inject  — render our own widget on the same origin with the given sitekey.
async function solve_turnstile(opts) {
  const t0 = Date.now();
  const timeout = opts.timeout_ms || 60000;
  const ctx = await new_context(opts);
  const page = await ctx.newPage();
  const log = [];
  const ua = opts.user_agent || UA;

  const finish = async (token, method) => {
    const cookies = await dump_cookies(ctx, page.url());
    return {
      ok: true, token, method, elapsed_ms: Date.now() - t0,
      final_url: page.url(), title: await page.title().catch(() => ''),
      user_agent: ua, cookies, cookie_header: cookie_header(cookies),
      netscape: netscape_jar(cookies), log,
    };
  };

  try {
    try {
      await page.goto(opts.url, { waitUntil: 'domcontentloaded', timeout: Math.min(timeout, 40000) });
    } catch (e) {
      log.push('goto: ' + e.message.split('\n')[0]);
    }
    if (!/^https?:/.test(page.url())) throw new Error('navigation failed: ' + page.url());
    log.push('origin=' + new URL(page.url()).origin);
    // The page's own CF precursor has to finish before a second widget can
    // render; injecting into a half-initialised page yields error 300010.
    try { await page.waitForLoadState('load', { timeout: 15000 }); } catch (e) {}
    await sleep(2500);

    try {
      const early = await read_token(page);
      if (early) { log.push('token already present'); return await finish(early, 'page-widget'); }
    } catch (e) {}

    // Path A — the site's own widget.
    const native_frames = await ensure_widget(page, 15000, log);
    log.push('native_widgets=' + native_frames.length +
             (sitekeys_in_frames(page).length ? ' sitekey=' + sitekeys_in_frames(page)[0] : ''));
    if (native_frames.length) {
      const deadline = Date.now() + Math.min(timeout, 45000);
      let last = 0;
      let fired = false;
      while (Date.now() < deadline) {
        const token = await read_token(page);
        if (token) { log.push('native token'); return await finish(token, 'page-widget'); }
        // A widget in execution-mode renders no interactive box and stays
        // silent until execute() is called.
        if (!fired && Date.now() - t0 > 6000) {
          fired = await execute_widget(page);
          if (fired) log.push('native execute()');
        }
        if (Date.now() - last > 2500) { last = Date.now(); await click_widget(page); }
        await sleep(300);
      }
      log.push('native widget did not resolve');
    }

    // Path B — inject our own widget on the page's origin.
    const sitekey = opts.sitekey;
    if (!sitekey) throw new Error('sitekey required (no native widget resolved)');

    await page.evaluate(async () => {
      if (window.turnstile) return;
      await new Promise((resolve, reject) => {
        const s = document.createElement('script');
        s.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit&onload=__ts_api_ready';
        s.async = true;
        window.__ts_api_ready = resolve;
        s.onerror = () => reject(new Error('turnstile api load failed'));
        (document.head || document.documentElement).appendChild(s);
        setTimeout(() => (window.turnstile ? resolve() : reject(new Error('turnstile api timeout'))), 25000);
      });
    });
    log.push('api loaded');

    await page.evaluate(({ sitekey, action, cdata }) => {
      window.__tsToken = null; window.__tsErr = null;
      let host = document.getElementById('__ts_solver_host');
      if (!host) {
        host = document.createElement('div');
        host.id = '__ts_solver_host';
        host.style.cssText = 'position:fixed;left:8px;top:8px;z-index:2147483647;background:#fff;padding:2px';
        (document.body || document.documentElement).appendChild(host);
      }
      host.innerHTML = '';
      const el = document.createElement('div');
      host.appendChild(el);
      window.__tsWidget = window.turnstile.render(el, {
        sitekey, action: action || undefined, cdata: cdata || undefined,
        theme: 'light', language: 'en',
        retry: 'never', 'refresh-expired': 'manual',
        callback: (t) => { window.__tsToken = t; },
        'error-callback': (e) => { window.__tsErr = 'error-' + String(e || 'unknown'); },
        'timeout-callback': () => { window.__tsErr = window.__tsErr || 'widget-timeout'; },
        'unsupported-callback': () => { window.__tsErr = 'unsupported'; },
      });
    }, { sitekey, action: opts.action, cdata: opts.cdata });
    log.push('render()');

    const deadline = Date.now() + Math.min(timeout, 55000);
    let last = 0;
    let fired = false;
    while (Date.now() < deadline) {
      const token = await read_token(page);
      if (token) { log.push('injected token'); return await finish(token, 'widget-callback'); }
      const err = await page.evaluate(() => window.__tsErr).catch(() => null);
      if (err) { log.push('widget: ' + err); break; }
      // Invisible / execute-mode widgets stay idle until execute() is called.
      if (!fired && Date.now() - t0 > 4000) {
        fired = await execute_widget(page, await page.evaluate(() => window.__tsWidget).catch(() => null));
        if (fired) log.push('injected execute()');
      }
      if (Date.now() - last > 2500) { last = Date.now(); await click_widget(page); }
      await sleep(300);
    }
    throw new Error('no token (' + log.join(' | ') + ')');
  } finally {
    if (!ctx.__persistent) await bounded(ctx.close(), 8000);
    else await bounded(page.close(), 8000);
    touch_idle();
  }
}

// ---------------------------------------------------------------- clearance
async function solve_clearance(opts) {
  const t0 = Date.now();
  const timeout = opts.timeout_ms || 90000;
  const ctx = await new_context(opts);
  const page = await ctx.newPage();
  const log = [];
  const ua = opts.user_agent || UA;
  let status = 0;
  let doc = { status: 0, mitigated: null };
  page.on('response', (r) => {
    try {
      if (!r.request().isNavigationRequest()) return;
      if (r.frame() !== page.mainFrame()) return;
      const h = r.headers() || {};
      doc = { status: r.status(), mitigated: h['cf-mitigated'] || null };
    } catch (e) {}
  });

  // A page stuck mid-challenge can leave evaluate/frames calls pending
  // forever. Every observation is raced against a wall clock so the handler
  // always answers before the caller's HTTP budget expires.
  const guard = (p, ms, fallback) => Promise.race([
    Promise.resolve(p).catch(() => fallback),
    sleep(ms).then(() => fallback),
  ]);

  const snapshot = async () => {
    const cookies = await guard(dump_cookies(ctx, page.url()), 3000, []);
    const clearance = cookies.find(c => c.name === 'cf_clearance');
    const title = await guard(page.title(), 3000, '');
    const frames = await guard(widget_frames(page), 3000, []);
    // Served means: 200 from the origin and Cloudflare did not mitigate it.
    const served = doc.status >= 200 && doc.status < 300 && !doc.mitigated;
    const challenged = !served && (CHALLENGE_TITLE.test(title) || frames.length > 0);
    return { cookies, clearance, title, challenged, served, doc_status: doc.status, mitigated: doc.mitigated };
  };

  try {
    try {
      const resp = await page.goto(opts.url, { waitUntil: opts.wait_until || 'domcontentloaded', timeout: Math.min(timeout, 45000) });
      status = resp ? resp.status() : 0;
    } catch (e) {
      log.push('goto: ' + e.message.split('\n')[0]);
    }
    log.push('status=' + status);

    const deadline = Date.now() + timeout;
    const reload_marks = [0.3, 0.62].map(f => Date.now() + Math.floor(timeout * f));
    let reload_idx = 0;
    let last_click = 0;
    let saw_widget = false;
    let state = await snapshot();

    while (Date.now() < deadline) {
      state = await snapshot();
      if (state.clearance && state.served) {
        log.push('cleared: ' + state.doc_status + ' served');
        return await done(state, true);
      }
      // CF's own advice: a stalled interstitial usually clears on a reload.
      if (reload_idx < reload_marks.length && Date.now() > reload_marks[reload_idx] && state.challenged) {
        reload_idx += 1;
        log.push('reload#' + reload_idx);
        await bounded(page.reload({ waitUntil: 'domcontentloaded', timeout: 20000 }).catch(() => {}), 22000);
        last_click = 0;
        await sleep(1200);
        continue;
      }
      if (state.challenged && Date.now() - last_click > 3000) {
        last_click = Date.now();
        await click_widget(page);
      }
      if (state.challenged && !saw_widget) {
        saw_widget = (await ensure_widget(page, 2500, log, false)).length > 0;
      }
      await sleep(600);
    }

    state = await snapshot();
    // A cf_clearance cookie is written while the challenge is still running;
    // only an actually-served page proves it is valid.
    if (state.clearance && state.served) {
      log.push('clearance present at deadline, page served');
      return await done(state, true);
    }
    if (state.clearance) {
      log.push('clearance cookie present but page not served (status=' +
               state.doc_status + ' mitigated=' + state.mitigated + ')');
    }
    log.push('stalled: title=' + JSON.stringify(state.title.slice(0, 60)));
    return await done(state, false);

    async function done(s, ok) {
      const body = await bounded(page.evaluate(() => (document.body ? document.body.innerText.slice(0, 3000) : '')).catch(() => ''), 5000);
      return {
        ok,
        method: 'browser',
        status,
        final_url: page.url(),
        title: s.title,
        doc_status: s.doc_status,
        cf_mitigated: s.mitigated,
        elapsed_ms: Date.now() - t0,
        user_agent: ua,
        clearance: s.clearance ? s.clearance.value : null,
        cookies: s.cookies,
        cookie_header: cookie_header(s.cookies),
        netscape: netscape_jar(s.cookies),
        body_sample: body,
        log,
        error: ok ? null : 'challenge did not clear within ' + Math.round(timeout / 1000) + 's',
      };
    }
  } finally {
    if (!ctx.__persistent) await bounded(ctx.close(), 8000);
    else await bounded(page.close(), 8000);
    touch_idle();
  }
}

// ---------------------------------------------------------------- navigate
// Many sites (podcastmp3, snipcast-style downloaders) only mount the widget
// after the form is submitted. Fill the first text field, then press the
// primary control. Returns true if anything was pressed.
async function submit_form(page, opts, log) {
  const sample = opts.sample || 'https://open.spotify.com/episode/4rOoJ6Egrf8K2IrywzwOMk';
  const pattern = opts.trigger || 'download|convert|summar|get|start|continue|submit|verify|search';
  const re = new RegExp(pattern, 'i');

  const inputs = page.locator('input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]):not([type="submit"]), textarea');
  const n = await inputs.count().catch(() => 0);
  for (let i = 0; i < Math.min(n, 5); i++) {
    const el = inputs.nth(i);
    try {
      if (!(await el.isVisible())) continue;
      await el.fill(sample, { timeout: 4000 });
      log.push('filled[' + i + ']');
      break;
    } catch (e) {}
  }

  const buttons = page.locator('button, [role="button"], input[type="submit"]');
  const bn = await buttons.count().catch(() => 0);
  for (let i = 0; i < bn; i++) {
    const b = buttons.nth(i);
    try {
      if (!(await b.isVisible())) continue;
      const text = (
        (await b.innerText({ timeout: 1500 }).catch(() => '')) + ' ' +
        ((await b.getAttribute('value').catch(() => '')) || '')
      ).trim().replace(/\s+/g, ' ');
      if (!re.test(text)) continue;
      try { await b.click({ timeout: 5000 }); }
      catch (e) { await b.click({ timeout: 4000, force: true }).catch(() => {}); }
      log.push('clicked:' + text.slice(0, 24));
      return true;
    } catch (e) {}
  }
  log.push('no submit control matched /' + pattern + '/');
  return false;
}

async function navigate(opts) {
  const t0 = Date.now();
  const ctx = await new_context(opts);
  const page = await ctx.newPage();
  const log = [];
  try {
    const resp = await page.goto(opts.url, { waitUntil: opts.wait_until || 'domcontentloaded', timeout: opts.timeout_ms || 45000 });
    await sleep(Number(opts.settle_ms || 1200));
    if (opts.submit) {
      await submit_form(page, opts, log);
      await sleep(Number(opts.post_submit_ms || 2000));
    }
    await ensure_widget(page, Number(opts.widget_wait_ms || 15000), log);
    const cookies = await dump_cookies(ctx, page.url());
    const sites = await page.evaluate(() => window.__tsSites || []).catch(() => []);
    const frame_keys = sitekeys_in_frames(page).map(k => ({ sitekey: k, source: 'widget-frame' }));
    return {
      ok: true,
      status: resp ? resp.status() : 0,
      final_url: page.url(),
      title: await page.title().catch(() => ''),
      html: (await page.content().catch(() => '')).slice(0, 300000),
      render_sites: sites,
      widget_sitekeys: frame_keys,
      frames_seen: page.frames().map(f => f.url().slice(0, 120)),
      widget_frames: (await widget_frames(page)).map(f => f.frame.url()).slice(0, 5),
      scripts: await page.evaluate(() => Array.from(document.scripts).map(s => s.src).filter(s => /^https?:/.test(s))).catch(() => []),
      submitted: !!opts.submit,
      log,
      user_agent: opts.user_agent || UA,
      cookies,
      cookie_header: cookie_header(cookies),
      netscape: netscape_jar(cookies),
      elapsed_ms: Date.now() - t0,
    };
  } finally {
    if (!ctx.__persistent) await bounded(ctx.close(), 8000);
    else await bounded(page.close(), 8000);
    touch_idle();
  }
}

// ---------------------------------------------------------------- server
const ROUTES = { turnstile: solve_turnstile, clearance: solve_clearance, navigate };

function send(res, code, body) {
  const payload = JSON.stringify(body);
  res.writeHead(code, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(payload) });
  res.end(payload);
}

const server = http.createServer((req, res) => {
  if (req.method === 'GET' && req.url === '/health') {
    return send(res, 200, {
      ok: true,
      browser_connected: !!((browser && browser.isConnected()) || (persistent && persistent.pages)),
      profile: USE_PROFILE ? PROFILE_DIR : null,
      chrome: EXECUTABLE,
      version: CHROME_VERSION,
      headless: HEADLESS,
      user_agent: UA,
    });
  }
  if (req.method === 'POST' && req.url === '/shutdown') {
    send(res, 200, { ok: true });
    setTimeout(() => process.exit(0), 100);
    return;
  }
  const route = req.url.split('?')[0].replace(/^\//, '');
  const handler = ROUTES[route];
  if (req.method !== 'POST' || !handler) return send(res, 404, { ok: false, error: 'no route ' + req.url });

  let raw = '';
  req.on('data', (c) => { raw += c; if (raw.length > 5e6) req.destroy(); });
  req.on('end', async () => {
    let opts = {};
    try { opts = raw ? JSON.parse(raw) : {}; } catch (e) { return send(res, 400, { ok: false, error: 'bad json' }); }
    const started = Date.now();
    try {
      const result = await handler(opts);
      send(res, 200, result);
    } catch (e) {
      send(res, 200, {
        ok: false,
        error: (e && e.message) || String(e),
        elapsed_ms: Date.now() - started,
        user_agent: UA,
      });
    }
  });
});

server.listen(PORT, '127.0.0.1', () => {
  const p = server.address().port;
  console.log(JSON.stringify({ ready: true, port: p, chrome: EXECUTABLE, version: CHROME_VERSION, headless: HEADLESS }));
});

process.on('SIGTERM', async () => { try { if (persistent) await persistent.close(); if (browser) await browser.close(); } catch (e) {} process.exit(0); });
process.on('SIGINT', async () => { try { if (browser) await browser.close(); } catch (e) {} process.exit(0); });
