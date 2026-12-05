import { defineConfig } from 'vite';
import { viteStaticCopy } from 'vite-plugin-static-copy';

// pdf.js loads cMaps and base-14 font data at runtime from plain URLs, so those
// directories are copied out of node_modules for both dev and build.
export default defineConfig({
  plugins: [
    viteStaticCopy({
      targets: [
        { src: 'node_modules/pdfjs-dist/cmaps/*', dest: 'pdfjs/cmaps', rename: { stripBase: 3 } },
        {
          src: 'node_modules/pdfjs-dist/standard_fonts/*',
          dest: 'pdfjs/standard_fonts',
          rename: { stripBase: 3 },
        },
      ],
    }),
  ],
});
