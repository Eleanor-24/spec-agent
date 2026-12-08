"""平台兼容。

Windows 上 psycopg3 的异步模式**不支持**默认的 ProactorEventLoop，
必须切到 SelectorEventLoop，否则连接池初始化会超时：

    Psycopg cannot use the 'ProactorEventLoop' to run in async mode

Python 3.8 起 Windows 默认就是 Proactor，所以这是一个"在 Linux 上永远遇不到"的坑。
所有入口（uvicorn / CLI 脚本）都必须在这行之前调用 ensure_selector_loop()。
"""
from __future__ import annotations

import asyncio
import sys


def ensure_selector_loop() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
