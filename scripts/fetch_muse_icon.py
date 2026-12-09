#!/usr/bin/env python3
"""Fetch Muse's official favicon/touch-icon from https://muse.ai/ and save assets/muse.{png,ico}."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
import re
import sys
from urllib.parse import urljoin

from PIL import Image, ImageDraw
import requests

ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = ROOT / "assets"
PNG_PATH = ASSETS_DIR / "muse.png"
ICO_PATH = ASSETS_DIR / "muse.ico"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
ICON_SIZES = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.I)
ATTR_RE = re.compile(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")


def _extract_icon_urls(html: str, base_url: str) -> list[str]:
    candidates: list[tuple[int, str]] = []
    for tag in LINK_TAG_RE.findall(html):
        attrs: dict[str, str] = {}
        for k, v1, v2, v3 in ATTR_RE.findall(tag):
            attrs[k.lower()] = v1 or v2 or v3 or ""
        rel = attrs.get("rel", "").lower()
        href = attrs.get("href", "").strip()
        if not href or "icon" not in rel:
            continue
        if href.lower().endswith(".svg") or "image/svg" in attrs.get("type", "").lower():
            continue
        score = 10
        if "apple-touch-icon" in rel:
            score += 50
        sizes = attrs.get("sizes", "")
        m = re.search(r"(\d+)x\d+", sizes)
        if m:
            score += min(int(m.group(1)), 512)
        candidates.append((score, urljoin(base_url, href)))
    candidates.sort(key=lambda x: x[0], reverse=True)
    urls = [u for _, u in candidates]
    for fallback in (urljoin(base_url, "/apple-touch-icon.png"), urljoin(base_url, "/favicon.ico")):
        if fallback not in urls:
            urls.append(fallback)
    return urls


def _render_fallback_icon() -> Image.Image:
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((8, 8, size - 8, size - 8), radius=56, fill=(17, 24, 39, 255), outline=(45, 212, 191, 255), width=8)
    # Stylized 'M' mark
    pts = [(64, 188), (64, 72), (128, 140), (192, 72), (192, 188)]
    draw.line(pts, fill=(45, 212, 191, 255), width=24, joint="curve")
    return img


def fetch_and_save(base_url: str = "https://muse.ai/") -> tuple[bool, Path, Path]:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*"}
    icon_urls: list[str] = []
    try:
        resp = requests.get(base_url, headers=headers, timeout=15)
        if resp.ok and resp.text:
            icon_urls = _extract_icon_urls(resp.text, base_url)
    except Exception:
        pass

    if not icon_urls:
        icon_urls = [urljoin(base_url, "/apple-touch-icon.png"), urljoin(base_url, "/favicon.ico")]

    fetched_img: Image.Image | None = None
    source_url = ""
    for url in icon_urls:
        try:
            r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
            if not r.ok or not r.content:
                continue
            im = Image.open(BytesIO(r.content))
            im.load()
            fetched_img = im.convert("RGBA")
            source_url = url
            break
        except Exception:
            continue

    used_official = fetched_img is not None
    img = fetched_img if fetched_img is not None else _render_fallback_icon()
    png_img = img.resize((256, 256), Image.Resampling.LANCZOS)
    png_img.save(PNG_PATH, format="PNG")
    png_img.save(ICO_PATH, format="ICO", sizes=ICON_SIZES)

    if used_official:
        print(f"OK: fetched official Muse icon from {source_url} -> {ICO_PATH}")
    else:
        print(f"WARN: could not fetch raster icon from {base_url}; generated fallback icon -> {ICO_PATH}", file=sys.stderr)
    return used_official, PNG_PATH, ICO_PATH


if __name__ == "__main__":
    fetch_and_save()
