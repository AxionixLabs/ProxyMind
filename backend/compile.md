# 本地工具服务构建

在仓库根目录安装服务依赖和 Nuitka 后，运行对应平台的构建入口。脚本优先使用仓库的虚拟环境。

在缺少本机工具目录的新工作区，先执行 `python -m backend.dependencies`。
它为 Windows x64 或 macOS ARM64 下载 Android Platform Tools、k6 和 FFmpeg 工具，
以 SHA-256 校验原始文件并启动 ADB、k6、FFmpeg 和 FFprobe。全部成功后才写入
`backend/requires/windows/` 或 `backend/requires/macos/`，遇到已有目录会停止。
下载缓存位于 `.cache/runtime-tools/`，命中缓存仍会校验。GitHub Actions 会自动完成此步骤。

| 平台 | 命令 | 产物 |
| --- | --- | --- |
| Windows | `backend\compile.bat` | `artifacts/runtimes/helix/win-x64/<版本>/runtime/helix.dist/helix.exe` |
| macOS | `bash backend/compile.sh` | `artifacts/runtimes/helix/macos-arm64/<版本>/runtime/helix.app` |

两个入口均调用 `python build.py helix`，归档与发布见[维护指南](../docs/maintainer-guide.md#可选运行库发布)。客户端构建会排除这些目录，npm 平台包也不包含服务。
发布后通过客户端确认下载或运行 `mind upgrade helix` 安装到用户状态根下的
`runtimes/tool-service/<平台>/<版本>-<摘要前16位>/`。

安装包显示名和版本取自 `backend/utilities/const.py` 的 `APP_DESC`、`APP_VERSION`。
源码启动和打包构建共用 `backend/service.py`。构建脚本通过 `APP_NAME` 指定可执行文件和分发目录的名称。
修改显示名时保留已发布的运行库路径、macOS 包标识和 MCP 注册名。

开发时在仓库根目录运行 `python -m backend.service`，用 `python -m backend.service --help` 查看参数。
服务日志默认写入 `~/.helix/storage/service.log`，工具默认输出写入同级的 `outputs/` 子目录。
`HELIX_STORAGE_ROOT` 优先于 `HELIX_HOME`，两者均可覆盖默认根目录。
