# frame-art — 4K Museum Art Mode Mod & Live Sonos Cinema RSI App

A local, zero-cloud toolkit for **Samsung The Frame TV (2022–2026)** and **whole-home Sonos ecosystems**, combining:

1. **Custom 4K Museum Art Mode Mod** — Exceeds Samsung's native Art Mode with physically-modeled vintage cotton-rag parchment framing, oil-paint reflectance emulation, 475 CC0 gigapixel masterworks, movie-safe time-of-day rotation, and a local Samsung ACR/spyware DNS sinkhole.
2. **Custom Sonos Multi-Zone Cinema & Live Acoustic RSI App** — A closed-loop real-time room acoustics engine + 1-tap iPhone Home Screen PWA (with Screen Wake Lock) that listens from your couch, classifies live movie scenes (`Dialogue` / `Score` / `Action LFE`), runs dynamic volume leveling, and continuously balances multi-zone Sonos surround + EQ without cloud dependencies.

---

## Part 1 — Custom Samsung Frame 4K Art Mode Mod

Native Samsung Frame Art Mode still reads like a backlit LCD because its digital mattes are flat solid hex colors with no physical bevel lighting, no outer bezel shadow, and bright emissive white points.

`frame-art` replaces native mattes (`matte="none"`) with a **native `3840×2160` physical optics pipeline** (`src/frame_art/catalog.py`):

