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

use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc;
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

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

fn validate_handshake(handshake: &Handshake) -> Result<(), String> {
    if handshake.kind != HANDSHAKE_KIND {
        return Err("sidecar 握手类型无效。".to_string());
    }
    if handshake.host != "127.0.0.1" {
        return Err(format!(
            "sidecar 报告的监听地址是 {}，不是 127.0.0.1。",
            handshake.host
        ));
    }
    if handshake.port == 0 || handshake.token.trim().is_empty() {
        return Err("sidecar 握手缺少有效端口或启动令牌。".to_string());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::OsString;
    use std::sync::atomic::{AtomicU64, Ordering};

    static ENV_LOCK: Mutex<()> = Mutex::new(());
    static TEST_SEQUENCE: AtomicU64 = AtomicU64::new(0);

    struct TestDir(PathBuf);

    impl TestDir {
        fn new(label: &str) -> Self {
            let sequence = TEST_SEQUENCE.fetch_add(1, Ordering::Relaxed);
            let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                .join("..")
                .join("..")
                .join(".tmp")
                .join(format!(
                    "phase11-rust-sidecar-{label}-{}-{sequence}",
                    std::process::id()
                ));
            fs::create_dir_all(&path).expect("应能创建受控 Phase 11 临时目录");
            Self(path)
        }

        fn path(&self) -> &Path {
            &self.0
        }
    }

    impl Drop for TestDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    struct EnvRestore {
        resource_dir: Option<OsString>,
    }

    impl EnvRestore {
        fn capture() -> Self {
            Self {
                resource_dir: std::env::var_os("NOVEL_OS_RESOURCE_DIR"),
            }
        }
    }

    impl Drop for EnvRestore {
        fn drop(&mut self) {
            if let Some(value) = &self.resource_dir {
                std::env::set_var("NOVEL_OS_RESOURCE_DIR", value);
            } else {
                std::env::remove_var("NOVEL_OS_RESOURCE_DIR");
            }
        }
    }

    fn handshake() -> Handshake {
        Handshake {
            kind: HANDSHAKE_KIND.to_string(),
            host: "127.0.0.1".to_string(),
            port: 43123,
            token: "test-token".to_string(),
            pid: 42,
            version: "test".to_string(),
        }
    }

    fn create_dev_fallback(project_root: &Path) {
        let python = project_root
            .join("backend")
            .join(".venv")
            .join("Scripts")
            .join("python.exe");
        fs::create_dir_all(python.parent().expect("python.exe 应有父目录"))
            .expect("应能创建受控开发态 venv 目录");
        fs::write(python, b"test python").expect("应能创建受控开发态 python 占位文件");
        fs::write(
            project_root.join("backend").join("main.py"),
            b"# test entrypoint\n",
        )
        .expect("应能创建受控开发态入口文件");
    }

    fn write_manifest(dir: &Path, bytes: &[u8], recorded_bytes: u64, sha256: &str) {
        let manifest = format!(
            r#"{{"filename":"novel-os-sidecar.exe","bytes":{recorded_bytes},"sha256":"{sha256}"}}"#
        );
        fs::write(dir.join("sidecar-manifest.json"), manifest)
            .expect("应能写入受控 sidecar manifest");
        fs::write(dir.join("novel-os-sidecar.exe"), bytes).expect("应能写入受控 sidecar 文件");
    }

    fn sha256(bytes: &[u8]) -> String {
        format!("{:x}", Sha256::digest(bytes))
    }

    #[test]
    fn accepts_loopback_nonempty_handshake() {
        assert!(validate_handshake(&handshake()).is_ok());
    }

    #[test]
    fn rejects_non_loopback_host() {
        let mut value = handshake();
        value.host = "0.0.0.0".to_string();
        assert!(validate_handshake(&value).is_err());
    }

    #[test]
    fn rejects_empty_token_and_zero_port() {
        let mut value = handshake();
        value.token.clear();
        assert!(validate_handshake(&value).is_err());
        value.token = "ok".to_string();
        value.port = 0;
        assert!(validate_handshake(&value).is_err());
    }

    #[test]
    fn resource_dir_missing_sidecar_does_not_fall_back_to_development_venv() {
        let _lock = ENV_LOCK.lock().expect("环境变量测试锁不应被污染");
        let _restore = EnvRestore::capture();
        let root = TestDir::new("missing-sidecar");
        let project_root = root.path().join("project");
        let resource_dir = root.path().join("resources");
        fs::create_dir_all(&resource_dir).expect("应能创建受控资源目录");
        create_dev_fallback(&project_root);
        std::env::set_var("NOVEL_OS_RESOURCE_DIR", &resource_dir);

        let error = resolve_sidecar_command(&project_root).expect_err("缺少资源 sidecar 必须失败");
        assert!(error.contains("发布资源目录缺少 sidecar"));
    }

    #[test]
    fn resource_dir_missing_manifest_does_not_fall_back_to_development_venv() {
        let _lock = ENV_LOCK.lock().expect("环境变量测试锁不应被污染");
        let _restore = EnvRestore::capture();
        let root = TestDir::new("missing-manifest");
        let project_root = root.path().join("project");
        let resource_dir = root.path().join("resources");
        fs::create_dir_all(&resource_dir).expect("应能创建受控资源目录");
        fs::write(resource_dir.join("novel-os-sidecar.exe"), b"sidecar")
            .expect("应能创建受控 sidecar 文件");
        create_dev_fallback(&project_root);
        std::env::set_var("NOVEL_OS_RESOURCE_DIR", &resource_dir);

        let error = resolve_sidecar_command(&project_root).expect_err("缺少资源 manifest 必须失败");
        assert!(error.contains("无法读取发布清单"));
    }

    #[test]
    fn resource_dir_rejects_manifest_size_and_sha256_mismatch() {
        let _lock = ENV_LOCK.lock().expect("环境变量测试锁不应被污染");
        let _restore = EnvRestore::capture();
        let root = TestDir::new("manifest-integrity");
        let project_root = root.path().join("project");
        let resource_dir = root.path().join("resources");
        let bytes = b"sidecar";
        fs::create_dir_all(&resource_dir).expect("应能创建受控资源目录");
        create_dev_fallback(&project_root);
        std::env::set_var("NOVEL_OS_RESOURCE_DIR", &resource_dir);

        write_manifest(&resource_dir, bytes, bytes.len() as u64 + 1, &sha256(bytes));
        let size_error = resolve_sidecar_command(&project_root).expect_err("字节数不匹配必须失败");
        assert!(size_error.contains("字节数与清单不一致"));

        write_manifest(
            &resource_dir,
            bytes,
            bytes.len() as u64,
            "0".repeat(64).as_str(),
        );
        let hash_error =
            resolve_sidecar_command(&project_root).expect_err("SHA-256 不匹配必须失败");
        assert!(hash_error.contains("SHA-256 与清单不一致"));
    }

    #[test]
    fn resource_dir_accepts_utf8_bom_manifest() {
        let _lock = ENV_LOCK.lock().expect("环境变量测试锁不应被污染");
        let _restore = EnvRestore::capture();
        let root = TestDir::new("manifest-bom");
        let project_root = root.path().join("project");
        let resource_dir = root.path().join("resources");
        let bytes = b"sidecar";
        fs::create_dir_all(&resource_dir).expect("应能创建受控资源目录");
        write_manifest(&resource_dir, bytes, bytes.len() as u64, &sha256(bytes));
        let manifest_path = resource_dir.join("sidecar-manifest.json");
        let mut manifest = vec![0xEF, 0xBB, 0xBF];
        manifest.extend(fs::read(&manifest_path).expect("应能读取受控 manifest"));
        fs::write(&manifest_path, manifest).expect("应能写入带 BOM 的受控 manifest");
        create_dev_fallback(&project_root);
        std::env::set_var("NOVEL_OS_RESOURCE_DIR", &resource_dir);

        let (program, args) =
            resolve_sidecar_command(&project_root).expect("带 UTF-8 BOM 的历史 manifest 应能解析");
        assert_eq!(program, resource_dir.join("novel-os-sidecar.exe"));
        assert!(args.is_empty());
    }

    /// 取一个已关闭的回环端口：绑定后立即释放。
    ///
    /// 让 shutdown 的控制面请求快速失败，既不依赖真实 sidecar，
    /// 也保证测试不会连到任何正在运行的服务。
    fn closed_loopback_port() -> u16 {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("应能绑定回环临时端口");
        let port = listener.local_addr().expect("应能读取临时端口").port();
        drop(listener);
        port
    }

    /// 把受控子进程包装成 SidecarProcess，连接信息指向已关闭端口。
    fn managed_process(child: Child) -> SidecarProcess {
        let pid = child.id();
        SidecarProcess {
            child,
            connection: SidecarConnection {
                host: "127.0.0.1".to_string(),
                port: closed_loopback_port(),
                token: "phase11-test-token".to_string(),
                pid,
                version: "test".to_string(),
            },
        }
    }

    /// 立即退出的受控子进程，用于覆盖“进程已退出后再回收”的路径。
    #[cfg(windows)]
    fn spawn_exiting_child() -> Child {
        Command::new("cmd")
            .args(["/c", "exit", "0"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("应能启动受控的立即退出子进程")
    }

    /// 不响应控制面的长驻受控子进程，用于覆盖宽限期超时后的强制终止路径。
    #[cfg(windows)]
    fn spawn_unresponsive_child() -> Child {
        Command::new("powershell")
            .args([
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Start-Sleep -Seconds 120",
            ])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("应能启动受控的长驻子进程")
    }

    /// 用外部查询判断进程是否存在，不消耗 Child 的退出状态。
    #[cfg(windows)]
    fn process_exists(pid: u32) -> bool {
        let output = Command::new("tasklist")
            .args(["/FI", &format!("PID eq {pid}"), "/NH"])
            .output()
            .expect("应能查询受控进程列表");
        String::from_utf8_lossy(&output.stdout).contains(&pid.to_string())
    }

    /// sidecar 未启动时调用 shutdown 必须安全返回空操作。
    #[test]
    fn shutdown_without_sidecar_is_a_safe_noop() {
        let state = SidecarState::new();

        assert_eq!(shutdown_sidecar_state(&state), None);
        assert_eq!(shutdown_sidecar_state(&state), None);
        assert!(state.connection().is_none());
    }

    /// 状态锁被污染时必须记录原因并安全返回，不 panic。
    #[test]
    fn shutdown_survives_poisoned_state_lock() {
        let state = SidecarState::new();
        let poisoned = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _guard = state.process.lock().expect("首次加锁应成功");
            panic!("phase11-intentional-poison");
        }));
        assert!(poisoned.is_err(), "应已触发状态锁污染");
        assert!(state.process.lock().is_err(), "状态锁应处于污染状态");

        assert_eq!(shutdown_sidecar_state(&state), None);
    }

    /// 两条退出路径的幂等性：CloseRequested 回收后，RunEvent::Exit 兜底是空操作。
    ///
    /// 规格 19.2、30.3：重复退出事件不得重复关闭、不得 panic、不得残留进程。
    #[cfg(windows)]
    #[test]
    fn shutdown_is_idempotent_across_close_requested_and_run_event_exit() {
        let state = SidecarState::new();
        let child = spawn_exiting_child();
        let pid = child.id();
        *state.process.lock().expect("状态锁不应被污染") = Some(managed_process(child));
        assert!(state.connection().is_some(), "回收前应能读到连接信息");

        // 第一条路径：WindowEvent::CloseRequested。
        let first = shutdown_sidecar_state(&state);
        assert_eq!(first, Some(ShutdownOutcome::GracefulExit));
        assert!(
            state.process.lock().expect("状态锁不应被污染").is_none(),
            "回收后状态必须清空"
        );
        assert!(state.connection().is_none(), "回收后不得再暴露连接信息");

        // 第二条路径：RunEvent::Exit 兜底。
        assert_eq!(shutdown_sidecar_state(&state), None, "兜底路径必须是空操作");
        assert!(!process_exists(pid), "不得残留受控子进程");
    }

    /// 调用前已自行退出的进程：必须完成回收、返回正常退出，不报错、不 panic。
    #[cfg(windows)]
    #[test]
    fn shutdown_reaps_already_exited_process_without_error() {
        let child = spawn_exiting_child();
        let pid = child.id();

        let deadline = Instant::now() + Duration::from_secs(10);
        while process_exists(pid) && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(50));
        }
        assert!(!process_exists(pid), "受控子进程应已自行退出");

        // 此时进程已退出但句柄尚未回收，shutdown 必须完成 wait() 回收。
        assert_eq!(
            managed_process(child).shutdown(),
            ShutdownOutcome::GracefulExit
        );
    }

    /// 宽限期内不响应控制面的进程：必须终止进程树并 wait() 回收（规格 30.3）。
    #[cfg(windows)]
    #[test]
    fn shutdown_force_kills_unresponsive_process_and_reaps_it() {
        let child = spawn_unresponsive_child();
        let pid = child.id();
        assert!(process_exists(pid), "受控长驻子进程应已启动");

        let outcome = managed_process(child).shutdown();

        assert_eq!(outcome, ShutdownOutcome::ForcedKill);
        assert!(!process_exists(pid), "强制终止后不得残留受控子进程");
    }

    #[test]
    fn resource_dir_with_matching_manifest_has_priority_over_development_venv() {
        let _lock = ENV_LOCK.lock().expect("环境变量测试锁不应被污染");
        let _restore = EnvRestore::capture();
        let root = TestDir::new("resource-priority");
        let project_root = root.path().join("project");
        let resource_dir = root.path().join("resources");
        let bytes = b"sidecar";
        fs::create_dir_all(&resource_dir).expect("应能创建受控资源目录");
        write_manifest(&resource_dir, bytes, bytes.len() as u64, &sha256(bytes));
        create_dev_fallback(&project_root);
        std::env::set_var("NOVEL_OS_RESOURCE_DIR", &resource_dir);

        let (program, args) = resolve_sidecar_command(&project_root).expect("匹配的资源应可解析");
        assert_eq!(program, resource_dir.join("novel-os-sidecar.exe"));
        assert!(args.is_empty());
    }
}

