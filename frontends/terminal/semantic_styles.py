# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from dataclasses import dataclass
from enum import Enum

from agent.ports.presentation import TextStyle
from .capabilities import TerminalCapabilities
from .color_support import (
    TerminalColorLevel,
    TerminalColorSupport,
)
from .palette import (
    best_color,
    blend_color,
    contrast_ratio,
    is_light_color,
    readable_color,
)
from .probe import RgbColor

_LIGHT_ACCENT_RGB: RgbColor = (0, 95, 135)
_DARK_FAILURE_RGB: RgbColor = (240, 128, 136)
_LIGHT_FAILURE_RGB: RgbColor = (168, 43, 59)
_DARK_BRAND_RGB: RgbColor = (45, 212, 191)
_LIGHT_BRAND_RGB: RgbColor = (0, 105, 92)


class TerminalSemanticRole(str, Enum):
    """描述普通终端文本可使用的稳定语义角色。"""

    PRIMARY = "primary"
    SECONDARY = "secondary"
    ACCENT = "accent"
    SELECTED = "selected"
    SUCCESS = "success"
    FAILURE = "failure"
    ATTENTION = "attention"
    BRAND = "brand"


_ANSI_ROLE_COLORS: dict[TerminalSemanticRole, str | None] = {
    TerminalSemanticRole.PRIMARY: None,
    TerminalSemanticRole.SECONDARY: None,
    TerminalSemanticRole.ACCENT: "ansicyan",
    TerminalSemanticRole.SELECTED: "ansicyan",
    TerminalSemanticRole.SUCCESS: "ansigreen",
    TerminalSemanticRole.FAILURE: "ansired",
    TerminalSemanticRole.ATTENTION: "ansiyellow",
    TerminalSemanticRole.BRAND: "ansibrightcyan",
}

_RICH_ROLE_COLORS: dict[TerminalSemanticRole, str | None] = {
    TerminalSemanticRole.PRIMARY: None,
    TerminalSemanticRole.SECONDARY: None,
    TerminalSemanticRole.ACCENT: "cyan",
    TerminalSemanticRole.SELECTED: "cyan",
    TerminalSemanticRole.SUCCESS: "green",
    TerminalSemanticRole.FAILURE: "red",
    TerminalSemanticRole.ATTENTION: "yellow",
    TerminalSemanticRole.BRAND: "bright_cyan",
}


def semantic_text_style(
    role: TerminalSemanticRole,
    *,
    bold: bool | None = None,
    dim: bool | None = None,
    italic: bool = False,
    underline: bool = False,
) -> TextStyle:
    """把语义角色转换为跨终端前端共享的 ANSI 文本样式。"""

    default_bold = role is TerminalSemanticRole.SELECTED
    default_dim = role is TerminalSemanticRole.SECONDARY
    return TextStyle(
        foreground=_ANSI_ROLE_COLORS[role],
        bold=default_bold if bold is None else bold,
        dim=default_dim if dim is None else dim,
        italic=italic,
        underline=underline,
    )


def semantic_role_for_ansi_color(value: str | None) -> TerminalSemanticRole | None:
    """返回 ANSI 命名色在普通终端文本中的语义角色。"""

    color = str(value or "").strip().casefold()
    return {
        "ansicyan": TerminalSemanticRole.ACCENT,
        "ansigreen": TerminalSemanticRole.SUCCESS,
        "ansired": TerminalSemanticRole.FAILURE,
        "ansiyellow": TerminalSemanticRole.ATTENTION,
        "ansibrightcyan": TerminalSemanticRole.BRAND,
    }.get(color)


def semantic_rich_style(
    role: TerminalSemanticRole,
    *,
    bold: bool = False,
    dim: bool = False,
) -> str:
    """把语义角色转换为 Rich 使用的命名色样式。"""

    parts = [
        name
        for enabled, name in ((bold, "bold"), (dim, "dim"))
        if enabled
    ]
    if color := _RICH_ROLE_COLORS[role]:
        parts.append(color)
    return " ".join(parts)


class TerminalThemeTone(str, Enum):
    """描述默认终端背景的明暗结论。"""

    DARK = "dark"
    LIGHT = "light"
    UNKNOWN = "unknown"



class ShellTokenRole(str, Enum):
    """描述 Shell 命令展示词法与主题之间的稳定角色。"""
    HEAD = "head"
    FLAG = "flag"
    VARIABLE = "variable"
    PATH = "path"
    STRING = "string"
    NUMBER = "number"
    OPERATOR = "operator"
    COMMENT = "comment"
    TEXT = "text"
    SPACE = "space"