- **Symmetric Vintage Cotton-Rag Parchment (`184 px` ≈ `2.7"` on all 4 sides of a 65" Frame):** Synthesized at true 1:1 4K with multi-octave tea/rag aging patina, isotropic cotton fibers, sparse microscopic sepia rag flecks, and aged edge warmth — deterministically seeded per artwork so no two frames repeat.
- **3D Physical Depth & Unified Overhead Gallery Light Field:**
  - **Outer frame rabbet ambient occlusion shadow** along all 4 outer edges (`top > sides > bottom`) so the TV's actual physical bezel appears recessed in front of real paper.
  - **8-ply hand-cut 45° mitered museum bevel (`13 px`)** with overhead-left lighting (shadowed top cut, softly lit bottom rag core) and a soft recessed drop shadow cast directly onto the oil canvas beneath.
- **Reflective Oil-Paint Emulation:**
  - Photo-calibrated matte reflectance tone-mapping (`#C5B89F` antique parchment, `gamma 1.09` velvety midtone varnish depth, `0.85` warm lead-white ceiling, warm raw-umber black floor) to match indoor wall/plaster reflectance instead of glowing like a monitor.
  - Overhead-left raking-light impasto micro-relief gated strictly on real brushstroke ridges (preserving authentic 19th-century canvas weave from gigapixel museum scans).
  - Salience-guided composition (`Sobel + chroma`) so horizons, bridges, boats, and figures stay centered naturally inside the symmetric window.
- **475 CC0 Gigapixel World Masterworks (`data/master_catalog.json`):** Curated across **104 canonical masters** and 11 movements (Renaissance, Baroque & Dutch Golden Age, 18th Century/Rococo, Romanticism, Realism/Barbizon, Hudson River School & American Masters, Impressionism, Post-Impressionism, Early Modern, Japanese Masters) from the **National Gallery of Art** and **Cleveland Museum of Art** open-access collections (up to `40,998×32,676 px` source scans).
- **Movie-Safe Time-of-Day Rotation (`src/frame_art/scheduler.py`):** Automatically rotates paintings by `morning` / `afternoon` / `dusk` luminance & warmth *only* when The Frame reports `artmode == "on"` — never interrupts movies or live TV.
- **Samsung ACR / Telemetry / Ad DNS Shield (`src/frame_art/privacy.py`):** Built-in async UDP DNS sinkhole blocking 65+ Samsung ACR, ad, and telemetry suffixes while preserving NTP time sync and streaming apps (also exports `data/samsung-spyware-blocklist.txt` for Eero/Pi-hole/AdGuard/NextDNS).

---

## Part 2 — Custom Sonos Multi-Zone Cinema & Live Acoustic RSI App

Built for real living rooms where soundbars, stereo pairs, and subwoofers must work together cleanly without echo or manual Sonos app juggling (`src/frame_art/sonos.py`, `src/frame_art/acoustics.py`, `src/frame_art/web.py`):

- **Front-Heavy Multi-Zone Theater Default (`apply_theater_master_tune`):**
  - Unifies front stereo pairs + 0 ms bonded Sub, mid-front spatial pairs (e.g., Era 300s), side fill, and a proportionally balanced rear soundbar (with Speech Enhancement off and rear treble roll-off so vocal consonants lock dead-center onto the TV screen).
  - Enables `AutoplayLinkedZones` (`TV`) and ungroups distant rooms automatically.
- **24/7 Edge-Triggered TV-Wake Watcher (`TvWakeCinemaWatcher`):** Polls the eARC anchor every 10s; on genuine `OFF → ON` transitions it restores the unified cinema default without ever resetting volume mid-movie.
- **Live Dual-Loop Acoustic RSI Engine (`DynamicSurroundRSI` + `AdaptiveCinemaTuner`):**
  - **Fast loop (every 3s):** Analyzes raw unprocessed 48 kHz room audio from your couch, classifies `DIALOGUE` vs. `SCORE_SPATIAL` vs. `ACTION_LFE`, measures speech-band (500–3500 Hz) envelope modulation clarity (`reverb_clarity`), levels whispered passages vs. loud blasts (Dynamic Volume), and smoothly slew-limits multi-zone balances while respecting manual TV remote adjustments.
  - **Slow loop:** Feeds active playback (`> -58 dBFS`) into an EMA spectral controller with strict cinema guardrails to refine Bass, Treble, and Sub Gain without V-shape EQ drift.
- **1-Tap iPhone Home Screen PWA (`https://<lan-ip>:8791/autotune`):**
  - Includes `/manifest.webmanifest`, `/icon.svg`, automatic **Screen Wake Lock**, 1-tap auto-start, live scene & per-zone telemetry, and a 1-tap **Reset 7-Spk Default** button.
- **Room Impulse & Spatial Calibration Tools:**
  - `/calibrate` — Couch Spatial Mapper using Farina Exponential Sine Sweeps (ESS) + TV dialogue probes to compute RT60, C50 clarity, early reflections, and speaker placement.
  - `/listen` — Multi-clip movie recorder archiving labeled room captures for offline acoustic inspection.

---

## Quickstart

Requires Python 3.14+ and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/lindendoss/frame-art.git
cd frame-art
uv sync
```

### 1. Discover & Pair Your Samsung Frame TV
```bash
uv run frame-art discover
uv run frame-art pair
```

### 2. Fetch & Render the 4K Vintage Parchment Gallery
```bash
# Default Impressionist starter set (32 works) or render all 475 works from data/master_catalog.json
uv run frame-art fetch --framing parchment
```

### 3. Run the 24/7 Web Gallery, HTTPS iPhone RSI PWA & Movie-Safe Rotator
```bash
uv run frame-art web --port 8790 --rotate
```
- **Web Gallery & Sonos Dashboard:** `http://<your-mac-ip>:8790`
- **iPhone Live Cinema RSI PWA:** `https://<your-mac-ip>:8791/autotune` *(Share → Add to Home Screen in Safari)*
- **Couch Spatial Mapper:** `https://<your-mac-ip>:8791/calibrate`

*(Place a self-signed LAN TLS cert/key in `data/certs/cert.pem` and `data/certs/key.pem` to enable the HTTPS port `8791` required by iOS Safari for microphone access.)*

### 4. Optional — Local Samsung Spyware DNS Shield
```bash
sudo uv run frame-art dns-shield --port 53
```

---

## Verification

```bash
uv run python -m unittest discover -s tests -v
```

Covers catalog integrity, symmetric vintage parchment framing & 3D bevel/rabbet physics, movie-safe Art Mode rotation guards, edge-triggered TV-wake cinema restoration, Sonos multi-zone grouping & dynamic RSI scene steering, Farina ESS room deconvolution, HTTP Range WAV streaming, and live UDP DNS spyware sinkholing (`17/17` deterministic tests).

## License

Code is MIT licensed. All 475 artworks referenced in `data/master_catalog.json` are **CC0 Public Domain** open-access museum scans from the National Gallery of Art and Cleveland Museum of Art.
