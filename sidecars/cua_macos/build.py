# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""保留原有组件构建命令和调用者指定的相对输出路径。"""

import sys
from pathlib import Path


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from tools.desktop_macos import main

    main()
