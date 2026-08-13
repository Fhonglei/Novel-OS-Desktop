//! Python sidecar 的启动、握手与终止。
//!
//! 规格依据：
//! - 第 19.2 节：sidecar 只监听 127.0.0.1，端口随机；每次启动生成高熵令牌；
//!   进程随主窗口退出而终止，不留僵尸进程。
//! - 第 30.3 节：关闭主窗口后 sidecar 必须在规定超时内退出。
//! - 第 25.2 节：运行数据目录由 NOVEL_OS_DATA_DIR 定位，固定在 D 盘。
//!
//! 握手协议：sidecar 启动后往 stdout 写一行 JSON，形如
//! `{"type":"novel-os-sidecar-ready","host":"127.0.0.1","port":54321,"token":"...","pid":1234}`。
//! Rust 侧按行读取，拿到端口与令牌后保存在内存里，通过 Tauri command 交给前端。
//!
//! 为什么令牌走 stdout 而不是命令行参数：Windows 上任意进程都能通过 WMI
//! 读到其他进程的完整命令行。stdout 管道只有父进程能读。

use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc;
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

/// 等待 sidecar 输出握手行的上限。
/// Python 解释器加载 FastAPI 与 CrewAI 依赖树需要几秒，给足余量。
const HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(60);

/// 退出时等待 sidecar 自行结束的上限，超时后强杀（规格 30.3）。
const SHUTDOWN_GRACE: Duration = Duration::from_secs(5);

/// 规格 25.2 规定的运行数据根目录。
const DEFAULT_DATA_DIR: &str = r"D:\Novel-OS-Desktop-Data";

/// sidecar 通过 stdout 交给父进程的连接信息。
#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct SidecarConnection {
    pub host: String,
    pub port: u16,
    pub token: String,
    pub pid: u32,
    pub version: String,
}

/// 握手行的完整结构。`type` 字段用于区分握手行与其他 stdout 输出。
#[derive(Debug, Deserialize)]
struct Handshake {
    #[serde(rename = "type")]
    kind: String,
    host: String,
    port: u16,
    token: String,
    pid: u32,
    version: String,
}

const HANDSHAKE_KIND: &str = "novel-os-sidecar-ready";

/// 受管的 sidecar 进程。
pub struct SidecarProcess {
    child: Child,
    pub connection: SidecarConnection,
}

impl SidecarProcess {
    /// 终止 sidecar：先请求正常退出，超时后强杀。
    ///
    /// 规格 19.2 要求不留僵尸进程。这里的 wait() 是关键：
    /// kill() 之后必须 wait() 回收进程表项，否则在 Windows 上
    /// 句柄仍被占用，任务管理器里会看到残留条目。
    pub fn shutdown(mut self) {
        let pid = self.connection.pid;

        // Windows 没有 SIGTERM。sidecar 侧有父进程看门狗（main.py 的
        // start_parent_watchdog），父进程一消失它会自行退出。这里先关掉
        // stdin/stdout 管道让它感知到，再给一段宽限期。
        drop(self.child.stdin.take());
        drop(self.child.stdout.take());

        let deadline = Instant::now() + SHUTDOWN_GRACE;
        loop {
            match self.child.try_wait() {
                Ok(Some(status)) => {
                    log_line(&format!(
                        "sidecar（PID {pid}）已自行退出，状态 {status}"
                    ));
                    return;
                }
                Ok(None) => {
                    if Instant::now() >= deadline {
                        break;
                    }
                    thread::sleep(Duration::from_millis(100));
                }
                Err(err) => {
                    log_line(&format!("查询 sidecar（PID {pid}）状态失败：{err}"));
                    break;
                }
            }
        }

        log_line(&format!(
            "sidecar（PID {pid}）在 {} 秒内未退出，执行强制终止",
            SHUTDOWN_GRACE.as_secs()
        ));
        if let Err(err) = self.child.kill() {
            log_line(&format!("强制终止 sidecar（PID {pid}）失败：{err}"));
        }
        // 必须回收，否则留下僵尸进程。
        match self.child.wait() {
            Ok(status) => log_line(&format!("sidecar（PID {pid}）已终止，状态 {status}")),
            Err(err) => log_line(&format!("回收 sidecar（PID {pid}）失败：{err}")),
        }
    }
}

