# Sky 桌面接口

Eidos 安装器为 mind 选定 Sky 版本后，新建的 JS 会话从共享运行时读取固定摘要的 `desktop.js`。缺少该文件或摘要不符时不会注入扩展。原有 JS 权限、嵌套工具审批和原生 Sidecar 继续生效。

```js
const windows = await computer.listWindows()
const view = await computer.capture(windows[0].window, true)
console.log(view.state)
```

示例假定首个窗口就是已获准的目标。指定窗口和是否需要截图后，从 `view.state` 读取控件树及截图坐标信息。截图经原有图片附件通道交付。核对目标后使用 `await view.click(x,y)`，每次输入后须重新观察。Esc、指示层或输入监听异常、通信中断都会停止本轮控制，重置不能恢复本轮权限。

原生活动和授权规则见[桌面 Sidecar](../docs/desktop-sidecar.md)。验证已安装版本时，使用隔离用户目录，先运行安装器的 `mind ensure`，再将 `SKY_TEST_ROOT` 设为安装回执中的根目录，运行 `python -m pytest tests/integration/test_computer_integration.py -q`。
