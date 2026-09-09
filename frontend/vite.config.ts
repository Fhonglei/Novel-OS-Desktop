import { fileURLToPath, URL } from 'node:url';

import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

/**
 * Vite 配置。
 *
 * 规格依据：第 25.2 节（构建产物与缓存必须在 D 盘）、第 19.2 节（只监听回环地址）。
 */
export default defineConfig({
  plugins: [react()],

  // 与 tsconfig.json 的 @/* -> src/* 保持一致；应用原本已经依赖该别名。
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },

  // Tauri 开发时通过这个端口加载前端。固定端口是 Tauri 的要求
  // （tauri.conf.json 的 devUrl 必须与之一致），与规格 19.2 要求
  // 随机端口的对象不同：那条针对的是 Python sidecar 的 API 端口。
  server: {
    port: 5183,
    // 端口被占用时直接失败，不要静默换端口，否则 Tauri 会加载不到前端。
    strictPort: true,
    host: '127.0.0.1',
    /*
     * 浏览器模式的 HMR 联调（scripts\dev-web.ps1）：改前端不再需要整包
     * `npm run build`，请求由这里转给 web_main 起的后端（固定 8760）。
     *
     * 令牌走 NOVEL_OS_DEV_TOKEN 环境变量、由代理注进每个转发请求，
     * 不进浏览器——比生产注入（令牌在 HTML 里）更强。环境变量没设时
     * 不加头，后端会 401 missing_launch_token，页面顶部横幅会指出成因。
     *
     * 对 Tauri dev 无影响：Tauri 的前端经 invoke 拿到随机端口后**直连**
     * sidecar，请求根本不经过 5183，这两条 proxy 规则只被浏览器联调命中。
     */
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8760',
        configure: proxy => {
          proxy.on('proxyReq', proxyReq => {
            const token = process.env.NOVEL_OS_DEV_TOKEN;
            if (token) proxyReq.setHeader('X-Novel-OS-Token', token);
          });
        },
      },
      '/health': {
        target: 'http://127.0.0.1:8760',
        configure: proxy => {
          proxy.on('proxyReq', proxyReq => {
            const token = process.env.NOVEL_OS_DEV_TOKEN;
            if (token) proxyReq.setHeader('X-Novel-OS-Token', token);
          });
        },
      },
    },
  },

  // 构建产物目录。相对 frontend/，被 .gitignore 排除。
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // Tauri 打包的是本地文件，不需要 sourcemap 体积，但保留便于排错。
    sourcemap: true,
    target: 'chrome120',
    // React 本体单独成 chunk。覆盖层已按需加载（OverlayRouter 的 lazy），
    // 剩余主包 = 常驻工作区 + React；把 React 拆出去之后改业务代码不再
    // 使整包失效，各 chunk 也都回到 500 KB 警告线以内。
    // 这是 rolldown 版 vite 的写法（rolldownOptions.output.advancedChunks）。
    rolldownOptions: {
      output: {
        advancedChunks: {
          groups: [
            { name: 'react-vendor', test: /node_modules[\\/](react|react-dom|scheduler)[\\/]/ },
          ],
        },
      },
    },
  },

  // Vite 缓存目录。默认在 node_modules/.vite，已随 node_modules 落在 D 盘。
  cacheDir: 'node_modules/.vite',

  clearScreen: false,

  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
  },
});
