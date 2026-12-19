"""pytest 共享配置。

关键点：本文件必须在任何 crewai 导入之前设置遥测环境变量。
pytest 收集测试时会先导入 conftest.py，所以这里是测试进程的最早时机，
等价于 main.py 在生产进程中的作用（规格 9.8）。
"""

import os
from pathlib import Path

os.environ["CREWAI_DISABLE_TELEMETRY"] = "true"
os.environ["OTEL_SDK_DISABLED"] = "true"
os.environ["CREWAI_DISABLE_TRACKING"] = "true"

for _trace_var in (
    "LANGCHAIN_TRACING_V2",
    "LANGCHAIN_TRACING",
    "LANGSMITH_TRACING",
    "LANGSMITH_API_KEY",
    "LANGCHAIN_API_KEY",
    "LANGCHAIN_ENDPOINT",
    "LANGSMITH_ENDPOINT",
):
    os.environ.pop(_trace_var, None)

# CrewAI 的落盘位置（规格 25.2 规则 6：不得写入 %APPDATA% / %LOCALAPPDATA%）。
#
# 不设时 crewai 走 appdirs，在 Windows 上落到
# %LOCALAPPDATA%\CrewAI\<当前工作目录名>\latest_kickoff_task_outputs.db。
# 测试进程一样会写——实测 C:\Users\...\AppData\Local\CrewAI\backend\ 就是跑
# pytest 攒出来的（目录名取自 cwd，所以是 "backend"）。
#
# 测试不许碰真实数据目录，所以指到 .tmp 下。pytest.ini 已把 basetemp 写死在
# .tmp/pytest，这里同级放一个 crewai 目录，跟着一起留在 D 盘。
#
# 并行（pytest-xdist）时每个 worker 一个子目录：crewai 往里写一个 SQLite 库，
# 多个进程同写一个库会互相锁住。xdist 在导入 conftest 之前就设好了
# PYTEST_XDIST_WORKER，串行运行时没有这个变量，路径与原先一致。
os.environ["CREWAI_STORAGE_DIR"] = str(
    Path(__file__).resolve().parent.parent.parent / ".tmp" / "crewai-test"
    / os.environ.get("PYTEST_XDIST_WORKER", "")
)

# --- 以上必须最先执行 ---

import sys

import pytest

# 让测试能以 `from utils.auth import ...` 的形式导入后端模块，
# 与 main.py 的导入方式保持一致。
BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


@pytest.fixture
def temp_data_dir(tmp_path: Path) -> Path:
    """临时运行数据目录。

    测试绝不能碰真实的 D:\\Novel-OS-Desktop-Data。
    """
    data_dir = tmp_path / "novel-os-data"
    data_dir.mkdir()
    return data_dir
