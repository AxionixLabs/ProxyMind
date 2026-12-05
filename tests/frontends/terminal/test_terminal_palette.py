from frontends.terminal.color_support import TerminalColorLevel
from frontends.terminal.palette import best_color, blend_color, contrast_ratio, readable_color


def test_best_color_matches_codex_diff_xterm_targets() -> None:
    assert best_color((33, 58, 43), TerminalColorLevel.TRUECOLOR) == "#213A2B"
    assert best_color((0, 95, 0), TerminalColorLevel.ANSI256) == "#005F00"
    assert best_color((175, 255, 175), TerminalColorLevel.ANSI256) == "#AFFFAF"


def test_non_rich_color_levels_do_not_emit_rgb() -> None:
    assert best_color((0, 95, 135), TerminalColorLevel.ANSI16) is None
    assert best_color((0, 95, 135), TerminalColorLevel.NONE) is None
    assert best_color((0, 95, 135), TerminalColorLevel.UNKNOWN) is None


def test_blend_color_clamps_ratio() -> None:
    assert blend_color((255, 255, 255), (0, 0, 0), 0.12) == (31, 31, 31)
    assert blend_color((255, 255, 255), (0, 0, 0), 2) == (255, 255, 255)



def test_contrast_ratio_is_symmetric_and_matches_black_white():
    assert contrast_ratio((0, 0, 0), (255, 255, 255)) == 21
    assert contrast_ratio((255, 255, 255), (0, 0, 0)) == 21
    assert contrast_ratio((120, 130, 140), (120, 130, 140)) == 1


def test_readable_color_preserves_already_readable_truecolor():
    assert readable_color((134, 217, 174), (0, 0, 0), TerminalColorLevel.TRUECOLOR) == "#86D9AE"
    assert readable_color((134, 217, 174), (0, 0, 0), TerminalColorLevel.NONE) is None
    assert readable_color((134, 217, 174), (0, 0, 0), TerminalColorLevel.ANSI16) is None


def test_readable_color_checks_quantized_output_not_only_source_rgb():
    background = (128, 128, 128)
    for level in (TerminalColorLevel.TRUECOLOR, TerminalColorLevel.ANSI256):
        color = readable_color((140, 150, 160), background, level)
        assert color is not None
        rgb = tuple(int(color[i:i+2], 16) for i in (1, 3, 5))
        assert contrast_ratio(rgb, background) >= 4.5
