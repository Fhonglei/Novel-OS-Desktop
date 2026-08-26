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
