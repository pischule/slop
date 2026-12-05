/**
 * Shared logic for the PDF field filler.
 *
 * Deliberately dependency-free: the very same module runs in the browser and
 * in the Node checks (tools/check.mjs). pdf.js is used only to *read* the text
 * layer, pdf-lib only to *write* the result; both are passed in by the caller.
 *
 * Coordinates
 * -----------
 * pdf.js reports text matrices in the page's user space, i.e. without the
 * page's /Rotate. pdf-lib draws in exactly the same space, and the viewer
 * applies /Rotate on top for both. So no rotation bookkeeping is needed here:
 * the baseline origin, the size and the angle are copied as-is.
 */

export const DEFAULT_SEARCH = "null";

/** Height of the patch above the baseline, in em. Covers caps and diacritics. */
const COVER_ASCENT = 0.95;
/** Depth of the patch below the baseline, in em. Covers descenders. */
const COVER_DESCENT = 0.3;

const BOLD_RE = /bold|black|heavy|semibold|demi/i;
const ITALIC_RE = /italic|oblique/i;
const MONO_RE = /courier|mono|consol/i;
const SERIF_RE = /times|tinos|serif|georgia|garamond|cambria|book|roman|palatino|schoolbook/i;

/**
 * Derive usable font traits from a PDF base font name such as
 * "YSHOJD+TimesNewRomanPS-BoldMT".
 */
export function fontTraits(rawName = "") {
  const name = String(rawName).replace(/^[A-Z]{6}\+/, "").replace(/[_-]+/g, " ");
  const mono = MONO_RE.test(name);
  return {
    name,
    bold: BOLD_RE.test(name),
    italic: ITALIC_RE.test(name),
    family: mono ? "mono" : SERIF_RE.test(name) ? "serif" : "sans",
  };
}

/** Bundled font file for the given traits. */
export function fontFile(traits) {
  const family = traits.family === "serif" ? "Tinos" : "Arimo";
  const style =
    traits.bold && traits.italic ? "BoldItalic" : traits.bold ? "Bold" : traits.italic ? "Italic" : "Regular";
  return `${family}-${style}.ttf`;
}

/**
 * Geometry of a pdf.js text item, in page user space.
 * `u` is the position along the baseline, `normal` the perpendicular offset
 * used to group items into visual lines (it is rotation invariant).
 */
export function textGeometry(item) {
  const [a, b, c, d, e, f] = item.transform;
  const size = Math.hypot(a, b) || item.height || 12;
  const dir = { x: a / size, y: b / size };
  const up = { x: c / size, y: d / size };
  return {
    x: e,
    y: f,
    size,
    width: item.width ?? 0,
    angle: (Math.atan2(b, a) * 180) / Math.PI,
    dir,
    up,
    u: e * dir.x + f * dir.y,
    normal: -e * dir.y + f * dir.x,
  };
}

/** Map a point given in (along baseline, above baseline) em-units to page space. */
export function pointAt(geo, u, v) {
  return {
    x: geo.x + geo.dir.x * u + geo.up.x * v,
    y: geo.y + geo.dir.y * u + geo.up.y * v,
  };
}

/** Axis-aligned rectangle (pdf-lib can only draw those) covering a text run. */
export function coverRect(geo, pad = 0.6) {
  const corners = [
    pointAt(geo, -pad, -COVER_DESCENT * geo.size - pad),
    pointAt(geo, geo.width + pad, -COVER_DESCENT * geo.size - pad),
    pointAt(geo, geo.width + pad, COVER_ASCENT * geo.size + pad),
    pointAt(geo, -pad, COVER_ASCENT * geo.size + pad),
  ];
  const xs = corners.map((p) => p.x);
  const ys = corners.map((p) => p.y);
  const x0 = Math.min(...xs);
  const y0 = Math.min(...ys);
  return { x: x0, y: y0, width: Math.max(...xs) - x0, height: Math.max(...ys) - y0 };
}