/// 受管的 sidecar 进程。
pub struct SidecarProcess {
    child: Child,
    pub connection: SidecarConnection,
}

/// sidecar 回收结果。
///
/// 只用于让 `WindowEvent::CloseRequested` 与 `RunEvent::Exit` 两条退出路径的
/// 回收语义可被单元测试断言；生产代码忽略该返回值，关闭流程与日志不受影响。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ShutdownOutcome {
    /// 进程在宽限期内退出（含调用前已退出、仅需回收句柄的情况）。
    GracefulExit,
    /// 宽限期内未退出，已终止进程树并完成 `wait()` 回收。
    ForcedKill,
    /// 强制终止后回收失败，可能残留句柄，日志已记录原始错误。
    ReapFailed,
}

impl SidecarProcess {
    /// 终止 sidecar：先经仅 loopback、令牌保护的控制面正常退出，超时后终止进程树。
    ///
    /// 规格 19.2 要求不留僵尸进程。无论正常或强制路径，最终都必须 `wait()`，
    /// 否则 Windows 仍可能保留子进程句柄。stdin/stdout 并非 Python sidecar 的
    /// 关闭协议：它不读取 stdin，且 stdout 在握手时已经被读取线程接管。
    ///
    /// 取走 `self`：类型系统保证同一进程不会被关闭两次，重复退出事件的幂等性
    /// 由 [`shutdown_sidecar_state`] 的 `Option::take` 负责。
    pub fn shutdown(mut self) -> ShutdownOutcome {
        let pid = self.child.id();
        match request_graceful_shutdown(&self.connection) {
            Ok(()) => log_line(&format!("已请求 sidecar（PID {pid}）正常退出")),
            Err(err) => log_line(&format!("请求 sidecar（PID {pid}）正常退出失败：{err}")),
        }

        let deadline = Instant::now() + SHUTDOWN_GRACE;
        loop {
            match self.child.try_wait() {
                Ok(Some(status)) => {
                    log_line(&format!("sidecar（PID {pid}）已正常退出，状态 {status}"));
                    return ShutdownOutcome::GracefulExit;
                }
                Ok(None) if Instant::now() < deadline => thread::sleep(Duration::from_millis(100)),
                Ok(None) => break,
                Err(err) => {
                    log_line(&format!("查询 sidecar（PID {pid}）状态失败：{err}"));
                    break;
                }
            }
        }

        log_line(&format!(
            "sidecar（PID {pid}）在 {} 秒内未退出，终止其进程树",
            SHUTDOWN_GRACE.as_secs()
        ));
        if let Err(err) = kill_process_tree(&mut self.child, pid) {
            log_line(&format!("强制终止 sidecar（PID {pid}）失败：{err}"));
        }
        match self.child.wait() {
            Ok(status) => {
                log_line(&format!("sidecar（PID {pid}）已回收，状态 {status}"));
                ShutdownOutcome::ForcedKill
            }
            Err(err) => {
                log_line(&format!("回收 sidecar（PID {pid}）失败：{err}"));
                ShutdownOutcome::ReapFailed
            }
        }
    }
}

