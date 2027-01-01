# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing
from dataclasses import replace

from agent.ports.environment import (
    EnvironmentSwitchError,
    ExecutionEnvironment,
    LoginMethod,
    SignInPrompt,
    SignInRequired,
)
from frontends.terminal.text import sanitize_terminal_line
from ..contracts.menu import MenuRefresh
from ..core.models import (
    STANDARD_MENU_FOOTER_HINT,
    MenuDescriptionLayout,
    MenuEmptyAcceptAction,
    MenuFooterCommand,
    MenuFooterHint,
    MenuOption,
    MenuRequest,
    MenuShortcutAction,
)

if typing.TYPE_CHECKING:
    from ..runtime.ports import MenuSelectionPort


_STARTUP_FOOTER = MenuFooterHint(
    commands=(
        MenuFooterCommand((MenuShortcutAction.ACCEPT,), "to confirm"),
        MenuFooterCommand((MenuShortcutAction.CANCEL, MenuShortcutAction.INTERRUPT), "to quit"),
    ),
    separator=", ",
)


def _waiting_menu(prompt: SignInPrompt | None, *, starting: bool = False) -> MenuRequest:
    """只在临时菜单内显示链接与设备码，关闭后不写入会话转录。"""
    body: tuple[str, ...] = ("Checking your sign-in status.",)
    title = "Checking sign-in…"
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
            MenuFooterCommand((MenuShortcutAction.CANCEL, MenuShortcutAction.INTERRUPT), "to cancel"),
        )),
    )


async def _connect(
    runtime: "MenuSelectionPort",
    environment: ExecutionEnvironment,
    method: LoginMethod | None,
    *,
    restore: bool,
) -> bool | SignInRequired:
    """在同一临时菜单内等待授权或取消，返回假表示已取消。"""
    ready: asyncio.Future[MenuRefresh] = asyncio.get_running_loop().create_future()

    async def connect() -> SignInRequired | None:
        """等待取消入口就绪，再展示授权和启动状态。"""
        refresh = await ready
        return await environment.connect(
            method, lambda item: refresh(_waiting_menu(item, starting=item is None)), restore=restore,
        )

    waiting = replace(_waiting_menu(None), on_open=ready.set_result)
    menu = asyncio.create_task(runtime.select_menu(waiting))
    connection = asyncio.create_task(connect(), name="cloud sign-in")
    try:
        await asyncio.wait((connection, menu), return_when=asyncio.FIRST_COMPLETED)
        if not connection.done():
            menu.result()
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)
            if connection.cancelled():
                return False
        required = connection.result()
        return True if required is None else required
    finally:
        menu.cancel()
        connection.cancel()
        await asyncio.gather(menu, connection, return_exceptions=True)


async def sign_in(
    runtime: "MenuSelectionPort",
    environment: ExecutionEnvironment,
    *,
    restore: bool,
    preferences_url: str | None = None,
) -> bool:
    """启动时检查登录并恢复执行位置，环境菜单复用相同的登录和重试流程。"""
    method: LoginMethod | None = None
    challenge: SignInRequired | None = None
    while True:
        error = ""
        body: tuple[str, ...] = ()
        options: tuple[MenuOption, ...]
        try:
            result = await _connect(runtime, environment, method, restore=restore)
        except EnvironmentSwitchError as failure:
            error = sanitize_terminal_line(str(failure))
            challenge = None
        else:
            if isinstance(result, SignInRequired):
                challenge = result
            elif result or not restore or method is None:
                return result
        if challenge is None:
            options = (MenuOption("retry", "Retry"),)
        else:
            body = (challenge.origin,)
            options = (
                MenuOption("browser", "Sign in with browser", "Open the browser on this device"),
                MenuOption("device", "Sign in with device code", "Use a browser on another device"),
            )
        if restore:
            options += (MenuOption("quit", "Quit"),)
        if preferences_url:
            body += (f"Preferences: {preferences_url}",)
        elif error:
            body += ("Check Service in /preferences.",)
        selected = await runtime.select_menu(MenuRequest(
            title="Sign in" if restore else "Cloud",
            view_id="env:cloud",
            selected=int(challenge is not None and method == "device"),
            body=body,
            body_wrap=True,
            status=error,
            footer_hint=_STARTUP_FOOTER if restore else STANDARD_MENU_FOOTER_HINT,
            description_layout=MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW,
            options=options,
        ))
        if selected is None or selected == "quit":
            return False
        method = selected if selected in ("browser", "device") else None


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
            MenuOption(
                "cloud", "Cloud", (environment.server_url or "") if remote else "Use the service in Preferences",
                is_current=remote,
            ),
        ),
        selected=int(remote),
    ))
    if selected == "local" and remote:
        await environment.switch_local()
        return True
    if selected != "cloud":
        return False
    if remote:
        action = await runtime.select_menu(MenuRequest(
            title="Cloud",
            view_id="env:cloud",
            body=(environment.server_url or "",),
            body_wrap=True,
            footer_hint=STANDARD_MENU_FOOTER_HINT,
            options=(
                MenuOption("connect", "Reconnect", "Use the service in Preferences"),
                MenuOption("sign-out", "Sign out", "Revoke access and use Local"),
            ),
        ))
        if action is None:
            return False
        if action == "sign-out":
            await environment.sign_out()
            return True
    return await sign_in(runtime, environment, restore=False)


if __name__ == '__main__':
    pass
