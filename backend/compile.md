# 本地工具服务构建

在仓库根目录安装服务依赖和 Nuitka 后，运行对应平台的构建入口。脚本优先使用仓库的虚拟环境。

| 平台 | 命令 | 产物 |
| --- | --- | --- |
| Windows | `backend\compile.bat` | `schematic/supports/windows/helix.dist/helix.exe` |
| macOS | `bash backend/compile.sh` | `schematic/supports/macos/helix.app` |

安装包显示名和版本取自 `backend/utilities/const.py` 的 `APP_DESC`、`APP_VERSION`。
入口文件、可执行文件名、macOS 包标识和 MCP 注册名是既有技术标识，修改显示名时保持不变。

开发时可用 `python -m backend.helix --help` 检查独立入口。
服务默认使用 `~/.helix/storage/` 存放日志，工具默认输出写入其 `outputs/` 子目录。
`HELIX_STORAGE_ROOT` 优先于 `HELIX_HOME`，两者均可覆盖默认根目录。
