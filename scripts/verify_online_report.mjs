import { chromium } from 'playwright';
import fs from 'node:fs';
import path from 'node:path';

function arg(name) { const i = process.argv.indexOf(name); return i >= 0 ? process.argv[i + 1] : null; }
const url = arg('--url'); const out = arg('--out') || 'online-report.json';
if (!url) { console.error('Usage: node verify_online_report.mjs --url <URL> [--out file.json]'); process.exit(2); }
const result = { schema_version: '1.0', url, accessed_at: new Date().toISOString(), status: 'ERROR', final_url: null, title: '', text: '', screenshot: null, error: null };
try {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  const response = await page.goto(url, { waitUntil: 'networkidle', timeout: 60000 });
  await page.waitForTimeout(5000);
  result.final_url = page.url(); result.http_status = response?.status() ?? null;
  result.title = await page.title(); result.text = (await page.locator('body').innerText()).slice(0, 200000);
  const screenshot = path.join(path.dirname(out), path.basename(out, path.extname(out)) + '.png');
  await page.screenshot({ path: screenshot, fullPage: true }); result.screenshot = screenshot; result.status = 'OK';
  await browser.close();
} catch (e) { result.error = String(e.message || e); }
fs.writeFileSync(out, JSON.stringify(result, null, 2), 'utf8');
console.log(out);
