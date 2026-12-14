import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  // Match FastAPI static mount for worklets and other assets emitted by Vite.
  base: "/static/dist/",
  plugins: [vue()],
  build: {
    manifest: true,
    outDir: 'app/static/dist',
    emptyOutDir: true,
    rollupOptions: {
      input: 'frontend/main.js',
    },
  },
  test: {
    environment: 'jsdom',
    include: ['frontend/**/*.test.js'],
  },
})
