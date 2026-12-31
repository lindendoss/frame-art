"""Sonos whole-home Dolby Atmos optimizer & 1-click Full Home TV toggle for Samsung The Frame Pro (2026)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
from dataclasses import asdict, dataclass
from typing import Any

import soco
import soco.config

soco.config.REQUEST_TIMEOUT = 4.0

from frame_art.config import DATA_DIR, FrameConfig, ensure_dirs
from frame_art.tv import FrameTVController

log = logging.getLogger("frame_art.sonos")

SONOS_STATE_PATH = DATA_DIR / "sonos_toggle_state.json"


@dataclass
class SonosSpeakerInfo:
    room: str
    ip: str
    model: str
    uid: str
    volume: int
    muted: bool
    is_coordinator: bool
    coordinator_room: str
    group_members: list[str]
    transport_state: str
    is_playing_tv: bool
    is_soundbar: bool
    has_hdmi_earc: bool
    has_bluetooth: bool
    has_airplay2: bool
    has_line_in: bool
    bass: int | None = None
    treble: int | None = None
    loudness: bool | None = None
    audio_delay: int | None = None
    dialog_mode: bool | None = None
    night_mode: bool | None = None
    sub_bonded: bool = False


def _capabilities_for_model(model: str) -> dict[str, bool]:
    m = model.lower()
    is_arc = "arc" in m
    is_beam = "beam" in m
    is_era = "era 100" in m or "era 300" in m
    is_five = "five" in m
    is_move_roam = "move" in m or "roam" in m
    return {
        "has_hdmi_earc": is_arc or is_beam,
        "has_bluetooth": is_arc or is_era or is_move_roam,
        "has_airplay2": True,
        "has_line_in": is_five or is_era or "port" in m or "amp" in m,
    }


def _recommended_eq_for_model(model: str) -> dict[str, Any]:
    """Acoustic optimization targets tuned per Sonos speaker family for smooth, clear TV & Atmos audio."""
    m = model.lower()
    if "arc" in m or "beam" in m:
        return {
            "bass": 2,
            "treble": 1,
            "loudness": True,
            "audio_delay": 0,
            "night_mode": False,
            "dialog_level": 1,
            "sub_gain": 2,
            "surround_level": 1,
        }
    if "era 300" in m:
        return {"bass": 1, "treble": 1, "loudness": True}
    if "five" in m:
        return {"bass": 1, "treble": 1, "loudness": True}
    # Era 100 / Era 100 SL / One / Move
    return {"bass": 2, "treble": 1, "loudness": True}


def load_sonos_toggle_state() -> dict[str, Any]:
    ensure_dirs()
    if SONOS_STATE_PATH.exists():
        try:
            return json.loads(SONOS_STATE_PATH.read_text())
        except Exception:
            pass
    return {"full_home_tv_active": False, "saved_volumes": {}, "saved_groups": {}}


def save_sonos_toggle_state(state: dict[str, Any]) -> None:
    ensure_dirs()
    SONOS_STATE_PATH.write_text(json.dumps(state, indent=2) + "\n")


def discover_sonos_zones(timeout: float = 3.0) -> list[soco.SoCo]:
    """Return all visible Sonos room zones sorted by room name."""
    zones = soco.discover(timeout=timeout)
    if not zones:
        return []
    visible = [z for z in zones if getattr(z, "is_visible", True)]
    return sorted(visible or list(zones), key=lambda z: z.player_name.lower())


def get_sonos_topology(timeout: float = 3.0) -> list[SonosSpeakerInfo]:
    """Inspect all Sonos rooms on the LAN with EQ, capabilities, group membership, and TV state."""
    zones = discover_sonos_zones(timeout=timeout)
    results: list[SonosSpeakerInfo] = []
    for z in zones:
        try:
            info = z.get_speaker_info()
            model = info.get("model_name", "Sonos")
            caps = _capabilities_for_model(model)
            grp = z.group
            coord_name = grp.coordinator.player_name if grp and grp.coordinator else z.player_name
            members = sorted(m.player_name for m in grp.members) if grp else [z.player_name]
            tinfo = z.get_current_transport_info()
            state = tinfo.get("current_transport_state", "UNKNOWN")
            is_sb = bool(getattr(z, "is_soundbar", False) or caps["has_hdmi_earc"])
            audio_delay = None
            dialog_mode = None
            night_mode = None
            if is_sb:
                try:
                    audio_delay = int(z.audio_delay) if z.audio_delay is not None else None
                except Exception:
                    pass
                try:
                    dialog_mode = z.dialog_mode
                except Exception:
                    pass
                try:
                    night_mode = z.night_mode
                except Exception:
                    pass
            results.append(
                SonosSpeakerInfo(
                    room=z.player_name,
                    ip=z.ip_address,
                    model=model,
                    uid=z.uid,
                    volume=int(z.volume),
                    muted=bool(z.mute),
                    is_coordinator=bool(z.is_coordinator),
                    coordinator_room=coord_name,
                    group_members=members,
                    transport_state=state,
                    is_playing_tv=bool(z.is_playing_tv),
                    is_soundbar=is_sb,
                    bass=getattr(z, "bass", None),
                    treble=getattr(z, "treble", None),
                    loudness=getattr(z, "loudness", None),
                    audio_delay=audio_delay,
                    dialog_mode=dialog_mode,
                    night_mode=night_mode,
                    sub_bonded=getattr(z, "sub_enabled", None) is not None,
                    **caps,
                )
            )
        except Exception as exc:
            log.warning("Failed reading Sonos speaker %s: %s", z.ip_address, exc)
    return results


def resolve_preset_rooms(
    all_rooms: list[str],
    anchor_room: str,
    preset: str,
    custom_rooms: list[str] | None = None,
) -> list[str]:
    """Resolve a routing preset into target room names (excluding anchor)."""
    other = [r for r in all_rooms if r.lower() != anchor_room.lower()]
    p = preset.lower().strip()
    if p in ("arc_only", "solo", "anchor"):
        return []
    if p == "family_room":
        return [r for r in other if "family" in r.lower() or "den" in r.lower()]
    if p == "downstairs":
        keys = ("family", "den", "kitchen", "dining")
        return [r for r in other if any(k in r.lower() for k in keys)]
    if p == "whole_home":
        return other
    if p == "custom" and custom_rooms:
        wanted = {c.lower() for c in custom_rooms}
        return [r for r in other if r.lower() in wanted]
    return other


def _find_zone(zones: list[soco.SoCo], room_name: str) -> soco.SoCo:
    target = room_name.strip().lower()
    for z in zones:
        if z.player_name.lower() == target:
            return z
    for z in zones:
        if getattr(z, "is_soundbar", False):
            return z
    raise KeyError(f"Sonos room not found: {room_name}")


def optimize_sonos_atmos_sound(anchor_room: str = "Family Room 2") -> dict[str, Any]:
    """Optimize EQ, Loudness, Dolby Atmos settings, 0ms delay, and TV Autoplay across all Sonos speakers."""
    zones = discover_sonos_zones()
    if not zones:
        raise RuntimeError("No Sonos speakers found on the local network.")

    optimized: list[dict[str, Any]] = []
    warnings: list[str] = []

    def _tune(z: soco.SoCo) -> dict[str, Any]:
        info = z.get_speaker_info()
        model = info.get("model_name", "Sonos")
        rec = _recommended_eq_for_model(model)
        applied: dict[str, Any] = {}

        for attr in ("bass", "treble", "loudness"):
            if attr in rec:
                try:
                    setattr(z, attr, rec[attr])
                    applied[attr] = rec[attr]
                except Exception as exc:
                    applied[f"{attr}_err"] = str(exc)

        is_sb = bool(getattr(z, "is_soundbar", False) or "arc" in model.lower() or "beam" in model.lower())
        if is_sb:
            for attr in ("audio_delay", "night_mode"):
                if attr in rec:
                    try:
                        setattr(z, attr, rec[attr])
                        applied[attr] = rec[attr]
                    except Exception:
                        pass
            for eq_key, val_key in (
                ("DialogLevel", "dialog_level"),
                ("SubEnable", None),
                ("SubGain", "sub_gain"),
                ("SurroundEnable", None),
                ("SurroundLevel", "surround_level"),
            ):
                try:
                    val = 1 if val_key is None else rec[val_key]
                    z.renderingControl.SetEQ(
                        [("InstanceID", 0), ("EQType", eq_key), ("DesiredValue", val)]
                    )
                    applied[eq_key] = val
                except Exception:
                    pass
            # Enable smooth Sonos TV Autoplay + keep linked rooms glued cleanly to TV audio
            try:
                z.deviceProperties.SetAutoplayRoomUUID([("RoomUUID", z.uid), ("Source", "TV")])
                z.deviceProperties.SetAutoplayLinkedZones([("IncludeLinkedZones", 1), ("Source", "TV")])
                applied["tv_autoplay_linked_zones"] = True
            except Exception as exc:
                applied["tv_autoplay_err"] = str(exc)

        sub_bonded = getattr(z, "sub_enabled", None) is not None
        return {
            "room": z.player_name,
            "ip": z.ip_address,
            "model": model,
            "is_soundbar": is_sb,
            "sub_bonded": sub_bonded,
            "applied": applied,
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        optimized = list(ex.map(_tune, zones))

    # Check if Sub 4 is bonded to a non-soundbar room instead of the Arc Ultra
    arc_rec = next((o for o in optimized if o["room"].lower() == anchor_room.lower()), None)
    sub_holders = [o["room"] for o in optimized if o["sub_bonded"] and not o["is_soundbar"]]
    if arc_rec and not arc_rec["sub_bonded"] and sub_holders:
        warnings.append(
            f"Sub 4 is currently bonded to {', '.join(sub_holders)} instead of your Dolby Atmos "
            f"Sonos Arc Ultra ({arc_rec['room']}). Re-bond Sub 4 to '{arc_rec['room']}' in the Sonos app "
            f"for true 0ms Dolby Atmos bass!"
        )

    return {"optimized_count": len(optimized), "speakers": optimized, "warnings": warnings}


def route_tv_audio(
    anchor_room: str = "Family Room 2",
    preset: str = "whole_home",
    mode: str = "earc",
    custom_rooms: list[str] | None = None,
    ambient_volume: int | None = None,
) -> dict[str, Any]:
    """Route TV audio smoothly from anchor speaker (Arc Ultra / Bluetooth Sonos) to chosen rooms."""
    zones = discover_sonos_zones()
    if not zones:
        raise RuntimeError("No Sonos speakers discovered on the local network.")

    anchor = _find_zone(zones, anchor_room)
    all_names = [z.player_name for z in zones]
    join_names = resolve_preset_rooms(all_names, anchor.player_name, preset, custom_rooms)

    # Make anchor the single coordinator so audio fans out in 1 clean hop (prevents Wi-Fi echo/glitches)
    if not anchor.is_coordinator:
        anchor.unjoin()

    is_sb = bool(getattr(anchor, "is_soundbar", False))
    if is_sb:
        try:
            anchor.audio_delay = 0
        except Exception:
            pass
        try:
            anchor.deviceProperties.SetAutoplayLinkedZones([("IncludeLinkedZones", 1), ("Source", "TV")])
        except Exception:
            pass
        if mode.lower() == "earc":
            try:
                anchor.switch_to_tv()
            except Exception as exc:
                log.warning("switch_to_tv warning on %s: %s", anchor.player_name, exc)

    join_set = {n.lower() for n in join_names}
    joined: list[str] = []
    unjoined: list[str] = []

    def _apply_member(z: soco.SoCo) -> tuple[str, str]:
        if z.uid == anchor.uid:
            return ("anchor", z.player_name)
        if z.player_name.lower() in join_set:
            if not (z.group and z.group.coordinator.uid == anchor.uid):
                z.join(anchor)
            if ambient_volume is not None and z.volume < ambient_volume:
                z.volume = max(0, min(100, ambient_volume))
            return ("joined", z.player_name)
        if z.group and z.group.coordinator.uid == anchor.uid:
            z.unjoin()
            return ("unjoined", z.player_name)
        return ("unchanged", z.player_name)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for action, name in ex.map(_apply_member, zones):
            if action == "joined":
                joined.append(name)
            elif action == "unjoined":
                unjoined.append(name)

    return {
        "anchor": anchor.player_name,
        "anchor_ip": anchor.ip_address,
        "mode": mode,
        "preset": preset,
        "joined_rooms": sorted(joined),
        "unjoined_rooms": sorted(unjoined),
        "total_active_rooms": 1 + len(joined),
    }


def toggle_full_home_tv(
    cfg: FrameConfig,
    enable: bool | None = None,
    mode: str | None = None,
    ambient_volume: int = 18,
) -> dict[str, Any]:
    """Simple 1-click Full Home Streaming TV toggle.

    - ON:  Snapshots current volumes, switches Arc Ultra to TV input with 0ms delay & Autoplay Linked Zones,
           smoothly groups ALL 11 Sonos rooms (13 speakers), and lifts whisper-quiet rooms to smooth ambient level.
    - OFF: Smoothly ungroups all whole-home rooms from Arc Ultra and restores saved volumes.
    """
    state = load_sonos_toggle_state()
    currently_on = bool(state.get("full_home_tv_active", False))
    target_on = (not currently_on) if enable is None else bool(enable)
    audio_mode = mode or cfg.sonos_audio_mode

    if target_on:
        zones = discover_sonos_zones()
        saved_vols = {z.player_name: int(z.volume) for z in zones}
        res = route_tv_audio(
            anchor_room=cfg.sonos_anchor_room,
            preset="whole_home",
            mode=audio_mode,
            ambient_volume=ambient_volume,
        )
        state["full_home_tv_active"] = True
        state["saved_volumes"] = saved_vols
        state["mode"] = audio_mode
        save_sonos_toggle_state(state)
        return {"active": True, **res}

    # Turning OFF: restore solo Arc Ultra (0ms Atmos) and restore previous volumes
    undone = ungroup_sonos_rooms()
    saved_vols = state.get("saved_volumes") or {}
    if saved_vols:
        zones = discover_sonos_zones()
        for z in zones:
            if z.player_name in saved_vols:
                try:
                    z.volume = int(saved_vols[z.player_name])
                except Exception:
                    pass
    state["full_home_tv_active"] = False
    save_sonos_toggle_state(state)
    return {"active": False, "ungrouped_rooms": undone}


def ungroup_sonos_rooms(rooms: list[str] | None = None) -> list[str]:
    """Ungroup specified Sonos rooms (or all rooms if rooms is None) in parallel."""
    zones = discover_sonos_zones()
    wanted = {r.lower() for r in rooms} if rooms else None

    def _unjoin(z: soco.SoCo) -> str | None:
        if wanted is not None and z.player_name.lower() not in wanted:
            return None
        try:
            if z.group and len(z.group.members) > 1:
                z.unjoin()
                return z.player_name
        except Exception:
            pass
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        return sorted(r for r in ex.map(_unjoin, zones) if r)


def set_sonos_volume(level: int, room: str | None = None, all_rooms: bool = False) -> dict[str, int]:
    """Set volume (0–100) on a single Sonos room or across all rooms."""
    vol = max(0, min(100, int(level)))
    zones = discover_sonos_zones()
    updated: dict[str, int] = {}
    for z in zones:
        if all_rooms or (room and z.player_name.lower() == room.strip().lower()):
            z.volume = vol
            updated[z.player_name] = vol
    if not updated:
        raise KeyError(f"No Sonos room matched '{room}'")
    return updated


async def watch_tv_audio_sync(
    cfg: FrameConfig,
    poll_seconds: float = 5.0,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Automatically toggle Full Home TV Sonos audio on when The Frame exits Art Mode to TV Mode,
    and cleanly restore when The Frame returns to Art Mode or Standby.
    """
    ctrl = FrameTVController(cfg)
    last_watching: bool | None = None
    log.info("Starting Frame TV <-> Sonos auto-sync (anchor=%s)", cfg.sonos_anchor_room)
    while True:
        try:
            st = await ctrl.status()
            rest = st.get("rest") or {}
            power = str(rest.get("power_state", "")).lower()
            art_mode = st.get("art_mode")
            is_watching_tv = (power == "on") and (art_mode in ("off", False))

            if last_watching is not None and is_watching_tv != last_watching:
                res = await asyncio.to_thread(toggle_full_home_tv, cfg, is_watching_tv)
                log.info("Frame TV mode changed -> Sonos Full Home TV=%s (%s)", is_watching_tv, res)
            last_watching = is_watching_tv
        except Exception as exc:
            log.debug("TV/Sonos sync poll error: %s", exc)

        if stop_event:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=poll_seconds)
                return
            except asyncio.TimeoutError:
                continue
        else:
            await asyncio.sleep(poll_seconds)


