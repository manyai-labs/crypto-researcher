import { resolve } from 'node:path';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  root: resolve(__dirname, 'cockpit'),
  base: '/cockpit-assets/',
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@cockpit': resolve(__dirname, 'src/cockpit'),
      '@styles': resolve(__dirname, 'src/styles'),
    },
  },
  build: {
    outDir: resolve(__dirname, '../src/crux/dashboard/static/cockpit'),
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ['react', 'react-dom'],
          motion: ['framer-motion'],
          icons: ['lucide-react'],
        },
      },
    },
  },
  server: {
    port: 5174,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8080', changeOrigin: true },
      '/ws': { target: 'ws://127.0.0.1:8080', ws: true },
      '/static': { target: 'http://127.0.0.1:8080', changeOrigin: true },
    },
  },
});
