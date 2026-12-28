"""Android 端内嵌的 BiliSong 本地服务入口。"""
from __future__ import annotations

import os
import socket
import threading


def _pick_port(preferred: int = 8765) -> int:
    for port in (preferred, 0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            return sock.getsockname()[1]
        except OSError:
            continue
        finally:
            sock.close()
    return preferred


def start(data_dir: str = "") -> str:
    """启动本地 FastAPI 服务并返回监听端口。"""
    if data_dir and data_dir.strip():
        target = os.path.abspath(data_dir.strip())
    else:
        home = os.environ.get("HOME") or os.getcwd()
        target = os.path.join(home, "data")
    os.makedirs(target, exist_ok=True)
    os.environ["BILISONG_DATA"] = target
    os.environ["BILISONG_MOBILE"] = "1"
    port = _pick_port()
    import uvicorn
    import app as app_module

    config = uvicorn.Config(
        app_module.app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="bilisong-uvicorn", daemon=True)
    thread.start()
    return str(port)
