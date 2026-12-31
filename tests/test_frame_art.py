"""Deterministic tests for frame-art 4K rendering, catalog integrity, scheduler, and DNS spyware shield."""

from __future__ import annotations

import asyncio
import socket
import unittest
from PIL import Image
from dnslib import DNSRecord

from frame_art.catalog import IMPRESSIONIST_CATALOG, UHD_HEIGHT, UHD_WIDTH, render_uhd_canvas
from frame_art.config import FrameConfig
from frame_art.acoustics import AdaptiveCinemaTuner, DynamicSurroundRSI, analyze_room_recording, compute_eq_from_measurement, generate_ess_and_inverse
from frame_art.privacy import DnsShieldServer, SpywareFilter
from frame_art.scheduler import current_mood_for_hour
from frame_art.sonos import _capabilities_for_model, resolve_preset_rooms


class TestCatalogAndRenderer(unittest.TestCase):
    def test_catalog_integrity(self) -> None:
        self.assertGreaterEqual(len(IMPRESSIONIST_CATALOG), 25)
        slugs = [a.slug for a in IMPRESSIONIST_CATALOG]
        self.assertEqual(len(slugs), len(set(slugs)), "Duplicate slugs in catalog")
        for a in IMPRESSIONIST_CATALOG:
            self.assertGreaterEqual(a.native_width, UHD_WIDTH, f"{a.slug} native width < 4K")
            self.assertIn(a.mood, {"morning", "afternoon", "dusk"})
            self.assertTrue(a.source_url.startswith("https://api.nga.gov/iiif/"))

    def test_smart_framing_wide_uses_cover(self) -> None:
        wide = Image.new("RGB", (4000, 2400), (120, 140, 160))  # aspect 1.67
        out, eff = render_uhd_canvas(wide, mode="smart")
        self.assertEqual(eff, "cover")
        self.assertEqual(out.size, (UHD_WIDTH, UHD_HEIGHT))

    def test_smart_framing_4x3_uses_museum_matte(self) -> None:
        classic = Image.new("RGB", (4000, 3000), (30, 80, 120))  # aspect 1.33
        out, eff = render_uhd_canvas(classic, mode="smart", matte_color="#F3EFE6")
        self.assertEqual(eff, "matte")
        self.assertEqual(out.size, (UHD_WIDTH, UHD_HEIGHT))
        # Outer corner should be archival warm matte color
        self.assertEqual(out.getpixel((5, 5)), (243, 239, 230))
        # Center pixel should be the painting
        self.assertEqual(out.getpixel((UHD_WIDTH // 2, UHD_HEIGHT // 2)), (30, 80, 120))

    def test_vintage_parchment_symmetry_bevel_and_realism(self) -> None:
        import numpy as np

        sample = Image.new("RGB", (2400, 1600), (60, 110, 140))
        out, eff = render_uhd_canvas(sample, mode="parchment", margin_px=184, bevel_px=13, seed_key="test-parchment")
        self.assertEqual(eff, "parchment")
        self.assertEqual(out.size, (UHD_WIDTH, UHD_HEIGHT))
        arr = np.asarray(out, dtype=np.float32)

        # 1. Parchment border must have organic cotton-rag texture (not flat digital RGB)
        top_strip = arr[40:140, 400:1200]
        self.assertGreater(float(np.std(top_strip)), 2.0)
        # 2. Exact 4-side symmetry: all four inner corners at 184px must be artwork, while 170px is bevel/mat
        # Check warm parchment color at symmetric midpoints (92px from each of the 4 outer edges)
        for py, px in ((92, UHD_WIDTH // 2), (UHD_HEIGHT - 92, UHD_WIDTH // 2), (UHD_HEIGHT // 2, 92), (UHD_HEIGHT // 2, UHD_WIDTH - 92)):
            r, g, b = arr[py, px]
            self.assertGreater(r, b, "Vintage parchment must remain warm (R > B) on all 4 sides")
        # 3. 3D overhead bevel physics: bottom bevel catches light (brighter than shadowed top bevel)
        top_bevel_lum = float(arr[175, UHD_WIDTH // 2].mean())
        bot_bevel_lum = float(arr[UHD_HEIGHT - 176, UHD_WIDTH // 2].mean())
        self.assertGreater(bot_bevel_lum, top_bevel_lum + 15.0)
        # 4. Outer physical frame rabbet shadow: very top edge darker than middle of top parchment border
        self.assertLess(float(arr[2, UHD_WIDTH // 2].mean()), float(arr[92, UHD_WIDTH // 2].mean()) - 15.0)

    def test_mood_schedule(self) -> None:
        self.assertEqual(current_mood_for_hour(8), "morning")
        self.assertEqual(current_mood_for_hour(14), "afternoon")
        self.assertEqual(current_mood_for_hour(20), "dusk")
        self.assertEqual(current_mood_for_hour(2), "dusk")


class TestSpywareShield(unittest.TestCase):
    def test_domain_filtering(self) -> None:
        f = SpywareFilter(block_firmware_updates=False)
        # Must block ACR, telemetry, and Samsung ads (exact & subdomains)
        for bad in (
            "log-ingestion.samsungacr.com",
            "acr-us-prd.samsungcloud.tv",
            "ads.samsung.com",
            "events.samsungads.com",
            "osb-apps.samsungqbe.com",
            "smetrics.samsung.com",
            "sub.doubleclick.net",
        ):
            self.assertTrue(f.is_blocked(bad), f"Expected blocked: {bad}")

        # Must allow NTP time sync and normal streaming apps
        for good in (
            "time.samsungcloudsolution.com",
            "pool.ntp.org",
            "www.netflix.com",
            "youtube.com",
            "api.nga.gov",
            "otn.samsungcloudcdn.com",
        ):
            self.assertFalse(f.is_blocked(good), f"Expected allowed: {good}")

    def test_block_firmware_updates_flag(self) -> None:
        f = SpywareFilter(block_firmware_updates=True)
        self.assertTrue(f.is_blocked("otn.samsungcloudcdn.com"))

    def test_live_udp_dns_sinkhole(self) -> None:
        async def _run() -> None:
            cfg = FrameConfig(upstream_dns="1.1.1.1")
            # Bind to a free ephemeral UDP port on localhost
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            probe.close()

            srv = DnsShieldServer(cfg, bind_host="127.0.0.1", port=port)
            await srv.start()
            try:
                q = DNSRecord.question("log-ingestion.samsungacr.com", "A")
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.settimeout(2.0)
                sock.sendto(q.pack(), ("127.0.0.1", port))
                raw, _ = await asyncio.to_thread(sock.recvfrom, 2048)
                sock.close()
                ans = DNSRecord.parse(raw)
                self.assertEqual(len(ans.rr), 1)
                self.assertEqual(str(ans.rr[0].rdata), "0.0.0.0")
                self.assertEqual(srv.stats.blocked_queries, 1)
            finally:
                srv.stop()

        asyncio.run(_run())


class TestSonosWholeHome(unittest.TestCase):
    def test_capabilities_by_model(self) -> None:
        arc = _capabilities_for_model("Sonos Arc Ultra")
        self.assertTrue(arc["has_hdmi_earc"])
        self.assertTrue(arc["has_bluetooth"])
        self.assertTrue(arc["has_airplay2"])

        five = _capabilities_for_model("Sonos Five")
        self.assertFalse(five["has_hdmi_earc"])
        self.assertTrue(five["has_line_in"])
        self.assertTrue(five["has_airplay2"])

        era = _capabilities_for_model("Sonos Era 100 SL")
        self.assertTrue(era["has_bluetooth"])
        self.assertTrue(era["has_airplay2"])

    def test_preset_room_resolution(self) -> None:
        rooms = [
            "Bedroom", "Den", "Dining Room", "Family Room", "Family Room 2",
            "Family Room 3", "Family Room 4", "Family Room 5", "Family Room 7",
            "Kitchen", "Office",
        ]
        self.assertEqual(resolve_preset_rooms(rooms, "Family Room 2", "arc_only"), [])
        fam = resolve_preset_rooms(rooms, "Family Room 2", "family_room")
        self.assertIn("Family Room 7", fam)
        self.assertIn("Den", fam)
        self.assertNotIn("Bedroom", fam)
        whole = resolve_preset_rooms(rooms, "Family Room 2", "whole_home")
        self.assertEqual(len(whole), 10)
        self.assertNotIn("Family Room 2", whole)


class TestRoomAcousticsDSP(unittest.TestCase):
    def test_ess_deconvolution_detects_direct_and_echo(self) -> None:
        import numpy as np

        sweep, inv = generate_ess_and_inverse(sr=48000, duration=1.5)
        # Simulate direct path + 35ms wall reflection (0.35 amplitude) + tiny noise floor
        lead = np.zeros(12000, dtype=np.float32)
        tail = np.zeros(24000, dtype=np.float32)
        sig = np.concatenate([lead, sweep, tail])
        delay = int(0.035 * 48000)
        echoed = sig.copy()
        echoed[delay:] += 0.35 * sig[:-delay]
        rng = np.random.default_rng(42)
        echoed += rng.normal(0, 1e-4, size=len(echoed)).astype(np.float32)

        m = analyze_room_recording(echoed, inv, sr=48000)
        self.assertGreater(m["snr_db"], 25.0)
        self.assertIsNotNone(m["early_echo_ms"])
        self.assertAlmostEqual(m["early_echo_ms"], 35.0, delta=3.0)
        bass, treble, _ = compute_eq_from_measurement(m, "Sonos Arc Ultra")
        self.assertTrue(-5 <= bass <= 5)
        self.assertTrue(-4 <= treble <= 4)

    def test_wav_server_supports_head_and_range(self) -> None:
        import httpx
        from frame_art.acoustics import _start_temp_wav_server, build_sweep_wav_bytes

        sweep, _ = generate_ess_and_inverse(sr=48000, duration=0.5)
        wav = build_sweep_wav_bytes(sweep, sr=48000)
        srv, url = _start_temp_wav_server(wav)
        try:
            r_head = httpx.head(url, timeout=3.0)
            self.assertEqual(r_head.status_code, 200)
            self.assertEqual(r_head.headers.get("accept-ranges"), "bytes")
            self.assertEqual(int(r_head.headers["content-length"]), len(wav))

            r_rng = httpx.get(url, headers={"Range": "bytes=0-1023"}, timeout=3.0)
            self.assertEqual(r_rng.status_code, 206)
            self.assertEqual(len(r_rng.content), 1024)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_adaptive_tuner_closed_loop_behavior(self) -> None:
        tuner = AdaptiveCinemaTuner(alpha=0.5, min_adjust_interval_sec=0.0)
        # Quiet pause must be skipped
        r0 = tuner.compute_step(
            {"sub_lfe_30_80": 0.0, "mud_160_350": 0.0, "dialogue_clarity_1200_4000": 0.0, "sibilance_4000_8000": -20.0},
            rms_dbfs=-75.0,
        )
        self.assertTrue(r0["skipped"])
        # Boomy, muffled movie audio -> should nudge bass down and treble up on tick 2
        boomy = {"sub_lfe_30_80": 32.0, "mud_160_350": 22.0, "dialogue_clarity_1200_4000": -10.0, "sibilance_4000_8000": -24.0}
        tuner.compute_step(boomy, rms_dbfs=-45.0)
        r2 = tuner.compute_step(boomy, rms_dbfs=-45.0)
        self.assertEqual(r2["deltas"].get("bass"), -1)
        self.assertEqual(r2["deltas"].get("sub_gain"), -1)
        self.assertEqual(r2["deltas"].get("treble"), 1)

    def test_rotation_never_interrupts_active_movie(self) -> None:
        from unittest.mock import AsyncMock, MagicMock, patch
        from frame_art.scheduler import rotate_if_in_art_mode

        fake_tv = MagicMock()
        fake_tv.get_artmode = AsyncMock(return_value="off")

        class _Ctx:
            async def __aenter__(self): return fake_tv
            async def __aexit__(self, *a): return False

        with patch("frame_art.scheduler.FrameTVController") as mock_cls:
            inst = mock_cls.return_value
            inst.has_token.return_value = True
            inst.art_session.return_value = _Ctx()
            res = asyncio.run(rotate_if_in_art_mode(FrameConfig()))
            self.assertIsNone(res)

    def test_dynamic_surround_rsi_scene_steering_and_dynamic_volume(self) -> None:
        eng = DynamicSurroundRSI()
        eng.reset(intensity="cinema", dynamic_vol=True)
        base = {"Family Room": 46, "Family Room 6": 30, "Family Room 3": 18, "Family Room 2": 20}

        # 1. Dialogue scene -> lifts Front Fives under TV, ducks Era 300s & behind-couch Arc Ultra (without silencing)
        dlg = {"sub_lfe_30_80": 8.0, "punch_80_160": 10.0, "mud_160_350": 12.0, "dialogue_body_350_1200": 9.0, "dialogue_clarity_1200_4000": -2.0, "sibilance_4000_8000": -18.0}
        r_dlg = eng.compute_dynamic_targets(base, dlg, rms_dbfs=-55.0, crest_db=18.0)
        self.assertEqual(r_dlg["scene"], "DIALOGUE")
        self.assertGreater(r_dlg["target_vols"]["Family Room"], base["Family Room"])
        self.assertLess(r_dlg["target_vols"]["Family Room 2"], base["Family Room 2"])
        self.assertGreaterEqual(r_dlg["target_vols"]["Family Room 2"], 14)

        # 2. Big Action / LFE scene -> swells Mid-Front Era 300 and Rear Arc Ultra while Front Fives stay dominant
        act = {"sub_lfe_30_80": 30.0, "punch_80_160": 26.0, "mud_160_350": 16.0, "dialogue_body_350_1200": 5.0, "dialogue_clarity_1200_4000": -5.0, "sibilance_4000_8000": -17.0}
        r_act = eng.compute_dynamic_targets(base, act, rms_dbfs=-54.0, crest_db=19.0)
        self.assertEqual(r_act["scene"], "ACTION_LFE")
        self.assertGreater(r_act["target_vols"]["Family Room 6"], base["Family Room 6"])
        self.assertGreater(r_act["target_vols"]["Family Room 3"], base["Family Room 3"])

    def test_unified_greatroom_default_groups_all_7_speakers(self) -> None:
        from unittest.mock import MagicMock, patch
        from frame_art.acoustics import apply_theater_master_tune

        def _make_zone(name: str, uid: str, *, has_sub: bool = False, coord: object | None = None):
            z = MagicMock()
            z.player_name = name
            z.uid = uid
            z.is_visible = True
            z.is_coordinator = True
            z.has_subwoofer = has_sub
            z.has_satellites = False
            z.is_playing_tv = True
            z.group = MagicMock()
            z.group.coordinator = coord or z
            z.group.members = [z]
            return z

        arc = _make_zone("Family Room 2", "RINCON_ARC")
        front = _make_zone("Family Room", "RINCON_FRONT", has_sub=True)
        era = _make_zone("Family Room 6", "RINCON_ERA")
        side = _make_zone("Family Room 3", "RINCON_SIDE")
        kitchen = _make_zone("Kitchen", "RINCON_KIT", coord=arc)

        def _join_arc(z):
            def _do(target):
                z.group.coordinator = target
                if z not in target.group.members:
                    target.group.members.append(z)
            return _do

        front.join.side_effect = _join_arc(front)
        era.join.side_effect = _join_arc(era)
        side.join.side_effect = _join_arc(side)

        with patch("frame_art.acoustics.discover_sonos_zones", return_value=[arc, front, era, side, kitchen]), \
             patch("frame_art.acoustics.time.sleep"):
            res = apply_theater_master_tune()

        self.assertEqual(res["mode"], "front_heavy_7spk_theater_default")
        self.assertEqual(res["verified_group"], ["Family Room", "Family Room 2", "Family Room 3", "Family Room 6"])
        self.assertEqual(front.volume, 36)
        self.assertEqual(era.volume, 24)
        self.assertEqual(arc.volume, 12)
        self.assertEqual(side.volume, 12)
        self.assertEqual(arc.treble, -4)
        kitchen.unjoin.assert_called_once()

    def test_tv_wake_watcher_triggers_only_on_off_to_on_edge(self) -> None:
        from frame_art.scheduler import TvWakeCinemaWatcher

        w = TvWakeCinemaWatcher()
        calls = 0

        def _apply() -> None:
            nonlocal calls
            calls += 1

        # Startup mid-movie must NEVER jolt/reset active playback
        self.assertFalse(w.step(True, _apply))
        self.assertEqual(calls, 0)
        # Staying ON must not re-fire
        self.assertFalse(w.step(True, _apply))
        self.assertEqual(calls, 0)
        # Going OFF records idle state
        self.assertFalse(w.step(False, _apply))
        self.assertEqual(calls, 0)
        # Genuine OFF -> ON transition triggers exactly once
        self.assertTrue(w.step(True, _apply))
        self.assertEqual(calls, 1)
        # Staying ON after wake does not re-fire
        self.assertFalse(w.step(True, _apply))
        self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
