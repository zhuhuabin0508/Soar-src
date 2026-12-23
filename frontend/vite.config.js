import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Vite 配置：开启 /api 代理方便本地联调后端
export default defineConfig({
  plugins: [react()],
  build: {
    // 关闭 Vite 默认注入的 modulepreload 内联 polyfill，
    // 保证 dist/index.html 无内联脚本，生产 CSP 可用纯 'self'（无 nonce / unsafe-*）
    modulePreload: { polyfill: false },
    // P2-12: 代码分割。echarts 单独 62M、react 全家桶 12M+，不拆会挤出一个
    // >3MB 的巨型 chunk，正式环境低配机器首屏卡死。按依赖拆成独立 chunk 并行加载。
    chunkSizeWarningLimit: 1200,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return
          if (id.includes('react-router-dom') || id.includes('react-dom') || /[\\/]react[\\/]/.test(id)) return 'react'
          if (id.includes('echarts')) return 'echarts'
          if (id.includes('reactflow') || id.includes('react-virtual')) return 'reactflow'
          if (id.includes('xlsx') || id.includes('docx-preview')) return 'xlsx'
          if (id.includes('zustand')) return 'zustand'
        },
      },
    },
  },
  server: {
    // 宿主机 Vite dev server 监听 8080（与 dev 后端 8001 配套；生产 nginx 容器已停用）
    port: 8080,
    // 后端容器映射到宿主机 8001（soar-backend-dev，uvicorn --reload 热重载），
    // 因此本机开发时 /api 代理须指向 8001，否则请求超时、页面加载不出数据。
    proxy: {
      // 仅代理 /api/ 前缀，避免误匹配前端路由 /api-open（直接访问/刷新该路由会返回后端 404）
      // ws: true 让 /api/ 前缀的 WebSocket 升级请求同样走代理（通知实时推送通道）
      '^/api/': { target: 'http://localhost:8001', changeOrigin: true, ws: true },
    },
  },
})
