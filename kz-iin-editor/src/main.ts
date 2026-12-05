import './style.css';

import * as pdfjs from 'pdfjs-dist';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import pdfWorkerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url';

import { DEFAULT_SEARCH, collectTargets, coverRect, renderPdf, type Target, type TextItemLike } from './core.ts';

pdfjs.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

/* ------------------------------------------------------------------ elements */

function el<T extends Element>(selector: string): T {
  const node = document.querySelector<T>(selector);
  if (!node) throw new Error(`Element not found: ${selector}`);
  return node;
}

const els = {
  drop: el<HTMLElement>('#drop'),
  dropTitle: el<HTMLParagraphElement>('#dropTitle'),
  file: el<HTMLInputElement>('#file'),
  error: el<HTMLParagraphElement>('#error'),
  workspace: el<HTMLElement>('#workspace'),
  fileName: el<HTMLSpanElement>('#fileName'),
  pageInfo: el<HTMLSpanElement>('#pageInfo'),
  reset: el<HTMLButtonElement>('#reset'),
  canvas: el<HTMLCanvasElement>('#canvas'),
  highlights: el<HTMLDivElement>('#highlights'),
  fill: el<HTMLInputElement>('#fill'),
  found: el<HTMLParagraphElement>('#found'),
  apply: el<HTMLButtonElement>('#apply'),
  status: el<HTMLParagraphElement>('#status'),
  result: el<HTMLElement>('#result'),
  resultCanvas: el<HTMLCanvasElement>('#resultCanvas'),
  download: el<HTMLAnchorElement>('#download'),
  resultNote: el<HTMLParagraphElement>('#resultNote'),
};

/* --------------------------------------------------------------------- state */

interface AppState {
  name: string;
  bytes: Uint8Array | null;
  pdf: PDFDocumentProxy | null;
  targets: Target[];
  resultUrl: string | null;
  fontCache: Map<string, Promise<Uint8Array>>;
  busy: boolean;
}

const state: AppState = {
  name: '',
  bytes: null,
  pdf: null,
  targets: [],
  resultUrl: null,
  fontCache: new Map(),
  busy: false,
};

/* ---------------------------------------------------------------- rendering */

async function renderPage(pdf: PDFDocumentProxy, pageNumber: number, canvas: HTMLCanvasElement): Promise<void> {
  const page = await pdf.getPage(pageNumber);
  const base = page.getViewport({ scale: 1 });
  const ratio = window.devicePixelRatio || 1;
  const cssWidth = Math.max(240, canvas.parentElement?.clientWidth || base.width);
  const viewport = page.getViewport({ scale: (cssWidth / base.width) * ratio });

  canvas.width = Math.max(1, Math.floor(viewport.width));
  canvas.height = Math.max(1, Math.floor(viewport.height));
  canvas.style.width = '100%';
  canvas.style.height = 'auto';

  const context = canvas.getContext('2d', { alpha: false });
  if (!context) throw new Error('2D canvas context is unavailable');
  await page.render({ canvasContext: context, viewport }).promise;
}

/* -------------------------------------------------------------- file loading */

async function loadFile(file?: File): Promise<void> {
  if (!file) return;
  if (!/\.pdf$/i.test(file.name) && file.type !== 'application/pdf') {
    showError('Это не похоже на PDF. Нужен файл .pdf');
    return;
  }
  setBusy(true, 'Читаем документ…');
  hideError();
  revokeResult();

  try {
    const bytes = new Uint8Array(await file.arrayBuffer());
    state.name = file.name;
    state.bytes = bytes;
    state.pdf = await pdfjs.getDocument({ ...pdfjsOptions(), data: bytes.slice() }).promise;
    state.fontCache.clear();

    els.workspace.hidden = false;
    els.result.hidden = true;
    els.fileName.textContent = file.name;
    els.dropTitle.textContent = 'Загрузить другой PDF';
    els.pageInfo.textContent = `${state.pdf.numPages} ${plural(state.pdf.numPages, 'страница', 'страницы', 'страниц')}`;
    els.drop.classList.add('drop--compact');

    await scan();
    await renderPage(state.pdf, 1, els.canvas);
    await drawHighlights();

    els.fill.value = '';
    els.fill.focus();
    setBusy(false);
  } catch (error) {
    console.error(error);
    setBusy(false);
    reset();
    showError('Не удалось открыть PDF. Возможно, он повреждён или защищён паролем.');
  }
}