/// 终止状态里的 sidecar 并把状态置空。
///
/// 与 Tauri 的 `AppHandle` 解耦，使 `WindowEvent::CloseRequested` 与
/// `RunEvent::Exit` 共用的回收语义可以被单元测试覆盖（规格 19.2、30.3）。
///
/// 可重复调用：进程从 `Option` 中取走，因此第二条退出路径是空操作，
/// 返回 `None` 表示无需回收（无进程，或状态锁已污染且已记录原因）。
pub fn shutdown_sidecar_state(state: &SidecarState) -> Option<ShutdownOutcome> {
    let taken = match state.process.lock() {
        Ok(mut guard) => guard.take(),
        Err(err) => {
            eprintln!("[novel-os] 获取 sidecar 状态锁失败，无法正常终止：{err}");
            return None;
        }
    };

    taken.map(SidecarProcess::shutdown)
}

fn request_graceful_shutdown(connection: &SidecarConnection) -> Result<(), String> {
    let address: SocketAddr = format!("{}:{}", connection.host, connection.port)
        .parse()
        .map_err(|err| format!("sidecar 地址无效：{err}"))?;
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_secs(2))
        .map_err(|err| format!("连接 sidecar 控制面失败：{err}"))?;
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .map_err(|err| format!("设置 sidecar 读取超时失败：{err}"))?;
    let request = format!(
        "POST /internal/shutdown HTTP/1.1\r\nHost: {}\r\nX-Novel-OS-Token: {}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
        address, connection.token
    );
    stream
        .write_all(request.as_bytes())
        .map_err(|err| format!("发送 sidecar 正常退出请求失败：{err}"))?;
    let mut response = String::new();
    stream
        .read_to_string(&mut response)
        .map_err(|err| format!("读取 sidecar 正常退出响应失败：{err}"))?;
    if response.starts_with("HTTP/1.1 200") {
        Ok(())
    } else {
        Err("sidecar 正常退出端点未返回 200。".to_string())
    }
}

