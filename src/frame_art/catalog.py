"""Curated UHD/4K public-domain Impressionist museum catalog and 3840x2160 renderer."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps
from scipy.ndimage import gaussian_filter, sobel

from frame_art.config import CUSTOM_DIR, DATA_DIR, GALLERY_DIR, ensure_dirs

Image.MAX_IMAGE_PIXELS = 400_000_000

UHD_WIDTH = 3840
UHD_HEIGHT = 2160
UHD_ASPECT = UHD_WIDTH / UHD_HEIGHT
USER_AGENT = "FrameArtGallery/1.0 (Personal UHD Art Frame; CC0 Open Access)"


@dataclass(frozen=True)
class ArtworkSpec:
    slug: str
    title: str
    artist: str
    year: str
    museum: str
    source_url: str
    native_width: int
    native_height: int
    mood: str  # morning | afternoon | dusk
    license: str = "CC0 Public Domain"
    framing_override: str | None = None  # optional cover | matte


# Verified CC0 Public Domain gigapixel/4K+ museum scans from the National Gallery of Art (IIIF)
# and Cleveland Museum of Art Open Access. Every NGA IIIF URL renders directly at 3840px+
# from native 6,000px–35,000px archival museum scans.
IMPRESSIONIST_CATALOG: list[ArtworkSpec] = [
    # --- Claude Monet ---
    ArtworkSpec(
        slug="monet-cliffs-at-pourville-1882",
        title="Cliffs at Pourville",
        artist="Claude Monet",
        year="1882",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/31a2c319-1d47-4119-82c1-dbe8f9ed2e58/full/3840,/0/default.jpg",
        native_width=20692,
        native_height=12341,
        mood="morning",
    ),
    ArtworkSpec(
        slug="monet-japanese-footbridge-1899",
        title="The Japanese Footbridge",
        artist="Claude Monet",
        year="1899",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/0b9cefb5-1ee4-401a-8154-8d4039191a28/full/3840,/0/default.jpg",
        native_width=29700,
        native_height=23942,
        mood="afternoon",
    ),
    ArtworkSpec(
        slug="monet-waterloo-bridge-dusk-1904",
        title="Waterloo Bridge, London, at Dusk",
        artist="Claude Monet",
        year="1904",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/a7858589-5528-4273-bb1a-638c6a3caca7/full/3840,/0/default.jpg",
        native_width=18814,
        native_height=12079,
        mood="dusk",
    ),
    ArtworkSpec(
        slug="monet-waterloo-bridge-gray-day-1903",
        title="Waterloo Bridge, Gray Day",
        artist="Claude Monet",
        year="1903",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/5f0f2f71-1428-4fc7-a951-0fab4fe39ffd/full/3840,/0/default.jpg",
        native_width=26826,
        native_height=17298,
        mood="dusk",
    ),
    ArtworkSpec(
        slug="monet-waterloo-bridge-sunset-1904",
        title="Waterloo Bridge, London, at Sunset",
        artist="Claude Monet",
        year="1904",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/e5c0853d-e3ac-49c2-884e-c0ac3b0af597/full/3840,/0/default.jpg",
        native_width=18666,
        native_height=13152,
        mood="dusk",
    ),
    ArtworkSpec(
        slug="monet-houses-of-parliament-sunset-1903",
        title="The Houses of Parliament, Sunset",
        artist="Claude Monet",
        year="1903",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/9eae6258-ec1c-442f-b353-a89cff510113/full/3840,/0/default.jpg",
        native_width=17031,
        native_height=15043,
        mood="dusk",
    ),
    ArtworkSpec(
        slug="monet-palazzo-da-mula-venice-1908",
        title="Palazzo da Mula, Venice",
        artist="Claude Monet",
        year="1908",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/f339a180-c87a-446b-8605-060f7b53f1a3/full/3840,/0/default.jpg",
        native_width=17104,
        native_height=12985,
        mood="dusk",
    ),
    ArtworkSpec(
        slug="monet-artists-garden-argenteuil-1873",
        title="The Artist's Garden in Argenteuil (Corner with Dahlias)",
        artist="Claude Monet",
        year="1873",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/4196f97b-1edb-4fae-aa9f-882afe35978b/full/3840,/0/default.jpg",
        native_width=17348,
        native_height=12979,
        mood="afternoon",
    ),
    ArtworkSpec(
        slug="monet-banks-of-the-seine-vetheuil-1880",
        title="Banks of the Seine, Vétheuil",
        artist="Claude Monet",
        year="1880",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/5dd2009f-7782-43d8-9892-be5733d8f43b/full/3840,/0/default.jpg",
        native_width=18220,
        native_height=13277,
        mood="afternoon",
    ),
    ArtworkSpec(
        slug="monet-morning-haze-1888",
        title="Morning Haze",
        artist="Claude Monet",
        year="1888",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/36bd94fc-291f-43cb-9fd4-7b391fe3f0e5/full/3840,/0/default.jpg",
        native_width=5980,
        native_height=4756,
        mood="morning",
    ),
    ArtworkSpec(
        slug="monet-sainte-adresse-1867",
        title="Sainte-Adresse",
        artist="Claude Monet",
        year="1867",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/579777b9-33fb-493e-8e2c-89b972019854/full/3840,/0/default.jpg",
        native_width=19047,
        native_height=13249,
        mood="morning",
    ),
    # --- Berthe Morisot ---
    ArtworkSpec(
        slug="morisot-harbor-at-lorient-1869",
        title="The Harbor at Lorient",
        artist="Berthe Morisot",
        year="1869",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/bf6c7c73-82e8-4ef7-8ac8-71920c8eb2b9/full/3840,/0/default.jpg",
        native_width=27871,
        native_height=16521,
        mood="morning",
    ),
    ArtworkSpec(
        slug="morisot-the-sisters-1869",
        title="The Sisters",
        artist="Berthe Morisot",
        year="1869",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/798b462e-a54f-4750-bc2a-e96172576fcb/full/3840,/0/default.jpg",
        native_width=30906,
        native_height=19591,
        mood="afternoon",
    ),
    # --- Auguste Renoir ---
    ArtworkSpec(
        slug="renoir-regatta-at-argenteuil-1874",
        title="Regatta at Argenteuil",
        artist="Auguste Renoir",
        year="1874",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/bb8d8019-7d4b-4b27-8098-436ff7b1d3f6/full/3840,/0/default.jpg",
        native_width=13563,
        native_height=9581,
        mood="afternoon",
    ),
    ArtworkSpec(
        slug="renoir-maison-de-la-poste-cagnes-1906",
        title="Maison de la Poste, Cagnes",
        artist="Auguste Renoir",
        year="1906–1907",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/a09fb093-8aa6-460e-971d-e22dd3425ac8/full/3840,/0/default.jpg",
        native_width=6512,
        native_height=3599,
        mood="afternoon",
    ),
    ArtworkSpec(
        slug="renoir-landscape-at-vetheuil-1890",
        title="Landscape at Vétheuil",
        artist="Auguste Renoir",
        year="c. 1890",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/c986c2b3-cb9f-4c57-a888-217eedc8330a/full/3840,/0/default.jpg",
        native_width=10135,
        native_height=6974,
        mood="afternoon",
    ),
    # --- Camille Pissarro ---
    ArtworkSpec(
        slug="pissarro-charing-cross-bridge-1890",
        title="Charing Cross Bridge, London",
        artist="Camille Pissarro",
        year="1890",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/b4419dc5-cea3-4a69-9c48-60a896901ca1/full/3840,/0/default.jpg",
        native_width=19627,
        native_height=12736,
        mood="dusk",
    ),
    ArtworkSpec(
        slug="pissarro-landscape-ile-de-france-1873",
        title="Landscape, Ile-de-France",
        artist="Camille Pissarro",
        year="1873",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/30176908-83b2-4f53-9e84-1af98c8db759/full/3840,/0/default.jpg",
        native_width=14204,
        native_height=9580,
        mood="morning",
    ),
    # --- Alfred Sisley ---
    ArtworkSpec(
        slug="sisley-boulevard-heloise-argenteuil-1872",
        title="Boulevard Héloïse, Argenteuil",
        artist="Alfred Sisley",
        year="1872",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/0408957a-17a2-49d8-96dd-f3ee2acb77b3/full/3840,/0/default.jpg",
        native_width=8505,
        native_height=5554,
        mood="morning",
    ),
    ArtworkSpec(
        slug="sisley-flood-at-port-marly-1872",
        title="Flood at Port-Marly",
        artist="Alfred Sisley",
        year="1872",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/b74f7de3-fb66-406b-80b9-3a8381097bf6/full/3840,/0/default.jpg",
        native_width=29434,
        native_height=21890,
        mood="morning",
    ),
    ArtworkSpec(
        slug="sisley-first-snow-veneux-nadon-1878",
        title="First Snow at Veneux-Nadon",
        artist="Alfred Sisley",
        year="1878",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/391cb2aa-b6d1-4417-979c-9e29337ce027/full/3840,/0/default.jpg",
        native_width=17176,
        native_height=12859,
        mood="morning",
    ),
    # --- Gustave Caillebotte ---
    ArtworkSpec(
        slug="caillebotte-skiffs-1877",
        title="Skiffs",
        artist="Gustave Caillebotte",
        year="1877",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/3313430c-1c8b-4b56-9563-7b20a070c6ef/full/3840,/0/default.jpg",
        native_width=23093,
        native_height=17622,
        mood="afternoon",
    ),
    # --- Edgar Degas ---
    ArtworkSpec(
        slug="degas-the-dance-class-1873",
        title="The Dance Class",
        artist="Edgar Degas",
        year="c. 1873",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/5aabd016-748d-4f81-855d-7963dc5a62b4/full/3840,/0/default.jpg",
        native_width=16933,
        native_height=12896,
        mood="dusk",
    ),
    # --- Mary Cassatt ---
    ArtworkSpec(
        slug="cassatt-the-boating-party-1893",
        title="The Boating Party",
        artist="Mary Cassatt",
        year="1893–1894",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/f8b6727d-6998-4f2a-9708-8694b9c69f54/full/3840,/0/default.jpg",
        native_width=32425,
        native_height=24827,
        mood="afternoon",
    ),
    # --- Eugène Boudin ---
    ArtworkSpec(
        slug="boudin-concert-casino-deauville-1865",
        title="Concert at the Casino of Deauville",
        artist="Eugène Boudin",
        year="1865",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/cb524d0a-8ec6-400d-a6ee-e90bcb0cf74a/full/3840,/0/default.jpg",
        native_width=10067,
        native_height=5666,
        mood="afternoon",
    ),
    ArtworkSpec(
        slug="boudin-fair-in-brittany-1874",
        title="Fair in Brittany",
        artist="Eugène Boudin",
        year="1874",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/88b584ac-904a-41f6-ae3a-0bada5224a3e/full/3840,/0/default.jpg",
        native_width=12259,
        native_height=7071,
        mood="afternoon",
    ),
    ArtworkSpec(
        slug="boudin-beach-at-villerville-1864",
        title="The Beach at Villerville",
        artist="Eugène Boudin",
        year="1864",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/b94db39d-9c08-4e31-9373-a042b662ead6/full/3840,/0/default.jpg",
        native_width=20392,
        native_height=12096,
        mood="morning",
    ),
    # --- Georges Seurat ---
    ArtworkSpec(
        slug="seurat-study-la-grande-jatte-1884",
        title='Study for "La Grande Jatte"',
        artist="Georges Seurat",
        year="1884–1885",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/a65a3648-e5a9-48a5-82c6-e002562a2baa/full/3840,/0/default.jpg",
        native_width=7697,
        native_height=4812,
        mood="afternoon",
    ),
    # --- Henri Edmond Cross ---
    ArtworkSpec(
        slug="cross-calanque-des-antibois-1891",
        title="Calanque des Antibois",
        artist="Henri Edmond Cross",
        year="1891–1892",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/b7ab66f0-1522-46e6-b6e0-128875563fbb/full/3840,/0/default.jpg",
        native_width=17948,
        native_height=12664,
        mood="afternoon",
    ),
    # --- Vincent van Gogh (Post-Impressionist companion pieces) ---
    ArtworkSpec(
        slug="vangogh-farmhouse-in-provence-1888",
        title="Farmhouse in Provence",
        artist="Vincent van Gogh",
        year="1888",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/51c369a2-cc20-43f6-8262-25877c4377eb/full/3840,/0/default.jpg",
        native_width=31183,
        native_height=23388,
        mood="afternoon",
    ),
    ArtworkSpec(
        slug="vangogh-flower-beds-in-holland-1883",
        title="Flower Beds in Holland",
        artist="Vincent van Gogh",
        year="c. 1883",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/de9ed4a3-3aed-4e56-b4c0-8c64a6ca4cc5/full/3840,/0/default.jpg",
        native_width=35365,
        native_height=25890,
        mood="morning",
    ),
    ArtworkSpec(
        slug="vangogh-olive-orchard-1889",
        title="The Olive Orchard",
        artist="Vincent van Gogh",
        year="1889",
        museum="National Gallery of Art, Washington",
        source_url="https://api.nga.gov/iiif/f07617e8-43ad-4954-8223-4b40dce37061/full/3840,/0/default.jpg",
        native_width=22832,
        native_height=18013,
        mood="dusk",
    ),
]


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    if len(c) != 6:
        return (223, 211, 189)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def _salience_crop_resize(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Resize and crop img to (target_w, target_h) using edge + chroma salience
    so focal subjects (horizons, bridges, gardens, figures) stay naturally composed."""
    src_w, src_h = img.size
    scale = max(target_w / src_w, target_h / src_h)
    new_w = max(target_w, int(round(src_w * scale)))
    new_h = max(target_h, int(round(src_h * scale)))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    if new_w == target_w and new_h == target_h:
        return resized

    # Compute fast salience map on 256px proxy
    proxy_w = 256
    proxy_h = max(16, int(round(new_h * (proxy_w / new_w))))
    proxy = np.asarray(resized.resize((proxy_w, proxy_h), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
    lum = 0.299 * proxy[..., 0] + 0.587 * proxy[..., 1] + 0.114 * proxy[..., 2]
    grad = np.hypot(sobel(lum, axis=0), sobel(lum, axis=1))
    sat = proxy.max(axis=2) - proxy.min(axis=2)
    sal = gaussian_filter(grad + 0.45 * sat, sigma=4.0)

    if new_w > target_w:
        profile = sal.mean(axis=0) + 1e-4
        xs = np.linspace(0.0, 1.0, len(profile))
        cx = float((profile * xs).sum() / profile.sum())
        # Blend salience center with geometric center for natural museum composition
        cx = 0.60 * cx + 0.40 * 0.5
        left = int(np.clip(round(cx * new_w - target_w / 2.0), 0, new_w - target_w))
    else:
        left = 0

    if new_h > target_h:
        profile = sal.mean(axis=1) + 1e-4
        ys = np.linspace(0.0, 1.0, len(profile))
        cy = float((profile * ys).sum() / profile.sum())
        cy = 0.65 * cy + 0.35 * 0.5
        top = int(np.clip(round(cy * new_h - target_h / 2.0), 0, new_h - target_h))
    else:
        top = 0

    return resized.crop((left, top, left + target_w, top + target_h))


def classify_painting_mood(art_rgb: np.ndarray) -> str:
    """Classify a painting's natural time-of-day mood from its actual luminance and warmth:
      - 'morning': high-key airy light (luminance >= 0.56)
      - 'afternoon': warm luminous mid-key daylight (0.37 <= luminance < 0.56)
      - 'dusk': moody chiaroscuro, sunsets, nocturnes, or rich dark Old Masters (luminance < 0.37)
    """
    arr = art_rgb.astype(np.float32) / 255.0
    lum = float((0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]).mean())
    warmth = float((arr[..., 0] - arr[..., 2]).mean())
    if lum >= 0.54 and warmth < 0.14:
        return "morning"
    if lum < 0.38 or (lum < 0.45 and warmth > 0.12):
        return "dusk"
    return "afternoon"


def _emulate_oil_on_matte_panel(art_rgb: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Physically transform a backlit digital museum scan so it reads as real reflective
    oil paint on woven canvas when displayed on a matte 4K Samsung Frame Pro Mini-LED LCD:
      1. Warm gallery white-point harmony (~4900K living-room balance) & mineral pigment chroma.
      2. Photo-calibrated museum-reflectance exposure (gamma 1.09 velvety midtones, soft highlight
         roll-off to 0.85 warm matte lead-white ceiling, warm raw-umber black floor — eliminates
         the backlit 'TV bright' glow on the 2026 Frame Pro panel).
      3. Directional overhead-left raking-light impasto micro-relief on real scanned brushstrokes.
    """
    arr = art_rgb.astype(np.float32) / 255.0

    # 1. Warm gallery white-point & natural mineral-pigment chroma balance
    lum_raw = 0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]
    arr = lum_raw[..., None] + 0.96 * (arr - lum_raw[..., None])
    arr[..., 0] *= 1.018
    arr[..., 1] *= 1.002
    arr[..., 2] *= 0.962
    arr = np.clip(arr, 0.0, 1.0)

    # 2. Velvety museum oil-glaze gamma + reflective matte-paper luminance ceiling (0.85 max):
    #    Prevents bright skies/whites from blooming on the high-output 2026 Frame Pro Mini-LED.
    arr = np.power(arr, 1.09)
    mid_s = arr + 0.028 * np.sin(2.0 * np.pi * arr) * (arr * (1.0 - arr) * 4.0)
    mid_s = np.clip(mid_s, 0.0, 1.0)
    shoulder = np.where(
        mid_s > 0.72,
        0.72 + (mid_s - 0.72) * (0.125 / 0.28) * (1.0 - 0.20 * ((mid_s - 0.72) / 0.28)),
        mid_s,
    )
    black_floor = np.array([0.042, 0.038, 0.033], dtype=np.float32)
    arr = black_floor + shoulder * (0.985 - black_floor)

    # 3. Directional overhead-left raking-light impasto relief (strictly gated on real paint ridges)
    lum = 0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]
    smooth_lum = gaussian_filter(lum, sigma=2.4)
    ridge = lum - smooth_lum
    gx = np.zeros_like(ridge)
    gy = np.zeros_like(ridge)
    gx[:, 1:-1] = (ridge[:, 2:] - ridge[:, :-2]) * 0.5
    gy[1:-1, :] = (ridge[2:, :] - ridge[:-2, :]) * 0.5
    raking = -0.55 * gx - 0.83 * gy
    ridge_mag = np.clip(np.abs(ridge) * 13.0, 0.0, 1.0)
    impasto_delta = np.clip(raking * 1.10, -0.042, 0.042) * ridge_mag
    arr = arr + impasto_delta[..., None]

    # 4. Ultra-fine organic non-periodic matte pigment tooth (1:1 native 4K, zero grid moire)
    h, w = arr.shape[:2]
    tooth = rng.normal(0.0, 0.0055, size=(h, w)).astype(np.float32)
    arr = arr * (1.0 + tooth[..., None])

    return np.clip(arr * 255.0, 0.0, 255.0).astype(np.float32)


def _generate_vintage_parchment_canvas(
    width: int,
    height: int,
    base_rgb: tuple[int, int, int],
    rng: np.random.Generator,
) -> np.ndarray:
    """Synthesize a physically authentic 19th-century handmade cotton-rag vintage parchment
    matboard at native 4K resolution with multi-octave tea/rag aging patina, organic isotropic
    cotton fibers (zero grid artifacts), subtle sepia flecks, unified overhead museum light
    falloff, and physical outer frame rabbet AO shadow."""
    canvas = np.empty((height, width, 3), dtype=np.float32)
    canvas[..., 0] = base_rgb[0]
    canvas[..., 1] = base_rgb[1]
    canvas[..., 2] = base_rgb[2]

    # 1. Macro organic parchment aging clouds (warm antique tea-patina variation)
    sh, sw = height // 8, width // 8
    patina_l = gaussian_filter(rng.normal(0.0, 1.0, size=(sh, sw)).astype(np.float32), sigma=11.0)
    patina_l /= max(float(np.std(patina_l)), 1e-4)
    patina_up = np.asarray(
        Image.fromarray(((patina_l * 0.2 + 0.5).clip(0, 1) * 255).astype(np.uint8)).resize(
            (width, height), Image.Resampling.BICUBIC
        ),
        dtype=np.float32,
    ) / 255.0 - 0.5
    canvas[..., 0] += patina_up * 12.0
    canvas[..., 1] += patina_up * 14.5
    canvas[..., 2] += patina_up * 19.5

    # 2. Mid-scale cotton deckle mottling (organic rag paper translucency)
    mh, mw = height // 4, width // 4
    mid = gaussian_filter(rng.normal(0.0, 1.0, size=(mh, mw)).astype(np.float32), sigma=3.8)
    mid /= max(float(np.std(mid)), 1e-4)
    mid_up = np.asarray(
        Image.fromarray(((mid * 0.22 + 0.5).clip(0, 1) * 255).astype(np.uint8)).resize(
            (width, height), Image.Resampling.BICUBIC
        ),
        dtype=np.float32,
    ) / 255.0 - 0.5
    canvas[..., 0] += mid_up * 7.0
    canvas[..., 1] += mid_up * 7.8
    canvas[..., 2] += mid_up * 9.8

    # 3. True 1:1 native 4K organic cotton-rag paper tooth (isotropic, zero blocky plaid!)
    fine_raw = rng.normal(0.0, 1.0, size=(height, width)).astype(np.float32)
    soft_fibers = gaussian_filter(fine_raw, sigma=1.15)
    soft_fibers /= max(float(np.std(soft_fibers)), 1e-4)
    micro_tooth = fine_raw * 0.30 + soft_fibers * 0.70
    canvas[..., 0] += micro_tooth * 2.5
    canvas[..., 1] += micro_tooth * 2.6
    canvas[..., 2] += micro_tooth * 2.9

    # Subtle authentic warm sepia cotton-rag inclusions (tiny handmade paper flecks at 1:1 4K)
    fleck_mask = rng.random((height, width)) < 0.00055
    if np.any(fleck_mask):
        flecks = gaussian_filter(fleck_mask.astype(np.float32), sigma=1.05)
        canvas[..., 0] -= flecks * 34.0
        canvas[..., 1] -= flecks * 42.0
        canvas[..., 2] -= flecks * 54.0

    # 4. Subtle vintage parchment edge warmth (edges of aged rag paper oxidize slightly warmer)
    yn = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    xn = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]
    edge_r2 = ((xn - 0.50) * 1.35) ** 2 + ((yn - 0.50) * 1.35) ** 2
    age_warm = np.clip(edge_r2, 0.0, 1.0)
    canvas[..., 0] -= age_warm * 3.5
    canvas[..., 1] -= age_warm * 5.5
    canvas[..., 2] -= age_warm * 9.5

    # 5. Unified overhead gallery lighting gradient (kills flat backlit LCD look)
    dist2 = ((xn - 0.50) * 1.05) ** 2 + ((yn - 0.25) * 1.15) ** 2
    light_field = 1.028 - 0.085 * np.clip(dist2, 0.0, 1.2)
    canvas *= light_field[..., None]

    # 6. Outer physical frame rabbet shadow (recesses parchment behind the TV's physical bezel!)
    y_px = np.arange(height, dtype=np.float32)[:, None]
    x_px = np.arange(width, dtype=np.float32)[None, :]
    top_ao = 1.0 - 0.27 * np.exp(-y_px / 20.0)
    left_ao = 1.0 - 0.17 * np.exp(-x_px / 13.0)
    right_ao = 1.0 - 0.16 * np.exp(-(width - 1.0 - x_px) / 13.0)
    bot_ao = 1.0 - 0.10 * np.exp(-(height - 1.0 - y_px) / 9.0)
    rabbet_ao = top_ao * left_ao * right_ao * bot_ao
    canvas *= rabbet_ao[..., None]

    return np.clip(canvas, 0.0, 255.0)


def render_uhd_canvas(
    img: Image.Image,
    mode: str = "parchment",
    matte_color: str = "#C5B89F",
    margin_px: int = 184,
    bevel_px: int = 13,
    seed_key: str | None = None,
) -> tuple[Image.Image, str]:
    """Render an image into exact 3840x2160 UHD sRGB for Samsung The Frame.

    Modes:
      - 'parchment': Museum-grade symmetric vintage cotton-rag parchment frame (equal 184px = ~2.7"
        width on all 4 sides of a 65" Frame), 8-ply hand-cut mitered 45° antique-rag bevel, overhead
        gallery lighting, outer frame rabbet AO shadow, inner recessed canvas cast shadow, and
        reflective oil-paint micro-relief.
      - 'cover': Full-bleed 16:9 edge-to-edge oil canvas.
      - 'matte': Classic aspect-preserving flat matte.
      - 'smart': 'cover' for wide >= 1.50, 'matte' for narrower.

    Returns (rendered_image, effective_mode).
    """
    img = ImageOps.exif_transpose(img).convert("RGB")
    src_w, src_h = img.size
    aspect = src_w / max(src_h, 1)

    if mode == "parchment":
        effective = "parchment"
    elif mode == "smart":
        effective = "cover" if aspect >= 1.50 else "matte"
    elif mode in ("cover", "matte", "contain"):
        effective = "cover" if mode == "cover" else "matte"
    else:
        effective = "parchment"

    if effective == "parchment":
        # Deterministic per-artwork seed for organic rag paper & grain
        if seed_key:
            seed_int = int(hashlib.sha256(seed_key.encode("utf-8")).hexdigest()[:8], 16)
        else:
            sample = np.asarray(img.resize((16, 16), Image.Resampling.BILINEAR), dtype=np.uint8).tobytes()
            seed_int = int(hashlib.sha256(sample).hexdigest()[:8], 16)
        rng = np.random.default_rng(seed_int)

        # Exact symmetric margins on ALL 4 sides (top == bottom == left == right == margin_px)
        m = int(margin_px)
        bv = int(bevel_px)
        x0, y0 = m, m
        x1, y1 = UHD_WIDTH - m, UHD_HEIGHT - m
        art_w, art_h = x1 - x0, y1 - y0

        # 1. Build vintage cotton-rag parchment matboard with outer bezel rabbet shadow
        bg_rgb = _hex_to_rgb(matte_color)
        canvas = _generate_vintage_parchment_canvas(UHD_WIDTH, UHD_HEIGHT, bg_rgb, rng)

        # 2. Carve authentic 8-ply hand-cut 45° mitered museum bevel around the symmetric window
        bx0, by0 = x0 - bv, y0 - bv
        bx1, by1 = x1 + bv, y1 + bv
        yy, xx = np.mgrid[by0:by1, bx0:bx1]
        in_window = (xx >= x0) & (xx < x1) & (yy >= y0) & (yy < y1)
        in_bevel = ~in_window

        d_top = yy - by0
        d_bot = (by1 - 1) - yy
        d_left = xx - bx0
        d_right = (bx1 - 1) - xx

        is_top = in_bevel & (d_top <= d_left) & (d_top <= d_right) & (yy < y0)
        is_bot = in_bevel & (d_bot <= d_left) & (d_bot <= d_right) & (yy >= y1)
        is_left = in_bevel & (~is_top) & (~is_bot) & (xx < x0)
        is_right = in_bevel & (~is_top) & (~is_bot) & (xx >= x1)

        # Exposed antique cream rag-board core (calibrated to matte wall luminance, never glowing white!)
        core = np.array([204.0, 193.0, 173.0], dtype=np.float32)
        bevel_patch = canvas[by0:by1, bx0:bx1].copy()
        b_tex = rng.normal(0.0, 1.5, size=(by1 - by0, bx1 - bx0, 1)).astype(np.float32)

        t_top = np.clip(d_top / max(bv, 1), 0.0, 1.0)[..., None]
        t_bot = np.clip(d_bot / max(bv, 1), 0.0, 1.0)[..., None]
        t_left = np.clip(d_left / max(bv, 1), 0.0, 1.0)[..., None]
        t_right = np.clip(d_right / max(bv, 1), 0.0, 1.0)[..., None]

        # Physically realistic overhead-left gallery lighting on the 45° cut rag core
        top_col = core * (0.81 - 0.09 * t_top) + b_tex
        left_col = core * (0.89 - 0.06 * t_left) + b_tex
        bot_col = core * (1.025 + 0.020 * (1.0 - t_bot)) + b_tex
        right_col = core * (0.975 - 0.025 * t_right) + b_tex

        bevel_patch = np.where(is_top[..., None], top_col, bevel_patch)
        bevel_patch = np.where(is_left[..., None], left_col, bevel_patch)
        bevel_patch = np.where(is_bot[..., None], bot_col, bevel_patch)
        bevel_patch = np.where(is_right[..., None], right_col, bevel_patch)

        # Soften the hand-cut bevel micro-chamfer slightly so edges look cut in rag paper, not vector CG
        softened = np.stack([gaussian_filter(bevel_patch[..., c], sigma=0.55) for c in range(3)], axis=-1)
        bevel_patch = np.where(in_bevel[..., None], 0.65 * bevel_patch + 0.35 * softened, bevel_patch)

        # Subtle outer paper-cut lip highlight/shadow
        outer_rim_sh = (
            ((yy == by0) & (xx >= bx0) & (xx < bx1))
            | ((xx == bx0) & (yy >= by0) & (yy < by1))
        )
        outer_rim_lit = (
            ((yy == by1 - 1) & (xx >= bx0) & (xx < bx1))
            | ((xx == bx1 - 1) & (yy >= by0) & (yy < by1))
        )
        bevel_patch = np.where(outer_rim_sh[..., None], bevel_patch * 0.93, bevel_patch)
        bevel_patch = np.where(outer_rim_lit[..., None], bevel_patch * 1.018, bevel_patch)
        canvas[by0:by1, bx0:bx1] = np.clip(bevel_patch, 0.0, 255.0)

        # 3. Compose & optically emulate real oil paint inside the symmetric window
        art_img = _salience_crop_resize(img, art_w, art_h)
        art_arr = _emulate_oil_on_matte_panel(np.asarray(art_img, dtype=np.float32), rng)

        # Match the parchment's subtle overhead gallery light field across the painting
        ayn = np.linspace(0.0, 1.0, art_h, dtype=np.float32)[:, None]
        axn = np.linspace(0.0, 1.0, art_w, dtype=np.float32)[None, :]
        adist2 = ((axn - 0.50) * 1.0) ** 2 + ((ayn - 0.25) * 1.05) ** 2
        art_arr *= (1.016 - 0.045 * np.clip(adist2, 0.0, 1.1))[..., None]

        # 4. Cast realistic 3D recessed shadow from the 8-ply matboard onto the oil canvas edges
        ay = np.arange(art_h, dtype=np.float32)[:, None]
        ax = np.arange(art_w, dtype=np.float32)[None, :]
        sh_top = 1.0 - 0.36 * np.exp(-ay / 6.5)
        sh_left = 1.0 - 0.22 * np.exp(-ax / 4.5)
        sh_right = 1.0 - 0.09 * np.exp(-(art_w - 1.0 - ax) / 2.8)
        sh_bot = 1.0 - 0.08 * np.exp(-(art_h - 1.0 - ay) / 2.5)
        crevice = 1.0 - 0.24 * np.exp(
            -np.minimum(np.minimum(ay, art_h - 1.0 - ay), np.minimum(ax, art_w - 1.0 - ax)) / 1.15
        )
        art_arr *= (sh_top * sh_left * sh_right * sh_bot * crevice)[..., None]

        canvas[y0:y1, x0:x1] = np.clip(art_arr, 0.0, 255.0)
        out = Image.fromarray(np.clip(np.rint(canvas), 0, 255).astype(np.uint8), mode="RGB")
        return out, "parchment"

    if effective == "cover":
        canvas = _salience_crop_resize(img, UHD_WIDTH, UHD_HEIGHT)
    else:
        bg_rgb = _hex_to_rgb(matte_color)
        canvas = Image.new("RGB", (UHD_WIDTH, UHD_HEIGHT), bg_rgb)
        pad_y = 128
        pad_x = 180
        max_w = UHD_WIDTH - 2 * pad_x
        max_h = UHD_HEIGHT - 2 * pad_y
        scale = min(max_w / src_w, max_h / src_h)
        art_w = max(1, int(round(src_w * scale)))
        art_h = max(1, int(round(src_h * scale)))
        art = img.resize((art_w, art_h), Image.Resampling.LANCZOS)
        x = (UHD_WIDTH - art_w) // 2
        y = (UHD_HEIGHT - art_h) // 2

        # Subtle museum bevel shadow around the recessed mat window
        draw = ImageDraw.Draw(canvas)
        shadow = tuple(max(0, ch - 34) for ch in bg_rgb)
        bevel = tuple(max(0, ch - 18) for ch in bg_rgb)
        draw.rectangle([x - 6, y - 6, x + art_w + 5, y + art_h + 5], fill=bevel)
        draw.rectangle([x - 3, y - 3, x + art_w + 2, y + art_h + 2], fill=shadow)
        canvas.paste(art, (x, y))

    # Gentle unsharp mask so impasto brushwork stays crisp on the matte 4K panel
    canvas = canvas.filter(ImageFilter.UnsharpMask(radius=0.8, percent=40, threshold=2))
    return canvas, effective


def manifest_path() -> Path:
    return GALLERY_DIR / "manifest.json"


def load_manifest() -> dict[str, Any]:
    ensure_dirs()
    p = manifest_path()
    if p.exists():
        return json.loads(p.read_text())
    return {"items": []}


def save_manifest(data: dict[str, Any]) -> None:
    ensure_dirs()
    manifest_path().write_text(json.dumps(data, indent=2) + "\n")


def fetch_catalog(
    limit: int | None = None,
    framing_mode: str = "parchment",
    matte_color: str = "#DFD3BD",
    force: bool = False,
    progress_cb=None,
) -> list[dict[str, Any]]:
    """Download/cache public-domain museum scans and render them to exact 3840x2160 baseline JPEGs."""
    ensure_dirs()
    raw_dir = GALLERY_DIR / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    specs = IMPRESSIONIST_CATALOG[:limit] if limit else IMPRESSIONIST_CATALOG
    existing = {item["slug"]: item for item in load_manifest().get("items", [])}
    results: list[dict[str, Any]] = []

    with httpx.Client(
        timeout=60.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        for idx, spec in enumerate(specs, start=1):
            out_path = GALLERY_DIR / f"{spec.slug}.jpg"
            thumb_path = GALLERY_DIR / f"{spec.slug}.thumb.jpg"
            raw_path = raw_dir / f"{spec.slug}.jpg"
            effective_req = spec.framing_override or framing_mode

            if (
                not force
                and out_path.exists()
                and thumb_path.exists()
                and spec.slug in existing
                and existing[spec.slug].get("requested_mode") == effective_req
            ):
                results.append(existing[spec.slug])
                if progress_cb:
                    progress_cb(idx, len(specs), spec, "cached")
                continue

            if not raw_path.exists() or raw_path.stat().st_size < 100_000:
                if progress_cb:
                    progress_cb(idx, len(specs), spec, "downloading")
                resp = client.get(spec.source_url)
                resp.raise_for_status()
                raw_path.write_bytes(resp.content)
            elif progress_cb:
                progress_cb(idx, len(specs), spec, "rendering")

            with Image.open(raw_path) as raw_img:
                rendered, effective = render_uhd_canvas(
                    raw_img, mode=effective_req, matte_color=matte_color, seed_key=spec.slug
                )
                # Baseline sRGB JPEG (progressive=False) for maximum Samsung Frame compatibility
                rendered.save(
                    out_path,
                    format="JPEG",
                    quality=95,
                    subsampling=0,
                    optimize=True,
                    progressive=False,
                )
                thumb = rendered.resize((640, 360), Image.Resampling.LANCZOS)
                thumb.save(thumb_path, format="JPEG", quality=85, optimize=True)

            rec = {
                **asdict(spec),
                "file": str(out_path),
                "thumb": str(thumb_path),
                "width": UHD_WIDTH,
                "height": UHD_HEIGHT,
                "requested_mode": effective_req,
                "framing": effective,
                "bytes": out_path.stat().st_size,
            }
            existing[spec.slug] = rec
            results.append(rec)
            if progress_cb:
                progress_cb(idx, len(specs), spec, f"saved ({effective})")

    # Also include any user-dropped local 4K images in gallery/custom/
    custom_items = ingest_custom_images(framing_mode=framing_mode, matte_color=matte_color)
    merged_by_slug = {r["slug"]: r for r in results}
    for c in custom_items:
        merged_by_slug[c["slug"]] = c
    all_items = list(merged_by_slug.values())
    save_manifest({"items": all_items})
    return all_items


def ingest_custom_images(
    framing_mode: str = "smart",
    matte_color: str = "#F3EFE6",
) -> list[dict[str, Any]]:
    """Process any user-placed images in gallery/custom/ into 3840x2160 Frame-ready JPEGs."""
    ensure_dirs()
    out_items: list[dict[str, Any]] = []
    for path in sorted(CUSTOM_DIR.iterdir()):
        if path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"}:
            continue
        slug = f"custom-{path.stem.lower().replace(' ', '-')}"
        out_path = GALLERY_DIR / f"{slug}.jpg"
        thumb_path = GALLERY_DIR / f"{slug}.thumb.jpg"
        if not out_path.exists() or out_path.stat().st_mtime < path.stat().st_mtime:
            with Image.open(path) as raw_img:
                nw, nh = raw_img.size
                rendered, effective = render_uhd_canvas(
                    raw_img, mode=framing_mode, matte_color=matte_color
                )
                rendered.save(
                    out_path,
                    format="JPEG",
                    quality=95,
                    subsampling=0,
                    optimize=True,
                    progressive=False,
                )
                rendered.resize((640, 360), Image.Resampling.LANCZOS).save(
                    thumb_path, format="JPEG", quality=85, optimize=True
                )
        else:
            with Image.open(path) as raw_img:
                nw, nh = raw_img.size
            effective = framing_mode
        out_items.append(
            {
                "slug": slug,
                "title": path.stem.replace("-", " ").replace("_", " ").title(),
                "artist": "Custom Collection",
                "year": "",
                "museum": "Local Gallery",
                "source_url": str(path),
                "native_width": nw,
                "native_height": nh,
                "mood": "any",
                "license": "User Provided",
                "file": str(out_path),
                "thumb": str(thumb_path),
                "width": UHD_WIDTH,
                "height": UHD_HEIGHT,
                "requested_mode": framing_mode,
                "framing": effective,
                "bytes": out_path.stat().st_size,
            }
        )
    return out_items
