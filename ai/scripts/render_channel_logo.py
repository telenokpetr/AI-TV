"""Generate the vector logo for the starter channel ``vitya``.

The PNG used by the dashboard is rendered from this SVG with a headless
browser or resvg:

    python scripts/render_channel_logo.py
    chrome --headless --disable-gpu --screenshot=vitya-logo.png \
        --window-size=1024,1024 --hide-scrollbars vitya-logo.svg

Only the Python standard library is required for SVG generation.  For
example, the committed PNG was rendered with ``resvg_py.svg_to_bytes``
at 1024x1024.
"""
from __future__ import annotations

import math
from pathlib import Path

OUTPUT = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "ai_tv_agent"
    / "panel_static"
    / "channels"
    / "vitya-logo.svg"
)


def shaggy_blob(
    cx: float,
    cy: float,
    radius: float,
    *,
    lobes: int,
    amplitude: float,
    points: int = 96,
    squash: float = 0.88,
) -> str:
    """Build a smooth closed scarf-like path with a wavy shaggy outline."""
    coordinates: list[tuple[float, float]] = []
    for index in range(points):
        angle = 2 * math.pi * index / points
        wave = (
            math.cos(lobes * angle)
            + 0.32 * math.cos((lobes * 2) * angle + 0.8)
            + 0.18 * math.sin((lobes // 2) * angle + 0.3)
        )
        r = radius + amplitude * wave
        coordinates.append(
            (cx + r * math.cos(angle), cy + r * squash * math.sin(angle))
        )

    def point(index: int) -> tuple[float, float]:
        return coordinates[index % points]

    pieces = [f"M{coordinates[0][0]:.1f},{coordinates[0][1]:.1f}"]
    tension = 1.0 / 6.0
    for index in range(points):
        p0 = point(index - 1)
        p1 = point(index)
        p2 = point(index + 1)
        p3 = point(index + 2)
        c1 = (
            p1[0] + (p2[0] - p0[0]) * tension,
            p1[1] + (p2[1] - p0[1]) * tension,
        )
        c2 = (
            p2[0] - (p3[0] - p1[0]) * tension,
            p2[1] - (p3[1] - p1[1]) * tension,
        )
        pieces.append(
            f"C{c1[0]:.1f},{c1[1]:.1f} {c2[0]:.1f},{c2[1]:.1f} "
            f"{p2[0]:.1f},{p2[1]:.1f}"
        )
    pieces.append("Z")
    return " ".join(pieces)


def sparkle(x: float, y: float, size: float, color: str, opacity: float = 1.0) -> str:
    return (
        f'<path d="M{x},{y - size} Q{x + size * 0.16},{y - size * 0.16} '
        f'{x + size},{y} Q{x + size * 0.16},{y + size * 0.16} {x},{y + size} '
        f'Q{x - size * 0.16},{y + size * 0.16} {x - size},{y} '
        f'Q{x - size * 0.16},{y - size * 0.16} {x},{y - size} Z" '
        f'fill="{color}" opacity="{opacity}"/>'
    )


def build_svg() -> str:
    body = shaggy_blob(512, 425, 162, lobes=14, amplitude=18)
    inner_body = shaggy_blob(512, 425, 145, lobes=14, amplitude=14)
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">',
        "<defs>",
        '<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#1c0f31"/>'
        '<stop offset="0.52" stop-color="#10172b"/>'
        '<stop offset="1" stop-color="#072c34"/>'
        "</linearGradient>",
        '<linearGradient id="border" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#ffb44a"/>'
        '<stop offset="0.52" stop-color="#ff668d"/>'
        '<stop offset="1" stop-color="#4de0d0"/>'
        "</linearGradient>",
        '<linearGradient id="screen" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#15384a"/>'
        '<stop offset="1" stop-color="#0d1324"/>'
        "</linearGradient>",
        '<linearGradient id="fur" x1="0.05" y1="0" x2="0.95" y2="1">'
        '<stop offset="0" stop-color="#ffc35a"/>'
        '<stop offset="0.48" stop-color="#ff8f58"/>'
        '<stop offset="1" stop-color="#ff5e8d"/>'
        "</linearGradient>",
        '<linearGradient id="word" x1="0" y1="0" x2="1" y2="0">'
        '<stop offset="0" stop-color="#ffd36d"/>'
        '<stop offset="0.52" stop-color="#ff9b69"/>'
        '<stop offset="1" stop-color="#ff6794"/>'
        "</linearGradient>",
        '<radialGradient id="glow" cx="50%" cy="44%" r="58%">'
        '<stop offset="0" stop-color="#ffb44a" stop-opacity="0.3"/>'
        '<stop offset="0.52" stop-color="#ff5e8d" stop-opacity="0.09"/>'
        '<stop offset="1" stop-color="#000000" stop-opacity="0"/>'
        "</radialGradient>",
        '<filter id="shadow" x="-20%" y="-20%" width="140%" height="150%">'
        '<feDropShadow dx="0" dy="14" stdDeviation="12" flood-color="#000000" flood-opacity="0.45"/>'
        "</filter>",
        '<filter id="soft" x="-30%" y="-30%" width="160%" height="160%">'
        '<feGaussianBlur stdDeviation="18"/>'
        "</filter>",
        "</defs>",
        # Badge background
        '<rect x="24" y="24" width="976" height="976" rx="226" fill="url(#bg)"/>',
        '<rect x="24" y="24" width="976" height="976" rx="226" fill="url(#glow)"/>',
        '<rect x="40" y="40" width="944" height="944" rx="212" fill="none" stroke="url(#border)" stroke-width="12"/>',
        # decorative dots and sparks
        '<circle cx="112" cy="512" r="7" fill="#4de0d0" opacity="0.75"/>',
        '<circle cx="144" cy="538" r="4" fill="#ffb44a" opacity="0.7"/>',
        '<circle cx="906" cy="150" r="6" fill="#ffb44a" opacity="0.8"/>',
        '<circle cx="934" cy="182" r="4" fill="#4de0d0" opacity="0.7"/>',
        sparkle(156, 142, 28, "#ffd36d", 0.95),
        sparkle(882, 382, 22, "#4de0d0", 0.9),
        sparkle(876, 832, 18, "#ff7ba0", 0.85),
        sparkle(132, 742, 16, "#ffd36d", 0.75),
        # Antennas
        '<g fill="none" stroke="#ffb44a" stroke-width="17" stroke-linecap="round">'
        '<path d="M452 168 L394 86"/><path d="M572 168 L630 86"/>'
        "</g>",
        '<circle cx="394" cy="86" r="23" fill="#ffd36d"/>',
        '<circle cx="630" cy="86" r="23" fill="#4de0d0"/>',
        # TV body
        '<rect x="170" y="152" width="684" height="486" rx="106" fill="#1b102d" stroke="url(#border)" stroke-width="16" filter="url(#shadow)"/>',
        '<rect x="204" y="186" width="616" height="418" rx="76" fill="url(#screen)" stroke="#07121d" stroke-width="8"/>',
        # Subtle scan lines inside the TV screen
        '<g opacity="0.12" stroke="#b6f6ff" stroke-width="3">'
        + "".join(
            f'<path d="M232 {222 + i * 34} H792"/>' for i in range(11)
        )
        + "</g>",
        # Mascot drop glow
        f'<path d="{body}" fill="#ff6b6b" opacity="0.35" filter="url(#soft)"/>',
        # Ears
        '<path d="M386 314 Q406 222 476 274 Z" fill="#ff8d58" stroke="#2a1138" stroke-width="14" stroke-linejoin="round"/>',
        '<path d="M638 314 Q618 222 548 274 Z" fill="#ff5e8d" stroke="#2a1138" stroke-width="14" stroke-linejoin="round"/>',
        # Shaggy body
        f'<path d="{body}" fill="url(#fur)" stroke="#2a1138" stroke-width="15" stroke-linejoin="round"/>',
        # fur texture
        f'<path d="{inner_body}" fill="none" stroke="#fff2d1" stroke-width="7" stroke-dasharray="5 26" stroke-linecap="round" opacity="0.36"/>',
        '<path d="M407 303 q30 -38 62 -20 M617 303 q-30 -38 -62 -20" fill="none" stroke="#fff2d1" stroke-width="10" stroke-linecap="round" opacity="0.38"/>',
        # Eyes
        '<g filter="url(#shadow)">'
        '<circle cx="456" cy="409" r="49" fill="#fff8ec" stroke="#2a1138" stroke-width="12"/>'
        '<circle cx="568" cy="409" r="49" fill="#fff8ec" stroke="#2a1138" stroke-width="12"/>'
        "</g>",
        '<circle cx="472" cy="417" r="24" fill="#211526"/>',
        '<circle cx="584" cy="417" r="24" fill="#211526"/>',
        '<circle cx="480" cy="408" r="8" fill="#ffffff"/>',
        '<circle cx="592" cy="408" r="8" fill="#ffffff"/>',
        '<path d="M412 356 Q452 328 494 345 M612 356 Q572 328 530 345" fill="none" stroke="#2a1138" stroke-width="14" stroke-linecap="round"/>',
        # Cheeks and nose
        '<ellipse cx="412" cy="478" rx="28" ry="19" fill="#ffe08a" opacity="0.52"/>',
        '<ellipse cx="612" cy="478" rx="28" ry="19" fill="#ffe08a" opacity="0.52"/>',
        '<path d="M494 454 Q512 446 530 454 Q528 474 512 480 Q496 474 494 454 Z" fill="#9a335c" stroke="#2a1138" stroke-width="8" stroke-linejoin="round"/>',
        # Smile and tongue
        '<path d="M438 486 Q512 574 586 486" fill="#2a1138" stroke="#2a1138" stroke-width="12" stroke-linejoin="round"/>',
        '<path d="M475 531 Q512 588 549 531 Q512 543 475 531 Z" fill="#ff7b9d" stroke="#2a1138" stroke-width="9" stroke-linejoin="round"/>',
        # TV controls
        '<circle cx="280" cy="602" r="7" fill="#ffb44a"/>',
        '<circle cx="303" cy="602" r="7" fill="#4de0d0"/>',
        '<circle cx="326" cy="602" r="7" fill="#ff668d"/>',
        # Wordmark
        '<g filter="url(#shadow)">',
        '<text x="512" y="790" text-anchor="middle" font-family="Arial Black, Segoe UI Black, Impact, sans-serif" font-size="144" font-weight="900" letter-spacing="8" fill="#fff6e6">ВИТЯ</text>',
        '<text x="512" y="906" text-anchor="middle" font-family="Arial Black, Segoe UI Black, Impact, sans-serif" font-size="74" font-weight="900" letter-spacing="4" fill="url(#word)">ЛОХМАТАЯ ЖОПА</text>',
        "</g>",
        "</svg>",
    ]
    return "\n".join(parts) + "\n"


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(build_svg(), encoding="utf-8")
    print(OUTPUT)


if __name__ == "__main__":
    main()
