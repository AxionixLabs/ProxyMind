# -*- coding: utf-8 -*-

import pytest

from frontends.terminal.color_support import (
    TerminalColorLevel,
    TerminalColorSupport,
)
from frontends.terminal.palette import contrast_ratio
from frontends.terminal.semantic_styles import (
    TerminalSemanticRole,
    TerminalThemeTone,
    resolve_terminal_semantic_styles,
    semantic_role_for_ansi_color,
    semantic_rich_style,
    semantic_text_style,
)


@pytest.mark.parametrize(
    ("level", "expected_accent", "expected_brand"),
    (
        (TerminalColorLevel.TRUECOLOR, "#005F87", "#00695C"),
        (TerminalColorLevel.ANSI256, "#005F87", "#005F5F"),
        (TerminalColorLevel.ANSI16, "ansicyan", "ansibrightcyan"),
    ),
)
def test_light_theme_uses_deep_cyan_accent(
    level: TerminalColorLevel,
    expected_accent: str,
    expected_brand: str,
) -> None:
    styles = resolve_terminal_semantic_styles(
        TerminalColorSupport.fixed(level),
        foreground=(0, 0, 0),
        background=(255, 255, 255),
    )

    assert styles.tone is TerminalThemeTone.LIGHT
    assert styles.accent.foreground == expected_accent
    assert styles.selected.foreground == expected_accent
    assert styles.brand.foreground == expected_brand


@pytest.mark.parametrize(
    ("level", "expected_brand"),
    (
        (TerminalColorLevel.TRUECOLOR, "#2DD4BF"),
        (TerminalColorLevel.ANSI256, "#5FD7AF"),
        (TerminalColorLevel.ANSI16, "ansibrightcyan"),
    ),
)
def test_dark_theme_uses_spectral_or_ansi_semantics(
    level: TerminalColorLevel,
    expected_brand: str,
) -> None:
    styles = resolve_terminal_semantic_styles(
        TerminalColorSupport.fixed(level),
        foreground=(255, 255, 255),
        background=(0, 0, 0),
    )

    assert styles.tone is TerminalThemeTone.DARK
    if level is TerminalColorLevel.ANSI16:
        assert styles.accent.foreground == "ansicyan"
        assert styles.success.foreground == "ansigreen"
        assert styles.failure.foreground == "ansired"
        assert styles.attention.foreground == "ansiyellow"
    elif level is TerminalColorLevel.TRUECOLOR:
        assert styles.accent.foreground == "#7DE0CD"
        assert styles.success.foreground == "#86D9AE"
        assert styles.failure.foreground == "#F08088"
        assert styles.attention.foreground == "#E5B978"
    else:
        assert all(
            style.foreground and style.foreground.startswith("#")
            for style in (styles.accent, styles.success, styles.failure, styles.attention)
        )
    assert styles.brand.foreground == expected_brand


def test_disabled_color_never_uses_fallback_color() -> None:
    styles = resolve_terminal_semantic_styles(
        TerminalColorSupport.fixed(TerminalColorLevel.NONE),
        foreground=(255, 255, 255),
        background=(0, 0, 0),
    )

    assert styles.accent.foreground is None
    assert styles.success.foreground is None
    assert styles.failure.foreground is None
    assert styles.attention.foreground is None
    assert styles.brand.foreground is None
    assert styles.user_surface.background is None
    assert styles.selected_surface.background is None
    assert styles.selected_surface.reverse


def test_unknown_color_level_uses_only_basic_ansi_semantics() -> None:
    styles = resolve_terminal_semantic_styles(
        TerminalColorSupport.fixed(TerminalColorLevel.UNKNOWN),
        foreground=(255, 255, 255),
        background=(0, 0, 0),
    )

    assert styles.accent.foreground == "ansicyan"
    assert styles.success.foreground == "ansigreen"
    assert styles.failure.foreground == "ansired"
    assert styles.attention.foreground == "ansiyellow"
    assert styles.brand.foreground == "ansibrightcyan"
    assert styles.user_surface.background is None
    assert styles.selected_surface.background is None


def test_brand_helpers_use_bright_cyan_semantics() -> None:
    assert semantic_text_style(
        TerminalSemanticRole.BRAND
    ).foreground == "ansibrightcyan"
    assert semantic_role_for_ansi_color(
        "ansibrightcyan"
    ) is TerminalSemanticRole.BRAND
    assert semantic_rich_style(TerminalSemanticRole.BRAND) == "bright_cyan"


