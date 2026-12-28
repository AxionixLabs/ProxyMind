# npm 发布工作流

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

`sync:applications` 也会同步元数据。它将当前品牌的 macOS 应用复制到包内固定的
`applications/Client.app`。安装后的启动器无需 Python。
Windows 的 `applications/Structure` 和 macOS 应用包的 `Contents/Structure`
只包含空的 `Workspace`。运行报告保存在用户状态目录的 `reports/`，不随应用分发。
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

```shell
$target = "packages\runtime-win32\applications\ClientRuntime\schematic\supports\windows\helix.dist"; if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force -ErrorAction Stop }
```

```shell
$target = "packages\runtime-win32\applications\ClientRuntime\schematic\supports\windows\helix.dist"; if (Test-Path -LiteralPath $target) { throw "$target still exists" }
```

### 🪟 Dry Run

```shell
npm publish -w @craftline/mind-win32 --dry-run --access public; if ($LASTEXITCODE -eq 0) { npm publish -w @craftline/mind --dry-run --access public }
```

### 🪟 发布前本地安装测试

```shell
npm pack -w @craftline/mind-win32; if ($LASTEXITCODE -eq 0) { npm pack -w @craftline/mind }
```

### 🪟 安装本地 tarball：

```shell
npm install -g craftline-mind-win32-1.3.2.tgz craftline-mind-1.3.2.tgz
```

### 🪟 验证命令入口：

```shell
mind
```

### 🪟 卸载测试包：

```shell
Get-NetTCPConnection -LocalPort 3333 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }; npm uninstall -g @craftline/mind @craftline/mind-win32
```

### 🪟 发布
```shell
npm publish -w @craftline/mind-win32 --access public
```

```shell
npm publish -w @craftline/mind --access public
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

```bash
target="packages/runtime-darwin/applications/Client.app/Contents/MacOS/schematic/supports/macos/helix.app"; rm -rf "$target"
```

```bash
target="packages/runtime-darwin/applications/Client.app/Contents/MacOS/schematic/supports/macos/helix.app"; test ! -e "$target" || { echo "$target still exists" >&2; exit 1; }
```

### 🍎 Dry Run

```bash
npm publish -w @craftline/mind-darwin --dry-run --access public && npm publish -w @craftline/mind --dry-run --access public
```

### 🍎 发布前本地安装测试

```bash
npm pack -w @craftline/mind-darwin && npm pack -w @craftline/mind
```

### 🍎 安装本地 tarball：

```bash
npm install -g craftline-mind-darwin-1.3.2.tgz craftline-mind-1.3.2.tgz
```

### 🍎 验证命令入口：

```bash
mind
```

### 🍎 卸载测试包：

```bash
lsof -ti tcp:3333 | while read -r pid; do kill -9 "$pid"; done; npm uninstall -g @craftline/mind @craftline/mind-darwin
```

### 🍎 发布

```bash
npm publish -w @craftline/mind-darwin --access public
```

```bash
npm publish -w @craftline/mind --access public
```
