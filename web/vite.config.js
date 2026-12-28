import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import path from 'path'

// 构建产物直接输出到后端的静态目录，由 FastAPI 同源托管
export default defineConfig({
  plugins: [vue()],
  base: '/',
  build: {
    outDir: path.resolve(__dirname, '../lyg_api/static/web'),
    emptyOutDir: true,
  },
  server: {
    host: '127.0.0.1',
    port: 5174,
    strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8080',
        changeOrigin: true,
      },
    },
  },
})