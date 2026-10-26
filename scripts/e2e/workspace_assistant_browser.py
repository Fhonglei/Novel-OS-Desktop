"""用真实 Playwright CLI 页面执行设备命令并读取刷新证据。"""

import json
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]


class LiveBrowser:
    def __init__(self, url, output, *, headed=False):
        self.url, self.output, self.headed = url, output, headed
        self.session = "workspace-live-" + uuid4().hex[:12]
        self.node = shutil.which("node")
        candidates = list((ROOT / ".cache/npm/_npx").glob("*/node_modules/@playwright/cli/package.json"))
        if not self.node or not candidates:
            raise RuntimeError("真实页面验收需要 Node 与 Playwright CLI；请先按项目环境安装并运行 CLI。")
        package = max(candidates, key=lambda path: path.stat().st_mtime)
        self.cli = package.parent / json.loads(package.read_text(encoding="utf-8"))["bin"]["playwright-cli"]
        self.evidence = {}

    def command(self, *arguments):
        # 直接启动 Node；不把含引号的页面脚本交给 Windows 的 cmd 或 PowerShell。
        result = subprocess.run([self.node, str(self.cli), "-s=" + self.session, *arguments], cwd=ROOT,
            capture_output=True, text=True, encoding="utf-8", timeout=45,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode or "### Error" in result.stdout:
            self.output.mkdir(parents=True, exist_ok=True)
            with (self.output / "browser-errors.log").open("a", encoding="utf-8") as log:
                log.write(arguments[0] + "\n" + result.stdout[-12000:] + "\n" + result.stderr[-4000:] + "\n")
            raise RuntimeError("真实浏览器操作失败，请查看隔离服务与 Playwright 会话。")
        return result.stdout.strip()

    def evaluate(self, expression):
        return json.loads(self.command("eval", expression, "--raw"))

    def wait_workspace(self):
        self.command("run-code", """async page => {
            await page.locator('.shell').waitFor({state:'visible'});
            const dock = page.locator('.dock.workspace-agent');
            const toggle = page.getByRole('button', {name:'AI 坞', exact:true});
            if (!await dock.isVisible() && await toggle.isVisible()) await toggle.click();
            await dock.waitFor({state:'visible'});
        }""")

    def reload(self):
        self.command("run-code", "async page => { await page.reload({waitUntil:'domcontentloaded'}); }")
        self.wait_workspace()

    def __enter__(self):
        self.command("open", self.url, *(["--headed"] if self.headed else []))
        self.command("resize", "1366", "900")
        (self.output / "browser-session.json").write_text(json.dumps({"url": self.url, "session": self.session}, ensure_ascii=False, indent=2), encoding="utf-8")
        return self

    def __exit__(self, *args):
        if args[0]:
            # 普通业务超时也保留最后页面，不能只在 CLI 自身报错时留下证据。
            try:
                self.output.mkdir(parents=True, exist_ok=True)
                snapshot = self.command("snapshot")
                (self.output / "browser-failure-snapshot.txt").write_text(snapshot, encoding="utf-8")
                observed = self.observe()
                (self.output / "browser-failure-state.json").write_text(json.dumps(observed, ensure_ascii=False, indent=2), encoding="utf-8")
                self.command("screenshot", "--filename=" + str(self.output / "browser-failure.png"))
            except Exception as error:
                (self.output / "browser-failure-capture.txt").write_text(str(error), encoding="utf-8")
        try:
            self.command("close")
        except RuntimeError:
            if not args[0]:
                raise

    def prepare(self, fixture):
        context = {"place": "workspace", "projectId": fixture["project_id"], "chapterId": (fixture["chapters"] or [""])[0]}
        storage = {"novel-os.lastPlace.v1": json.dumps(context),
            "novel-os.chat-session." + fixture["project_id"]: fixture["session_id"], "novel-os.theme.v1": "dark"}
        self.evaluate("() => { const values = " + json.dumps(storage) + "; for (const [key,value] of Object.entries(values)) localStorage.setItem(key,value); localStorage.removeItem('novel-os.prose.v2'); return true; }")
        self.reload()
        self.command("snapshot")
        self.evidence = {"initial": self.observe()}
        fixture["browser_initial"] = self.evidence["initial"]

    def observe(self):
        return self.evaluate("""() => ({
            theme: document.documentElement.dataset.theme,
            stored_theme: localStorage.getItem('novel-os.theme.v1'),
            prose: JSON.parse(localStorage.getItem('novel-os.prose.v2') || 'null'),
            last_place: JSON.parse(localStorage.getItem('novel-os.lastPlace.v1') || 'null'),
            editor_font_size: document.querySelector('.cm-content') ? getComputedStyle(document.querySelector('.cm-content')).fontSize : null,
            active_chapter: document.querySelector('[aria-current="page"]')?.textContent || null
        })""")

    def verify(self, fixture, attempt_id):
        before = self.observe()
        self.reload()
        after = self.observe()
        self.evidence.update(before_reload=before, after_reload=after)
        if fixture["scenario"] == "C10":
            baseline = (fixture["browser_initial"].get("prose") or {}).get("fontSize", 15)
            fixture["browser_reload_verified"] = (before["theme"] == after["theme"] == after["stored_theme"] == "light"
                and (before.get("prose") or {}).get("fontSize") == (after.get("prose") or {}).get("fontSize") == baseline + 1)
        if fixture["scenario"] == "C01":
            fixture["browser_navigation"] = {"before": before.get("last_place"), "after": after.get("last_place")}
        self.command("snapshot")
        images = ROOT / "output/playwright/workspace-agent"
        images.mkdir(parents=True, exist_ok=True)
        filename = images / f"{self.session}-{attempt_id}.png"
        self.command("screenshot", "--filename=" + str(filename))
        self.evidence["screenshot"] = str(filename)
        (self.output / f"browser-{attempt_id}.json").write_text(json.dumps(self.evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        return self.evidence
