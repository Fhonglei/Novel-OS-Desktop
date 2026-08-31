"""CrewAI 落盘位置必须在 D 盘数据目录下（规格 25.2 规则 6）。

## 为什么需要这道守卫

CrewAI 不设 `CREWAI_STORAGE_DIR` 时走
`appdirs.user_data_dir(Path.cwd().name, "CrewAI")`（vendor 源码
`crewai_core/paths.py:16-26`），在 Windows 上落到
`%LOCALAPPDATA%\\CrewAI\\<当前工作目录名>\\latest_kickoff_task_outputs.db`。

这是实测发现的，不是推测：诊断裸 sqlite 连接时，回溯指向 crewai 的
`kickoff_task_outputs_storage.py`，顺着查下去在
`C:\\Users\\...\\AppData\\Local\\CrewAI\\` 底下找到了三份库，其中 `backend\\`
那份的时间戳正是当次 pytest 全量跑的时间。

这类违规没有任何即时症状：功能照常，测试照过，只是数据悄悄留在 C 盘，而且因为
目录名取自 cwd，同一个项目在不同工作目录下会散成好几份。所以只能靠守卫盯住。

## 变量名有坑

它叫 STORAGE_DIR，但被当作 **app name** 传给 appdirs，不是拼在既有前缀后面。
给绝对路径时 Windows 的 join 会整段顶掉前缀，于是等价于直接指定目录。这条也是
实测确认的，所以下面顺带钉住——万一 appdirs 换了 join 语义，这里会先红。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest


class TestStorageDirIsSetBeforeCrewaiImport:
    """测试进程自身也不许写 C 盘。"""

    def test_env_var_is_set(self) -> None:
        assert os.environ.get("CREWAI_STORAGE_DIR"), (
            "conftest.py 必须在导入 crewai 之前设置 CREWAI_STORAGE_DIR，"
            "否则测试进程会往 %LOCALAPPDATA%\\CrewAI\\ 写库。"
        )

    def test_env_var_points_to_d_drive(self) -> None:
        target = Path(os.environ["CREWAI_STORAGE_DIR"]).resolve()
        assert target.drive.upper() == "D:", f"CrewAI 落盘目录不在 D 盘：{target}"

    def test_env_var_is_not_under_appdata(self) -> None:
        target = str(Path(os.environ["CREWAI_STORAGE_DIR"]).resolve()).lower()
        for forbidden in ("appdata", "localappdata"):
            assert forbidden not in target, (
                f"CrewAI 落盘目录落在 {forbidden} 下：{target}（规格 25.2 规则 6）"
            )


class TestProductionEntrypointDerivesTheDir:
    """生产入口的推导函数：环境变量 > 规格兜底值，且尊重 --data-dir。"""

    def test_explicit_data_dir_wins(self, tmp_path: Path) -> None:
        import main

        result = Path(main._crewai_storage_dir(tmp_path))
        assert result == tmp_path / "crewai"

    def test_falls_back_to_env_var(self, tmp_path: Path, monkeypatch) -> None:
        import main

        monkeypatch.setenv("NOVEL_OS_DATA_DIR", str(tmp_path))
        assert Path(main._crewai_storage_dir()) == tmp_path / "crewai"

    def test_falls_back_to_spec_default_when_env_missing(self, monkeypatch) -> None:
        import main

        from utils.paths import DEFAULT_DATA_DIR

        monkeypatch.delenv("NOVEL_OS_DATA_DIR", raising=False)
        assert Path(main._crewai_storage_dir()) == DEFAULT_DATA_DIR / "crewai"

    def test_never_returns_an_appdata_path(self, monkeypatch) -> None:
        """兜底路径本身也不许在 %APPDATA% 下——兜底值改错了这里会红。"""
        import main

        monkeypatch.delenv("NOVEL_OS_DATA_DIR", raising=False)
        result = main._crewai_storage_dir().lower()
        assert "appdata" not in result


class TestImportingMainDoesNotHijackTheTestDir:
    """`import main` 不许把测试的落盘目录改掉。

    这一条是真被咬出来的：顶部原先直接赋值，于是任何测试 `import main` 都会把
    conftest.py 设好的 `.tmp` 路径盖成真实数据目录，全量跑确实往
    `D:\\Novel-OS-Desktop-Data\\crewai\\` 写了文件。没有任何测试会因此变红——
    症状只有「C 盘（或真实数据目录）里多了东西」，所以必须钉住。
    """

    def test_env_var_survives_importing_main(self) -> None:
        before = os.environ.get("CREWAI_STORAGE_DIR")

        import main  # noqa: F401  导入即可能覆盖，这就是被测行为

        assert os.environ.get("CREWAI_STORAGE_DIR") == before, (
            "导入 main 改掉了 CREWAI_STORAGE_DIR。main.py 顶部必须尊重外部已设的值，"
            "否则测试会往真实运行数据目录写。"
        )

    def test_main_records_that_the_value_came_from_outside(self) -> None:
        import main

        assert main.CREWAI_STORAGE_DIR_IS_EXTERNAL is True, (
            "conftest.py 先设过值，main.py 应当识别为外部指定并保持不动。"
        )

    def test_real_data_dir_is_not_the_test_target(self) -> None:
        """测试的落盘目录不能是真实运行数据目录。"""
        from utils.paths import DEFAULT_DATA_DIR

        target = Path(os.environ["CREWAI_STORAGE_DIR"]).resolve()
        assert DEFAULT_DATA_DIR.resolve() not in target.parents, (
            f"测试的 CrewAI 落盘目录在真实运行数据目录下：{target}"
        )


class TestCrewaiHonoursTheVariable:
    """钉住 crewai 侧的解析语义：绝对路径原样生效。"""

    def test_absolute_path_replaces_the_appdirs_prefix(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        crewai_core_paths = pytest.importorskip("crewai_core.paths")

        monkeypatch.setenv("CREWAI_STORAGE_DIR", str(tmp_path / "crewai"))
        resolved = Path(crewai_core_paths.db_storage_path()).resolve()
        assert resolved == (tmp_path / "crewai").resolve(), (
            "crewai 不再把绝对路径当整条目录用了——顶部设置环境变量的做法要重新验证。"
        )

    def test_storage_object_uses_the_configured_dir(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """真实构造一次存储对象，确认库文件落在配置目录里。

        这一条比只查环境变量强：crewai 是在**构造存储对象时**才读变量的，
        中间任何一层改了读取时机，这里都会红。
        """
        storage_mod = pytest.importorskip(
            "crewai.memory.storage.kickoff_task_outputs_storage"
        )

        target = tmp_path / "crewai"
        monkeypatch.setenv("CREWAI_STORAGE_DIR", str(target))
        storage = storage_mod.KickoffTaskOutputsSQLiteStorage()
        assert Path(storage.db_path).resolve().parent == target.resolve()
        assert Path(storage.db_path).exists(), "存储对象应当已建库"