fn kill_process_tree(child: &mut Child, pid: u32) -> Result<(), String> {
    #[cfg(windows)]
    {
        let status = Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .status()
            .map_err(|err| format!("启动 taskkill 失败：{err}"))?;
        if status.success() || child.try_wait().ok().flatten().is_some() {
            return Ok(());
        }
        return Err(format!("taskkill 退出状态 {status}"));
    }
    #[cfg(not(windows))]
    {
        child
            .kill()
            .map_err(|err| format!("终止 sidecar 失败：{err}"))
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

    let data_dir =
        std::env::var("NOVEL_OS_DATA_DIR").unwrap_or_else(|_| DEFAULT_DATA_DIR.to_string());

    log_line(&format!(
        "正在启动 sidecar：{} {:?}",
        program.display(),
        args
    ));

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

    let mut child = command.spawn().map_err(|err| {
        format!("启动 Python sidecar 失败：{err}。请确认 backend\\.venv 已创建。")
    })?;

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
            // 防御性检查：sidecar 必须只监听回环地址、使用随机端口并提供令牌。
            if let Err(message) = validate_handshake(&handshake) {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("{message} 已终止启动。"));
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
    // Release 中该变量由 lib.rs 的 Tauri resource_dir 写入；资源缺失或校验失败
    // 必须显式失败，不能悄悄回退到工作区 backend/.venv。
    if let Ok(resource_dir) = std::env::var("NOVEL_OS_RESOURCE_DIR") {
        let dir = PathBuf::from(resource_dir);
        let bundled = dir.join("novel-os-sidecar.exe");
        let manifest = dir.join("sidecar-manifest.json");
        if !bundled.is_file() {
            return Err(format!("发布资源目录缺少 sidecar：{}。", bundled.display()));
        }
        verify_bundled_sidecar(&bundled, &manifest)?;
        return Ok((bundled, Vec::new()));
    }

    // 兼容直接运行已解包资源的诊断场景；正式 release 走上面的明确 resource_dir。
    let mut bundled_candidates = Vec::new();
    if let Ok(exe_dir) = std::env::current_exe().map(|p| p.parent().map(Path::to_path_buf)) {
        if let Some(dir) = exe_dir {
            bundled_candidates.push(dir.join("resources"));
            bundled_candidates.push(dir);
        }
    }
    for dir in bundled_candidates {
        let bundled = dir.join("novel-os-sidecar.exe");
        if bundled.is_file() {
            let manifest = dir.join("sidecar-manifest.json");
            verify_bundled_sidecar(&bundled, &manifest)?;
            return Ok((bundled, Vec::new()));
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

    Ok((venv_python, vec![main_py.to_string_lossy().into_owned()]))
}

#[derive(Debug, Deserialize)]
struct SidecarManifest {
    filename: String,
    bytes: u64,
    sha256: String,
}

fn verify_bundled_sidecar(sidecar: &Path, manifest_path: &Path) -> Result<(), String> {
    let raw = fs::read(manifest_path).map_err(|err| {
        format!(
            "已找到 sidecar，但无法读取发布清单 {}：{err}",
            manifest_path.display()
        )
    })?;
    // Windows PowerShell 5.1 的 Set-Content -Encoding utf8 会写入 UTF-8 BOM。
    // JSON 规范不包含 BOM，但历史构建产物已经使用该编码；读取时兼容它，
    // 同时 build-sidecar.ps1 会在后续构建中写无 BOM UTF-8。
    let json = raw.strip_prefix(&[0xEF, 0xBB, 0xBF]).unwrap_or(&raw);
    let manifest: SidecarManifest =
        serde_json::from_slice(json).map_err(|err| format!("sidecar 发布清单格式无效：{err}"))?;
    if manifest.filename != "novel-os-sidecar.exe"
        || sidecar.file_name().and_then(|name| name.to_str()) != Some(manifest.filename.as_str())
    {
        return Err("sidecar 发布清单中的文件名无效。".to_string());
    }
    let metadata =
        fs::metadata(sidecar).map_err(|err| format!("无法读取发布 sidecar 元数据：{err}"))?;
    if metadata.len() != manifest.bytes {
        return Err("发布 sidecar 字节数与清单不一致。".to_string());
    }
    let bytes = fs::read(sidecar).map_err(|err| format!("无法读取发布 sidecar 计算摘要：{err}"))?;
    let actual = format!("{:x}", Sha256::digest(bytes));
    if actual != manifest.sha256.to_ascii_lowercase() {
        return Err("发布 sidecar SHA-256 与清单不一致。".to_string());
    }
    Ok(())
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
