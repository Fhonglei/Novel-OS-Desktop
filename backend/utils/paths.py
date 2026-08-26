"""运行数据路径解析。

规格依据：第 25.2 节。所有运行数据（数据库、索引、日志、备份、导出、密钥）
统一由 NOVEL_OS_DATA_DIR 定位，默认 D:\\Novel-OS-Desktop-Data。

硬性规则：不得写入 %APPDATA%、%LOCALAPPDATA%、桌面或项目 git 目录。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# 规格 25.2 规定的 RUNTIME_ROOT。环境变量缺失时的兜底值，
# 不是可配置的默认目录，改这里等于违反规格。
DEFAULT_DATA_DIR = Path(r"D:\Novel-OS-Desktop-Data")


@dataclass(frozen=True)
class RuntimePaths:
    """运行期各类数据的落地位置。"""

    data_dir: Path
    db_path: Path
    indexes_dir: Path
    logs_dir: Path
    backups_dir: Path
    exports_dir: Path
    secrets_dir: Path
    #: 知识库导入的原始文件（迁移 016）。解析结果落库，这里只留原件。
    knowledge_dir: Path

    @classmethod
    def resolve(cls, explicit_dir: str | None = None) -> RuntimePaths:
        """解析运行数据根目录并确保子目录存在。

        优先级：命令行参数 > 环境变量 NOVEL_OS_DATA_DIR > 规格默认值。
        """
        if explicit_dir:
            data_dir = Path(explicit_dir)
        else:
            env_dir = os.environ.get("NOVEL_OS_DATA_DIR")
            data_dir = Path(env_dir) if env_dir else DEFAULT_DATA_DIR

        data_dir = data_dir.resolve()

        paths = cls(
            data_dir=data_dir,
            db_path=data_dir / "novel_os.db",
            indexes_dir=data_dir / "indexes",
            logs_dir=data_dir / "logs",
            backups_dir=data_dir / "backups",
            exports_dir=data_dir / "exports",
            secrets_dir=data_dir / "secrets",
            knowledge_dir=data_dir / "knowledge",
        )
        paths.ensure_dirs()
        return paths

    def ensure_dirs(self) -> None:
        """创建缺失的目录。已存在的不动。"""
        for directory in (
            self.data_dir,
            self.indexes_dir,
            self.logs_dir,
            self.backups_dir,
            self.exports_dir,
            self.secrets_dir,
            self.knowledge_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
