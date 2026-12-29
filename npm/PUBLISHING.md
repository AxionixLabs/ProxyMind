# npm 发布工作流

常规发布使用仓库根目录的[统一客户端发布入口](../docs/maintainer-guide.md#统一客户端发布)。两端分别执行 `python build.py release` 预演。正式构建先检查工具服务和桌面组件的签名清单，显式添加 `--publish` 才上传 Sky、RG 和当前平台客户端，双端同版本齐备后自动发布一次启动器。只更新 Sky 或 RG 时分别加 `--sky-only` 或 `--rg-only`，独立发行不会触碰 npm。

以下为诊断与单包维护命令。手工发布不会检查 Sky 下载源与双端就绪状态，请勿将本机回环地址的预演包发布到 npm。两端共用的启动器每个版本只发布一次。

## 登录和配置 Token

```bash
npm login
npm config set //registry.npmjs.org/:_authToken "npm_xxx"
```

**Windows：**
```shell
npm whoami; npm config get registry
```

**macOS：**
```bash
npm whoami && npm config get registry
```

---

## 验证登录和版本

```bash
npm view @craftline/mind version
npm view @craftline/mind-win32 version
npm view @craftline/mind-darwin version
```

---

### 升级版本

修改 `metadata/const.py` 中的版本后，在激活仓库虚拟环境的 npm 工作目录执行以下命令。提交同步后的三个包清单，保持包名、命令和包内二进制路径不变。仅修改显示名时，包描述和启动器提示保持中性。

```shell
npm run sync:product
npm run check
```

`sync:applications` 从仓库的 `artifacts/client/` 读取当前平台产物并同步元数据。它将当前品牌的 macOS 应用复制到包内固定的
`applications/Client.app`。安装后的启动器无需 Python。
请使用 `python build.py release` 的产物同步平台包。本机独立构建内置执行内核，不能直接发布到 npm。
Windows 仅同步启动脚本与 `ClientRuntime/`。运行报告保存在用户状态目录的 `reports/`，不随应用分发。
客户端构建、同步与打包均排除独立工具服务。同步或打包遇到含服务的旧产物时，请重新构建客户端。
工作区的三个目录为 `packages/launcher`、`packages/runtime-win32` 和
`packages/runtime-darwin`。使用 `npm run dry:launcher` 检查启动器发布内容。

---

## 🪟 Windows 发布

进入 npm 工作目录，后续 `npm pack`、本地 tarball 安装和发布命令都在该目录执行。

```shell
Set-Location .\npm; npm pkg get version --workspaces
```

### 🪟 同步产物

```shell
npm run sync:applications
```

### 🪟 Dry Run

```shell
npm publish -w ./packages/runtime-win32 --dry-run --access public; if ($LASTEXITCODE -eq 0) { npm publish -w ./packages/launcher --dry-run --access public }
```

### 🪟 发布前本地安装测试

```shell
$runtime = npm pack --silent -w ./packages/runtime-win32
if ($LASTEXITCODE -ne 0) { throw "Runtime pack failed" }
$launcher = npm pack --silent -w ./packages/launcher
if ($LASTEXITCODE -ne 0) { throw "Launcher pack failed" }
```

### 🪟 安装本地 tarball：

```shell
npm install -g ".\$runtime" ".\$launcher"
```

### 🪟 验证命令入口：

```shell
mind
```

### 🪟 卸载测试包：

```shell
npm uninstall -g @craftline/mind @craftline/mind-win32
```

### 🪟 发布
```shell
npm publish -w ./packages/runtime-win32 --access public
```

```shell
npm publish -w ./packages/launcher --access public
```

---

## 🍎 macOS 发布

进入 npm 工作目录，后续 `npm pack`、本地 tarball 安装和发布命令都在该目录执行。

```bash
cd npm && npm pkg get version --workspaces
```

### 🍎 同步产物

```bash
npm run sync:applications
```

### 🍎 Dry Run

```bash
npm publish -w ./packages/runtime-darwin --dry-run --access public && npm publish -w ./packages/launcher --dry-run --access public
```

### 🍎 发布前本地安装测试

```bash
runtime=$(npm pack --silent -w ./packages/runtime-darwin) && launcher=$(npm pack --silent -w ./packages/launcher)
```

### 🍎 安装本地 tarball：

```bash
npm install -g "./$runtime" "./$launcher"
```

### 🍎 验证命令入口：

```bash
mind
```

### 🍎 卸载测试包：

```bash
npm uninstall -g @craftline/mind @craftline/mind-darwin
```

### 🍎 发布

```bash
npm publish -w ./packages/runtime-darwin --access public
```

```bash
npm publish -w ./packages/launcher --access public
```
