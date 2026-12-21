// Only called by the owned PG/Web runner with a real test_ BFF session.
const fs = require('node:fs');
const assert = require('node:assert/strict');
const path = require('node:path');
const os = require('node:os');
const { chromium } = require(path.resolve(__dirname, '../../baby_panel_for_cecilia/node_modules/playwright'));

(async () => {
  const input = JSON.parse(fs.readFileSync(0, 'utf8'));
  assert.equal(input.base, 'http://127.0.0.2:3089');
  assert.match(input.cookie, /growdesk_web=/);
  assert.ok(input.screenshotDirectory.startsWith('/tmp/'));
  fs.mkdirSync(input.screenshotDirectory, { recursive: true });
  let executablePath = chromium.executablePath();
  if (!fs.existsSync(executablePath)) {
    const cache = path.join(os.homedir(), '.cache/ms-playwright');
    executablePath = fs.readdirSync(cache).filter(name => /^chromium-\d+$/.test(name)).sort().reverse()
      .flatMap(name => ['chrome-linux-arm64/chrome', 'chrome-linux64/chrome'].map(binary => path.join(cache, name, binary)))
      .find(binary => fs.existsSync(binary));
    assert.ok(executablePath);
  }
  const browser = await chromium.launch({ headless: true, executablePath });
  try {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
    // This production-mode artifact issues a Secure cookie; the owned HTTP
    // listener receives the real login cookie header and verifies it normally.
    await context.setExtraHTTPHeaders({ Cookie: input.cookie });
    await context.route('**/*', route => new URL(route.request().url()).origin === input.base ? route.continue() : route.abort());
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(input.base + '/settings');
    await page.getByRole('heading', { name: '设置', exact: true }).waitFor();
    await page.getByRole('heading', { name: 'AI 模型设置', exact: true }).waitFor();
    await page.waitForFunction(() => {
      const select = document.querySelector('[aria-label="每日日报 API 配置"]');
      return select && !select.disabled;
    });
    assert.equal(await page.locator('#ai-models details').count(), 0);
    for (const label of ['每日日报', '育儿建议', '记录解析', '营养识别', '生长记录 OCR', '医疗单据 OCR', '语音记录整理']) {
      assert.ok(await page.locator('section').getByRole('combobox', { name: label + ' API 配置', exact: true }).first().isVisible());
    }
    const daily = page.locator('section[aria-label="每日日报"]');
    await daily.getByRole('combobox', { name: '每日日报 API 配置', exact: true }).selectOption('test_fast');
    const saved = page.waitForResponse(response => response.url().endsWith('/api/ai/preferences') && response.request().method() === 'PUT' && response.status() === 200);
    await daily.getByRole('button', { name: '保存', exact: true }).click();
    const payload = await (await saved).json();
    assert.equal(payload.data.feature, 'daily_summary');
    assert.equal(payload.data.profileId, 'test_fast');
    await page.reload();
    await page.waitForFunction(() => document.querySelector('[aria-label="每日日报 API 配置"]')?.value === 'test_fast');
    assert.equal(await page.getByRole('link', { name: '设置', exact: true }).getAttribute('aria-current'), 'page');
    await page.screenshot({ path: path.join(input.screenshotDirectory, 'settings-390.png'), fullPage: true });
    await page.setViewportSize({ width: 320, height: 740 });
    assert.ok(await page.getByRole('link', { name: '设置', exact: true }).isVisible());
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false);
    await page.screenshot({ path: path.join(input.screenshotDirectory, 'settings-320.png'), fullPage: true });
    await page.setViewportSize({ width: 1280, height: 900 });
    const navigation = page.getByRole('link', { name: '设置', exact: true });
    assert.ok(await navigation.isVisible());
    assert.equal(await navigation.getAttribute('href'), '/settings');
    assert.equal(await navigation.getAttribute('aria-current'), 'page');
    await page.screenshot({ path: path.join(input.screenshotDirectory, 'settings-1280.png'), fullPage: true });
    assert.deepEqual(errors, []);
    console.log('PASS real Next settings direct login restore, expanded controls, save/reload, mobile/desktop direct navigation and screenshots');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
