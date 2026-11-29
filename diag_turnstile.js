// solver-cf · diag_turnstile.js · Node + playwright-core — dump the CF challenge
// network conversation for a page so a silent widget becomes a readable verdict.
//   node diag_turnstile.js <url> [sitekey]
const path = require('path');
// playwright-core hard-refuses android at import time; the browser is real
// Chromium from Termux, so present the host as linux before the require.
Object.defineProperty(process, 'platform', { value: 'linux', configurable: true });
const { chromium } = require(path.join(process.env.HOME, 'playwright-mcp/node_modules/playwright-core'));

const UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36';
const url = process.argv[2];
const sitekey = process.argv[3] || '';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({
    headless: true,
    executablePath: '/data/data/com.termux/files/usr/bin/chromium-browser',
    args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu',
           '--use-gl=swiftshader', '--disable-blink-features=AutomationControlled'],
  });
  const ctx = await browser.newContext({ userAgent: UA, viewport: { width: 1366, height: 768 } });
  const page = await ctx.newPage();

  const seen = [];
  page.on('response', async (r) => {
    const u = r.url();
    if (!u.includes('challenges.cloudflare.com') && !u.includes('challenge-platform')) return;
    let body = '';
    try {
      const ct = (r.headers()['content-type'] || '').toLowerCase();
      if (ct.includes('json') || ct.includes('text')) body = (await r.text()).replace(/\s+/g, ' ').slice(0, 400);
    } catch (e) {}
    const line = `${r.status()} ${u.replace(/^https:\/\/challenges\.cloudflare\.com/, '')} :: ${body}`;
    if (!seen.includes(line)) { seen.push(line); console.log('[net]', line); }
  });
  page.on('framenavigated', (f) => {
    const u = f.url();
    if (u.includes('challenges.cloudflare.com')) console.log('[frame]', u.slice(0, 160));
  });
  page.on('console', (m) => {
    const t = m.text();
    if (/turnstile|challenge|error/i.test(t)) console.log('[console]', t.slice(0, 200));
  });

  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45000 }).catch((e) => console.log('[goto]', e.message.split('\n')[0]));
  await page.waitForLoadState('load', { timeout: 15000 }).catch(() => {});
  await sleep(4000);

  const frames = page.frames().filter((f) => f.url().includes('challenges.cloudflare.com'));
  console.log('[widgets]', frames.length);
  for (const f of frames) {
    const el = await f.frameElement().catch(() => null);
    const box = el ? await el.boundingBox().catch(() => null) : null;
    console.log('[box]', JSON.stringify(box), f.url().slice(0, 120));
  }

  // Click the widget like a user, then watch what CF answers.
  for (const f of frames) {
    const el = await f.frameElement().catch(() => null);
    const box = el ? await el.boundingBox().catch(() => null) : null;
    if (box && box.width > 10) {
      for (const [fx, fy] of [[0.165, 0.77], [0.5, 0.5]]) {
        await page.mouse.click(box.x + box.width * fx, box.y + box.height * fy).catch(() => {});
        await sleep(700);
      }
      break;
    }
  }
  await sleep(12000);

  const state = await page.evaluate(() => {
    const sel = 'input[name="cf-turnstile-response"], [id^="cf-chl-widget-"][id$="_response"]';
    const vals = [...document.querySelectorAll(sel)].map((e) => e.value || '(empty)');
    return {
      inputs: vals,
      getResponse: (() => { try { return window.turnstile ? window.turnstile.getResponse() : '(no api)'; } catch (e) { return 'err'; } })(),
      title: document.title,
    };
  }).catch((e) => ({ err: e.message }));
  console.log('[state]', JSON.stringify(state));
  console.log('[sitekey]', sitekey);
  await browser.close();
})().catch((e) => { console.error('[fatal]', e.message); process.exit(1); });
