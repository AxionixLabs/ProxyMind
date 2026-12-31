# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import socket
from unittest.mock import patch

import uvicorn

from sidecars.helix.service import main


def serve() -> None:
    """用正式启动入口装配服务，仅将监听位置换为系统分配的回环端口。"""
    with patch("sidecars.helix.utilities.runtime.Active.active"), patch.object(uvicorn, "run") as launch:
        main()
    config = uvicorn.Config(launch.call_args.args[0], log_config=None, access_log=False, ws="none")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        print(listener.getsockname()[1], flush=True)
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == '__main__':
    serve()
