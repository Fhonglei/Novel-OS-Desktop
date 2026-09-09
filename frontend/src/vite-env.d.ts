/// <reference types="vite/client" />

/*
 * Vite 注入的编译期常量类型（import.meta.env 等）。
 *
 * 这是 Vite 脚手架的标配文件，本项目原先没有它是因为没有代码用到
 * import.meta.env；sidecarClient 的 dev 联调兜底用上了 import.meta.env.DEV，
 * 缺这份声明 tsc 会报「Property 'env' does not exist on type 'ImportMeta'」。
 */
