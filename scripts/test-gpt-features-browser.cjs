// Called only with the owned runner's real test_ BFF session and loopback URL.
const fs = require('node:fs');
const assert = require('node:assert/strict');
const path = require('node:path');
const os = require('node:os');
const { chromium } = require(path.resolve(__dirname, '../../baby_panel_for_cecilia/node_modules/playwright'));

(async () => {
  const input = JSON.parse(fs.readFileSync(0, 'utf8'));
  assert.equal(input.base, 'http://127.0.0.2:3089');
  assert.match(input.cookie, /growdesk_web=/);
  assert.equal(input.screenshotDirectory, '/tmp/growdesk-gpt-features-screenshots-20261023');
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
  const rows = [
    ['每日日报', 'daily_summary', false], ['育儿建议', 'tips', false],
    ['记录解析', 'record_parse', false], ['营养识别', 'nutrition_parse', true],
    ['生长记录 OCR', 'growth_ocr', true], ['医疗单据 OCR', 'medical_ocr', true],
    ['语音记录整理', 'voice', false],
  ];
  try {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
    await context.setExtraHTTPHeaders({ Cookie: input.cookie });
    await context.route('**/*', route => new URL(route.request().url()).origin === input.base ? route.continue() : route.abort());
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(input.base + '/settings');
    await page.getByRole('heading', { name: 'AI 模型设置', exact: true }).waitFor();
    for (const [label, feature, vision] of rows) {
      const row = page.locator(`section[aria-label="${label}"]`);
      const source = row.getByRole('combobox', { name: label + ' 模型来源', exact: true });
      await source.selectOption('chatgpt');
      await page.waitForFunction(label => {
        const select = document.querySelector(`[aria-label="${label} ChatGPT 账号"]`);
        return select && !select.disabled && [...select.options].some(option => option.value === 'test.gpt.profile.alpha');
      }, label);
      await row.getByRole('combobox', { name: label + ' ChatGPT 账号', exact: true }).selectOption('test.gpt.profile.alpha');
      const model = row.getByRole('combobox', { name: label + ' 模型', exact: true });
      const modelId = vision ? 'test-gpt-vision' : 'test-gpt-text';
      await page.waitForFunction(({ label, modelId }) => {
        const select = document.querySelector(`[aria-label="${label} 模型"]`);
        return select && !select.disabled && [...select.options].some(option => option.value === modelId);
      }, { label, modelId });
      if (vision) assert.equal(await model.locator('option[value="test-gpt-text"]').count(), 0);
      await model.selectOption(modelId);
      const save = row.getByRole('button', { name: '保存', exact: true });
      if (await save.isEnabled()) {
        const saved = page.waitForResponse(response => response.url().endsWith('/api/ai/preferences')
          && response.request().method() === 'PUT' && response.request().postDataJSON().feature === feature);
        await save.click();
        const response = await saved;
        assert.equal(response.status(), 200);
        assert.deepEqual((await response.json()).data, {
          feature, source: 'chatgpt', profileId: 'test.gpt.profile.alpha', modelId,
        });
      }
    }
    await page.reload();
    for (const [label, , vision] of rows) {
      await page.waitForFunction(({ label, modelId }) => {
        return document.querySelector(`[aria-label="${label} 模型来源"]`)?.value === 'chatgpt'
          && document.querySelector(`[aria-label="${label} ChatGPT 账号"]`)?.value === 'test.gpt.profile.alpha'
          && document.querySelector(`[aria-label="${label} 模型"]`)?.value === modelId;
      }, { label, modelId: vision ? 'test-gpt-vision' : 'test-gpt-text' });
    }
    for (const width of [320, 390, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate(() => window.scrollTo(0, 0));
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false);
      const settings = page.getByRole('link', { name: '设置', exact: true });
      assert.ok(await settings.isVisible());
      assert.equal(await settings.getAttribute('aria-current'), 'page');
      await page.screenshot({ path: path.join(input.screenshotDirectory, `settings-gpt-${width}.png`), fullPage: true });
    }
    assert.deepEqual(errors, []);
    console.log('PASS real settings UI selects/saves/restores ChatGPT for all seven features, filters vision models and fits 320/390/1280px');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.stack || error.message); process.exitCode = 1; });