def sonos_topology_as_dicts(timeout: float = 3.0) -> list[dict[str, Any]]:
    return [asdict(s) for s in get_sonos_topology(timeout=timeout)]


def wireless_zero_lag_guide(cfg: FrameConfig) -> str:
    return f"""
========================================================================
  DOLBY ATMOS + FULL-HOME WIRELESS TV: SAMSUNG FRAME -> SONOS MESH
========================================================================
Anchor Soundbar : {cfg.sonos_anchor_room} (Sonos Arc / Arc Ultra via HDMI eARC)
Audio Mode      : {cfg.sonos_audio_mode} | TV Preset: {cfg.sonos_tv_preset}

HOW TO GET TRUE, GLITCH-FREE DOLBY ATMOS WITH ZERO CABLES TO THE WALL:
  Important: Dolby Atmos CANNOT travel over Bluetooth or AirPlay 2 (both downmix TV to stereo).
  Because Samsung Frame Pro beams video wirelessly from its Wireless One Connect Box
  (up to 30 ft) to the wall-mounted screen:

  1. Place the Wireless One Connect Box near your Sonos soundbar ("{cfg.sonos_anchor_room}")
     and connect ONE HDMI 2.1 cable from One Connect HDMI eARC -> Sonos soundbar.
     -> Your Frame TV screen stays 100% WIRELESS on the wall!
     -> Your Sonos system receives uncompressed, 0ms-lag Dolby Atmos!

  2. On Samsung Frame TV: Settings -> Sound -> Expert Settings:
       HDMI-eARC Mode              : Auto
       Digital Output Audio Format : Pass-Through   (critical for raw Dolby Atmos + 0ms lag!)
       Dolby Atmos Compatibility   : ON
       Audio Delay                 : 0 ms

  3. In the Sonos App (2 taps — unlocks full wireless 0ms Dolby Atmos bass + surrounds):
       • Settings -> Office -> Remove Sub
       • Settings -> Family Room 2 (Arc Ultra) -> Add Sub -> select Sub 4
       • Optional: Bond a matching pair (e.g., 2x Era 100 SL or 2x Sonos Five or 2x Era 300)
         to "Family Room 2" as Rear Surrounds -> Sonos uses a dedicated 0ms 5GHz Atmos link!
       • Run Trueplay in the Sonos App once bonded.

  4. FULL HOME STREAMING TV (1-CLICK TOGGLE):
       • Click "Full Home TV: ON" in the Web UI (or run `uv run frame-art sonos toggle`).
       • Arc Ultra becomes the single Wi-Fi master coordinator with TV Autoplay Linked Zones ON
         and streams smoothly to all 13 Sonos speakers in every room with optimized EQ!
       • Click "Full Home TV: OFF" to cleanly ungroup back to solo 0ms Dolby Atmos & restore volumes!
""".strip()
