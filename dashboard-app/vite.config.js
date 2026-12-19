import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Build output goes to dashboard/app/ so the existing server can serve it
// next to dashboard/dist/index.html, which stays untouched.
export default defineConfig({
  plugins: [react()],
  base: './',
  server: {
    // Extra host name allowed for dev access (for example a Tailscale Serve name), set through
    // KESTREL_TAILNET_HOST so the name is not committed to the repo.
    allowedHosts: process.env.KESTREL_TAILNET_HOST ? [process.env.KESTREL_TAILNET_HOST] : undefined,
    // In dev, forward API calls to the Kestrel server on this machine.
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      '/ws': { target: 'ws://127.0.0.1:8000', ws: true, changeOrigin: true },
      // server-rendered pages: the report index, report files, the Kite login and the weekly review
      '/reports': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      '/auth': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      '/reviews': { target: 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
  build: {
    outDir: '../dashboard/app',
    emptyOutDir: true,
  },
});
