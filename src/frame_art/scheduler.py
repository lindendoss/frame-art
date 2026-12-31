"""Custom coded Art Mode scheduler with time-of-day Impressionist mood curation."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from typing import Any

from frame_art.catalog import load_manifest
from frame_art.config import FrameConfig
from frame_art.tv import FrameTVController

log = logging.getLogger("frame_art.scheduler")


def current_mood_for_hour(hour: int | None = None) -> str:
    h = dt.datetime.now().hour if hour is None else hour
    if 6 <= h < 12:
        return "morning"
    if 12 <= h < 17:
        return "afternoon"
    return "dusk"


def list_gallery_items(mood: str | None = None) -> list[dict[str, Any]]:
    items = load_manifest().get("items", [])
    if not mood or mood == "any":
        return items
    matched = [it for it in items if it.get("mood") in (mood, "any")]
    return matched if matched else items


def pick_next_item(
    current_slug: str | None,
    mood: str | None = None,
) -> dict[str, Any]:
    """Pick the next museum masterwork in the mood pool, avoiding repeating the same artist back-to-back."""
    pool = list_gallery_items(mood=mood)
    if not pool:
        raise RuntimeError("Gallery is empty. Run `frame-art fetch` first to download 4K museum scans.")
    slugs = [it["slug"] for it in pool]
    if current_slug in slugs:
        cur_idx = slugs.index(current_slug)
        cur_artist = pool[cur_idx].get("artist")
        # Step through the pool with a prime stride when large so eras & artists mix organically
        stride = 17 if len(pool) > 40 else 1
        for step in range(1, len(pool) + 1):
            cand = pool[(cur_idx + step * stride) % len(pool)]
            if cand["slug"] != current_slug and (cand.get("artist") != cur_artist or len(pool) <= 5):
                return cand
        return pool[(cur_idx + 1) % len(pool)]
    return pool[0]


async def show_artwork_by_slug(
    cfg: FrameConfig,
    slug: str,
    matte: str | None = None,
    enter_art_mode: bool = True,
) -> dict[str, Any]:
    items = load_manifest().get("items", [])
    item = next((it for it in items if it["slug"] == slug), None)
    if not item:
        raise KeyError(f"Artwork slug not found in gallery: {slug}")
    ctrl = FrameTVController(cfg)
    cid = await ctrl.upload_and_show(
        slug=item["slug"],
        image_path=item["file"],
        matte=matte,
        show=True,
        enter_art_mode=enter_art_mode,
    )
    return {**item, "content_id": cid}


async def show_next_artwork(
    cfg: FrameConfig,
    mood: str | None = None,
    matte: str | None = None,
) -> dict[str, Any]:
    ctrl = FrameTVController(cfg)
    state = ctrl.load_state()
    effective_mood = mood
    if effective_mood is None and cfg.mood_schedule:
        effective_mood = current_mood_for_hour()
    nxt = pick_next_item(state.get("current_slug"), mood=effective_mood)
    return await show_artwork_by_slug(cfg, nxt["slug"], matte=matte, enter_art_mode=True)


async def rotate_if_in_art_mode(
    cfg: FrameConfig,
    mood: str | None = None,
    matte: str | None = None,
) -> dict[str, Any] | None:
    """Safely advance artwork ONLY when The Frame is already in Art Mode.

    Never interrupts live TV / movie playback, menus, or standby, and never calls set_artmode(True).
    """
    ctrl = FrameTVController(cfg)
    if not ctrl.has_token():
        return None
    async with ctrl.art_session() as tv:
        art_mode = await tv.get_artmode()
    if str(art_mode).lower() != "on":
        log.info("Skipping Art Mode rotation because TV is active/not in Art Mode (art_mode=%r)", art_mode)
        return None

    state = ctrl.load_state()
    effective_mood = mood
    if effective_mood is None and cfg.mood_schedule:
        effective_mood = current_mood_for_hour()
    nxt = pick_next_item(state.get("current_slug"), mood=effective_mood)
    return await show_artwork_by_slug(cfg, nxt["slug"], matte=matte, enter_art_mode=False)


async def run_rotation_loop(
    cfg: FrameConfig,
    interval_minutes: int | None = None,
    use_mood: bool | None = None,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Continuously rotate 4K Impressionist paintings ONLY while TV is already in Art Mode."""
    minutes = max(1, interval_minutes or cfg.rotation_minutes)
    mood_enabled = cfg.mood_schedule if use_mood is None else use_mood
    log.info("Starting movie-safe Frame Art rotation every %d min (mood_schedule=%s)", minutes, mood_enabled)

    while True:
        # Always sleep BEFORE rotating so server restarts never interrupt an active movie
        if stop_event:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=minutes * 60)
                return
            except asyncio.TimeoutError:
                pass
        else:
            await asyncio.sleep(minutes * 60)

        try:
            mood = current_mood_for_hour() if mood_enabled else "any"
            shown = await rotate_if_in_art_mode(cfg, mood=mood)
            if shown:
                log.info(
                    "Displayed [%s] %s — %s (%s)",
                    mood,
                    shown["title"],
                    shown["artist"],
                    shown["content_id"],
                )
        except Exception as exc:
            log.warning("Rotation step failed (will retry next cycle): %s", exc)


class TvWakeCinemaWatcher:
    """Edge-triggered watcher that restores the Front-Heavy 7-Speaker Theater Default
    automatically whenever the TV transitions from OFF -> ON, without ever interrupting
    or resetting volume mid-movie.
    """

    def __init__(self) -> None:
        self.last_playing_tv: bool | None = None
        self.last_applied_ts: str | None = None
        self.trigger_count: int = 0

    def step(self, is_playing_tv: bool, apply_fn: Any) -> bool:
        if self.last_playing_tv is None:
            self.last_playing_tv = bool(is_playing_tv)
            return False
        fired = False
        if (not self.last_playing_tv) and bool(is_playing_tv):
            apply_fn()
            self.trigger_count += 1
            self.last_applied_ts = dt.datetime.now().strftime("%H:%M:%S")
            fired = True
        self.last_playing_tv = bool(is_playing_tv)
        return fired


async def run_tv_wake_watcher_loop(
    interval_sec: float = 10.0,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Background loop watching Sonos Arc Ultra TV state to auto-apply the 7-speaker default on TV wake."""
    from frame_art.acoustics import apply_theater_master_tune, get_dynamic_rsi
    from frame_art.sonos import discover_sonos_zones

    watcher = TvWakeCinemaWatcher()

    def _poll_and_maybe_apply() -> bool:
        zones = [z for z in discover_sonos_zones(timeout=1.5) if getattr(z, "is_visible", True)]
        arc = next((z for z in zones if z.player_name == "Family Room 2"), None)
        if arc is None:
            return False

        def _restore() -> None:
            apply_theater_master_tune()
            get_dynamic_rsi().reset()

        return watcher.step(bool(arc.is_playing_tv), _restore)

    log.info("Starting TV-wake Great Room cinema watcher (poll every %.0fs)", interval_sec)
    while True:
        try:
            fired = await asyncio.to_thread(_poll_and_maybe_apply)
            if fired:
                log.info("TV woke up -> auto-restored Front-Heavy 7-Speaker Theater Default")
        except Exception as exc:
            log.debug("TV-wake watcher poll skipped: %s", exc)

        if stop_event is not None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_sec)
                return
            except asyncio.TimeoutError:
                pass
        else:
            await asyncio.sleep(interval_sec)
