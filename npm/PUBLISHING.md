# 手动发布 npm 包

在 Windows x64、macOS ARM64 各使用同一个提交和版本。修改 `metadata/const.py` 的 `APP_VERSION` 后，
在仓库根目录执行 `python build.py`。该命令同步版本，生成系统安装包、运行库上传目录和经过校验的 npm 归档。
签名密钥和安装器工作目录不属于发布内容。

## 发布前检查

1. 参照[维护指南](../docs/maintainer-guide.md#统一客户端发布)，将两端客户端各自输出的 R2 内容上传至桶根。可选组件由 `python build.py runtimes` 生成，可单独开启自动上传。
2. 用各自构建目录内的安装器核对 `kernel`、`sky`、`rg`、`helix` 和 `cua` 的下载清单。
3. 进入终端打印的本批 npm 包目录 `artifacts/release/<版本>/<本次构建>/npm/`，运行 `npm whoami` 核对发布账户，必要时执行 `npm login`。不要将令牌写入仓库。
4. 用本批的两个 `.tgz` 在临时目录执行 `npm install --offline --no-audit --no-fund <平台包路径> <主包路径>`，运行本地 `pika --version` 检查版本和启动路径。

## 发布顺序

先分别在两台机器上发布各自的平台包。以下命令将 `<版本>` 替换为实际版本后执行。

Windows x64

```powershell
npm publish ./popkita-pika-win32-<版本>.tgz --access public
```

macOS ARM64

```shell
npm publish ./popkita-pika-darwin-<版本>.tgz --access public
```

确认两个平台的同版本都可下载后，从任一端发布一次主包。

```shell
npm view @popkita/pika-win32@<版本> version
npm view @popkita/pika-darwin@<版本> version
npm publish ./popkita-pika-<版本>.tgz --access public
npm view @popkita/pika@<版本> version
```

主包通过精确版本的可选依赖选择本机平台包。两个平台都在 `applications/ClientRuntime/` 中提供 CLI 和安装器，无需单独发布 Zyra。
完整 macOS 应用由 DMG 分发，避免 npm 解包时丢失应用资源的签名属性。
若平台包已经发布，请先核对已发布的版本和完整性，不要尝试以相同版本覆盖。
