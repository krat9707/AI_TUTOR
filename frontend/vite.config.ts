import { defineConfig } from 'vite';
import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const pdfPackage = new URL('./node_modules/pdfjs-dist/', import.meta.url);
const { version } = JSON.parse(readFileSync(new URL('package.json', pdfPackage), 'utf8'));
const pdfPath = 'pdfjs/' + version + '/';

export default defineConfig({
  base: '/static/frontend/',
  define: { __PDFJS_PATH__: JSON.stringify(pdfPath) },
  plugins: [{
    name: 'axiom-pdf-assets',
    apply: 'build',
    generateBundle() {
      const urls = ['legacy/build/pdf.min.mjs', 'legacy/build/pdf.worker.min.mjs',
        'legacy/build/pdf.renderer.min.mjs', 'LICENSE'];
      for (const folder of ['cmaps', 'iccs', 'standard_fonts', 'wasm']) {
        for (const name of readdirSync(fileURLToPath(new URL(folder, pdfPackage)))) {
          urls.push(folder + '/' + name);
        }
      }
      for (const url of urls) {
        this.emitFile({ type: 'asset', fileName: pdfPath + url, source: readFileSync(new URL(url, pdfPackage)) });
      }
    },
  }],
  build: {
    outDir: '../static/frontend',
    emptyOutDir: true,
    manifest: true,
    rolldownOptions: {
      input: [
        'src/pages/history.tsx', 'src/pages/dashboard.tsx',
        'src/pages/landing.ts', 'src/pages/auth.tsx', 'src/pages/profile.tsx',
        'src/pages/chat.tsx', 'src/pages/study.tsx', 'src/pages/reader.tsx', 'src/pages/pdf.tsx',
      ],
    },
  },
});
