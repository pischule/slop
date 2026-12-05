#!/usr/bin/env node
/**
 * Builds a demo certificate with fictional data and `null` in the patronymic
 * field, so the app can be shown and tested without anyone's real document.
 *
 * Layout follows a real Kazakh IIN certificate: two language columns, the same
 * rows and typography. The fonts are the bundled Tinos faces (metric clone of
 * Times New Roman), data is made up, and a faint watermark says so.
 *
 * Usage: node scripts/make-sample.ts
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import fontkit from '@pdf-lib/fontkit';
import { degrees, PDFDocument, rgb, type PDFFont, type RGB } from 'pdf-lib';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const fonts = path.join(root, 'src', 'fonts');
const out = path.join(root, 'samples', 'iin-sample.pdf');

const fontBytes = (name: string): Uint8Array => new Uint8Array(fs.readFileSync(path.join(fonts, name)));

const doc = await PDFDocument.create();
doc.registerFontkit(fontkit);

const regular = await doc.embedFont(fontBytes('Tinos-Regular.ttf'));
const bold = await doc.embedFont(fontBytes('Tinos-Bold.ttf'));
const italic = await doc.embedFont(fontBytes('Tinos-Italic.ttf'));

const page = doc.addPage([842, 595]);
const black = rgb(0, 0, 0);

interface CentredOptions {
  font: PDFFont;
  size: number;
  y: number;
  left: number;
  right: number;
  color?: RGB;
  opacity?: number;
}

/** Draw text centred inside a column. */
function centred(text: string, { font, size, y, left, right, color = black, opacity = 1 }: CentredOptions): void {
  const width = font.widthOfTextAtSize(text, size);
  page.drawText(text, {
    x: (left + right) / 2 - width / 2,
    y,
    size,
    font,
    color,
    opacity,
  });
}

interface Column {
  left: number;
  right: number;
  valueX: number;
  title: [string, string];
  label: string;
  rows: Array<[string, string]>;
  footnote: string;
}

const columns: Column[] = [
  {
    left: 40,
    right: 400,
    valueX: 150,
    title: ['Жеке сәйкестендіру нөмірін', 'тіркеу туралы куәлік'],
    label: 'Жеке Сәйкестендіру Нөмірі (ЖСН):',
    rows: [
      ['Тегі', 'ИВАНОВ'],
      ['Аты', 'ИВАН'],
      ['Әкесінің аты', 'null'],
      ['Туған күні', '01.01.1990 ж.'],
      ['Туған жері', 'Беларусь'],
      ['Берген мекеме', 'ҚР Ішкі Істер министрлігі'],
      ['Берілген кезі', '12.01.2026 ж.'],
    ],
    footnote: 'Жеке басты куәландыратын құжатты ұсынған кезде жарамды',
  },
  {
    left: 442,
    right: 802,
    valueX: 552,
    title: ['Свидетельство о регистрации', 'индивидуального идентификационного номера'],
    label: 'Индивидуальный Идентификационный Номер (ИИН):',
    rows: [
      ['Фамилия', 'ИВАНОВ'],
      ['Имя', 'ИВАН'],
      ['Отчество', 'null'],
      ['Дата рождения', '01.01.1990 г.'],
      ['Место рождения', 'Беларусь'],
      ['Орган выдачи', 'Министерство внутренних дел РК'],
      ['Дата выдачи', '12.01.2026 г.'],
    ],
    footnote: 'Действительно только при предъявлении документа, удостоверяющего личность',
  },
];

const registrationNumber = '000123456789';
const iin = '010190300125';

// Faint watermark so nobody mistakes the file for a real document.
page.drawText('ОБРАЗЕЦ · ДАННЫЕ ВЫМЫШЛЕНЫ', {
  x: 96,
  y: 128,
  size: 34,
  font: bold,
  color: rgb(0.55, 0.58, 0.65),
  opacity: 0.14,
  rotate: degrees(22),
});

for (const column of columns) {
  centred(column.title[0], { font: bold, size: 17, y: 470, left: column.left, right: column.right });
  centred(column.title[1], { font: bold, size: 13, y: 449, left: column.left, right: column.right });
  centred(registrationNumber, { font: bold, size: 12.5, y: 429, left: column.left, right: column.right });
  centred(column.label, { font: regular, size: 13, y: 408, left: column.left, right: column.right });
  centred(iin, { font: bold, size: 22, y: 372, left: column.left, right: column.right });

  let y = 322;
  for (const [label, value] of column.rows) {
    page.drawText(label, { x: column.left, y, size: 13, font: regular, color: black });
    page.drawText(value, {
      x: column.valueX,
      y,
      size: 13,
      font: bold,
      color: black,
    });
    y -= 18;
  }

  page.drawText(column.footnote, {
    x: column.left,
    y: 78,
    size: 8.5,
    font: italic,
    color: black,
  });
}

doc.setTitle('Образец свидетельства ИИН (вымышленные данные)');
doc.setSubject('Демонстрационный документ: имя и номер вымышлены, отчество — null');
doc.setAuthor('iin-patronymic-editor');
doc.setProducer('iin-patronymic-editor');

fs.mkdirSync(path.dirname(out), { recursive: true });
fs.writeFileSync(out, await doc.save());
console.log(`sample → ${out}`);
