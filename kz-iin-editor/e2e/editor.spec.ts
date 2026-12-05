import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { expect, test } from '@playwright/test';
import * as pdfjs from 'pdfjs-dist/legacy/build/pdf.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const sample = path.join(here, '..', 'samples', 'iin-sample.pdf');

test('finds the null fields, fills the patronymic and downloads an edited PDF', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: /Редактор отчества/ })).toBeVisible();

  await page.setInputFiles('#file', sample);

  await expect(page.getByText(/Найдено полей «null»: 2/)).toBeVisible();
  await expect(page.getByText(/Әкесінің аты, Отчество/)).toBeVisible();
  await expect(page.locator('.highlight')).toHaveCount(2);

  const fill = page.getByLabel('Отчество');
  await fill.fill('иванович');
  await expect(fill).toHaveValue('ИВАНОВИЧ');

  await page.getByRole('button', { name: 'Создать PDF' }).click();

  await expect(page.getByRole('heading', { name: 'Готово' })).toBeVisible();
  await expect(page.getByText(/Подставлено полей: 2\./)).toBeVisible();

  const downloadPromise = page.waitForEvent('download');
  await page.getByRole('link', { name: 'Скачать PDF' }).click();
  const download = await downloadPromise;

  expect(download.suggestedFilename()).toBe('iin-sample-filled.pdf');

  const filePath = test.info().outputPath('iin-sample-filled.pdf');
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  await download.saveAs(filePath);

  // Parse the file the app produced, exactly as a PDF viewer would.
  const pdf = await pdfjs.getDocument({ data: new Uint8Array(fs.readFileSync(filePath)), isEvalSupported: false })
    .promise;
  expect(pdf.numPages).toBe(1);

  const content = await (await pdf.getPage(1)).getTextContent();
  const replaced = content.items.filter((item) => 'str' in item && item.str === 'ИВАНОВИЧ');
  expect(replaced).toHaveLength(2);

  await pdf.destroy();
});
