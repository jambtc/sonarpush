"""Genera le icone dell'applicazione dal marchio (SIP-0060).

Committate, non generate all'avvio: servirebbero strumenti grafici nel
contenitore di produzione per un file che cambia una volta l'anno.

    python scripts/build_icons.py
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "app" / "static" / "icons"

# La nota di `icons.svg#music` sul quadrato viola del marchio.
NOTE = (
    "M9 18V5l11-2v13M9 9l11-2M6 21c-2 0-3-1-3-2.5S4.5 16 6.5 16 10 17 10 18.5 8 21 6 21Z"
    "m11-2c-2 0-3-1-3-2.5s1.5-2.5 3.5-2.5 3.5 1 3.5 2.5S19 19 17 19Z"
)


def svg(size: int, padding: float, radius: float) -> str:
    """Il marchio su fondo viola, con il margine chiesto dal formato."""
    inner = 24 * (1 - 2 * padding)
    offset = 24 * padding
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}"
  viewBox="0 0 24 24">
  <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
    <stop offset="0" stop-color="#8387ff"/><stop offset="1" stop-color="#5256dc"/>
  </linearGradient></defs>
  <rect width="24" height="24" rx="{radius}" fill="url(#g)"/>
  <g transform="translate({offset} {offset}) scale({inner / 24})">
    <path d="{NOTE}" fill="none" stroke="#ffffff" stroke-width="1.8"
          stroke-linecap="round" stroke-linejoin="round"/>
  </g>
</svg>"""


def render(name: str, size: int, padding: float, radius: float) -> Path:
    source = ICONS / f".{name}.svg"
    source.write_text(svg(size, padding, radius))
    target = ICONS / name
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(source),
         "-vf", f"scale={size}:{size}", str(target)],
        check=True,
    )
    source.unlink()
    return target


def main() -> None:
    ICONS.mkdir(parents=True, exist_ok=True)
    render("icon-192.png", 192, 0.26, 5.5)
    render("icon-512.png", 512, 0.26, 5.5)
    # Android ritaglia in tondo: il marchio sta nel 60% centrale, e lo sfondo
    # arriva fino al bordo perche' il ritaglio non scopra un angolo vuoto.
    render("icon-maskable-512.png", 512, 0.30, 0)
    render("favicon-32.png", 32, 0.24, 5.5)
    render("apple-touch-icon.png", 180, 0.24, 0)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(ICONS / "favicon-32.png"),
         str(ROOT / "app" / "static" / "favicon.ico")],
        check=True,
    )
    for path in sorted(ICONS.iterdir()):
        print(f"{path.name:26} {path.stat().st_size:>7} byte")


if __name__ == "__main__":
    main()
