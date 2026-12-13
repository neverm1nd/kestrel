import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Build output goes to dashboard/app/ so the existing server can serve it
// next to dashboard/dist/index.html, which stays untouched.
export default defineConfig({
  plugins: [react()],
  base: './',
  build: {
    outDir: '../dashboard/app',
    emptyOutDir: true,
  },
});
