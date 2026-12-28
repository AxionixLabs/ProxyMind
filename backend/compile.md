# 本地工具服务构建

在仓库根目录安装服务依赖和 Nuitka 后，运行对应平台的构建入口。脚本优先使用仓库的虚拟环境。

| 平台 | 命令 | 产物 |
| --- | --- | --- |
| Windows | `backend\compile.bat` | `schematic/supports/windows/helix.dist/helix.exe` |
| macOS | `bash backend/compile.sh` | `schematic/supports/macos/helix.app` |

安装包显示名和版本取自 `backend/utilities/const.py` 的 `APP_DESC`、`APP_VERSION`。
源码启动和打包构建共用 `backend/service.py`。构建脚本通过 `APP_NAME` 指定可执行文件和分发目录的名称。
修改显示名时保留已发布的运行库路径、macOS 包标识和 MCP 注册名。

开发时在仓库根目录运行 `python -m backend.service`，用 `python -m backend.service --help` 查看参数。
服务日志默认写入 `~/.helix/storage/service.log`，工具默认输出写入同级的 `outputs/` 子目录。
`HELIX_STORAGE_ROOT` 优先于 `HELIX_HOME`，两者均可覆盖默认根目录。
