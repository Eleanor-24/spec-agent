"""开发用启动器。

为什么不用 `python -m uvicorn app.main:app`：
uvicorn 会先建事件循环再导入 app，在 Windows 上就会拿到 ProactorEventLoop，
导致 psycopg 异步连接池起不来。这个文件在导入 uvicorn 之前先把循环策略切好。

用法：
    python run.py              # 默认 127.0.0.1:8787
    python run.py --reload     # 开发热重载
"""
from __future__ import annotations

import argparse

from app.compat import ensure_selector_loop

ensure_selector_loop()

import uvicorn  # noqa: E402  （必须在策略切换之后导入）


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    uvicorn.run("app.main:app", host=args.host, port=args.port,
                reload=args.reload, log_level="info")


if __name__ == "__main__":
    main()
