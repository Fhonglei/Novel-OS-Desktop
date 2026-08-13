//! Novel OS Desktop 的 Tauri 应用入口。
//!
//! 职责：创建窗口、启动 Python sidecar、把连接信息交给前端、
//! 退出时确保 sidecar 一起终止。
//!
//! 规格依据：第 2 章（架构）、第 19.2 节（本地服务）、第 30.3 节（完成标准）。

mod sidecar;

use tauri::{Manager, RunEvent, State, WindowEvent};

use crate::sidecar::{resolve_project_root, spawn_sidecar, SidecarConnection, SidecarState};

/// 把 sidecar 连接信息交给前端。
///
/// 前端拿到后用其中的 token 调所有后端接口（规格 19.2）。
/// 令牌只在本机进程间传递，不落盘、不写日志。
#[tauri::command]
fn get_sidecar_connection(state: State<'_, SidecarState>) -> Result<SidecarConnection, String> {
    state.connection().ok_or_else(|| {
        "后端服务尚未就绪。若持续出现，请查看启动日志确认 Python sidecar 是否启动失败。"
            .to_string()
    })
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(SidecarState::new())
        .invoke_handler(tauri::generate_handler![get_sidecar_connection])
        .setup(|app| {
            let project_root = resolve_project_root();
            eprintln!("[novel-os] 项目根目录：{}", project_root.display());

            // 同步启动 sidecar 并等握手完成。
            // 选择同步而不是异步：前端第一件事就是调 /health，
            // 让它在 sidecar 就绪前拿到明确的错误比拿到半初始化状态更好排查。
            match spawn_sidecar(&project_root) {
                Ok(process) => {
                    let state = app.state::<SidecarState>();
                    let mut guard = state
                        .process
                        .lock()
                        .map_err(|err| format!("sidecar 状态锁被污染：{err}"))?;
                    *guard = Some(process);
                }
                Err(message) => {
                    // 启动失败不 panic：窗口照常打开，前端会显示中文错误，
                    // 用户能看到原因并读日志（规格 23.1 不允许静默失败）。
                    eprintln!("[novel-os] sidecar 启动失败：{message}");
                }
            }

            Ok(())
        })
        .on_window_event(|window, event| {
            // 主窗口关闭时立刻终止 sidecar（规格 19.2、30.3）。
            // 不等到 RunEvent::Exit：那时窗口已销毁，用户会看到进程残留几秒。
            if matches!(event, WindowEvent::CloseRequested { .. }) {
                shutdown_sidecar(window.app_handle());
            }
        })
        .build(tauri::generate_context!())
        .expect("Tauri 应用初始化失败")
        .run(|app_handle, event| {
            // 兜底：任何退出路径都要清理 sidecar，
            // 覆盖不经过 CloseRequested 的退出（例如托盘退出、系统关机）。
            if matches!(event, RunEvent::Exit) {
                shutdown_sidecar(app_handle);
            }
        });
}

/// 终止 sidecar。可重复调用：取走 Option 里的进程，第二次调用是空操作。
fn shutdown_sidecar(app_handle: &tauri::AppHandle) {
    let state = app_handle.state::<SidecarState>();
    let taken = match state.process.lock() {
        Ok(mut guard) => guard.take(),
        Err(err) => {
            eprintln!("[novel-os] 获取 sidecar 状态锁失败，无法正常终止：{err}");
            return;
        }
    };

    if let Some(process) = taken {
        process.shutdown();
    }
}
