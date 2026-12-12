import { defineConfig } from 'vite';

export default defineConfig({
  base: '/static/frontend/',
  build: {
    outDir: '../static/frontend',
    emptyOutDir: true,
    manifest: true,
    rolldownOptions: {
      input: [
        'src/pages/history.tsx', 'src/pages/dashboard.tsx',
        'src/pages/landing.ts', 'src/pages/auth.tsx', 'src/pages/profile.tsx',
        'src/pages/chat.tsx', 'src/pages/study.tsx', 'src/pages/reader.tsx',
      ],
    },
  },
});
