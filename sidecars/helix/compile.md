# 本地工具服务构建

在 Windows x64 或 macOS ARM64 上激活虚拟环境，在仓库根目录执行以下命令。

```shell
python -m pip install -r requirements.txt
python build.py helix
```

编译前自动检查 `sidecars/helix/requires/windows/` 或 `sidecars/helix/requires/macos/`。
首次构建会准备 ADB、k6、FFmpeg、FFprobe 及配套文件。后续构建只补齐缺失或空的文件，保留已有非空文件。
缺件优先从 `.cache/runtime-tools/` 获取，缓存缺失或校验失败时再联网下载。
缓存和新下载的归档均需通过 SHA-256 校验。脚本在临时目录启动本次解出的工具，检查通过后再写入目标目录。
准备失败时停止编译。也可以单独运行 `python -m sidecars.helix.dependencies` 提前准备工具。

平台快捷脚本优先使用仓库的虚拟环境。

| 平台 | 命令 | 产物 |
| --- | --- | --- |
| Windows | `sidecars\helix\compile.bat` | `artifacts/runtimes/helix/win-x64/<版本>/runtime/helix.dist/helix.exe` |
| macOS | `bash sidecars/helix/compile.sh` | `artifacts/runtimes/helix/macos-arm64/<版本>/runtime/helix.app` |

两个入口均调用 `python build.py helix`，归档与发布见[维护指南](../../docs/maintainer-guide.md#可选运行库发布)。客户端构建会排除这些目录，npm 平台包也不包含服务。
本地可反复执行该命令，新包通过校验后替换同版本目录。正式发布的同平台同版本只接受相同的 ZIP 内容。
重发原包使用 `python build.py helix --upload-only`，发布内容变化时先修改版本号。
发布后通过客户端确认下载或运行 `mind upgrade helix` 安装到 Zyra 客户端根下的
`runtimes/helix/<平台>/<完整摘要>/`。

安装包显示名和版本取自 `sidecars/helix/utilities/const.py` 的 `APP_DESC`、`APP_VERSION`。
源码启动和打包构建共用 `sidecars/helix/service.py`。构建脚本通过 `APP_NAME` 指定可执行文件和分发目录的名称。
修改显示名时保留已发布的运行库路径、macOS 包标识和 MCP 注册名。

开发时通过客户端 `--helix` 启动服务。可独立运行 `python -m sidecars.helix.service --help` 查看参数。
从 0.2.0 起，服务只接收配套宿主传入子进程的 `HELIX_MCP_AUTH_KEY`，启动时在加载工具前清除该环境变量。
缺少凭据时服务拒绝启动。不要把凭据写入命令行、全局环境、项目配置或发布包。
服务日志默认写入 `~/.helix/storage/service.log`，工具默认输出写入同级的 `outputs/` 子目录。
`HELIX_STORAGE_ROOT` 优先于 `HELIX_HOME`，两者均可覆盖默认根目录。
