import * as pdfjs from "./vendor/pdf.min.mjs";
import { DEFAULT_SEARCH, collectTargets, coverRect, renderPdf } from "./core.js";

const { PDFLib, fontkit } = window;

pdfjs.GlobalWorkerOptions.workerSrc = new URL("./vendor/pdf.worker.min.mjs", import.meta.url).toString();

const $ = (selector) => document.querySelector(selector);

const els = {
  drop: $("#drop"),
  dropTitle: $("#dropTitle"),
  file: $("#file"),
  error: $("#error"),
  workspace: $("#workspace"),
  fileName: $("#fileName"),
  pageInfo: $("#pageInfo"),
  reset: $("#reset"),
  canvas: $("#canvas"),
  highlights: $("#highlights"),
  fill: $("#fill"),
  found: $("#found"),
  apply: $("#apply"),
  status: $("#status"),
  result: $("#result"),
  resultCanvas: $("#resultCanvas"),
  download: $("#download"),
  resultNote: $("#resultNote"),
};

const state = {
  name: "",
  bytes: null,
  pdf: null,
  targets: [],
  resultUrl: null,
  fontCache: new Map(),
  busy: false,
};

/* ---------------------------------------------------------------- rendering */

async function renderPage(pdf, pageNumber, canvas) {
  const page = await pdf.getPage(pageNumber);
  const base = page.getViewport({ scale: 1 });
  const ratio = window.devicePixelRatio || 1;
  const cssWidth = Math.max(240, canvas.parentElement.clientWidth || base.width);
  const viewport = page.getViewport({ scale: (cssWidth / base.width) * ratio });

  canvas.width = Math.max(1, Math.floor(viewport.width));
  canvas.height = Math.max(1, Math.floor(viewport.height));
  canvas.style.width = "100%";
  canvas.style.height = "auto";

  const context = canvas.getContext("2d", { alpha: false });
  await page.render({ canvasContext: context, viewport }).promise;
}

/* -------------------------------------------------------------- file loading */

async function loadFile(file) {
  if (!file) return;
  if (!/\.pdf$/i.test(file.name) && file.type !== "application/pdf") {
    showError("Это не похоже на PDF. Нужен файл .pdf");
    return;
  }
  setBusy(true, "Читаем документ…");
  hideError();
  revokeResult();

  try {
    state.name = file.name;
    state.bytes = new Uint8Array(await file.arrayBuffer());
    state.pdf = await pdfjs.getDocument({ ...pdfjsOptions(), data: state.bytes.slice() }).promise;
    state.fontCache.clear();

    els.workspace.hidden = false;
    els.result.hidden = true;
    els.fileName.textContent = file.name;
    els.dropTitle.textContent = "Загрузить другой PDF";
    els.pageInfo.textContent = `${state.pdf.numPages} ${plural(state.pdf.numPages, "страница", "страницы", "страниц")}`;
    els.drop.classList.add("drop--compact");

    await scan();
    await renderPage(state.pdf, 1, els.canvas);
    await drawHighlights();

    els.fill.value = "";
    els.fill.focus();
    setBusy(false);
  } catch (error) {
    console.error(error);
    setBusy(false);
    showError("Не удалось открыть PDF. Возможно, он повреждён или защищён паролем.");
    reset();
  }
}

function reset() {
  hideError();
  state.name = "";
  state.bytes = null;
  state.pdf = null;
  state.targets = [];
  revokeResult();
  els.workspace.hidden = true;
  els.result.hidden = true;
  els.drop.classList.remove("drop--compact");
  els.dropTitle.textContent = "Перетащите PDF сюда";
  els.file.value = "";
  els.highlights.replaceChildren();
}

/* ---------------------------------------------------------- finding "null" */

async function scan() {
  if (!state.pdf) return;
  setBusy(true, "Ищем пустые поля…");

  const targets = [];
  for (let number = 1; number <= state.pdf.numPages; number += 1) {
    const page = await state.pdf.getPage(number);
    // Resolves fonts, so bold / italic can be detected for each text run.
    await page.getOperatorList();
    const text = await page.getTextContent();
    targets.push(
      ...collectTargets({
        items: text.items,
        commonObjs: page.commonObjs,
        pageIndex: number - 1,
        pageNumber: number,
        search: DEFAULT_SEARCH,
      }),
    );
  }

  state.targets = targets;
  els.found.textContent = targets.length
    ? `Найдено полей «${DEFAULT_SEARCH}»: ${targets.length} — ${targets.map((target) => target.label || "без подписи").join(", ")}`
    : `В этом PDF нет значений «${DEFAULT_SEARCH}».`;
  setBusy(false);
}

async function drawHighlights() {
  els.highlights.replaceChildren();
  if (!state.targets.length) return;

  const page = await state.pdf.getPage(1);
  const viewport = page.getViewport({ scale: 1 });

  for (const target of state.targets.filter((item) => item.pageIndex === 0)) {
    const rect = coverRect(target.geo, 1.5);
    const [x0, y0] = viewport.convertToViewportPoint(rect.x, rect.y);
    const [x1, y1] = viewport.convertToViewportPoint(rect.x + rect.width, rect.y + rect.height);
    const box = document.createElement("div");
    box.className = "highlight";
    box.style.left = `${(Math.min(x0, x1) / viewport.width) * 100}%`;
    box.style.top = `${(Math.min(y0, y1) / viewport.height) * 100}%`;
    box.style.width = `${(Math.abs(x1 - x0) / viewport.width) * 100}%`;
    box.style.height = `${(Math.abs(y1 - y0) / viewport.height) * 100}%`;
    els.highlights.append(box);
  }
}

