# 本地工具服务构建

在 Windows x64 或 macOS ARM64 上激活虚拟环境，在仓库根目录执行以下命令。

```shell
python -m pip install -r requirements.txt
python build.py helix
```

构建和启动服务都不需要 ADB、FFmpeg、FFprobe 或 k6。构建脚本不会下载或打包这些程序，
服务也不会修改 PATH。使用 Android 设备功能时，请自行安装 Android SDK Platform-Tools，
确保从启动客户端的终端可以运行 `adb version`。

平台快捷脚本优先使用仓库的虚拟环境。

| 平台 | 命令 | 产物 |
| --- | --- | --- |
| Windows | `sidecars\helix\compile.bat` | `artifacts/runtimes/helix/win-x64/<版本>/runtime/helix.dist/helix.exe` |
| macOS | `bash sidecars/helix/compile.sh` | `artifacts/runtimes/helix/macos-arm64/<版本>/runtime/helix.app` |

两个入口均调用 `python build.py helix`，归档与发布见[维护指南](../../docs/maintainer-guide.md#可选运行库发布)。客户端构建会排除这些目录，npm 平台包也不包含服务。
macOS 保留应用的标准启动入口，运行文件位于应用内部的 `Contents/Resources/runtime/`。打包时本地签名，并在 ZIP 解压后复核程序和应用签名。
本地可反复执行该命令，新包通过校验后替换同版本目录。正式发布的同平台同版本只接受相同的 ZIP 内容。
用原包重新生成手动上传目录使用 `python build.py helix --export-only`，发布内容变化时先修改版本号。
发布后通过客户端确认下载或运行 `pika upgrade helix` 安装到 Zyra 客户端根下的
`runtimes/helix/<平台>/<完整摘要>/`。

安装包显示名和版本取自 `sidecars/helix/utilities/const.py` 的 `APP_DESC`、`APP_VERSION`。
源码启动和打包构建共用 `sidecars/helix/service.py`。构建脚本通过 `APP_NAME` 指定可执行文件和分发目录的名称。
修改显示名时保留已发布的运行库路径、macOS 包标识和 MCP 注册名。

开发时通过客户端 `--helix` 启动服务。可独立运行 `python -m sidecars.helix.service --help` 查看参数。
从 0.3.0 起，客户端首次使用时在用户默认状态目录中生成私有随机密钥，供同一用户的多个终端复用。
客户端仅向工具服务子进程传入 `HELIX_MCP_AUTH_KEY`，服务在加载工具前清除该环境变量。无需手工配置。
客户端会验证服务身份和工具范围。若端口被旧版本或其他服务占用，请先确认并手动停止对应进程。
缺少凭据时服务拒绝启动。不要把凭据写入命令行、全局环境、项目配置或发布包。
服务日志默认写入 `~/.helix/storage/service.log`，工具默认输出写入同级的 `outputs/` 子目录。
`HELIX_STORAGE_ROOT` 优先于 `HELIX_HOME`，两者均可覆盖默认根目录。