function reset(): void {
  hideError();
  state.name = '';
  state.bytes = null;
  state.pdf = null;
  state.targets = [];
  revokeResult();
  els.workspace.hidden = true;
  els.result.hidden = true;
  els.drop.classList.remove('drop--compact');
  els.dropTitle.textContent = 'Перетащите PDF сюда';
  els.file.value = '';
  els.highlights.replaceChildren();
}

/* ---------------------------------------------------------- finding "null" */

async function scan(): Promise<void> {
  const pdf = state.pdf;
  if (!pdf) return;
  setBusy(true, 'Ищем пустые поля…');

  const targets: Target[] = [];
  for (let number = 1; number <= pdf.numPages; number += 1) {
    const page = await pdf.getPage(number);
    // Resolves fonts, so bold / italic can be detected for each text run.
    await page.getOperatorList();
    const content = await page.getTextContent();
    const items: TextItemLike[] = [];
    for (const item of content.items) {
      if (!('str' in item)) continue;
      items.push({
        str: item.str,
        width: item.width,
        height: item.height,
        transform: item.transform,
        fontName: item.fontName,
      });
    }
    targets.push(
      ...collectTargets({
        items,
        commonObjs: page.commonObjs,
        pageIndex: number - 1,
        pageNumber: number,
        search: DEFAULT_SEARCH,
      }),
    );
  }

  state.targets = targets;
  els.found.textContent = targets.length
    ? `Найдено полей «${DEFAULT_SEARCH}»: ${targets.length} — ${targets.map((target) => target.label || 'без подписи').join(', ')}`
    : `В этом PDF нет значений «${DEFAULT_SEARCH}».`;
  setBusy(false);
}

async function drawHighlights(): Promise<void> {
  els.highlights.replaceChildren();
  const pdf = state.pdf;
  if (!pdf || !state.targets.length) return;

  const page = await pdf.getPage(1);
  const viewport = page.getViewport({ scale: 1 });

  for (const target of state.targets.filter((item) => item.pageIndex === 0)) {
    const rect = coverRect(target.geo, 1.5);
    const [x0, y0] = viewport.convertToViewportPoint(rect.x, rect.y);
    const [x1, y1] = viewport.convertToViewportPoint(rect.x + rect.width, rect.y + rect.height);
    const box = document.createElement('div');
    box.className = 'highlight';
    box.style.left = `${(Math.min(x0, x1) / viewport.width) * 100}%`;
    box.style.top = `${(Math.min(y0, y1) / viewport.height) * 100}%`;
    box.style.width = `${(Math.abs(x1 - x0) / viewport.width) * 100}%`;
    box.style.height = `${(Math.abs(y1 - y0) / viewport.height) * 100}%`;
    els.highlights.append(box);
  }
}

/* --------------------------------------------------------------- generating */

async function apply(): Promise<void> {
  const pdfBytes = state.bytes;
  if (state.busy || !pdfBytes) return;

  const value = els.fill.value.trim().toUpperCase();
  if (!value) {
    els.status.textContent = 'Введите отчество.';
    els.fill.focus();
    return;
  }
  if (!state.targets.length) {
    els.status.textContent = `В этом PDF нет значений «${DEFAULT_SEARCH}».`;
    return;
  }

  setBusy(true, 'Собираем PDF…');
  hideError();
  try {
    const bytes = await renderPdf({
      pdfBytes,
      edits: state.targets.map((target) => ({ ...target, text: value })),
      loadFont: loadFontFile,
    });

    const blob = new Blob([new Uint8Array(bytes)], { type: 'application/pdf' });
    revokeResult();
    state.resultUrl = URL.createObjectURL(blob);
    els.download.href = state.resultUrl;
    els.download.download = `${state.name.replace(/\.pdf$/i, '')}-filled.pdf`;

    const edited = await pdfjs.getDocument({ ...pdfjsOptions(), data: bytes.slice() }).promise;
    await renderPage(edited, 1, els.resultCanvas);

    els.resultNote.textContent = `Подставлено полей: ${state.targets.length}. Значение нарисовано поверх исходного, поэтому старый текст остаётся в невидимом слое PDF.`;
    els.result.hidden = false;
    els.result.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    els.status.textContent = '';
    setBusy(false);
  } catch (error) {
    console.error(error);
    setBusy(false);
    els.status.textContent = '';
    showError('Не получилось собрать PDF. Попробуйте другой файл.');
  }
}

