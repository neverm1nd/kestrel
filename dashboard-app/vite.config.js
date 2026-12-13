import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Build output goes to dashboard/app/ so the existing server can serve it
// next to dashboard/dist/index.html, which stays untouched.
export default defineConfig({
  plugins: [react()],
  base: './',
  server: {
    // In dev, forward API calls to the Kestrel server on this machine.
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      '/ws': { target: 'ws://127.0.0.1:8000', ws: true, changeOrigin: true },
    },
  },
  build: {
    outDir: '../dashboard/app',
    emptyOutDir: true,
  },
});