_SHELL_ANSI_COLORS: dict[ShellTokenRole, str] = {
    ShellTokenRole.HEAD: "ansibrightcyan",
    ShellTokenRole.FLAG: "ansimagenta",
    ShellTokenRole.VARIABLE: "ansiblue",
    ShellTokenRole.STRING: "ansigreen",
    ShellTokenRole.NUMBER: "ansiyellow",
}

_SHELL_SPECTRAL_COLORS: dict[TerminalThemeTone, dict[ShellTokenRole, RgbColor]] = {
    TerminalThemeTone.DARK: {
        ShellTokenRole.HEAD: (125, 224, 205),
        ShellTokenRole.FLAG: (181, 161, 236),
        ShellTokenRole.VARIABLE: (148, 191, 247),
        ShellTokenRole.PATH: (193, 207, 222),
        ShellTokenRole.STRING: (134, 217, 174),
        ShellTokenRole.NUMBER: (229, 185, 120),
        ShellTokenRole.OPERATOR: (149, 166, 184),
        ShellTokenRole.COMMENT: (138, 153, 171),
    },
    TerminalThemeTone.LIGHT: {
        ShellTokenRole.HEAD: (0, 105, 92),
        ShellTokenRole.FLAG: (100, 65, 161),
        ShellTokenRole.VARIABLE: (35, 82, 148),
        ShellTokenRole.PATH: (55, 73, 94),
        ShellTokenRole.STRING: (27, 112, 68),
        ShellTokenRole.NUMBER: (145, 84, 14),
        ShellTokenRole.OPERATOR: (85, 103, 122),
        ShellTokenRole.COMMENT: (92, 106, 124),
    },
}


def shell_syntax_style(
    role: ShellTokenRole,
    *,
    tone: TerminalThemeTone = TerminalThemeTone.UNKNOWN,
    colors_enabled: bool = True,
    background: RgbColor | None = None,
    color_level: TerminalColorLevel = TerminalColorLevel.TRUECOLOR,
) -> TextStyle:
    """解析 Shell 前景语义；可选背景用于交互表面的实际色深校正。"""
    foreground = None
    if colors_enabled:
        if tone is TerminalThemeTone.UNKNOWN:
            foreground = _SHELL_ANSI_COLORS.get(role)
        else:
            rgb = _SHELL_SPECTRAL_COLORS[tone].get(role)
            if rgb is not None:
                foreground = (
                    readable_color(rgb, background, color_level)
                    if background is not None else best_color(rgb, color_level)
                )

    return TextStyle(
        foreground=foreground,
        bold=role is ShellTokenRole.HEAD or (
            role is ShellTokenRole.PATH and foreground is None
        ),
        dim=foreground is None and role in {
            ShellTokenRole.OPERATOR, ShellTokenRole.COMMENT,
        },
    )


@dataclass(frozen=True)
class TerminalRenderPolicy:
    """描述由冻结能力派生的前端样式策略，不拥有终端探测或业务状态。"""

    color_level: TerminalColorLevel
    backgrounds_allowed: bool


def resolve_terminal_render_policy(capabilities: TerminalCapabilities) -> TerminalRenderPolicy:
    """为组件和输出边界解析相同的颜色及背景策略。"""
    return TerminalRenderPolicy(
        color_level=capabilities.color_support.render_level,
        backgrounds_allowed=not capabilities.identity.is_ide_terminal,
    )


@dataclass(frozen=True)
class TerminalStyle:
    """描述与具体 TUI 组件无关的终端语义样式。"""

    foreground: str | None = None
    background: str | None = None
    bold: bool = False
    dim: bool = False
    reverse: bool = False


@dataclass(frozen=True)
class TerminalSemanticStyles:
    """保存一次终端会话解析后的全部通用语义 token。"""

    tone: TerminalThemeTone
    primary: TerminalStyle
    secondary: TerminalStyle
    accent: TerminalStyle
    accent_plain: TerminalStyle
    selected: TerminalStyle
    success: TerminalStyle
    failure: TerminalStyle
    attention: TerminalStyle
    brand: TerminalStyle
    separator: TerminalStyle
    user_surface: TerminalStyle
    approval_surface: TerminalStyle
    selected_surface: TerminalStyle
    zebra_surface: TerminalStyle


