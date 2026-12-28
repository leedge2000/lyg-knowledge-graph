"""以脱离会话的独立进程启动 API。

用途：后台 shell 会随会话结束被终止，导致服务不可用。本脚本用
CREATE_NEW_PROCESS_GROUP + DETACHED_PROCESS 启动 uvicorn，父进程退出后服务仍在。

运行：
    .venv/Scripts/python.exe scripts/start_api.py
"""

import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_DIR = BASE_DIR / "logs"
PYTHON = BASE_DIR / ".venv" / "Scripts" / "python.exe"
LOG_PATH = LOG_DIR / "api.out.log"


def main() -> None:
    """启动独立进程并打印 PID。"""
    if not PYTHON.exists():
        print(f"未找到虚拟环境解释器: {PYTHON}")
        sys.exit(1)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "ab") as log:
        process = subprocess.Popen(
            [str(PYTHON), "-m", "uvicorn", "lyg_api.api:app",
             "--host", "127.0.0.1", "--port", "8080"],
            cwd=str(BASE_DIR),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    print(f"已启动，PID={process.pid}")
    print(f"日志: {LOG_PATH}")
    print("接口文档: http://127.0.0.1:8080/docs")


if __name__ == "__main__":
    main()