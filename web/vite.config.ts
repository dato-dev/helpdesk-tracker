/// <reference types="vitest/config" />
import { fileURLToPath, URL } from 'node:url';

import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// Базовый URL API берётся из переменной сборки. Прежний фронтенд читал его из
// localStorage со значением по умолчанию http://localhost:8000: развёрнутое на
// сервере приложение стучалось в localhost пользователя (FE-03).
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 5173,
    // Запросы к API проксируются на бэкенд, поэтому в разработке приложение и
    // API живут на одном origin — как и в production за nginx. Это избавляет
    // от CORS и, главное, делает cookie сессии обычной first-party cookie.
    proxy: {
      '/api': {
        target: process.env.VITE_DEV_API_TARGET ?? 'http://localhost:8000',
        changeOrigin: false,
        // Поток событий не должен буферизоваться прокси разработки.
        configure: (proxy) => {
          proxy.on('proxyRes', (proxyRes) => {
            if (proxyRes.headers['content-type']?.includes('text/event-stream')) {
              proxyRes.headers['cache-control'] = 'no-store';
            }
          });
        },
      },
    },
  },
  build: {
    // Карты кода не выкладываются: вместе с ними в раздачу попадают исходники.
    sourcemap: false,
    target: 'es2022',
    rollupOptions: {
      output: {
        // Библиотеки выносятся отдельно: они меняются реже кода приложения, и
        // после релиза браузер перекачивает только его.
        manualChunks: {
          react: ['react', 'react-dom'],
          tanstack: ['@tanstack/react-query', '@tanstack/react-router'],
          i18n: ['i18next', 'react-i18next', 'i18next-browser-languagedetector'],
        },
      },
    },
  },
  test: {
    environment: 'jsdom',
    // В Node у fetch нет базового адреса страницы, поэтому в тестах API
    // адресуется абсолютным URL. В браузере переменная пуста — тот же origin.
    env: { VITE_API_BASE_URL: 'http://localhost:3000' },
    globals: true,
    setupFiles: ['./tests/setup.ts'],
    css: false,
    include: ['tests/**/*.test.{ts,tsx}'],
    coverage: {
      provider: 'v8',
      include: ['src/**/*.{ts,tsx}'],
      exclude: ['src/api/**', 'src/main.tsx'],
    },
  },
});