/* --------------------------------------------------------------- generating */

async function apply() {
  if (state.busy || !state.bytes) return;

  const value = els.fill.value.trim().toUpperCase();
  if (!value) {
    els.status.textContent = "Введите отчество.";
    els.fill.focus();
    return;
  }
  if (!state.targets.length) {
    els.status.textContent = `В этом PDF нет значений «${DEFAULT_SEARCH}».`;
    return;
  }

  setBusy(true, "Собираем PDF…");
  hideError();
  try {
    const bytes = await renderPdf({
      pdfBytes: state.bytes,
      edits: state.targets.map((target) => ({ ...target, text: value })),
      pdfLib: PDFLib,
      fontkit,
      loadFont: loadFontFile,
    });

    const blob = new Blob([bytes], { type: "application/pdf" });
    revokeResult();
    state.resultUrl = URL.createObjectURL(blob);
    els.download.href = state.resultUrl;
    els.download.download = `${state.name.replace(/\.pdf$/i, "")}-filled.pdf`;

    const edited = await pdfjs.getDocument({ ...pdfjsOptions(), data: bytes.slice() }).promise;
    await renderPage(edited, 1, els.resultCanvas);

    els.resultNote.textContent = `Подставлено полей: ${state.targets.length}. Значение нарисовано поверх исходного, поэтому старый текст остаётся в невидимом слое PDF.`;
    els.result.hidden = false;
    els.result.scrollIntoView({ behavior: "smooth", block: "nearest" });
    els.status.textContent = "";
    setBusy(false);
  } catch (error) {
    console.error(error);
    setBusy(false);
    els.status.textContent = "";
    showError("Не получилось собрать PDF. Попробуйте другой файл.");
  }
}

/* ------------------------------------------------------------- fonts / icons */

function loadFontFile(file) {
  if (!state.fontCache.has(file)) {
    const url = new URL(`./fonts/${file}`, import.meta.url);
    const cache = fetch(url).then((response) => {
      if (!response.ok) throw new Error(`font ${file}: ${response.status}`);
      return response.arrayBuffer().then((buffer) => new Uint8Array(buffer));
    });
    state.fontCache.set(file, cache);
  }
  return state.fontCache.get(file);
}

/* --------------------------------------------------------------------- chrome */

function setBusy(busy, message = "") {
  state.busy = busy;
  els.apply.disabled = busy || !state.targets.length || !els.fill.value.trim();
  els.apply.classList.toggle("is-busy", busy);
  els.status.textContent = message;
}

function showError(message) {
  els.error.textContent = message;
  els.error.hidden = false;
}

function hideError() {
  els.error.hidden = true;
}

/** A change in the input makes a previously generated PDF outdated. */
function invalidateResult() {
  if (!els.result.hidden) els.result.hidden = true;
}

function revokeResult() {
  if (state.resultUrl) URL.revokeObjectURL(state.resultUrl);
  state.resultUrl = null;
}

function pdfjsOptions() {
  return {
    isEvalSupported: false,
    standardFontDataUrl: new URL("./vendor/standard_fonts/", import.meta.url).toString(),
    cMapUrl: new URL("./vendor/cmaps/", import.meta.url).toString(),
    cMapPacked: true,
  };
}

function plural(number, one, few, many) {
  const mod10 = number % 10;
  const mod100 = number % 100;
  if (mod10 === 1 && mod100 !== 11) return one;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 10 || mod100 >= 20)) return few;
  return many;
}

/* -------------------------------------------------------------------- events */

els.drop.addEventListener("click", () => els.file.click());
els.drop.addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    els.file.click();
  }
});
els.file.addEventListener("change", () => loadFile(els.file.files?.[0]));

for (const type of ["dragenter", "dragover"]) {
  els.drop.addEventListener(type, (event) => {
    event.preventDefault();
    els.drop.classList.add("drop--over");
  });
}
for (const type of ["dragleave", "drop"]) {
  els.drop.addEventListener(type, (event) => {
    event.preventDefault();
    els.drop.classList.remove("drop--over");
  });
}
els.drop.addEventListener("drop", (event) => loadFile(event.dataTransfer?.files?.[0]));

// Dropping anywhere on the page should not navigate away.
window.addEventListener("dragover", (event) => event.preventDefault());
window.addEventListener("drop", (event) => event.preventDefault());

// The only field is the patronymic: it is always written in capitals.
els.fill.addEventListener("input", () => {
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

els.fill.addEventListener("keydown", (event) => {
  if (event.key === "Enter") apply();
});

els.apply.addEventListener("click", apply);
els.reset.addEventListener("click", reset);

let resizeTimer = 0;
window.addEventListener("resize", () => {
  window.clearTimeout(resizeTimer);
  resizeTimer = window.setTimeout(async () => {
    if (!state.pdf) return;
    await renderPage(state.pdf, 1, els.canvas);
    await drawHighlights();
  }, 200);
});
