import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  base: '/landing-assets/',
  plugins: [react(), tailwindcss()],
  build: {
    outDir: '../src/crux/dashboard/static/landing',
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks: {
          motion: ['framer-motion'],
          icons: ['lucide-react'],
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8080',
        changeOrigin: true,
      },
      '/app': {
        target: 'http://127.0.0.1:8080',
        changeOrigin: true,
      },
    },
  },
});