/* ------------------------------------------------------------- fonts / icons */

// Vite rewrites these imports to hashed asset URLs and copies the files into
// the build, so fonts keep working regardless of the deployment base path.
const fontUrls = import.meta.glob<string>('./fonts/*.ttf', {
  query: '?url',
  import: 'default',
  eager: true,
});

function loadFontFile(file: string): Promise<Uint8Array> {
  let cached = state.fontCache.get(file);
  if (!cached) {
    const url = fontUrls[`./fonts/${file}`];
    if (!url) throw new Error(`Unknown font: ${file}`);
    cached = fetch(url).then(async (response) => {
      if (!response.ok) throw new Error(`font ${file}: ${response.status}`);
      return new Uint8Array(await response.arrayBuffer());
    });
    state.fontCache.set(file, cached);
  }
  return cached;
}

/* --------------------------------------------------------------------- chrome */

function setBusy(busy: boolean, message = ''): void {
  state.busy = busy;
  els.apply.disabled = busy || !state.targets.length || !els.fill.value.trim();
  els.apply.classList.toggle('is-busy', busy);
  els.status.textContent = message;
}

function showError(message: string): void {
  els.error.textContent = message;
  els.error.hidden = false;
}

function hideError(): void {
  els.error.hidden = true;
}

/** A change in the input makes a previously generated PDF outdated. */
function invalidateResult(): void {
  if (!els.result.hidden) els.result.hidden = true;
}

function revokeResult(): void {
  if (state.resultUrl) URL.revokeObjectURL(state.resultUrl);
  state.resultUrl = null;
}

function pdfjsOptions() {
  return {
    isEvalSupported: false,
    standardFontDataUrl: `${import.meta.env.BASE_URL}pdfjs/standard_fonts/`,
    cMapUrl: `${import.meta.env.BASE_URL}pdfjs/cmaps/`,
    cMapPacked: true,
  };
}

function plural(number: number, one: string, few: string, many: string): string {
  const mod10 = number % 10;
  const mod100 = number % 100;
  if (mod10 === 1 && mod100 !== 11) return one;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 10 || mod100 >= 20)) return few;
  return many;
}

/* -------------------------------------------------------------------- events */

els.drop.addEventListener('click', () => els.file.click());
els.drop.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    els.file.click();
  }
});
els.file.addEventListener('change', () => void loadFile(els.file.files?.[0]));

for (const type of ['dragenter', 'dragover'] as const) {
  els.drop.addEventListener(type, (event) => {
    event.preventDefault();
    els.drop.classList.add('drop--over');
  });
}
for (const type of ['dragleave', 'drop'] as const) {
  els.drop.addEventListener(type, (event) => {
    event.preventDefault();
    els.drop.classList.remove('drop--over');
  });
}
els.drop.addEventListener('drop', (event) => void loadFile(event.dataTransfer?.files?.[0]));

// Dropping anywhere on the page should not navigate away.
window.addEventListener('dragover', (event) => event.preventDefault());
window.addEventListener('drop', (event) => event.preventDefault());

// The only field is the patronymic: it is always written in capitals.
els.fill.addEventListener('input', () => {
  const start = els.fill.selectionStart;
  const end = els.fill.selectionEnd;
  const upper = els.fill.value.toUpperCase();
  if (upper !== els.fill.value) {
    els.fill.value = upper;
    if (start !== null && end !== null) {
      try {
        els.fill.setSelectionRange(start, end);
      } catch {
        /* ignore */
      }
    }
  }
  els.apply.disabled = state.busy || !state.targets.length || !upper.trim();
  invalidateResult();
});

els.fill.addEventListener('keydown', (event) => {
  if (event.key === 'Enter') void apply();
});

els.apply.addEventListener('click', () => void apply());
els.reset.addEventListener('click', reset);

let resizeTimer = 0;
window.addEventListener('resize', () => {
  window.clearTimeout(resizeTimer);
  resizeTimer = window.setTimeout(() => {
    void (async () => {
      const pdf = state.pdf;
      if (!pdf) return;
      await renderPage(pdf, 1, els.canvas);
      await drawHighlights();
    })();
  }, 200);
});
