import { defineConfig } from 'vite';

export default defineConfig({
  base: '/static/frontend/',
  build: {
    outDir: '../static/frontend',
    emptyOutDir: true,
    manifest: true,
    rolldownOptions: { input: ['src/pages/history.tsx', 'src/pages/dashboard.tsx'] },
  },
});
