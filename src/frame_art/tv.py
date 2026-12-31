"""Async controller for Samsung The Frame TV (2022–2026 Art API + Remote)."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from samsungframetv.async_art import SamsungTVAsyncArt
from samsungframetv.async_remote import SamsungTVWSAsyncRemote

from frame_art.config import FrameConfig, STATE_PATH, ensure_dirs, fetch_tv_rest_info


class FrameTVController:
    """High-level wrapper around SamsungTVAsyncArt with persistent upload mapping."""

    def __init__(self, cfg: FrameConfig):
        self.cfg = cfg

    def _make_art(self, timeout: float = 15.0) -> SamsungTVAsyncArt:
        ensure_dirs()
        return SamsungTVAsyncArt(
            host=self.cfg.tv_ip,
            port=self.cfg.tv_port,
            token_file=self.cfg.token_file,
            timeout=timeout,
            name=self.cfg.client_name,
        )

    def _make_remote(self, timeout: float = 10.0) -> SamsungTVWSAsyncRemote:
        ensure_dirs()
        return SamsungTVWSAsyncRemote(
            host=self.cfg.tv_ip,
            port=self.cfg.tv_port,
            token_file=self.cfg.token_file,
            timeout=timeout,
            name=self.cfg.client_name,
        )

    def has_token(self) -> bool:
        p = Path(self.cfg.token_file)
        return p.exists() and bool(p.read_text().strip())

    def load_state(self) -> dict[str, Any]:
        ensure_dirs()
        if STATE_PATH.exists():
            return json.loads(STATE_PATH.read_text())
        return {"uploads": {}, "current_slug": None, "current_content_id": None}

    def save_state(self, state: dict[str, Any]) -> None:
        ensure_dirs()
        STATE_PATH.write_text(json.dumps(state, indent=2) + "\n")

    @asynccontextmanager
    async def art_session(self, timeout: float = 20.0) -> AsyncIterator[SamsungTVAsyncArt]:
        tv: SamsungTVAsyncArt | None = None
        last_err: Exception | None = None
        for attempt in range(4):
            tv = self._make_art(timeout=timeout)
            try:
                await tv.start_listening()
                last_err = None
                break
            except Exception as exc:
                last_err = exc
                await tv.close()
                tv = None
                await asyncio.sleep(0.6 * (attempt + 1))
        if last_err or tv is None:
            raise last_err or RuntimeError("Failed to open Frame TV art session")
        try:
            yield tv
        finally:
            await tv.close()

    async def pair(self, timeout: float = 60.0, force: bool = False) -> str | None:
        """Initiate pairing on port 8002 (triggers the on-screen 'Allow' prompt on the TV)."""
        tv = self._make_art(timeout=timeout)
        try:
            token = await tv.pair(timeout=timeout, force=force)
            return token
        finally:
            await tv.close()

    async def status(self) -> dict[str, Any]:
        """Return combined REST device info + Art Mode live state (if paired)."""
        rest = await asyncio.to_thread(fetch_tv_rest_info, self.cfg.tv_ip)
        out: dict[str, Any] = {
            "rest": rest,
            "paired": self.has_token(),
            "art_mode": None,
            "api_version": None,
            "current_art": None,
            "brightness": None,
            "memory": None,
            "my_photos_count": None,
        }
        if not rest or not self.has_token():
            return out

        async with self.art_session() as tv:
            for key, coro in (
                ("art_mode", tv.get_artmode()),
                ("api_version", tv.get_api_version()),
                ("current_art", tv.get_current()),
                ("brightness", tv.get_brightness()),
                ("memory", tv.get_myphoto_available_memory()),
                ("available", tv.available(category="MY-C0002")),
            ):
                try:
                    val = await coro
                    if key == "available":
                        out["my_photos_count"] = len(val) if isinstance(val, list) else None
                    else:
                        out[key] = val
                except Exception as exc:
                    out[f"{key}_error"] = str(exc)
        return out

    async def upload_and_show(
        self,
        slug: str,
        image_path: str | Path,
        matte: str | None = None,
        show: bool = True,
        enter_art_mode: bool = True,
    ) -> str:
        """Upload a 4K JPEG (or reuse existing TV content_id) and display it in Art Mode."""
        matte_id = matte if matte is not None else self.cfg.matte
        state = self.load_state()
        uploads: dict[str, str] = state.setdefault("uploads", {})

        async with self.art_session(timeout=45.0) as tv:
            # Verify whether previously uploaded content_id is still present on the TV
            existing_id = uploads.get(slug)
            if existing_id:
                try:
                    avail = await tv.available(category="MY-C0002")
                    avail_ids = {item.get("content_id") for item in (avail or []) if isinstance(item, dict)}
                    if existing_id not in avail_ids:
                        existing_id = None
                except Exception:
                    existing_id = None

            if not existing_id:
                # Prune oldest uploaded items if exceeding max_tv_uploads
                if len(uploads) >= self.cfg.max_tv_uploads:
                    to_prune = list(uploads.items())[: max(1, len(uploads) - self.cfg.max_tv_uploads + 1)]
                    prune_ids = [cid for s, cid in to_prune if s != state.get("current_slug")]
                    if prune_ids:
                        try:
                            await tv.delete_list(prune_ids)
                            for s, cid in to_prune:
                                if cid in prune_ids:
                                    uploads.pop(s, None)
                        except Exception:
                            pass

                existing_id = await tv.upload(
                    str(image_path),
                    matte=matte_id,
                    portrait_matte=matte_id,
                    file_type="JPEG",
                    timeout=45,
                )
                if not existing_id:
                    raise RuntimeError(f"TV returned empty content_id uploading {image_path}")
                uploads[slug] = existing_id

            if show:
                await tv.select_image(existing_id, category="MY-C0002", show=True)
                if matte_id:
                    try:
                        await tv.change_matte(existing_id, matte_id=matte_id)
                    except Exception:
                        pass
                if enter_art_mode:
                    try:
                        await tv.set_artmode(True)
                    except Exception:
                        pass
                state["current_slug"] = slug
                state["current_content_id"] = existing_id

        self.save_state(state)
        return existing_id

    async def set_art_mode(self, enabled: bool) -> bool:
        async with self.art_session() as tv:
            return await tv.set_artmode(enabled)

    async def set_brightness(self, level: int) -> Any:
        clamped = max(0, min(10, int(level)))
        async with self.art_session() as tv:
            return await tv.set_brightness(clamped)

    async def set_matte(self, matte_id: str) -> Any:
        state = self.load_state()
        cid = state.get("current_content_id")
        async with self.art_session() as tv:
            if not cid:
                cur = await tv.get_current()
                cid = cur.get("content_id") if isinstance(cur, dict) else None
            if not cid:
                raise RuntimeError("No active artwork content_id found on TV")
            return await tv.change_matte(cid, matte_id=matte_id)

    async def list_mattes(self) -> Any:
        async with self.art_session() as tv:
            return await tv.get_matte_list()

    async def open_settings_menu(self) -> None:
        """Send KEY_MENU via paired remote channel to jump directly to TV Settings."""
        remote = self._make_remote()
        try:
            await remote.start_listening()
            await remote.send_key("KEY_MENU")
        finally:
            await remote.close()
