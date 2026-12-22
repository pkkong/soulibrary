#!/usr/bin/env python3
"""Download blog book covers and compose the recommendation hero image.

Reads one or more manifests at content/blog/_assets/<slug>.json:

    {
      "post": "content/blog/<slug>.md",
      "hero": "public/static/img/blog/recommendations/<topic>/hero-cover-set.png",
      "covers": [{"title": "...", "file": "public/static/img/blog/book-covers/x.jpg", "urls": ["https://..."]}],
      "photos": [{"file": "public/static/img/blog/photos/x.jpg", "url": "https://...", "credit": "NASA", "license": "Public domain", "page": "https://..."}]
    }

"photos" (optional) are free-licence pictures for the post body, only from PHOTO_HOSTS
(public-domain NASA, Wikimedia Commons, 대한민국 정책브리핑 공공누리, Unsplash, Pexels).
No identifiable people, posters or film stills. Each is recorded in public/static/img/blog/photos/SOURCES.md.

Existing cover files are kept. Each newly downloaded cover is recorded in
public/static/img/blog/book-covers/SOURCES.md. The hero image is rebuilt only
when it is missing (or when --force-hero is given). Runs in GitHub Actions,
where image CDNs are reachable.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter

from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
PHOTO_SOURCES_MD = ROOT / "public/static/img/blog/photos/SOURCES.md"
PHOTO_HOSTS = (
    "images-assets.nasa.gov", "images.nasa.gov", "www.nasa.gov",  # public domain
    "upload.wikimedia.org",  # Wikimedia Commons (CC licences; credit required)
    "www.korea.kr", "korea.kr",  # 공공누리 1유형
    "images.unsplash.com", "images.pexels.com",  # Unsplash/Pexels licence: free incl. commercial
)
PHOTO_MAX_WIDTH = 1200
SOURCES_MD = ROOT / "public/static/img/blog/book-covers/SOURCES.md"
COVER_HEIGHT = 400
HERO_SIZE = (1200, 760)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def looks_like_placeholder(img: Image.Image) -> bool:
    """Store CDNs answer missing covers with a near-blank 'no image' card (e.g. Kyobo's
    "제공된 상품이미지가 없습니다"). Real covers are rarely almost entirely pale and flat."""
    from PIL import ImageStat

    gray = img.convert("L").resize((60, 90))
    stat = ImageStat.Stat(gray)
    mean, std = stat.mean[0], stat.stddev[0]
    pale_share = sum(1 for value in gray.getdata() if value > 225) / (60 * 90)
    return mean > 225 and std < 25 and pale_share > 0.85


def download_cover(urls: list[str]) -> tuple[Image.Image, str]:
    errors = []
    for url in urls:
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=20)
            resp.raise_for_status()
            img = Image.open(io.BytesIO(resp.content)).convert("RGB")
            if img.width < 80 or img.height < 110:
                errors.append(f"{url}: too small {img.size}")
                continue
            if looks_like_placeholder(img):
                errors.append(f"{url}: looks like a 'no image' placeholder")
                continue
            return img, url
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{url}: {exc}")
    raise RuntimeError("no cover could be downloaded:\n  " + "\n  ".join(errors))


def save_cover(img: Image.Image, path: Path) -> None:
    ratio = COVER_HEIGHT / img.height
    img = img.resize((max(1, round(img.width * ratio)), COVER_HEIGHT), Image.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=90)


def record_source(path: Path, url: str) -> None:
    text = SOURCES_MD.read_text(encoding="utf-8")
    row = f"| `{path.name}` | `{url}` |"
    if f"| `{path.name}` |" in text:
        return
    if not text.endswith("\n"):
        text += "\n"
    SOURCES_MD.write_text(text + row + "\n", encoding="utf-8")


def rounded(img: Image.Image, radius: int) -> Image.Image:
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, img.width - 1, img.height - 1], radius, fill=255)
    out = img.convert("RGBA")
    out.putalpha(mask)
    return out


def compose_hero(cover_paths: list[Path], out_path: Path) -> None:
    width, height = HERO_SIZE
    bg = Image.new("RGB", HERO_SIZE, (247, 246, 243))
    draw = ImageDraw.Draw(bg)
    for y in range(height):
        shade = round(250 - 10 * (y / height))
        draw.line([(0, y), (width, y)], fill=(shade, shade - 1, shade - 4))
    canvas = bg.convert("RGBA")

    count = len(cover_paths)
    heights = [250, 300, 220, 270, 240, 290]
    angles = [-6, 3, -2, 1, -4, 5]
    tops = [440, 340, 450, 360, 470, 400]
    slot = width / (count + 1)
    for index, path in enumerate(cover_paths):
        cover = Image.open(path).convert("RGB")
        target_h = heights[index % len(heights)]
        cover = cover.resize((round(cover.width * target_h / cover.height), target_h), Image.LANCZOS)
        card = rounded(cover, 10).rotate(angles[index % len(angles)], expand=True, resample=Image.BICUBIC)

        shadow = Image.new("RGBA", (card.width + 60, card.height + 60), (0, 0, 0, 0))
        alpha = card.split()[-1].point(lambda v: min(v, 70))
        shadow_layer = Image.new("RGBA", card.size, (40, 32, 20, 255))
        shadow_layer.putalpha(alpha)
        shadow.paste(shadow_layer, (30, 40), shadow_layer)
        shadow = shadow.filter(ImageFilter.GaussianBlur(14))

        cx = round(slot * (index + 1))
        top = tops[index % len(tops)] - target_h // 4
        x = cx - card.width // 2
        canvas.alpha_composite(shadow, (max(0, x - 30), max(0, top - 30)))
        canvas.alpha_composite(card, (x, top))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(out_path, "PNG", optimize=True)


def download_photo(photo: dict) -> list[str]:
    path = ROOT / photo["file"]
    if path.exists():
        return []
    url = photo["url"]
    host = urlparse(url).hostname or ""
    if host not in PHOTO_HOSTS:
        raise RuntimeError(f"photo host not allowed: {host} (allowed: {', '.join(PHOTO_HOSTS)})")
    if not photo.get("credit") or not photo.get("license"):
        raise RuntimeError(f"photo {path.name} needs credit and license")
    resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
    resp.raise_for_status()
    img = Image.open(io.BytesIO(resp.content)).convert("RGB")
    if img.width > PHOTO_MAX_WIDTH:
        img = img.resize((PHOTO_MAX_WIDTH, round(img.height * PHOTO_MAX_WIDTH / img.width)), Image.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=85)
    if not PHOTO_SOURCES_MD.exists():
        PHOTO_SOURCES_MD.write_text("| file | source | credit | license |\n|---|---|---|---|\n", encoding="utf-8")
    text = PHOTO_SOURCES_MD.read_text(encoding="utf-8")
    if f"| `{path.name}` |" not in text:
        page = photo.get("page") or url
        PHOTO_SOURCES_MD.write_text(text + f"| `{path.name}` | {page} | {photo['credit']} | {photo['license']} |\n", encoding="utf-8")
    return [f"photo {path.name} <- {url}"]


def process(manifest_path: Path, force_hero: bool) -> list[str]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    changed: list[str] = []
    cover_paths: list[Path] = []
    for cover in manifest["covers"]:
        path = ROOT / cover["file"]
        cover_paths.append(path)
        if path.exists():
            continue
        img, url = download_cover(cover["urls"])
        save_cover(img, path)
        record_source(path, url)
        changed.append(f"cover {cover['title']} <- {url}")

    hero = ROOT / manifest["hero"]
    if force_hero or not hero.exists() or changed:
        compose_hero(cover_paths, hero)
        changed.append(f"hero {hero.relative_to(ROOT)}")
    for photo in manifest.get("photos") or []:
        changed.extend(download_photo(photo))
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifests", nargs="+", type=Path)
    parser.add_argument("--force-hero", action="store_true")
    args = parser.parse_args(argv)
    failed = False
    for manifest in args.manifests:
        try:
            for line in process(manifest, args.force_hero):
                print(f"[{manifest.name}] {line}")
        except Exception as exc:  # noqa: BLE001
            failed = True
            print(f"[{manifest.name}] FAILED: {exc}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
