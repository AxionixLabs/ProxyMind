# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""一次性回环回调的独立结果页，不依赖脚本、外部资源或回调参数。"""

from metadata import const

_STYLE = """
:root{color-scheme:dark;background:#01090e;--ease:cubic-bezier(.22,.72,.26,1)}
body{margin:0;background:radial-gradient(ellipse 49% 40% at 25% 28%, #04f3c522, transparent),
 radial-gradient(ellipse 50% 44% at 91% 39.5%, #1885ca20, transparent),
 radial-gradient(ellipse 62% 38% at 43% 96%, #098f9019, transparent),
 radial-gradient(ellipse 76% 66% at 25% 26%, #053139, transparent 76%),
 radial-gradient(ellipse 61% 76% at 90% 30%, #072235, transparent 77%),
 radial-gradient(ellipse 64% 42% at 64% 107%, #032629, transparent 85%), #01080f;height:100vh;height:100dvh}
.wave,.veil{position:fixed;inset:0;width:100%;height:100%;pointer-events:none}
.wave{fill:none}
.veil{background:radial-gradient(ellipse max(334px,25vw) max(130px,19vh) at 50% 59%, #020c11df 32%, transparent)}
main{position:fixed;inset-inline:0;margin:auto;top:calc(59vh - 30px);top:round(nearest,calc(59dvh - 30px),1px);
 box-sizing:border-box;width:min(348px,100vw - 48px);height:60px;padding:0 10px 0 23px;display:grid;
 grid-template-columns:20px 1fr 40px;align-items:center;gap:20px;color:#9dffe4;border-radius:40px;
 background:radial-gradient(ellipse 27% 1.6px at 50% 0,#d5fffa85,transparent),
 radial-gradient(ellipse 24% 1.8px at 50% 100%,#7deede48,transparent),
 radial-gradient(ellipse 55% 95% at 50% -26%,#acfff32b,transparent),
 linear-gradient(173deg,#32565caa,#102c35a6 42%,#0c252eb8 70%,#25454b96);
 box-shadow:0 9px 26px #0004,inset 0 5px 10px -6px #b6fcff38,inset 0 -4px 8px -5px #72efec24}
main svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.65;stroke-linecap:round;stroke-linejoin:round}
i{height:2px;background:linear-gradient(90deg,transparent,currentColor,transparent);opacity:.72;animation:settle 520ms var(--ease) both}
span{display:grid;place-items:center;width:40px;height:40px;border-radius:50%;color:#062320;
 --tint:#a4ffe3ed,#51cdbabf;
 --halo:#59edcc29;
 background:
 radial-gradient(ellipse 56% 33% at 38% 9%,#ffffffc4,transparent),
 radial-gradient(ellipse 67% 38% at 57% 105%,#e2ffffad,transparent),
 linear-gradient(155deg,var(--tint));
 box-shadow:inset 0 1px 2px #ffffffa3,inset 0 -2px 4px #08272924,0 2px 14px var(--halo)}
.failed{color:#ffb4a8}
.failed span{--tint:#ffdfd5f5,#ff8974dc;
 --halo:#ff907a3b}
span path{stroke-dasharray:24;animation:write 320ms 90ms var(--ease) both}
@keyframes write{from{stroke-dashoffset:24}}
@keyframes settle{from{transform:scale(.45,4);opacity:.18}60%{transform:scale(1,1.1);opacity:.94}}
@media(hover:none),(any-pointer:coarse){main{padding-left:47px;gap:9px}}
@media(max-height:420px){main{top:calc(55vh - 30px);top:round(nearest,calc(55dvh - 30px),1px)}}
@media(prefers-reduced-transparency:reduce){main{background-color:#0b2026}}
@media(prefers-reduced-motion:reduce){*{animation:none!important}}
"""