def test_rich_dark_theme_resolves_surfaces_and_separator_once() -> None:
    styles = resolve_terminal_semantic_styles(
        TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
        foreground=(255, 255, 255),
        background=(0, 0, 0),
    )

    assert styles.user_surface.background == "#1F1F1F"
    assert styles.approval_surface.background == "#1F1F1F"
    assert styles.selected_surface.background == "#1F1F1F"
    assert styles.zebra_surface.background == "#0E0E0E"
    assert styles.separator.foreground == "#333333"


def test_ansi16_never_creates_surface_backgrounds() -> None:
    styles = resolve_terminal_semantic_styles(
        TerminalColorSupport.fixed(TerminalColorLevel.ANSI16),
        foreground=(255, 255, 255),
        background=(0, 0, 0),
    )

    assert styles.user_surface.background is None
    assert styles.approval_surface.background is None
    assert styles.zebra_surface.background is None


@pytest.mark.parametrize("background", (
    (0, 0, 0), (16, 21, 28), (40, 46, 56), (115, 120, 125),
    (128, 128, 128), (160, 170, 180), (247, 248, 250), (255, 255, 255),
))
@pytest.mark.parametrize("level", (TerminalColorLevel.TRUECOLOR, TerminalColorLevel.ANSI256))
def test_spectral_status_foregrounds_meet_contrast_on_known_background(background, level):
    styles = resolve_terminal_semantic_styles(
        TerminalColorSupport.fixed(level), foreground=None, background=background,
    )
    for style in (styles.accent, styles.success, styles.failure, styles.attention, styles.brand):
        assert style.foreground and style.foreground.startswith("#")
        rgb = tuple(int(style.foreground[i:i+2], 16) for i in (1, 3, 5))
        assert contrast_ratio(rgb, background) >= 4.5
    assert styles.selected.foreground == styles.accent.foreground
    assert styles.accent.bold and styles.attention.bold


@pytest.mark.parametrize("level", (TerminalColorLevel.TRUECOLOR, TerminalColorLevel.ANSI256))
def test_unknown_background_preserves_terminal_owned_ansi_colors(level):
    styles = resolve_terminal_semantic_styles(
        TerminalColorSupport.fixed(level), foreground=None, background=None,
    )
    assert styles.accent.foreground == "ansicyan"
    assert styles.success.foreground == "ansigreen"
    assert styles.failure.foreground == "ansired"
    assert styles.attention.foreground is None
    assert styles.brand.foreground == "ansibrightcyan"


def test_light_theme_spectral_status_colors_are_distinct():
    styles = resolve_terminal_semantic_styles(
        TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
        foreground=(0, 0, 0), background=(255, 255, 255),
    )
    assert styles.success.foreground == "#1B7044"
    assert styles.failure.foreground == "#A82B3B"
    assert styles.attention.foreground == "#91540E"


@pytest.mark.parametrize("level", (TerminalColorLevel.TRUECOLOR, TerminalColorLevel.ANSI256))
def test_surface_fill_cannot_reduce_known_foreground_below_target(level):
    background = (0, 0, 0)
    foreground = (120, 120, 120)
    styles = resolve_terminal_semantic_styles(
        TerminalColorSupport.fixed(level), foreground=foreground, background=background,
    )
    assert contrast_ratio(foreground, background) >= 4.5
    assert styles.user_surface.background is None
    assert styles.approval_surface.background is None
    assert styles.selected_surface.background is None
    assert styles.selected_surface.reverse


@pytest.mark.parametrize("level", (TerminalColorLevel.TRUECOLOR, TerminalColorLevel.ANSI256))
@pytest.mark.parametrize("background", ((0, 0, 0), (128, 128, 128), (255, 255, 255)))
def test_retained_surface_fill_preserves_resolved_status_contrast(level, background):
    styles = resolve_terminal_semantic_styles(
        TerminalColorSupport.fixed(level), foreground=None, background=background,
    )
    for surface in (styles.user_surface, styles.approval_surface, styles.selected_surface, styles.zebra_surface):
        if surface.background is None:
            continue
        fill = tuple(int(surface.background[i:i+2], 16) for i in (1, 3, 5))
        for style in (styles.accent, styles.success, styles.failure, styles.attention, styles.brand):
            assert style.foreground is not None
            color = tuple(int(style.foreground[i:i+2], 16) for i in (1, 3, 5))
            assert contrast_ratio(color, fill) >= 4.5


if __name__ == '__main__':
    pass
