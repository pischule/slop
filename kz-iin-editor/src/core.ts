/**
 * Shared logic for the PDF field filler.
 *
 * The same module runs in the browser (bundled by Vite) and in the Node check
 * (scripts/check.ts). The caller supplies the pdf.js text items and the font
 * bytes; pdf-lib is used to write the result.
 *
 * Coordinates
 * -----------
 * pdf.js reports text matrices in the page's user space, i.e. without the
 * page's /Rotate. pdf-lib draws in exactly the same space, and the viewer
 * applies /Rotate on top for both. So no rotation bookkeeping is needed here:
 * the baseline origin, the size and the angle are copied as-is.
 */

import fontkit from '@pdf-lib/fontkit';
import { degrees, PDFDocument, rgb, type PDFFont } from 'pdf-lib';

export const DEFAULT_SEARCH = 'null';

/** Height of the patch above the baseline, in em. Covers caps and diacritics. */
const COVER_ASCENT = 0.95;
/** Depth of the patch below the baseline, in em. Covers descenders. */
const COVER_DESCENT = 0.3;

const BOLD_RE = /bold|black|heavy|semibold|demi/i;
const ITALIC_RE = /italic|oblique/i;
const MONO_RE = /courier|mono|consol/i;
const SERIF_RE = /times|tinos|serif|georgia|garamond|cambria|book|roman|palatino|schoolbook/i;

export type FontFamily = 'mono' | 'serif' | 'sans';

export interface FontTraits {
  name: string;
  bold: boolean;
  italic: boolean;
  family: FontFamily;
}

export interface Vec2 {
  x: number;
  y: number;
}

/** Geometry of a pdf.js text item, in page user space. */
export interface TextGeometry {
  x: number;
  y: number;
  size: number;
  width: number;
  angle: number;
  /** Unit vector along the baseline. */
  dir: Vec2;
  /** Unit vector perpendicular to the baseline. */
  up: Vec2;
  /** Position along the baseline, used to order items on a line. */
  u: number;
  /** Offset perpendicular to the baseline, used to group items into lines. */
  normal: number;
}

/** The subset of a pdf.js TextItem that this module needs. */
export interface TextItemLike {
  str: string;
  width?: number;
  height?: number;
  transform: number[];
  fontName?: string;
}

/** The subset of pdf.js' PDFObjects used to resolve a font name. */
export interface CommonObjsLike {
  get(name: string): { name?: string } | null | undefined;
}

/** A found placeholder, ready to be replaced. */
export interface Target {
  pageIndex: number;
  pageNumber: number;
  label: string;
  originalText: string;
  fontName: string;
  traits: FontTraits;
  geo: TextGeometry;
}

/** A target plus the text that replaces it. */
export interface Edit extends Target {
  text: string;
}

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface CollectTargetsOptions {
  items: TextItemLike[];
  commonObjs?: CommonObjsLike;
  pageIndex?: number;
  pageNumber?: number;
  search?: string;
}

export interface RenderOptions {
  pdfBytes: Uint8Array | ArrayBuffer;
  edits: Edit[];
  loadFont: (file: string) => Promise<Uint8Array>;
  coverColor?: string;
  textColor?: string;
}

/**
 * Derive usable font traits from a PDF base font name such as
 * "YSHOJD+TimesNewRomanPS-BoldMT".
 */
export function fontTraits(rawName = ''): FontTraits {
  const name = String(rawName).replace(/^[A-Z]{6}\+/, '').replace(/[_-]+/g, ' ');
  const mono = MONO_RE.test(name);
  return {
    name,
    bold: BOLD_RE.test(name),
    italic: ITALIC_RE.test(name),
    family: mono ? 'mono' : SERIF_RE.test(name) ? 'serif' : 'sans',
  };
}

/** Bundled font file for the given traits. */
export function fontFile(traits: FontTraits): string {
  const family = traits.family === 'serif' ? 'Tinos' : 'Arimo';
  const style =
    traits.bold && traits.italic ? 'BoldItalic' : traits.bold ? 'Bold' : traits.italic ? 'Italic' : 'Regular';
  return `${family}-${style}.ttf`;
}

export function textGeometry(item: Pick<TextItemLike, 'transform' | 'width' | 'height'>): TextGeometry {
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

/** Map a point given in (along baseline, above baseline) units to page space. */
export function pointAt(geo: TextGeometry, u: number, v: number): Vec2 {
  return {
    x: geo.x + geo.dir.x * u + geo.up.x * v,
    y: geo.y + geo.dir.y * u + geo.up.y * v,
  };
}

/** Axis-aligned rectangle (pdf-lib can only draw those) covering a text run. */
export function coverRect(geo: TextGeometry, pad = 0.6): Rect {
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

interface LineEntry {
  item: TextItemLike;
  geo: TextGeometry;
  fontName: string;
  traits: FontTraits;
}

/** Find the text that labels a value: the nearest run before it on the same line. */
function labelFor(entry: LineEntry, line: LineEntry[]): string {
  const index = line.indexOf(entry);
  if (index <= 0) return '';
  const parts: string[] = [];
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
  return parts.join(' ').replace(/\s+/g, ' ').trim().replace(/[:\s]+$/, '');
}

/**
 * Locate every occurrence of `search` in a pdf.js text content object.
 * Returns edit descriptors ready for `renderPdf`.
 */
export function collectTargets({
  items,
  commonObjs,
  pageIndex = 0,
  pageNumber = pageIndex + 1,
  search = DEFAULT_SEARCH,
}: CollectTargetsOptions): Target[] {
  const needle = search.trim();
  if (!needle) return [];

  const entries: LineEntry[] = items
    .filter((item) => typeof item.str === 'string' && item.str.trim())
    .map((item) => {
      let fontName = '';
      try {
        fontName = (item.fontName ? commonObjs?.get(item.fontName)?.name : '') ?? '';
      } catch {
        fontName = '';
      }
      return { item, geo: textGeometry(item), fontName, traits: fontTraits(fontName) };
    });

  // Group into visual lines: same direction + same perpendicular offset.
  const lines = new Map<string, LineEntry[]>();
  for (const entry of entries) {
    const key = `${Math.round(entry.geo.angle)}:${entry.geo.normal.toFixed(1)}`;
    const line = lines.get(key) ?? [];
    line.push(entry);
    lines.set(key, line);
  }
  for (const line of lines.values()) line.sort((a, b) => a.geo.u - b.geo.u);

  const targets: Target[] = [];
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

function hexToRgb(hex: string) {
  const value = String(hex || '#000000').replace('#', '');
  const full = value.length === 3 ? value.split('').map((c) => c + c).join('') : value.padEnd(6, '0');
  return rgb(
    Number.parseInt(full.slice(0, 2), 16) / 255,
    Number.parseInt(full.slice(2, 4), 16) / 255,
    Number.parseInt(full.slice(4, 6), 16) / 255,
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
 */
export async function renderPdf({
  pdfBytes,
  edits,
  loadFont,
  coverColor = '#ffffff',
  textColor = '#000000',
}: RenderOptions): Promise<Uint8Array> {
  const doc = await PDFDocument.load(pdfBytes);
  doc.registerFontkit(fontkit);

  const pages = doc.getPages();
  const fonts = new Map<string, PDFFont>();
  const background = hexToRgb(coverColor);
  const ink = hexToRgb(textColor);

  for (const edit of edits) {
    const text = edit.text.trim();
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
        rotate: degrees(edit.geo.angle),
      });
    }
  }

  return doc.save();
}
