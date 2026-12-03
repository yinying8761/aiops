import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'

// 开发服务器把 /api 前缀的请求代理到网关，避免浏览器跨域
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url))
    }
  },
  server: {
    // 端口可由环境变量覆盖：Windows 的 Hyper-V/WSL 会动态保留若干 TCP 端口段，
    // 5173 一旦落入保留区间就会报 EACCES，此时由 scripts/web.py 自动挑一个可用端口传入。
    port: Number(process.env.VITE_PORT) || 5173,
    host: '127.0.0.1',
    // 端口被占用时直接失败，而不是静默换一个端口（静默换端口会让脚本探测错位）
    strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8080',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, '')
      }
    }
  }
})
