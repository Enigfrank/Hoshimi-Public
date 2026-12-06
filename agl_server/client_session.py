"""服务就绪后在本进程接收客户端扩展事件，停服时等待采集完成收尾。"""

import argparse
import asyncio
from pathlib import Path
import struct
import threading

import config
from client_ext import CaptureCancelledError, ClientExitedError, capture
from .diagnostic_logging import client_log_directory


def collect_client(cancel):
    """启动本次游戏并持续采集；目标退出或接入失败均不停止服务端。"""
    try:
        options = argparse.Namespace(
            launch=True, pid=None, client_arg=[], duration=0, startup_timeout=120,
            target_exe=(Path(config.GAME_CLIENT_DIR) / "AetherGazer.exe").resolve(),
            dll=Path(config.CLIENT_EXT_DLL).resolve(),
            out=client_log_directory(config.BASE_DIR).resolve(),
        )
        capture(options, cancel)
    except ClientExitedError as error:
        print(f"[客户端采集] {error}；会话已结束，服务端继续运行。", flush=True)
    except CaptureCancelledError:
        print("[客户端采集] 已取消接入，游戏继续运行。", flush=True)
    except (OSError, ValueError, TypeError, struct.error) as error:
        print(f"[客户端采集失败] {error}；服务端继续运行。", flush=True)


async def run_client():
    """将阻塞式管道留在工作线程，取消后等待其排空事件、写摘要并释放句柄。"""
    cancel = threading.Event()
    worker = asyncio.create_task(asyncio.to_thread(collect_client, cancel))
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        cancel.set()
        await worker
        raise
