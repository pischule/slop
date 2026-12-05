/**
 * Regenerates docs/screenshot.png from the fictional demo certificate.
 *
 * Starts Vite, opens the app in headless Chromium, loads the sample PDF, enters
 * a patronymic and saves the viewport at the same size as the README image.
 *
 * Usage: node scripts/screenshot.ts [--out docs/screenshot.png] [--port 5175]
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { chromium, type Browser } from 'playwright';
import { createServer } from 'vite';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const sample = path.join(root, 'samples', 'iin-sample.pdf');
const args = process.argv.slice(2);

function flagValue(name: string): string | undefined {
  const index = args.indexOf(`--${name}`);
  if (index < 0) return undefined;
  const value = args[index + 1];
  if (!value) throw new Error(`--${name} needs a value`);
  return value;
}

const out = path.resolve(flagValue('out') ?? path.join(root, 'docs', 'screenshot.png'));
const port = Number(flagValue('port') ?? 5175);

const server = await createServer({
  root,
  logLevel: 'warn',
  server: { port, strictPort: true },
});

let browser: Browser | undefined;

try {
  await server.listen();
  const url = server.resolvedUrls?.local[0];
  if (!url) throw new Error('Vite did not expose a local URL');

  browser = await chromium.launch();
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1000 },
    deviceScaleFactor: 2,
    colorScheme: 'light',
  });

  await page.goto(url);
  await page.setInputFiles('#file', sample);
  await page.getByText(/Найдено полей «null»: 2/).waitFor();
  await page.locator('.highlight').first().waitFor();
  await page.getByLabel('Отчество').fill('ИВАНОВИЧ');
  await page.getByRole('button', { name: 'Создать PDF' }).waitFor({ state: 'visible' });

  // Let the preview canvas and the highlight animation settle.
  await page.waitForTimeout(300);

  fs.mkdirSync(path.dirname(out), { recursive: true });
  await page.screenshot({ path: out, type: 'png' });
  console.log(`screenshot → ${out}`);
} finally {
  await browser?.close();
  await server.close();
}
