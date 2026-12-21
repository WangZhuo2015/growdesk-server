// Called only by the owned PG/Web runner. No production URLs or credentials.
const fs = require('node:fs');
const assert = require('node:assert/strict');
const path = require('node:path');
const os = require('node:os');
const { chromium } = require(path.resolve(__dirname, '../../baby_panel_for_cecilia/node_modules/playwright'));

(async () => {
  const input = JSON.parse(fs.readFileSync(0, 'utf8'));
  assert.equal(input.base, 'http://127.0.0.2:3089');
  assert.match(input.nickname, /^test_/);
  assert.ok(input.screenshot.startsWith('/tmp/'));
  let executablePath = chromium.executablePath();
  if (!fs.existsSync(executablePath)) {
    const cache = path.join(os.homedir(), '.cache/ms-playwright');
    const installed = fs.readdirSync(cache).filter(name => /^chromium-\d+$/.test(name)).sort().reverse();
    executablePath = installed.flatMap(name => ['chrome-linux-arm64/chrome', 'chrome-linux64/chrome'].map(binary => path.join(cache, name, binary))).find(binary => fs.existsSync(binary));
    assert.ok(executablePath, 'Install a Chromium executable before running the browser check');
  }
  const browser = await chromium.launch({ headless: true, executablePath });
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    // The production artifact uses a Secure __Host cookie. This owned listener
    // is HTTP, so send the real BFF login cookie as a request header. Secure
    // cookie storage is not the behavior under test; the API verifies it normally.
    await context.setExtraHTTPHeaders({ Cookie: input.cookie });
    await context.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== input.base) return route.abort();
      // Match the public nginx asset-prefix rewrite using real artifact bytes.
      url.pathname = url.pathname.replace(/^\/_mcp-assets\/_next\/static\//, '/_next/static/');
      return route.continue({ url: url.href });
    });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(input.base + '/family/ai-usage?babyId=' + encodeURIComponent(input.babyId));
    await page.getByText('AI 连接与 MCP 访问统计', { exact: true }).waitFor();
    await page.getByText(input.nickname, { exact: false }).waitFor();
    const refreshed = page.waitForResponse(response => response.url().includes('/api/mcp/usage') && response.status() === 200);
    await page.getByRole('button', { name: '刷新', exact: true }).click();
    const payload = await (await refreshed).json();
    assert.equal(payload.data.baby.id, input.babyId);
    await page.getByRole('button', { name: '刷新', exact: true }).waitFor();
    assert.deepEqual(errors, []);
    await page.screenshot({ path: input.screenshot, fullPage: true });
    console.log('PASS authenticated usage dashboard initial render and refresh; no browser page errors; Chromium ' + browser.version());
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
