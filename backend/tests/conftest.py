"""pytest 共享配置。

关键点：本文件必须在任何 crewai 导入之前设置遥测环境变量。
pytest 收集测试时会先导入 conftest.py，所以这里是测试进程的最早时机，
等价于 main.py 在生产进程中的作用（规格 9.8）。
"""

import os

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

# --- 以上必须最先执行 ---

import sys
from pathlib import Path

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
