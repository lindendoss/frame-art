"""Command-line interface for frame-art (Samsung The Frame 4K Art Mode & Privacy Shield)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from frame_art.acoustics import build_and_apply_greatroom_cinema_tune, calibrate_greatroom, load_spatial_map
from frame_art.catalog import fetch_catalog, load_manifest
from frame_art.config import discover_samsung_tvs, get_local_lan_ip, load_config, save_config
from frame_art.privacy import DnsShieldServer, SpywareFilter, privacy_lockdown_guide
from frame_art.scheduler import run_rotation_loop, show_artwork_by_slug, show_next_artwork
from frame_art.sonos import (
    optimize_sonos_atmos_sound,
    route_tv_audio,
    set_sonos_volume,
    sonos_topology_as_dicts,
    toggle_full_home_tv,
    ungroup_sonos_rooms,
    watch_tv_audio_sync,
    wireless_zero_lag_guide,
)
from frame_art.tv import FrameTVController
from frame_art.web import run_web_server


def _cmd_discover(args: argparse.Namespace) -> int:
    cfg = load_config()
    tvs = discover_samsung_tvs(timeout=args.timeout)
    if not tvs:
        print("No Samsung TVs responded to SSDP discovery on the LAN.")
        return 1
    for tv in tvs:
        flag = " [FRAME TV]" if tv["frame_support"] else ""
        print(
            f"Found: {tv['name']} ({tv['model']}) @ {tv['ip']} "
            f"MAC={tv['mac']} Res={tv['resolution']} Power={tv['power_state']}{flag}"
        )
    frame = next((t for t in tvs if t["frame_support"]), tvs[0])
    cfg.tv_ip = frame["ip"]
    cfg.tv_mac = frame["mac"]
    cfg.tv_model = frame["model"]
    cfg.tv_name = frame["name"]
    save_config(cfg)
    print(f"Saved {cfg.tv_name} ({cfg.tv_ip}) to data/config.json")
    return 0


async def _cmd_pair(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.ip:
        cfg.tv_ip = args.ip
        save_config(cfg)
    ctrl = FrameTVController(cfg)
    print(f"Connecting to {cfg.tv_name} ({cfg.tv_ip}:{cfg.tv_port})...")
    print(">>> Look at your TV screen and press 'Allow' with the Samsung remote! <<<")
    token = await ctrl.pair(timeout=args.timeout, force=args.force)
    if token:
        print(f"Paired successfully! Token saved to {cfg.token_file}")
        return 0
    print("Pairing did not return a token. Ensure the TV is powered on and press Allow.")
    return 1


async def _cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config()
    ctrl = FrameTVController(cfg)
    info = await ctrl.status()
    print(json.dumps(info, indent=2, default=str))
    return 0


def _cmd_fetch(args: argparse.Namespace) -> int:
    cfg = load_config()
    mode = args.mode or cfg.framing_mode

    def _cb(idx: int, total: int, spec, status: str) -> None:
        print(f"[{idx:02d}/{total:02d}] {spec.artist} — {spec.title} ({spec.native_width}x{spec.native_height}): {status}")

    items = fetch_catalog(
        limit=args.limit,
        framing_mode=mode,
        matte_color=cfg.matte_color,
        force=args.force,
        progress_cb=_cb,
    )
    print(f"\nReady: {len(items)} UHD 4K (3840x2160) paintings in gallery/")
    return 0


def _cmd_list(_args: argparse.Namespace) -> int:
    items = load_manifest().get("items", [])
    if not items:
        print("Gallery is empty. Run `uv run frame-art fetch` first.")
        return 0
    for idx, it in enumerate(items, start=1):
        mb = it.get("bytes", 0) / (1024 * 1024)
        print(
            f"{idx:2d}. {it['slug']:44s} | {it['artist']:18s} | {it['title'][:36]:36s} "
            f"| {it['mood']:9s} | {it['framing']:5s} | {mb:.1f} MB"
        )
    return 0


async def _cmd_show(args: argparse.Namespace) -> int:
    cfg = load_config()
    res = await show_artwork_by_slug(cfg, args.slug, matte=args.matte)
    print(f"Displayed '{res['title']}' by {res['artist']} (content_id={res['content_id']})")
    return 0


async def _cmd_next(args: argparse.Namespace) -> int:
    cfg = load_config()
    res = await show_next_artwork(cfg, mood=args.mood, matte=args.matte)
    print(f"Displayed '{res['title']}' by {res['artist']} (content_id={res['content_id']})")
    return 0


async def _cmd_artmode(args: argparse.Namespace) -> int:
    cfg = load_config()
    ctrl = FrameTVController(cfg)
    enabled = args.state.lower() in ("on", "true", "1")
    ok = await ctrl.set_art_mode(enabled)
    print(f"Art Mode -> {'ON' if enabled else 'OFF'} (ack={ok})")
    return 0


async def _cmd_brightness(args: argparse.Namespace) -> int:
    cfg = load_config()
    ctrl = FrameTVController(cfg)
    await ctrl.set_brightness(args.level)
    print(f"Art Mode brightness -> {args.level}/10")
    return 0


async def _cmd_rotate(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cfg = load_config()
    await run_rotation_loop(cfg, interval_minutes=args.minutes, use_mood=not args.no_mood)
    return 0


async def _cmd_dns_shield(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.upstream:
        cfg.upstream_dns = args.upstream
    if args.block_updates:
        cfg.block_firmware_updates = True
    port = args.port
    server = DnsShieldServer(cfg, bind_host=args.bind, port=port)
    await server.start()
    lan_ip = get_local_lan_ip()
    print(f"Samsung Spyware DNS Shield active on {args.bind}:{port} (upstream={cfg.upstream_dns})")
    print(f"Blocking {len(server.filter.blocked_suffixes)} Samsung ACR / telemetry / ad domain rules.")
    print(f"Point your Frame TV ({cfg.tv_ip}) DNS setting to: {lan_ip}")
    print("Press Ctrl+C to stop.\n")
    last_count = 0
    try:
        while True:
            await asyncio.sleep(1.0)
            if server.stats.total_queries != last_count:
                last_count = server.stats.total_queries
                ev = server.stats.recent_events[0]
                print(f"[{ev['ts']}] {ev['action']:7s} {ev['client']:15s} {ev['qtype']:5s} {ev['domain']}")
    except (KeyboardInterrupt, asyncio.CancelledError):
        server.stop()
    return 0


async def _cmd_privacy(args: argparse.Namespace) -> int:
    cfg = load_config()
    print(privacy_lockdown_guide(cfg))
    if args.export_blocklist:
        f = SpywareFilter(block_firmware_updates=args.block_updates)
        out = Path(args.export_blocklist)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(f.export_hosts())
        print(f"\nExported {len(f.blocked_suffixes)} spyware blocklist entries to {out}")
    if args.open_tv_settings:
        ctrl = FrameTVController(cfg)
        await ctrl.open_settings_menu()
        print("Sent Settings menu key to The Frame TV.")
    return 0


async def _cmd_sonos(args: argparse.Namespace) -> int:
    cfg = load_config()
    action = args.sonos_cmd
    if action == "status":
        speakers = sonos_topology_as_dicts()
        print(f"Discovered {len(speakers)} Sonos rooms on LAN:")
        for s in speakers:
            caps = [
                k for k, v in (
                    ("eARC", s["has_hdmi_earc"]),
                    ("BT", s["has_bluetooth"]),
                    ("AirPlay2", s["has_airplay2"]),
                    ("LineIn", s["has_line_in"]),
                ) if v
            ]
            print(
                f"  {s['room']:16s} | {s['ip']:13s} | {s['model']:18s} | vol={s['volume']:3d}% "
                f"| grp={s['coordinator_room']:15s}({len(s['group_members']):2d}) | {','.join(caps)}"
            )
        return 0
    if action == "toggle":
        en = None if args.state == "toggle" else (args.state == "on")
        res = toggle_full_home_tv(cfg, enable=en, mode=args.mode, ambient_volume=args.ambient_volume)
        print(json.dumps(res, indent=2))
        return 0
    if action == "calibrate":
        def _cb(idx: int, total: int, room: str, model: str, msg: str) -> None:
            print(f"[{idx}/{total}] {room} ({model}): {msg}", flush=True)

        report = calibrate_greatroom(
            rooms=args.rooms,
            mic_name=args.mic,
            test_volume=args.volume,
            apply_changes=not args.dry_run,
            progress_cb=_cb,
        )
        print("\n=== GREAT ROOM ACOUSTIC CALIBRATION REPORT ===")
        print(json.dumps(report, indent=2))
        return 0
    if action == "cinema":
        tune = build_and_apply_greatroom_cinema_tune(anchor_volume=args.volume, group_great_room=not args.solo)
        print(json.dumps(tune, indent=2))
        return 0
    if action == "map":
        print(json.dumps(load_spatial_map(), indent=2))
        return 0
    if action == "optimize":
        res = optimize_sonos_atmos_sound(anchor_room=args.anchor or cfg.sonos_anchor_room)
        print(json.dumps(res, indent=2))
        return 0
    if action == "route":
        res = route_tv_audio(
            anchor_room=args.anchor or cfg.sonos_anchor_room,
            preset=args.preset,
            mode=args.mode,
            custom_rooms=args.rooms,
        )
        print(json.dumps(res, indent=2))
        return 0
    if action == "ungroup":
        done = ungroup_sonos_rooms()
        print(f"Ungrouped {len(done)} Sonos rooms: {', '.join(done) if done else '(already ungrouped)'}")
        return 0
    if action == "volume":
        updated = set_sonos_volume(args.level, room=args.room, all_rooms=args.all)
        print(json.dumps(updated, indent=2))
        return 0
    if action == "sync":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        if args.anchor:
            cfg.sonos_anchor_room = args.anchor
        if args.preset:
            cfg.sonos_tv_preset = args.preset
        if args.mode:
            cfg.sonos_audio_mode = args.mode
        await watch_tv_audio_sync(cfg)
        return 0
    if action == "guide":
        print(wireless_zero_lag_guide(cfg))
        return 0
    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="frame-art", description="Samsung The Frame 4K Art Mode & Privacy Shield")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("discover", help="Discover Samsung Frame TV on the local network")
    s.add_argument("--timeout", type=float, default=2.5)

    s = sub.add_parser("pair", help="Pair with Samsung Frame TV (requires pressing Allow on TV)")
    s.add_argument("--ip", help="Override TV IP address")
    s.add_argument("--timeout", type=float, default=60.0)
    s.add_argument("--force", action="store_true")

    sub.add_parser("status", help="Inspect TV device info & live Art Mode state")

    s = sub.add_parser("fetch", help="Download & render UHD 4K Impressionist museum scans")
    s.add_argument("--limit", type=int, help="Download only first N paintings")
    s.add_argument("--mode", choices=["smart", "cover", "matte"], help="Framing mode")
    s.add_argument("--force", action="store_true", help="Re-download and re-render existing items")

    sub.add_parser("list", help="List local UHD 4K gallery paintings")

    s = sub.add_parser("show", help="Upload & display a painting by slug in Art Mode")
    s.add_argument("slug")
    s.add_argument("--matte", help="Samsung Frame matte ID (default: none)")

    s = sub.add_parser("next", help="Advance to the next 4K Impressionist painting")
    s.add_argument("--mood", choices=["morning", "afternoon", "dusk", "any"])
    s.add_argument("--matte")

    s = sub.add_parser("artmode", help="Toggle Art Mode on or off")
    s.add_argument("state", choices=["on", "off"])

    s = sub.add_parser("brightness", help="Set Art Mode brightness (1–10)")
    s.add_argument("level", type=int)

    s = sub.add_parser("rotate", help="Run custom coded Art Mode rotation loop")
    s.add_argument("--minutes", type=int, default=30)
    s.add_argument("--no-mood", action="store_true", help="Disable time-of-day mood selection")

    s = sub.add_parser("web", help="Start local 4K Art Gallery & Privacy Shield web UI")
    s.add_argument("--port", type=int, default=8790)
    s.add_argument("--rotate", action="store_true", help="Also run auto-rotation in background")
    s.add_argument("--sonos-sync", action="store_true", help="Also auto-route Sonos whole-home TV audio")

    s = sub.add_parser("sonos", help="Control & route Samsung Frame TV audio to your Sonos whole-home system")
    ss = s.add_subparsers(dest="sonos_cmd", required=True)
    ss.add_parser("status", help="List all Sonos speakers, models, groups, and wireless capabilities")
    st = ss.add_parser("toggle", help="1-click Full Home Streaming TV toggle (on/off/toggle)")
    st.add_argument("state", nargs="?", choices=["toggle", "on", "off"], default="toggle")
    st.add_argument("--mode", choices=["earc", "bluetooth"])
    st.add_argument("--ambient-volume", type=int, default=18)
    so = ss.add_parser("optimize", help="Optimize Dolby Atmos, 0ms delay, TV Autoplay, and EQ across all speakers")
    so.add_argument("--anchor", help="Anchor Sonos soundbar room (default: Family Room 2)")
    sci = ss.add_parser("cinema", help="Apply saved Great Room spatial cinema tune (excludes out-of-room speakers)")
    sci.add_argument("--volume", type=int, default=34, help="Front Arc Ultra volume (default: 34)")
    sci.add_argument("--solo", action="store_true", help="Apply EQ without grouping secondary speakers")
    ss.add_parser("map", help="Show saved Great Room physical speaker spatial map")
    sc = ss.add_parser("calibrate", help="Play live sine sweeps, listen to room echoes/EQ via mic, and optimize Great Room")
    sc.add_argument("--mic", help="Microphone name substring (e.g. 'Lindenphone' or 'U3224KB')")
    sc.add_argument("--rooms", nargs="*", help="Specific Sonos rooms to calibrate (default: all Family Room speakers)")
    sc.add_argument("--volume", type=int, default=34, help="Sweep test volume (default: 34)")
    sc.add_argument("--dry-run", action="store_true", help="Measure only without applying EQ changes")
    sr = ss.add_parser("route", help="Route TV audio from anchor speaker to Sonos rooms")
    sr.add_argument("--preset", choices=["arc_only", "family_room", "downstairs", "whole_home", "custom"], default="whole_home")
    sr.add_argument("--anchor", help="Anchor Sonos room (default: Family Room 2 / Arc Ultra)")
    sr.add_argument("--mode", choices=["earc", "bluetooth"], default="earc")
    sr.add_argument("--rooms", nargs="*", help="Custom room list when --preset custom")
    ss.add_parser("ungroup", help="Ungroup all Sonos speakers (exit whole-home TV mode)")
    sv = ss.add_parser("volume", help="Set volume on a Sonos room or all rooms")
    sv.add_argument("level", type=int)
    sv.add_argument("--room", help="Target Sonos room name")
    sv.add_argument("--all", action="store_true", help="Apply volume to all Sonos rooms")
    sy = ss.add_parser("sync", help="Auto-group Sonos on TV Mode and ungroup on Art Mode")
    sy.add_argument("--preset", choices=["arc_only", "family_room", "downstairs", "whole_home"])
    sy.add_argument("--anchor")
    sy.add_argument("--mode", choices=["earc", "bluetooth"])
    ss.add_parser("guide", help="Show zero-lag wireless Frame Pro -> Sonos architecture guide")

    s = sub.add_parser("dns-shield", help="Run local Samsung Spyware/ACR DNS sinkhole server")
    s.add_argument("--bind", default="0.0.0.0")
    s.add_argument("--port", type=int, default=53)
    s.add_argument("--upstream", default="1.1.1.1")
    s.add_argument("--block-updates", action="store_true")

    s = sub.add_parser("privacy", help="Show Samsung TV anti-spyware lockdown guide & export blocklist")
    s.add_argument("--export-blocklist", help="Write hosts-format blocklist to path")
    s.add_argument("--block-updates", action="store_true")
    s.add_argument("--open-tv-settings", action="store_true", help="Send KEY_MENU to TV via paired remote")

    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.cmd
    if cmd == "discover":
        rc = _cmd_discover(args)
    elif cmd == "fetch":
        rc = _cmd_fetch(args)
    elif cmd == "list":
        rc = _cmd_list(args)
    elif cmd == "web":
        run_web_server(
            load_config(),
            port=args.port,
            enable_rotation=args.rotate,
            enable_sonos_sync=args.sonos_sync,
        )
        rc = 0
    elif cmd == "sonos":
        rc = asyncio.run(_cmd_sonos(args))
    elif cmd == "pair":
        rc = asyncio.run(_cmd_pair(args))
    elif cmd == "status":
        rc = asyncio.run(_cmd_status(args))
    elif cmd == "show":
        rc = asyncio.run(_cmd_show(args))
    elif cmd == "next":
        rc = asyncio.run(_cmd_next(args))
    elif cmd == "artmode":
        rc = asyncio.run(_cmd_artmode(args))
    elif cmd == "brightness":
        rc = asyncio.run(_cmd_brightness(args))
    elif cmd == "rotate":
        rc = asyncio.run(_cmd_rotate(args))
    elif cmd == "dns-shield":
        rc = asyncio.run(_cmd_dns_shield(args))
    elif cmd == "privacy":
        rc = asyncio.run(_cmd_privacy(args))
    else:
        parser.print_help()
        rc = 1
    sys.exit(rc)


if __name__ == "__main__":
    main()
