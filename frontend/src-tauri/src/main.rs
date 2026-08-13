// Windows 发布版不弹出额外的控制台窗口。
// 开发模式（debug）保留控制台，方便看 sidecar 的 stderr 输出。
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    novel_os_desktop_lib::run()
}
