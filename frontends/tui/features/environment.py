# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing
from dataclasses import dataclass

from agent.ports.environment import (
    EnvironmentSwitchError,
    ExecutionEnvironment,
    LoginMethod,
    SignInPrompt,
)
from frontends.terminal.text import sanitize_terminal_line
from ..core.models import (
    STANDARD_MENU_FOOTER_HINT,
    MenuDescriptionLayout,
    MenuEmptyAcceptAction,
    MenuFooterCommand,
    MenuFooterHint,
    MenuOption,
    MenuRequest,
    MenuShortcutAction,
    MenuTextInputMode,
)

if typing.TYPE_CHECKING:
    from ..runtime.ports import MenuSelectionPort

    class _EnvironmentMenuPort(MenuSelectionPort, typing.Protocol):
        """由 TUI 运行时在一次环境选择中维护菜单栈，地址页取消时恢复原菜单。"""

        def push_menu(self, request: MenuRequest) -> None:
            """同步压入子菜单，让后续按键交给新视图。"""
            ...


@dataclass(frozen=True, slots=True, repr=False)
class _ServerAddress:
    """区分待校验的输入文本与父菜单的操作标识。"""

    url: str


def _server_option(
    runtime: "_EnvironmentMenuPort",
    value: str,
    label: str,
    detail: str = "",
    *,
    current: str | None = None,
) -> MenuOption:
    """把地址编辑器作为子菜单打开，只有提交地址才完成父菜单。"""
    editor = MenuRequest(
        title="Cloud server",
        view_id="env:server",
        status="Enter a trusted HTTPS address.",
        text_input_mode=MenuTextInputMode.SINGLE_LINE,
        text_input_result_factory=_ServerAddress,
        initial_query=current or "",
        text_input_gutter="▌",
        search_placeholder="https://…",
        empty_accept_action=MenuEmptyAcceptAction.SUBMIT_QUERY,
        footer_hint=STANDARD_MENU_FOOTER_HINT,
        show_option_gutter=False,
        separate_options=False,
        surface_horizontal_inset=0,
    )
    return MenuOption(
        value, label, detail,
        on_select=lambda: runtime.push_menu(editor),
        dismiss_on_select=False,
        dismiss_parent_on_child_accept=True,
    )


def _waiting_menu(prompt: SignInPrompt | None, *, starting: bool = False) -> MenuRequest:
    """只在临时菜单内显示链接与设备码，关闭后不写入会话转录。"""
    body: tuple[str, ...] = ("Checking your connection and sign-in status.",)
    title = "Connecting to Cloud…"
    if starting:
        title = "Starting cloud environment…"
        body = ("Waiting for the server to become ready. Retrying automatically for up to 90 seconds.",)
    elif prompt is not None:
        title = "Waiting for sign-in"
        if prompt.code:
            body = ("Open this link and enter the code.", prompt.url, f"Code: {prompt.code}")
        else:
            body = ("If your browser didn't open, visit:", prompt.url)
    return MenuRequest(
        title=title,
        view_id="env:waiting",
        empty_accept_action=MenuEmptyAcceptAction.IGNORE,
        body=body,
        body_wrap=True,
        body_preserve_spacing=True,
        footer_hint=MenuFooterHint(commands=(
            MenuFooterCommand((MenuShortcutAction.CANCEL,), "to cancel"),
        )),
    )


async def _connect(
    runtime: "MenuSelectionPort",
    environment: ExecutionEnvironment,
    server_url: str,
    method: LoginMethod | None,
) -> bool | None:
    """并行等待连接与取消，返回空值表示用户关闭了临时菜单。"""
    updates: asyncio.Queue[SignInPrompt | None] = asyncio.Queue()
    connection = asyncio.create_task(
        environment.switch_cloud(server_url, method, updates.put_nowait),
        name="cloud sign-in",
    )
    menu = asyncio.create_task(runtime.select_menu(_waiting_menu(None)))
    prompt = asyncio.create_task(updates.get())
    try:
        while not connection.done() and not menu.done():
            await asyncio.wait((connection, menu, prompt), return_when=asyncio.FIRST_COMPLETED)
            if connection.done() or menu.done():
                break
            item = prompt.result()
            menu.cancel()
            await asyncio.gather(menu, return_exceptions=True)
            menu = asyncio.create_task(runtime.select_menu(_waiting_menu(item, starting=item is None)))
            prompt = asyncio.create_task(updates.get())
        if not connection.done():
            menu.result()
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)
            if connection.cancelled():
                return None
        return connection.result()
    finally:
        menu.cancel()
        connection.cancel()
        prompt.cancel()
        await asyncio.gather(menu, connection, prompt, return_exceptions=True)


async def _cloud_menu(
    runtime: "_EnvironmentMenuPort",
    environment: ExecutionEnvironment,
    server: str,
) -> bool:
    """复用已保存的授权，失效时再选择登录方式，允许更换服务器或退出。"""
    saved = environment.server_url
    action = "manage" if environment.remote and saved else "connect"
    while True:
        error = ""
        if action in ("connect", "browser", "device"):
            method: LoginMethod | None = None
            if action in ("browser", "device"):
                method = action
            try:
                connected = await _connect(runtime, environment, server, method)
            except EnvironmentSwitchError as failure:
                error = sanitize_terminal_line(str(failure))
            else:
                if connected is not False:
                    return bool(connected)
                action = "sign-in"

        if action == "sign-in":
            options = (
                MenuOption("browser", "Sign in with browser", "Open the browser on this device"),
                MenuOption("device", "Sign in with device code", "Use a browser on another device"),
            )
        else:
            options = (MenuOption("connect", "Retry" if error else "Reconnect"),)
        options += (_server_option(runtime, "change", "Change server", current=saved),)
        if server == saved and action != "sign-in":
            options += (MenuOption("sign-out", "Sign out", "Revoke access and use Local"),)
        selected = await runtime.select_menu(MenuRequest(
            title="Cloud sign-in" if action == "sign-in" else "Cloud",
            view_id="env:cloud",
            body=(server,) if not error or server == saved else (),
            body_wrap=True,
            status=error,
            footer_hint=STANDARD_MENU_FOOTER_HINT,
            description_layout=MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW,
            options=options,
        ))
        if selected is None:
            return False
        if isinstance(selected, _ServerAddress):
            server = selected.url
            action = "connect"
        elif selected == "sign-out":
            await environment.sign_out()
            return True
        else:
            action = selected


async def choose_environment(
    runtime: "_EnvironmentMenuPort",
    environment: ExecutionEnvironment,
) -> bool:
    """选择执行位置，取消菜单或重复选择本地时保持原会话。"""
    remote = environment.remote
    saved = environment.server_url
    cloud = (
        MenuOption("cloud", "Cloud", saved, is_current=remote)
        if saved else _server_option(runtime, "cloud", "Cloud", "Connect to a server")
    )
    selected = await runtime.select_menu(MenuRequest(
        title="Execution environment",
        view_id="env",
        status="Switching starts a new conversation.",
        footer_hint=STANDARD_MENU_FOOTER_HINT,
        description_layout=MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW,
        options=(
            MenuOption("local", "Local", "Run on this device", is_current=not remote),
            cloud,
        ),
        selected=int(remote),
    ))
    if selected == "local" and remote:
        await environment.switch_local()
        return True
    if isinstance(selected, _ServerAddress):
        return await _cloud_menu(runtime, environment, selected.url)
    if selected == "cloud" and saved:
        return await _cloud_menu(runtime, environment, saved)
    return False


if __name__ == '__main__':
    pass
