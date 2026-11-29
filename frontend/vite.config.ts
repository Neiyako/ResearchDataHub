import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import react from '@vitejs/plugin-react'

// 开发时前端在 5173，后端在 8765；生产构建产物由后端静态托管（同源）。
// 官方 DeepSeek chat-demo 是 React 应用，作为「React 岛屿」挂在 /assistant：
// 只有 src/chat 下的文件交给 React 插件，RDH 其余部分仍是 Vue。
export default defineConfig({
  plugins: [vue(), react({ include: ['**/src/chat/**/*.{ts,tsx}'] })],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) }
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8765', changeOrigin: true },
      '/ws': { target: 'ws://127.0.0.1:8765', ws: true }
    }
  },
  build: { outDir: 'dist', emptyOutDir: true }
})
