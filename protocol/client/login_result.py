# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""一次性回环回调的独立结果页，不依赖脚本、外部资源或回调参数。"""

from metadata import const

_STYLE = """
:root{color-scheme:dark;background:#01090e;--ease:cubic-bezier(.22,.72,.26,1)}
body{margin:0;background:radial-gradient(ellipse 66% 58% at 46% 35%,#064643,#052d30 31%,transparent 74%),
 radial-gradient(ellipse 64% 81% at 100% 44%,#082c36,transparent 75%),
 radial-gradient(ellipse 98% 45% at 14% 98%,#04282c,transparent 75%);height:100vh;height:100dvh}
.wave,.veil{position:fixed;inset:0;width:100%;height:100%;pointer-events:none}
.wave{fill:none;stroke:#44ffd6;stroke-width:.72;transform-origin:50% 59%;animation:gather 1.4s var(--ease) both}
.veil{background:radial-gradient(ellipse max(270px,27vw) max(160px,23vh) at 50% 59%,#020d12ec,#020e12c9 38%,transparent)}
main{position:fixed;inset-inline:0;margin:auto;top:calc(59vh - 30px);top:round(nearest,calc(59dvh - 30px),1px);
 box-sizing:border-box;width:min(348px,100vw - 48px);height:60px;padding:0 10px 0 23px;display:grid;
 grid-template-columns:20px 1fr 40px;align-items:center;gap:20px;color:#9dffe4;border-radius:40px;
 background:radial-gradient(ellipse 75% 140% at 30% -42%,#a4f8f426,transparent 81%),
 linear-gradient(115deg,#153338ed,#092027f5 63%,#0d292eed);box-shadow:0 14px 38px #0006,0 0 36px #36efda0e}
main svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.65;stroke-linecap:round;stroke-linejoin:round}
i{height:2px;background:linear-gradient(90deg,transparent,currentColor,transparent);opacity:.72;animation:settle 520ms var(--ease) both}
span{display:grid;place-items:center;width:40px;height:40px;border-radius:50%;color:#062320;
 background:linear-gradient(145deg,#ccfff0,#82f7d6);box-shadow:0 0 16px #4efed61c}
.failed{color:#ffb4a8}
.failed span{background:linear-gradient(145deg,#ffded4,#ff9987);box-shadow:0 0 25px #ff907a48}
span path{stroke-dasharray:24;animation:write 320ms 90ms var(--ease) both}
@keyframes gather{from{opacity:.82;transform:scale(1.035)}}
@keyframes write{from{stroke-dashoffset:24}}
@keyframes settle{from{transform:scale(.45,4);opacity:.18}60%{transform:scale(1,1.1);opacity:.94}}
@media(hover:none),(any-pointer:coarse){main{padding-left:47px;gap:9px}}
@media(max-width:540px){.veil{background:radial-gradient(ellipse 77% 24% at 50% 59%,#031215f5 10%,#010e14cf 47%,transparent)}}
@media(max-height:420px){main{top:calc(55vh - 30px);top:round(nearest,calc(55dvh - 30px),1px)}}
@media(prefers-reduced-motion:reduce){*{animation:none!important}}
"""


def _wave() -> str:
    """用相邻曲线插值绘制光带，回环页保持纯静态文档。"""
    lines: list[str] = []
    for index in range(45):
        lines.append(
            f'<path d="M-40 {510-index*6}C220 {475-index*13} 245 {50+index*10} 460 {185+index*3}'
            f'S730 {575-index*8} 926 {280-index*4}S1140 {160+index*9} 1480 {370+index*4}"/>'
        )
    band = "".join(lines)
    return (
        '<svg class="wave" viewBox="0 0 1440 900" preserveAspectRatio="none" aria-hidden="true">'
        f'<g id="ribbon" stroke-opacity=".34">{band}</g>'
        '<use href="#ribbon" opacity=".34" transform="translate(1440 1050) scale(-1 -.92)"/>'
        '<use href="#ribbon" opacity=".24" transform="translate(0 -205)"/>'
        '<use href="#ribbon" opacity=".4" stroke="#47ceff" transform="translate(1440 70) scale(-1 1)"/>'
        '</svg>'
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