def resolve_terminal_semantic_styles(
    color_support: TerminalColorSupport,
    *,
    foreground: RgbColor | None,
    background: RgbColor | None,
) -> TerminalSemanticStyles:
    """按色深和默认颜色一次性解析全部终端语义 token。"""

    level = color_support.render_level
    colors_enabled = level is not TerminalColorLevel.NONE
    tone = _theme_tone(background)

    accent_color: str | None = None
    success_color: str | None = None
    failure_color: str | None = None
    attention_color: str | None = None
    brand_color: str | None = None
    if colors_enabled:
        accent_color = _ANSI_ROLE_COLORS[TerminalSemanticRole.ACCENT]
        success_color = _ANSI_ROLE_COLORS[TerminalSemanticRole.SUCCESS]
        failure_color = _ANSI_ROLE_COLORS[TerminalSemanticRole.FAILURE]
        brand_color = _ANSI_ROLE_COLORS[TerminalSemanticRole.BRAND]
        if tone is TerminalThemeTone.DARK:
            attention_color = _ANSI_ROLE_COLORS[TerminalSemanticRole.ATTENTION]

        if (
            background is not None
            and tone is not TerminalThemeTone.UNKNOWN
            and level in {TerminalColorLevel.TRUECOLOR, TerminalColorLevel.ANSI256}
        ):
            spectral = _SHELL_SPECTRAL_COLORS[tone]
            light = tone is TerminalThemeTone.LIGHT
            accent_color = readable_color(
                _LIGHT_ACCENT_RGB if light else spectral[ShellTokenRole.HEAD],
                background, level,
            )
            success_color = readable_color(spectral[ShellTokenRole.STRING], background, level)
            failure_color = readable_color(
                _LIGHT_FAILURE_RGB if light else _DARK_FAILURE_RGB, background, level,
            )
            attention_color = readable_color(spectral[ShellTokenRole.NUMBER], background, level)
            brand_color = readable_color(
                _LIGHT_BRAND_RGB if light else _DARK_BRAND_RGB, background, level,
            )

    separator_color: str | None = None
    surface_color: str | None = None
    selected_surface_color: str | None = None
    zebra_surface_color: str | None = None
    if (
        level in {TerminalColorLevel.TRUECOLOR, TerminalColorLevel.ANSI256}
        and background is not None
    ):
        overlay = (0, 0, 0) if tone is TerminalThemeTone.LIGHT else (255, 255, 255)
        surface_ratio = 0.04 if tone is TerminalThemeTone.LIGHT else 0.12
        known_foregrounds = (
            *((foreground,) if foreground is not None else ()),
            *(
                _rgb_from_hex(color)
                for color in (accent_color, success_color, failure_color, attention_color, brand_color)
                if color is not None and color.startswith("#")
            ),
        )
        surface_color = _surface_background(
            blend_color(overlay, background, surface_ratio), level, known_foregrounds,
        )
        selected_surface_color = _surface_background(
            blend_color(overlay, background, 0.12), level, known_foregrounds,
        )
        zebra_surface_color = _surface_background(
            blend_color(overlay, background, 0.04 if tone is TerminalThemeTone.LIGHT else 0.055),
            level, known_foregrounds,
        )
        if foreground is not None:
            separator_color = best_color(
                blend_color(foreground, background, 0.20),
                level,
            )

    return TerminalSemanticStyles(
        tone=tone,
        primary=TerminalStyle(),
        secondary=TerminalStyle(dim=True),
        accent=TerminalStyle(foreground=accent_color, bold=True),
        accent_plain=TerminalStyle(foreground=accent_color),
        selected=TerminalStyle(foreground=accent_color, bold=True),
        success=TerminalStyle(foreground=success_color),
        failure=TerminalStyle(foreground=failure_color),
        attention=TerminalStyle(foreground=attention_color, bold=True),
        brand=TerminalStyle(foreground=brand_color),
        separator=TerminalStyle(
            foreground=separator_color,
            dim=separator_color is None,
        ),
        user_surface=TerminalStyle(background=surface_color),
        approval_surface=TerminalStyle(background=surface_color),
        selected_surface=TerminalStyle(
            background=selected_surface_color,
            reverse=selected_surface_color is None,
        ),
        zebra_surface=TerminalStyle(background=zebra_surface_color),
    )


def _surface_background(
    candidate: RgbColor,
    level: TerminalColorLevel,
    foregrounds: tuple[RgbColor, ...],
) -> str | None:
    """使用量化后的表面色检查已知文字；不安全时放弃装饰背景。"""
    color = best_color(candidate, level)
    if color is None:
        return None
    resolved = _rgb_from_hex(color)
    if any(contrast_ratio(text, resolved) < 4.5 for text in foregrounds):
        return None
    return color


def _rgb_from_hex(color: str) -> RgbColor:
    """解析本模块由色表生成的六位颜色。"""
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _theme_tone(background: RgbColor | None) -> TerminalThemeTone:
    """把可选默认背景解析为明暗主题。"""

    if background is None:
        return TerminalThemeTone.UNKNOWN
    if is_light_color(background):
        return TerminalThemeTone.LIGHT
    return TerminalThemeTone.DARK


if __name__ == '__main__':
    pass