/// 全局 sidecar 状态。Tauri 的 State 管理。
pub struct SidecarState {
    pub process: Mutex<Option<SidecarProcess>>,
}

impl SidecarState {
    pub fn new() -> Self {
        Self {
            process: Mutex::new(None),
        }
    }

    /// 取出连接信息的副本，供 Tauri command 返回前端。
    pub fn connection(&self) -> Option<SidecarConnection> {
        self.process
            .lock()
            .ok()
            .and_then(|guard| guard.as_ref().map(|p| p.connection.clone()))
    }
}

impl Default for SidecarState {
    fn default() -> Self {
        Self::new()
    }
}

/// 启动 sidecar 并完成握手。
///
/// 开发模式下直接调用 backend/.venv 里的 python.exe 跑 main.py；
/// 打包后（Phase 11）会改为调用 PyInstaller 产出的单 exe。
pub fn spawn_sidecar(project_root: &Path) -> Result<SidecarProcess, String> {
    let (program, args) = resolve_sidecar_command(project_root)?;

    let data_dir = std::env::var("NOVEL_OS_DATA_DIR").unwrap_or_else(|_| DEFAULT_DATA_DIR.to_string());

    log_line(&format!("正在启动 sidecar：{} {:?}", program.display(), args));

    let mut command = Command::new(&program);
    command
        .args(&args)
        // 把自己的 PID 交给 sidecar，让它的看门狗能监视父进程（规格 19.2）。
        .arg("--parent-pid")
        .arg(std::process::id().to_string())
        .arg("--data-dir")
        .arg(&data_dir)
        .env("NOVEL_OS_DATA_DIR", &data_dir)
        // 遥测双保险：sidecar 的 main.py 顶部也会设，这里再设一次，
        // 覆盖 main.py 被绕过执行的情况（规格 9.8）。
        .env("CREWAI_DISABLE_TELEMETRY", "true")
        .env("OTEL_SDK_DISABLED", "true")
        .env("CREWAI_DISABLE_TRACKING", "true")
        // Python 的 stdout 默认带缓冲，握手行可能卡在缓冲区里导致超时。
        .env("PYTHONUNBUFFERED", "1")
        // 确保 Python 用 UTF-8 处理中文日志，不受系统区域设置影响。
        .env("PYTHONUTF8", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        // stderr 继承父进程，日志直接进开发控制台。sidecar 自己也写滚动日志文件。
        .stderr(Stdio::inherit());

    // 不弹出黑色控制台窗口。
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = command
        .spawn()
        .map_err(|err| format!("启动 Python sidecar 失败：{err}。请确认 backend\\.venv 已创建。"))?;

    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "无法获取 sidecar 的 stdout 管道。".to_string())?;

    // 在独立线程里读握手行，主线程带超时等待。
    // 不能直接在主线程阻塞读：sidecar 若卡死会让整个应用挂起。
    let (tx, rx) = mpsc::channel::<Result<Handshake, String>>();
    thread::spawn(move || {
        let reader = BufReader::new(stdout);
        for line in reader.lines() {
            match line {
                Ok(text) => {
                    let trimmed = text.trim();
                    if trimmed.is_empty() {
                        continue;
                    }
                    match serde_json::from_str::<Handshake>(trimmed) {
                        Ok(handshake) if handshake.kind == HANDSHAKE_KIND => {
                            let _ = tx.send(Ok(handshake));
                            return;
                        }
                        // 不是握手行的输出（例如 uvicorn 的启动横幅）直接忽略。
                        _ => continue,
                    }
                }
                Err(err) => {
                    let _ = tx.send(Err(format!("读取 sidecar 输出失败：{err}")));
                    return;
                }
            }
        }
        let _ = tx.send(Err(
            "sidecar 的 stdout 已关闭，但没有收到握手信息。进程可能启动即崩溃，请查看 stderr。"
                .to_string(),
        ));
    });

    match rx.recv_timeout(HANDSHAKE_TIMEOUT) {
        Ok(Ok(handshake)) => {
            // 防御性检查：sidecar 必须只监听回环地址（规格 19.2）。
            // 万一将来有人改错了 host，这里立刻拦住，不要带着漏洞跑起来。
            if handshake.host != "127.0.0.1" {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!(
                    "sidecar 报告的监听地址是 {}，不是 127.0.0.1。按规格 19.2 必须只绑定回环地址，已终止启动。",
                    handshake.host
                ));
            }
            if handshake.token.trim().is_empty() {
                let _ = child.kill();
                let _ = child.wait();
                return Err("sidecar 未提供启动令牌，按规格 19.2 拒绝继续启动。".to_string());
            }

            log_line(&format!(
                "sidecar 就绪：{}:{}（PID {}，版本 {}）",
                handshake.host, handshake.port, handshake.pid, handshake.version
            ));

            Ok(SidecarProcess {
                child,
                connection: SidecarConnection {
                    host: handshake.host,
                    port: handshake.port,
                    token: handshake.token,
                    pid: handshake.pid,
                    version: handshake.version,
                },
            })
        }
        Ok(Err(message)) => {
            let _ = child.kill();
            let _ = child.wait();
            Err(message)
        }
        Err(_) => {
            let _ = child.kill();
            let _ = child.wait();
            Err(format!(
                "等待 sidecar 握手超过 {} 秒。请检查 backend\\.venv 是否完整、依赖是否已安装。",
                HANDSHAKE_TIMEOUT.as_secs()
            ))
        }
    }
}