/** Find the text that labels a value: the nearest run before it on the same line. */
function labelFor(entry, line) {
  const index = line.indexOf(entry);
  if (index <= 0) return "";
  const parts = [];
  let cursor = entry.geo.u;
  for (let i = index - 1; i >= 0 && parts.length < 4; i -= 1) {
    const previous = line[i];
    const gap = cursor - (previous.geo.u + previous.geo.width);
    if (parts.length === 0) {
      if (gap > 200) break;
    } else if (gap > previous.geo.size * 1.2) {
      break;
    }
    parts.unshift(previous.item.str.trim());
    cursor = previous.geo.u;
  }
  return parts.join(" ").replace(/\s+/g, " ").trim().replace(/[:\s]+$/, "");
}

/**
 * Locate every occurrence of `search` in a pdf.js text content object.
 * Returns edit descriptors ready for `renderPdf`.
 */
export function collectTargets({ items, commonObjs, pageIndex = 0, pageNumber = pageIndex + 1, search = DEFAULT_SEARCH }) {
  const needle = search.trim();
  if (!needle) return [];

  const entries = items
    .filter((item) => typeof item.str === "string" && item.str.trim())
    .map((item, index) => {
      let fontName = "";
      try {
        fontName = commonObjs?.get?.(item.fontName)?.name || "";
      } catch {
        fontName = "";
      }
      const geo = textGeometry(item);
      return { item, index, geo, fontName, traits: fontTraits(fontName) };
    });

  // Group into visual lines: same direction + same perpendicular offset.
  const lines = new Map();
  for (const entry of entries) {
    const key = `${Math.round(entry.geo.angle)}:${entry.geo.normal.toFixed(1)}`;
    const line = lines.get(key) ?? [];
    line.push(entry);
    lines.set(key, line);
  }
  for (const line of lines.values()) line.sort((a, b) => a.geo.u - b.geo.u);

  const targets = [];
  for (const line of lines.values()) {
    for (const entry of line) {
      if (entry.item.str.trim() !== needle) continue;
      targets.push({
        pageIndex,
        pageNumber,
        label: labelFor(entry, line),
        originalText: entry.item.str.trim(),
        fontName: entry.fontName,
        traits: entry.traits,
        geo: entry.geo,
      });
    }
  }
  return targets;
}

function hexToRgb(hex, pdfLib) {
  const value = String(hex || "#000000").replace("#", "");
  const full = value.length === 3 ? value.split("").map((c) => c + c).join("") : value.padEnd(6, "0");
  return pdfLib.rgb(
    parseInt(full.slice(0, 2), 16) / 255,
    parseInt(full.slice(2, 4), 16) / 255,
    parseInt(full.slice(4, 6), 16) / 255,
  );
}

/**
 * Produce the edited PDF.
 *
 * Each placeholder is hidden by a filled rectangle in the background colour and
 * the new value is drawn on top, on the original baseline, with the original
 * size, angle and a metric-compatible font. pdf-lib cannot delete content
 * stream operators, so the old text stays in the invisible text layer; that is
 * called out in the UI.
 *
 * @param {object} options
 * @param {Uint8Array|ArrayBuffer} options.pdfBytes source document
 * @param {Array} options.edits descriptors from collectTargets + `text`
 * @param {object} options.pdfLib the PDFLib namespace
 * @param {object} options.fontkit registered font engine
 * @param {(file: string) => Promise<Uint8Array>} options.loadFont
 */
export async function renderPdf({
  pdfBytes,
  edits,
  pdfLib,
  fontkit,
  loadFont,
  coverColor = "#ffffff",
  textColor = "#000000",
}) {
  const doc = await pdfLib.PDFDocument.load(pdfBytes);
  doc.registerFontkit(fontkit);

  const pages = doc.getPages();
  const fonts = new Map();
  const background = hexToRgb(coverColor, pdfLib);
  const ink = hexToRgb(textColor, pdfLib);

  for (const edit of edits) {
    const text = (edit.text ?? "").trim();
    const page = pages[edit.pageIndex];
    if (!page) continue;

    if (text) {
      const file = fontFile(edit.traits);
      let font = fonts.get(file);
      if (!font) {
        font = await doc.embedFont(await loadFont(file));
        fonts.set(file, font);
      }
      const rect = coverRect(edit.geo);
      page.drawRectangle({ ...rect, color: background, borderWidth: 0 });
      page.drawText(text, {
        x: edit.geo.x,
        y: edit.geo.y,
        size: edit.geo.size,
        font,
        color: ink,
        rotate: pdfLib.degrees(edit.geo.angle),
      });
    }
  }

  return doc.save();
}