def _wave() -> str:
    """按静止声纹的中心、半宽和弯曲量生成无脚本交接帧。"""
    # 在 1440 × 900 画布上等距采样，层次从远景到主光带。
    bands = (
        (15, 0.07, (886, 779, 656, 643, 731, 800, 881, 891, 833, 765, 735),
         (-24, 8, 34, 32, 1, -34, -45, -19, 26, 56, 45), (33, 30, -22, -38, 8, 40, 8, -38, -22, 30, 33)),
        (19, 0.10, (474, 313, 209, 209, 256, 267, 290, 294, 267, 240, 201),
         (87, -6, -73, -50, 28, 78, 78, 13, -65, -67, 14), (-17, -33, -29, -7, 19, 34, 28, 5, -21, -34, -26)),
        (18, 0.12, (569, 582, 421, 212, 112, 190, 307, 423, 454, 419, 406),
         (50, -11, -59, -46, 7, 42, 40, -6, -58, -53, 5), (2, -15, -22, -16, 0, 16, 22, 15, -2, -17, -22)),
        (44, 0.23, (491, 450, 321, 186, 145, 220, 305, 392, 398, 354, 333),
         (-83, -74, -9, 58, 68, 32, -25, -79, -75, -8, 69), (-34, -32, -21, -4, 29, 46, 22, -14, -28, -31, -27)),
    )
    lines: list[str] = []
    for count, alpha, rail, span, curl in bands:
        for index in range(count):
            position = 2 * index / (count - 1) - 1
            q = position * (0.70 + 0.30 * position * position)
            ys = [c + w * q + b * (1 - q * q) for c, w, b in zip(rail, span, curl, strict=True)]
            # 相邻三次曲线在采样点共用切线，避免光带上出现折角。
            path = [f'M0 {round(ys[0])}C48 {round(ys[0] + (ys[1] - ys[0]) / 3)}']
            for i in range(1, len(ys)):
                right = ys[i] - (ys[min(i + 1, 10)] - ys[i - 1]) / 6
                path.append(f'{144 * i - 48} {round(right)} {144 * i} {round(ys[i])}')
            curve = f"{path[0]} {path[1]}S{' '.join(path[2:])}"
            opacity = alpha * (1 - 0.85 * q * q)
            lines.append(f'<path d="{curve}" stroke-opacity="{opacity:.2f}"/>')
            if index == count // 2:
                lines.append(f'<path d="{curve}" stroke-width="10" stroke-opacity="{alpha / 6:.2f}"/>')
    return (
        '<svg class="wave" viewBox="0 0 1440 900" preserveAspectRatio="none" aria-hidden="true">'
        '<defs><linearGradient id="silk"><stop stop-color="#19efca"/>'
        '<stop offset=".48" stop-color="#98fff9"/><stop offset="1" stop-color="#17c4ff"/>'
        '</linearGradient></defs><g stroke="url(#silk)" stroke-width="1.6">'
        + "".join(lines) + '</g></svg>'
    )


def completion_page(success: bool) -> bytes:
    """仅根据换票和保存的最终结果生成响应，保留读屏提示。"""
    title = "Signed in" if success else "Sign-in incomplete"
    message = "You can close this tab and return to the terminal." if success else "Return to the terminal to continue."
    state = "complete" if success else "failed"
    mark = "M4 12l5 5 11-11" if success else "M5 5l14 14M19 5 5 19"
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
        f'<title>{title}</title><style>{_STYLE}</style></head><body>{_wave()}<div class="veil"></div>'
        f'<main class="{state}" role="status" aria-label="{title}. {message}">'
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2 4 5v6q0 7 8 11 8-4 8-11V5z'
        'M8.5 12l2.5 2.5 4.5-5"/></svg><i></i>'
        f'<span><svg viewBox="0 0 24 24" aria-hidden="true"><path d="{mark}"/></svg></span>'
        '</main></body></html>'
    ).encode(const.CHARSET)


if __name__ == '__main__':
    pass