/// 决定用什么命令启动 sidecar。
///
/// 优先用打包后的独立 exe（Phase 11 的 PyInstaller 产物）；
/// 找不到就回退到开发模式的 venv python + main.py。
fn resolve_sidecar_command(project_root: &Path) -> Result<(PathBuf, Vec<String>), String> {
    // 打包模式：sidecar exe 与主程序放在一起。
    if let Ok(exe_dir) = std::env::current_exe().map(|p| p.parent().map(Path::to_path_buf)) {
        if let Some(dir) = exe_dir {
            let bundled = dir.join("novel-os-sidecar.exe");
            if bundled.is_file() {
                return Ok((bundled, Vec::new()));
            }
        }
    }

    // 开发模式：backend/.venv/Scripts/python.exe backend/main.py
    let venv_python = project_root
        .join("backend")
        .join(".venv")
        .join("Scripts")
        .join("python.exe");
    let main_py = project_root.join("backend").join("main.py");

    if !venv_python.is_file() {
        return Err(format!(
            "找不到 Python 虚拟环境：{}。请先执行 scripts\\dev-env.ps1 并按 backend\\requirements.txt 安装依赖。",
            venv_python.display()
        ));
    }
    if !main_py.is_file() {
        return Err(format!("找不到后端入口文件：{}。", main_py.display()));
    }

    Ok((
        venv_python,
        vec![main_py.to_string_lossy().into_owned()],
    ))
}

/// 定位项目根目录 `D:\Novel-OS-Desktop`。
///
/// 开发模式下当前工作目录是 `frontend/src-tauri`（cargo 的行为），
/// 所以往上找两级。找不到就用规格 25.2 的硬编码路径兜底。
pub fn resolve_project_root() -> PathBuf {
    if let Ok(explicit) = std::env::var("NOVEL_OS_PROJECT_ROOT") {
        let path = PathBuf::from(explicit);
        if path.is_dir() {
            return path;
        }
    }

    if let Ok(cwd) = std::env::current_dir() {
        // cwd 可能是 frontend/src-tauri 或 frontend 或项目根。
        for candidate in [cwd.as_path(), cwd.parent().unwrap_or(&cwd)]
            .into_iter()
            .chain(cwd.parent().and_then(Path::parent))
        {
            if candidate.join("backend").join("main.py").is_file() {
                return candidate.to_path_buf();
            }
        }
    }

    PathBuf::from(r"D:\Novel-OS-Desktop")
}

/// 简单的启动期日志。
///
/// Tauri 侧不引入日志框架：Phase 0 只需要开发控制台可见的输出，
/// 结构化日志由 Python 侧统一负责（规格 19.3）。
fn log_line(message: &str) {
    eprintln!("[novel-os][sidecar] {message}");
}
