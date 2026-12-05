/**
 * Copy the browser builds of pdf-lib, fontkit and pdf.js from node_modules into
 * src/vendor, so the app stays a plain static site with no build step and no
 * network access at runtime.
 *
 * Usage: npm install && npm run vendor
 */

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const modules = path.join(root, "node_modules");
const vendor = path.join(root, "src", "vendor");

const files = [
  ["pdf-lib/dist/pdf-lib.min.js", "pdf-lib.min.js"],
  ["@pdf-lib/fontkit/dist/fontkit.umd.min.js", "fontkit.umd.min.js"],
  ["pdfjs-dist/build/pdf.min.mjs", "pdf.min.mjs"],
  ["pdfjs-dist/build/pdf.worker.min.mjs", "pdf.worker.min.mjs"],
];

fs.mkdirSync(vendor, { recursive: true });

for (const [from, to] of files) {
  const source = path.join(modules, from);
  if (!fs.existsSync(source)) throw new Error(`missing ${source} — run npm install first`);
  fs.copyFileSync(source, path.join(vendor, to));
  console.log(`vendor/${to}`);
}

// pdf.js needs these for non-embedded (base-14) fonts and CJK encodings.
for (const asset of ["standard_fonts", "cmaps"]) {
  const source = path.join(modules, "pdfjs-dist", asset);
  const target = path.join(vendor, asset);
  fs.rmSync(target, { recursive: true, force: true });
  fs.cpSync(source, target, { recursive: true });
  console.log(`vendor/${asset}/`);
}
