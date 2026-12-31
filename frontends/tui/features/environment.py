# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing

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


async def _edit_server(runtime: "MenuSelectionPort", current: str | None) -> str | None:
    """单独读取自托管地址，交给连接端口校验，不进入主输入历史。"""
    return await runtime.select_menu(MenuRequest(
        title="Cloud server",
        view_id="env:server",
        status="Enter a trusted HTTPS address.",
        text_input_mode=MenuTextInputMode.SINGLE_LINE,
        initial_query=current or "",
        text_input_gutter="▌",
        search_placeholder="https://…",
        empty_accept_action=MenuEmptyAcceptAction.SUBMIT_QUERY,
        footer_hint=STANDARD_MENU_FOOTER_HINT,
        show_option_gutter=False,
        separate_options=False,
        surface_horizontal_inset=0,
    ))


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
    runtime: "MenuSelectionPort",
    environment: ExecutionEnvironment,
) -> bool:
    """复用已保存的授权，失效时再选择登录方式，允许更换服务器或退出。"""
    saved = environment.server_url
    server = saved or await _edit_server(runtime, None)
    action = "manage" if environment.remote and saved else "connect"
    while server:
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
        options += (MenuOption("change", "Change server"),)
        if server == saved and action != "sign-in":
            options += (MenuOption("sign-out", "Sign out", "Revoke access and use Local"),)
        action = await runtime.select_menu(MenuRequest(
            title="Cloud sign-in" if action == "sign-in" else "Cloud",
            view_id="env:cloud",
            body=(server,) if not error or server == saved else (),
            body_wrap=True,
            status=error,
            footer_hint=STANDARD_MENU_FOOTER_HINT,
            description_layout=MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW,
            options=options,
        ))
        if action is None:
            return False
        if action == "change":
            server = await _edit_server(runtime, saved)
            action = "connect"
        elif action == "sign-out":
            await environment.sign_out()
            return True
    return False


async def choose_environment(
    runtime: "MenuSelectionPort",
    environment: ExecutionEnvironment,
) -> bool:
    """选择执行位置，取消菜单或重复选择本地时保持原会话。"""
    remote = environment.remote
    selected = await runtime.select_menu(MenuRequest(
        title="Execution environment",
        view_id="env",
        status="Switching starts a new conversation.",
        footer_hint=STANDARD_MENU_FOOTER_HINT,
        description_layout=MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW,
        options=(
            MenuOption("local", "Local", "Run on this device", is_current=not remote),
            MenuOption("cloud", "Cloud", environment.server_url or "Connect to a server", is_current=remote),
        ),
        selected=int(remote),
    ))
    if selected == "local" and remote:
        await environment.switch_local()
        return True
    if selected == "cloud":
        return await _cloud_menu(runtime, environment)
    return False


if __name__ == '__main__':
    pass
