"""Live Room Acoustics, Spatial Speaker Mapping & Great Room Cinema Tuner for Sonos.

Plays representative TV-style dialogue + cinematic soundscape + embedded Farina
exponential sine sweep over LAN HTTP to ALL Sonos speakers on the network while
recording from the user's iPhone on the couch over local HTTPS Wi-Fi.

Identifies which speakers are physically in the Great Room, records their exact
couch-relative location (Front/Rear/Side/Behind-TV/Other Room), measures RT60,
C50 vocal clarity, early reflections, behind-TV acoustic occlusion, and relative
SPL, and generates & applies a tailored Dolby Atmos / Spatial Cinema tune.
"""

from __future__ import annotations

import io
import json
import math
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np
import soco
import soco.config
import sounddevice as sd
from scipy.signal import butter, fftconvolve, resample_poly, sosfilt

from frame_art.config import DATA_DIR, ensure_dirs, get_local_lan_ip
from frame_art.sonos import discover_sonos_zones

soco.config.REQUEST_TIMEOUT = 5.0

CALIBRATION_REPORT_PATH = DATA_DIR / "greatroom_calibration.json"
SPATIAL_MAP_PATH = DATA_DIR / "greatroom_spatial_map.json"
LIVE_MOVIE_WAV_PATH = DATA_DIR / "live_movie_sample.wav"
LIVE_MOVIE_REPORT_PATH = DATA_DIR / "live_movie_analysis.json"
MOVIE_CLIPS_DIR = DATA_DIR / "movie_clips"
AUTOTUNE_HISTORY_PATH = DATA_DIR / "autotune_history.json"

SAMPLE_RATE = 48000
SWEEP_F0 = 45.0
SWEEP_F1 = 16000.0
SWEEP_DURATION = 3.2
TV_SWEEP_DURATION = 1.6
SWEEP_LEAD_SILENCE = 0.5
SWEEP_TAIL_SILENCE = 1.0

GREAT_ROOM_POSITIONS = {
    "front_center_behind_tv",
    "front_center",
    "front_left",
    "front_right",
    "side_left",
    "side_right",
    "rear_left",
    "rear_center_behind_couch",
    "rear_right",
    "open_adjacent",
}

# Target relative couch SPL offset (dB) vs reference anchor for spatial movies
SPATIAL_ROLE_OFFSET_DB: dict[str, float] = {
    "front_center_behind_tv": 0.0,
    "front_center": 0.0,
    "front_left": -2.5,
    "front_right": -2.5,
    "side_left": -4.0,
    "side_right": -4.0,
    "rear_left": -5.0,
    "rear_center_behind_couch": -4.5,
    "rear_right": -5.0,
    "open_adjacent": -6.0,
}


@dataclass
class SpeakerAcousticResult:
    room: str
    ip: str
    model: str
    snr_db: float
    spl_rel_db: float
    rt60_sec: float
    clarity_c50_db: float
    early_echo_ms: float | None
    band_db: dict[str, float]
    recommended_bass: int
    recommended_treble: int
    recommended_vol_trim_db: float
    applied: bool
    notes: list[str]


def generate_ess_and_inverse(
    sr: int = SAMPLE_RATE,
    f0: float = SWEEP_F0,
    f1: float = SWEEP_F1,
    duration: float = SWEEP_DURATION,
    amplitude: float = 0.42,
) -> tuple[np.ndarray, np.ndarray]:
    """Generate Farina exponential sine sweep (ESS) and exact matched inverse filter."""
    n = int(round(sr * duration))
    t = np.arange(n, dtype=np.float64) / sr
    k = duration / math.log(f1 / f0)
    phase = 2.0 * math.pi * f0 * k * (np.exp(t / k) - 1.0)
    sweep = amplitude * np.sin(phase)

    fade = int(0.035 * sr)
    win_in = 0.5 * (1.0 - np.cos(np.pi * np.arange(fade) / fade))
    sweep[:fade] *= win_in
    sweep[-fade:] *= win_in[::-1]

    inv_env = np.exp(-t / k)
    inv = sweep[::-1] * inv_env
    inv /= np.max(np.abs(inv)) + 1e-12
    return sweep.astype(np.float32), inv.astype(np.float32)


def _encode_stereo_wav(mono: np.ndarray, sr: int = SAMPLE_RATE) -> bytes:
    pcm = np.clip(mono * 32767.0, -32768, 32767).astype(np.int16)
    stereo = np.column_stack([pcm, pcm]).ravel()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return buf.getvalue()


def build_sweep_wav_bytes(sweep: np.ndarray, sr: int = SAMPLE_RATE) -> bytes:
    """Wrap the sweep in lead + tail silence and encode as 16-bit stereo PCM WAV for Sonos."""
    lead = np.zeros(int(SWEEP_LEAD_SILENCE * sr), dtype=np.float32)
    tail = np.zeros(int(SWEEP_TAIL_SILENCE * sr), dtype=np.float32)
    return _encode_stereo_wav(np.concatenate([lead, sweep, tail]), sr=sr)


def _synthesize_tv_dialogue(sr: int = SAMPLE_RATE) -> np.ndarray | None:
    """Synthesize a crisp spoken TV-dialogue line using macOS `say` (if available)."""
    say_bin = shutil.which("say")
    if not say_bin:
        return None
    try:
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "voice.wav"
            subprocess.run(
                [
                    say_bin,
                    "-v",
                    "Samantha",
                    "-r",
                    "185",
                    "-o",
                    str(wav_path),
                    "--data-format=LEI16@48000",
                    "Testing cinema dialogue and spatial sound from your couch.",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
            )
            with wave.open(str(wav_path), "rb") as wf:
                src_sr = wf.getframerate()
                n_ch = wf.getnchannels()
                raw = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
                if n_ch > 1:
                    raw = raw.reshape(-1, n_ch).mean(axis=1)
                if src_sr != sr:
                    raw = resample_poly(raw, sr, src_sr).astype(np.float32)
                peak = float(np.max(np.abs(raw))) + 1e-6
                return (raw / peak * 0.48).astype(np.float32)
    except Exception:
        return None


def build_tv_cinema_probe_assets(sr: int = SAMPLE_RATE) -> tuple[np.ndarray, bytes]:
    """Build representative TV-style cinema test WAV (spoken dialogue + warm movie bed + embedded ESS).

    Returns (ess_inverse_filter, wav_bytes).
    Total duration ~5.2s:
      0.0–0.4s : quiet ambient reference
      0.4–2.9s : realistic TV dialogue + warm cinematic low-end/mid/air bed
      3.0–4.6s : smooth 1.6s Farina ESS (45 Hz – 16 kHz) for exact impulse-response DSP
      4.6–5.4s : clean reverb decay tail
    """
    lead = np.zeros(int(0.4 * sr), dtype=np.float32)
    voice = _synthesize_tv_dialogue(sr=sr)
    if voice is None:
        voice = np.zeros(int(2.2 * sr), dtype=np.float32)
    # Trim/pad dialogue segment to 2.5s and layer a gentle warm cinematic chord bed (65Hz–6kHz)
    seg_len = int(2.5 * sr)
    bed_t = np.arange(seg_len, dtype=np.float64) / sr
    env = np.minimum(1.0, bed_t / 0.25) * np.minimum(1.0, (2.5 - bed_t) / 0.35)
    cinema_bed = (
        0.16 * np.sin(2 * np.pi * 65.4 * bed_t)       # C2 sub-bass cinema warmth
        + 0.12 * np.sin(2 * np.pi * 130.8 * bed_t)    # C3 cello foundation
        + 0.08 * np.sin(2 * np.pi * 196.0 * bed_t)    # G3 fifth
        + 0.06 * np.sin(2 * np.pi * 329.6 * bed_t)    # E4 harmonic warmth
        + 0.04 * np.sin(2 * np.pi * 523.25 * bed_t)   # C5 presence
    ) * env
    cinema_seg = cinema_bed.astype(np.float32)
    v_len = min(len(voice), seg_len)
    cinema_seg[:v_len] += voice[:v_len]

    gap = np.zeros(int(0.15 * sr), dtype=np.float32)
    sweep, inv = generate_ess_and_inverse(sr=sr, duration=TV_SWEEP_DURATION, amplitude=0.38)
    tail = np.zeros(int(0.95 * sr), dtype=np.float32)

    full = np.concatenate([lead, cinema_seg, gap, sweep, tail])
    full = np.clip(full, -0.92, 0.92)
    return inv, _encode_stereo_wav(full, sr=sr)


def analyze_room_recording(
    recorded: np.ndarray,
    inv_filter: np.ndarray,
    sr: int = SAMPLE_RATE,
) -> dict[str, Any]:
    """Deconvolve room impulse response (RIR) and compute frequency bands, RT60, C50 clarity, and echoes."""
    mono = recorded.astype(np.float64)
    if mono.ndim > 1:
        mono = mono.mean(axis=1)
    mono = mono - np.mean(mono)

    chunk = int(0.15 * sr)
    n_chunks = max(1, len(mono) // chunk)
    chunk_rms = [
        float(np.sqrt(np.mean(mono[i * chunk : (i + 1) * chunk] ** 2)))
        for i in range(n_chunks)
    ]
    noise_rms = max(min(chunk_rms), 1e-7)
    sig_rms = max(max(chunk_rms), 1e-7)
    snr_db = 20.0 * math.log10(sig_rms / noise_rms)
    spl_rel_db = 20.0 * math.log10(sig_rms)

    rir = fftconvolve(mono, inv_filter.astype(np.float64), mode="full")
    peak_idx = int(np.argmax(np.abs(rir)))
    peak_val = float(np.abs(rir[peak_idx])) + 1e-12

    pre = int(0.005 * sr)
    post = int(0.900 * sr)
    start = max(0, peak_idx - pre)
    end = min(len(rir), peak_idx + post)
    ir = rir[start:end] / peak_val
    t0 = peak_idx - start

    # C50 Speech Clarity Index (early 0–50ms vs late 50–500ms)
    n50 = min(len(ir), t0 + int(0.050 * sr))
    n500 = min(len(ir), t0 + int(0.500 * sr))
    e_early = float(np.sum(ir[t0:n50] ** 2)) + 1e-12
    e_late = float(np.sum(ir[n50:n500] ** 2)) + 1e-12
    clarity_c50_db = 10.0 * math.log10(e_early / e_late)

    # Strong early wall/ceiling reflection (10ms–120ms)
    e_start = min(len(ir), t0 + int(0.010 * sr))
    e_end = min(len(ir), t0 + int(0.120 * sr))
    early_echo_ms: float | None = None
    if e_end > e_start:
        seg = np.abs(ir[e_start:e_end])
        r_idx = int(np.argmax(seg))
        if float(seg[r_idx]) >= 0.18:
            early_echo_ms = round(((e_start + r_idx) - t0) * 1000.0 / sr, 1)

    # RT60 Reverberation Time (T20 on 250 Hz – 4 kHz)
    sos = butter(4, [250.0, 4000.0], btype="bandpass", fs=sr, output="sos")
    ir_bp = sosfilt(sos, ir[t0:])
    energy = ir_bp ** 2
    schroeder = np.cumsum(energy[::-1])[::-1]
    schroeder_db = 10.0 * np.log10(schroeder / (schroeder[0] + 1e-15) + 1e-15)
    idx_5 = np.where(schroeder_db <= -5.0)[0]
    idx_25 = np.where(schroeder_db <= -25.0)[0]
    if len(idx_5) > 0 and len(idx_25) > 0 and idx_25[0] > idx_5[0]:
        dt = (idx_25[0] - idx_5[0]) / sr
        rt60_sec = float(np.clip(dt * 3.0, 0.15, 2.5))
    else:
        rt60_sec = 0.45

    # 5-band frequency response relative to midrange
    # NOTE: Compensate for Farina ESS pink spectral weighting (+3 dB/octave toward high freqs)
    w_end = min(len(ir), t0 + int(0.180 * sr))
    ir_win = ir[max(0, t0 - int(0.002 * sr)) : w_end]
    n_fft = 1 << max(13, int(math.ceil(math.log2(max(len(ir_win), 2048)))))
    spec = np.abs(np.fft.rfft(ir_win, n=n_fft)) ** 2
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    # Apply +3 dB/oct (linear in f) equalization so a flat system reads ~0 dB across all bands
    spec_eq = spec * np.maximum(freqs, 20.0) / 1000.0

    def _band_db(f_lo: float, f_hi: float) -> float:
        mask = (freqs >= f_lo) & (freqs <= f_hi)
        if not np.any(mask):
            return 0.0
        return 10.0 * math.log10(float(np.mean(spec_eq[mask])) + 1e-15)

    raw_bands = {
        "sub_bass": _band_db(50, 120),
        "upper_bass": _band_db(120, 280),
        "midrange": _band_db(350, 2200),
        "presence": _band_db(2200, 6000),
        "treble": _band_db(6000, 12000),
    }
    ref = raw_bands["midrange"]
    rel_bands = {k: round(v - ref, 2) for k, v in raw_bands.items()}

    # Acoustic in-room heuristic: strong direct SNR and non-wall-muffled treble
    in_room_likely = (snr_db >= 11.0) and (rel_bands["presence"] >= -14.0)
    occluded_likely = (rel_bands["treble"] < -7.5) and (rel_bands["upper_bass"] > 1.5)

    return {
        "snr_db": round(snr_db, 1),
        "spl_rel_db": round(spl_rel_db, 1),
        "rt60_sec": round(rt60_sec, 2),
        "clarity_c50_db": round(clarity_c50_db, 1),
        "early_echo_ms": early_echo_ms,
        "band_db": rel_bands,
        "in_room_likely": in_room_likely,
        "occluded_likely": occluded_likely,
    }


def compute_eq_from_measurement(
    metrics: dict[str, Any],
    model: str,
    location: str | None = None,
) -> tuple[int, int, list[str]]:
    """Convert room acoustic measurements + physical placement into optimal Sonos Bass & Treble EQ."""
    bands = metrics["band_db"]
    rt60 = metrics["rt60_sec"]
    c50 = metrics["clarity_c50_db"]
    notes: list[str] = []

    bass_avg = 0.45 * bands["sub_bass"] + 0.55 * bands["upper_bass"]
    treble_avg = 0.55 * bands["presence"] + 0.45 * bands["treble"]

    target_bass = 1.5
    target_treble = -1.5

    if rt60 >= 0.70 or c50 < 2.0:
        target_bass -= 1.0
        target_treble -= 1.0
        notes.append(f"Live/reverberant Great Room (RT60={rt60:.2f}s, C50={c50:.1f}dB) — taming mud & echo")

    if bands["upper_bass"] > 4.0:
        notes.append(f"Upper-bass resonance (+{bands['upper_bass']:.1f}dB at 120–280Hz) — trimming bass")
    if metrics.get("early_echo_ms") is not None:
        notes.append(f"Early reflection detected at {metrics['early_echo_ms']}ms")

    rec_bass = int(round(np.clip((target_bass - bass_avg) * 0.45, -5, 5)))
    rec_treble = int(round(np.clip((target_treble - treble_avg) * 0.45, -4, 4)))

    # Behind-TV acoustic occlusion compensation (65" TV panel shadows tweeters & traps upper-bass)
    if location == "front_center_behind_tv":
        rec_treble = int(np.clip(max(rec_treble + 2, 2), -4, 5))
        rec_bass = int(np.clip(rec_bass - 1, -4, 4))
        notes.append("Behind-TV occlusion compensation: boosted Treble & tightened wall-bounce bass")
    elif location == "rear_center_behind_couch":
        # Soundbar behind the couch: tame harsh high-frequency close-ear glare & soften upper-bass couch proximity
        rec_treble = int(np.clip(min(rec_treble, 0), -3, 1))
        rec_bass = int(np.clip(rec_bass - 1, -4, 3))
        notes.append("Behind-couch soundbar voicing: softened close-ear highs & couch-proximity bass so dialogue feels wider, not behind your head")
    elif location in ("rear_left", "rear_right"):
        rec_treble = int(np.clip(min(rec_treble, 0), -4, 2))
        notes.append("Rear surround voicing: gently rolled off highs so voices stay anchored toward TV")
    elif location in ("front_left", "front_right", "front_center"):
        rec_treble = int(np.clip(rec_treble + 1, -3, 4))
        notes.append("Front TV-wall voicing: lifted vocal presence to anchor dialogue to the 65\" Frame screen")

    return rec_bass, rec_treble, notes


def _start_temp_wav_server(wav_bytes: bytes) -> tuple[ThreadingHTTPServer, str]:
    """Serve calibration WAV over LAN HTTP with HEAD + Range support."""
    total = len(wav_bytes)

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_HEAD(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(total))
            self.end_headers()

        def do_GET(self) -> None:
            rng = self.headers.get("Range")
            start, end, status = 0, total - 1, 200
            if rng and rng.startswith("bytes="):
                parts = rng.replace("bytes=", "").split(",")[0].strip().split("-")
                if parts[0]:
                    start = int(parts[0])
                if len(parts) > 1 and parts[1]:
                    end = min(int(parts[1]), total - 1)
                status = 206
            chunk = wav_bytes[start : end + 1]
            self.send_response(status)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Content-Length", str(len(chunk)))
            self.end_headers()
            try:
                self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, format: str, *args: Any) -> None:
            return

    srv = ThreadingHTTPServer(("0.0.0.0", 0), _Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://{get_local_lan_ip()}:{port}/sweep.wav"


_CACHED_TV_PROBE: dict[int, tuple[np.ndarray, bytes]] = {}
_CACHED_SWEEP_48K: tuple[np.ndarray, np.ndarray, bytes] | None = None


def get_cached_sweep_assets(sr: int = SAMPLE_RATE) -> tuple[np.ndarray, np.ndarray, bytes]:
    global _CACHED_SWEEP_48K
    if sr == SAMPLE_RATE and _CACHED_SWEEP_48K is not None:
        return _CACHED_SWEEP_48K
    sweep, inv = generate_ess_and_inverse(sr=sr)
    wav_bytes = build_sweep_wav_bytes(sweep, sr=sr)
    if sr == SAMPLE_RATE:
        _CACHED_SWEEP_48K = (sweep, inv, wav_bytes)
    return sweep, inv, wav_bytes


def get_cached_tv_probe(sr: int = SAMPLE_RATE) -> tuple[np.ndarray, bytes]:
    key = sr if sr in (44100, 48000) else SAMPLE_RATE
    if key not in _CACHED_TV_PROBE:
        _CACHED_TV_PROBE[key] = build_tv_cinema_probe_assets(sr=key)
    return _CACHED_TV_PROBE[key]


def list_all_sonos_targets() -> list[dict[str, Any]]:
    """Return ALL Sonos rooms on the LAN (Arc Ultra first, then Family Room, then rest) for room discovery."""
    zones = discover_sonos_zones()
    items = []
    for z in zones:
        info = z.get_speaker_info()
        model = info.get("model_name", "Sonos")
        items.append(
            {
                "room": z.player_name,
                "ip": z.ip_address,
                "model": model,
                "uid": z.uid,
                "volume": int(z.volume),
                "is_soundbar": "arc" in model.lower() or "beam" in model.lower(),
            }
        )
    items.sort(key=lambda x: (0 if x["is_soundbar"] else (1 if "family" in x["room"].lower() else 2), x["room"].lower()))
    return items


def list_greatroom_targets() -> list[dict[str, Any]]:
    """Backwards-compatible helper returning all Sonos targets so misnamed Great Room speakers are never missed."""
    return list_all_sonos_targets()


def analyze_live_movie_sample(
    pcm_f32_bytes: bytes,
    sr: int = SAMPLE_RATE,
    label: str = "scene",
) -> dict[str, Any]:
    """Save a real movie room recording to WAV (both latest + timestamped archive) and compute theater RTA."""
    samples = np.frombuffer(pcm_f32_bytes, dtype=np.float32)
    if samples.size < int(sr * 2.0):
        raise ValueError("Movie recording too short (<2s)")

    ensure_dirs()
    MOVIE_CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    safe_label = "".join(c if c.isalnum() or c in "-_" else "_" for c in (label or "scene").lower())[:24]
    ts_tag = time.strftime("%H%M%S")
    clip_wav = MOVIE_CLIPS_DIR / f"clip_{ts_tag}_{safe_label}.wav"
    clip_json = MOVIE_CLIPS_DIR / f"clip_{ts_tag}_{safe_label}.json"

    pcm16 = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
    for out_path in (LIVE_MOVIE_WAV_PATH, clip_wav):
        with wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm16.tobytes())

    x = samples.astype(np.float64) - np.mean(samples)
    rms = float(np.sqrt(np.mean(x ** 2))) + 1e-12
    peak = float(np.max(np.abs(x))) + 1e-12
    rms_dbfs = round(20.0 * math.log10(rms), 1)
    peak_dbfs = round(20.0 * math.log10(peak), 1)
    crest_db = round(peak_dbfs - rms_dbfs, 1)

    # Welch-style averaged power spectrum across overlapping 8192-sample Hann windows
    win_n = 8192
    hop = 4096
    win = np.hanning(win_n)
    acc = np.zeros(win_n // 2 + 1, dtype=np.float64)
    count = 0
    for start in range(0, max(1, len(x) - win_n), hop):
        seg = x[start : start + win_n]
        if len(seg) < win_n:
            seg = np.pad(seg, (0, win_n - len(seg)))
        acc += np.abs(np.fft.rfft(seg * win)) ** 2
        count += 1
    psd = acc / max(count, 1)
    freqs = np.fft.rfftfreq(win_n, d=1.0 / sr)

    def _band(lo: float, hi: float) -> float:
        m = (freqs >= lo) & (freqs <= hi)
        return 10.0 * math.log10(float(np.mean(psd[m])) + 1e-15) if np.any(m) else -90.0

    # 1/3-octave cinema RTA centers (ISO 266)
    centers = [31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500]
    rta = {}
    ref_1k = _band(890, 1120)
    for fc in centers:
        lo = fc / (2 ** (1 / 6))
        hi = fc * (2 ** (1 / 6))
        rta[str(fc)] = round(_band(lo, hi) - ref_1k, 1)

    bands = {
        "sub_lfe_30_80": round(_band(30, 80) - ref_1k, 1),
        "punch_80_160": round(_band(80, 160) - ref_1k, 1),
        "mud_160_350": round(_band(160, 350) - ref_1k, 1),
        "dialogue_body_350_1200": round(_band(350, 1200) - ref_1k, 1),
        "dialogue_clarity_1200_4000": round(_band(1200, 4000) - ref_1k, 1),
        "sibilance_4000_8000": round(_band(4000, 8000) - ref_1k, 1),
        "air_8000_14000": round(_band(8000, 14000) - ref_1k, 1),
    }

    report = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "label": safe_label,
        "duration_sec": round(len(x) / sr, 2),
        "sample_rate": sr,
        "wav_path": str(clip_wav),
        "rms_dbfs": rms_dbfs,
        "peak_dbfs": peak_dbfs,
        "crest_factor_db": crest_db,
        "cinema_bands_rel_1k_db": bands,
        "rta_third_octave_rel_1k_db": rta,
    }
    LIVE_MOVIE_REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n")
    clip_json.write_text(json.dumps(report, indent=2) + "\n")
    return report


class AdaptiveCinemaTuner:
    """Closed-loop continuous room acoustic optimizer for live movie playback.

    Integrates 10-second couch mic chunks with an Exponential Moving Average (EMA)
    so short movie dynamics (whispers vs explosions) never cause wild EQ pumping,
    while persistent room resonances (125–250Hz boom, LFE level, 2–5kHz clarity)
    are nudged smoothly by ±1 Sonos step until the Great Room locks onto a
    Dolby Cinema / Harman theater target curve.
    """

    # Pink-weighted Dolby Cinema target relative to 1 kHz (calibrated against real movie soundtracks + iPhone MEMS mic)
    TARGET_BANDS = {
        "sub_lfe_30_80": 22.0,
        "mud_160_350": 14.5,
        "dialogue_clarity_1200_4000": -4.8,
        "sibilance_4000_8000": -18.0,
    }

    def __init__(self, alpha: float = 0.35, min_adjust_interval_sec: float = 18.0):
        self.alpha = alpha
        self.min_adjust_interval_sec = min_adjust_interval_sec
        self.ema_bands: dict[str, float] | None = None
        self.ticks: int = 0
        self.converged_streak: int = 0
        self.last_adjust_ts: float = 0.0
        self.history: list[dict[str, Any]] = []

    def reset(self) -> None:
        self.ema_bands = None
        self.ticks = 0
        self.converged_streak = 0
        self.last_adjust_ts = 0.0
        self.history = []

    def compute_step(self, bands: dict[str, float], rms_dbfs: float) -> dict[str, Any]:
        """Pure DSP control step: update EMA, compute errors, and decide gentle ±1 Sonos EQ nudges."""
        if rms_dbfs < -66.0:
            return {
                "skipped": True,
                "reason": f"Quiet/paused movie frame ({rms_dbfs} dBFS)",
                "ticks": self.ticks,
                "convergence_pct": self._score(),
                "deltas": {},
            }

        self.ticks += 1
        if self.ema_bands is None:
            self.ema_bands = {k: float(v) for k, v in bands.items()}
        else:
            for k, v in bands.items():
                self.ema_bands[k] = (1.0 - self.alpha) * self.ema_bands.get(k, float(v)) + self.alpha * float(v)

        ema = self.ema_bands
        err_mud = ema["mud_160_350"] - self.TARGET_BANDS["mud_160_350"]
        err_lfe = ema["sub_lfe_30_80"] - self.TARGET_BANDS["sub_lfe_30_80"]
        err_clarity = ema["dialogue_clarity_1200_4000"] - self.TARGET_BANDS["dialogue_clarity_1200_4000"]
        err_sib = ema["sibilance_4000_8000"] - self.TARGET_BANDS["sibilance_4000_8000"]

        deltas: dict[str, int] = {}
        # Wait at least 2 ticks (~20s) to integrate real movie content before nudging
        now = time.monotonic()
        if self.ticks >= 2 and (now - self.last_adjust_ts >= self.min_adjust_interval_sec or self.last_adjust_ts == 0.0):
            # 1. Room mud (160–350 Hz) -> nudge Front & Rear Bass
            if err_mud > 3.5:
                deltas["bass"] = -1
            elif err_mud < -4.0:
                deltas["bass"] = +1

            # 2. Deep LFE (30–80 Hz) -> nudge Sub 4 SubGain
            if err_lfe > 4.5:
                deltas["sub_gain"] = -1
            elif err_lfe < -4.5:
                deltas["sub_gain"] = +1

            # 3. Dialogue clarity (1.2–4 kHz) with sibilance guard (4–8 kHz)
            if err_sib > 4.0:
                deltas["treble"] = -1
            elif err_clarity < -2.8 and err_sib < 2.0:
                deltas["treble"] = +1
            elif err_clarity > 3.5:
                deltas["treble"] = -1

            if deltas:
                self.last_adjust_ts = now

        score = self._score()
        if not deltas and self.ticks >= 3 and score >= 88:
            self.converged_streak += 1
        elif deltas:
            self.converged_streak = 0

        return {
            "skipped": False,
            "ticks": self.ticks,
            "ema_bands": {k: round(v, 1) for k, v in ema.items()},
            "errors_db": {
                "mud": round(err_mud, 1),
                "lfe": round(err_lfe, 1),
                "clarity": round(err_clarity, 1),
                "sibilance": round(err_sib, 1),
            },
            "deltas": deltas,
            "convergence_pct": score,
            "locked": self.converged_streak >= 3,
        }

    def _score(self) -> int:
        if not self.ema_bands:
            return 0
        errs = [
            abs(self.ema_bands["mud_160_350"] - self.TARGET_BANDS["mud_160_350"]),
            abs(self.ema_bands["sub_lfe_30_80"] - self.TARGET_BANDS["sub_lfe_30_80"]) * 0.7,
            abs(self.ema_bands["dialogue_clarity_1200_4000"] - self.TARGET_BANDS["dialogue_clarity_1200_4000"]) * 1.4,
        ]
        mean_err = sum(errs) / len(errs)
        return int(max(0, min(100, round(100.0 - mean_err * 6.5))))

    def process_pcm_and_apply(self, pcm_f32_bytes: bytes, sr: int = SAMPLE_RATE) -> dict[str, Any]:
        """Measure live 10s movie chunk, update EMA, and smoothly apply ±1 Sonos EQ nudges."""
        analysis = analyze_live_movie_sample(pcm_f32_bytes, sr=sr, label="autotune")
        step = self.compute_step(analysis["cinema_bands_rel_1k_db"], analysis["rms_dbfs"])
        applied_state: dict[str, Any] = {}

        deltas = step.get("deltas") or {}
        if deltas and not step.get("skipped"):
            zones = [z for z in discover_sonos_zones() if getattr(z, "is_visible", True)]
            by_name = {z.player_name: z for z in zones}

            for room_name, bass_lim, treb_lim in (
                ("Family Room", (-3, 2), (0, 4)),
                ("Family Room 6", (-3, 2), (0, 3)),
                ("Family Room 3", (-3, 1), (-1, 2)),
            ):
                z = by_name.get(room_name)
                if not z:
                    continue
                if "bass" in deltas:
                    z.bass = int(np.clip(z.bass + deltas["bass"], bass_lim[0], bass_lim[1]))
                if "treble" in deltas:
                    z.treble = int(np.clip(z.treble + deltas["treble"], treb_lim[0], treb_lim[1]))
                if room_name == "Family Room 6" and "sub_gain" in deltas:
                    try:
                        cur_sg = int(z.sub_gain or 0)
                        z.sub_gain = int(np.clip(cur_sg + deltas["sub_gain"], -1, 3))
                    except Exception:
                        pass
                applied_state[room_name] = {
                    "bass": z.bass,
                    "treble": z.treble,
                    "sub_gain": getattr(z, "sub_gain", None),
                }

        entry = {
            "ts": time.strftime("%H:%M:%S"),
            "rms_dbfs": analysis["rms_dbfs"],
            **step,
            "applied_state": applied_state,
        }
        self.history.append(entry)
        ensure_dirs()
        AUTOTUNE_HISTORY_PATH.write_text(json.dumps({"history": self.history[-40:]}, indent=2) + "\n")
        return entry


_GLOBAL_AUTOTUNER = AdaptiveCinemaTuner()


def get_autotuner() -> AdaptiveCinemaTuner:
    return _GLOBAL_AUTOTUNER


class DynamicSurroundRSI:
    """Dual-loop real-time Dynamic Multi-Zone Surround, Dynamic Volume, and Spectral RSI engine.

    - Fast loop (every ~3s): Classifies live movie scene (DIALOGUE / ACTION_LFE / SCORE_SPATIAL),
      computes Dynamic Volume leveling (lifts whispers, tames sudden blasts), and smoothly steers
      independent volumes across all 4 Great Room Sonos zones in parallel (<80ms) while respecting
      manual user volume changes.
    - Slow loop (every 8 active ticks ~24s): Feeds the long-term EMA into AdaptiveCinemaTuner
      to recursively refine Bass, Treble, and Sub 4 SubGain.
    """

    # Per-zone volume offsets relative to base anchor volume for each cinema scene:
    # Front-heavy dialogue lock on Family Room (2x Five + Sub 4 under TV),
    # while Family Room 2 (behind-couch Arc Ultra) stays balanced for rear wrap without stealing voices.
    SCENE_PROFILES: dict[str, dict[str, int]] = {
        "DIALOGUE":      {"Family Room": +2, "Family Room 6": -2, "Family Room 3": -3, "Family Room 2": -4},
        "SCORE_SPATIAL": {"Family Room": +1, "Family Room 6": +2, "Family Room 3": +1, "Family Room 2": +1},
        "ACTION_LFE":    {"Family Room": +1, "Family Room 6": +4, "Family Room 3": +2, "Family Room 2": +4},
    }

    INTENSITY_SCALE = {"subtle": 0.6, "cinema": 1.0, "imax": 1.4}

    def __init__(self) -> None:
        self.spectral_tuner = AdaptiveCinemaTuner(alpha=0.18, min_adjust_interval_sec=30.0)
        self.base_volumes: dict[str, int] = {}
        self.last_commanded: dict[str, int] = {}
        self.target_rms_dbfs: float | None = None
        self.scene_ema: str = "DIALOGUE"
        self.ticks: int = 0
        self.intensity: str = "cinema"
        self.dynamic_vol_enabled: bool = True
        self.history: list[dict[str, Any]] = []

    def reset(self, intensity: str = "cinema", dynamic_vol: bool = True) -> None:
        self.spectral_tuner.reset()
        self.base_volumes = {}
        self.last_commanded = {}
        self.target_rms_dbfs = None
        self.scene_ema = "DIALOGUE"
        self.ticks = 0
        self.intensity = intensity if intensity in self.INTENSITY_SCALE else "cinema"
        self.dynamic_vol_enabled = bool(dynamic_vol)
        self.history = []

    @staticmethod
    def classify_scene(bands: dict[str, float], crest_db: float) -> tuple[str, dict[str, float]]:
        """Classify live 3s movie audio into DIALOGUE, ACTION_LFE, or SCORE_SPATIAL."""
        lfe = bands["sub_lfe_30_80"]
        punch = bands["punch_80_160"]
        body = bands["dialogue_body_350_1200"]
        clarity = bands["dialogue_clarity_1200_4000"]

        # Weighted indicators calibrated to real Great Room movie spectra
        action_score = (lfe - 18.0) * 0.6 + (punch - 18.0) * 0.4 + max(0.0, crest_db - 16.0) * 0.5
        dialogue_score = (clarity + 6.0) * 0.7 + (body - 6.0) * 0.3 - max(0.0, lfe - 18.0) * 0.4
        score_spatial = (body - 3.0) * 0.4 + (punch - 10.0) * 0.3 + max(0.0, 17.0 - crest_db) * 0.6

        if action_score >= 4.0 and lfe >= 21.0:
            scene = "ACTION_LFE"
        elif dialogue_score >= score_spatial and lfe < 19.0:
            scene = "DIALOGUE"
        else:
            scene = "SCORE_SPATIAL"

        return scene, {
            "action": round(action_score, 1),
            "dialogue": round(dialogue_score, 1),
            "spatial": round(score_spatial, 1),
        }

    def compute_dynamic_targets(
        self,
        current_vols: dict[str, int],
        bands: dict[str, float],
        rms_dbfs: float,
        crest_db: float,
    ) -> dict[str, Any]:
        """Pure closed-loop controller: scene steering + dynamic volume leveling + slew limiting."""
        if rms_dbfs < -75.0:
            return {
                "skipped": True,
                "scene": "QUIET",
                "rms_dbfs": rms_dbfs,
                "dyn_trim": 0,
                "target_vols": dict(current_vols),
                "spectral": {"convergence_pct": self.spectral_tuner._score(), "deltas": {}},
            }

        # Initialize or detect manual user volume changes on the Front anchor so we NEVER fight the remote
        if not self.base_volumes:
            self.base_volumes = dict(current_vols)
        else:
            fr_cur = current_vols.get("Family Room")
            fr_last = self.last_commanded.get("Family Room")
            if fr_cur is not None and fr_last is not None and abs(fr_cur - fr_last) >= 3:
                delta_user = fr_cur - fr_last
                for k in list(self.base_volumes.keys()):
                    self.base_volumes[k] = int(np.clip(self.base_volumes[k] + delta_user, 4, 65))
                self.target_rms_dbfs = rms_dbfs

        if self.target_rms_dbfs is None:
            self.target_rms_dbfs = rms_dbfs
        else:
            # Very slow adaptation of target loudness (60s+ horizon)
            self.target_rms_dbfs = 0.94 * self.target_rms_dbfs + 0.06 * rms_dbfs

        self.ticks += 1
        scene, scores = self.classify_scene(bands, crest_db)
        self.scene_ema = scene
        scale = self.INTENSITY_SCALE.get(self.intensity, 1.0)

        # Dynamic Volume Leveling: gently lift whispered passages, gently tame loud explosions
        dyn_trim = 0
        if self.dynamic_vol_enabled:
            spl_err = self.target_rms_dbfs - rms_dbfs  # positive = quieter than target -> lift
            if spl_err > 3.5:
                dyn_trim = int(np.clip(round((spl_err - 2.5) * 0.45 * scale), 1, 4))
            elif spl_err < -4.5:
                dyn_trim = -int(np.clip(round((-spl_err - 3.5) * 0.45 * scale), 1, 4))

        profile = self.SCENE_PROFILES[scene]
        target_vols: dict[str, int] = {}
        for room, base_v in self.base_volumes.items():
            cur_v = current_vols.get(room, base_v)
            scene_off = int(round(profile.get(room, 0) * scale))
            # Behind-couch Arc Ultra scales proportionally to Front Fives so the front-to-rear
            # cinema ratio stays locked at any listening volume (never silenced, never smearing speech).
            if room == "Family Room 2":
                front_ref = current_vols.get("Family Room", self.base_volumes.get("Family Room", 36))
                lo = max(8, int(round(front_ref * 0.26)))
                hi = min(22, int(round(front_ref * 0.38))) if scene == "DIALOGUE" else min(26, int(round(front_ref * 0.48)))
                hi = max(lo, hi)
            else:
                lo = 8
                hi = 65
            desired = int(np.clip(base_v + scene_off + dyn_trim, lo, hi))
            # Smooth cinema slew-rate limit: max ±2 volume steps per tick (buttery, zero jumps)
            step = int(np.clip(desired - cur_v, -2, 2))
            target_vols[room] = int(np.clip(cur_v + step, lo, hi))

        self.last_commanded = dict(target_vols)

        # Slow spectral RSI update: only learn from active full-level playback (>-58 dBFS)
        # so quiet scenes never over-boost bass/treble into a hollow V-shape.
        if rms_dbfs >= -58.0:
            spectral = self.spectral_tuner.compute_step(bands, rms_dbfs)
        else:
            spectral = {"skipped": True, "convergence_pct": self.spectral_tuner._score(), "deltas": {}}

        return {
            "skipped": False,
            "ticks": self.ticks,
            "scene": scene,
            "scene_scores": scores,
            "rms_dbfs": rms_dbfs,
            "target_rms_dbfs": round(self.target_rms_dbfs, 1),
            "dyn_trim": dyn_trim,
            "target_vols": target_vols,
            "spectral": spectral,
        }

    def process_tick(self, pcm_f32_bytes: bytes, sr: int = SAMPLE_RATE) -> dict[str, Any]:
        """Measure live movie audio + room reverb MTI, then drive either:
        - TRUE BONDED 9.1.4 DOLBY ATMOS HARDWARE MIXER (SurroundLevel, SubGain, DialogLevel,
          Bass, Treble, Dynamic Volume on Family Room 2) when Sub 4 / Era 300s are bonded!
        - Or 4-zone grouped dynamic surround fallback when unbonded.
        """
        import concurrent.futures

        samples = np.frombuffer(pcm_f32_bytes, dtype=np.float32)
        if samples.size < int(sr * 1.2):
            raise ValueError("Dynamic tick recording too short")

        # Fast in-memory spectral + live room reverb (envelope modulation) analysis
        x = samples.astype(np.float64) - np.mean(samples)
        rms = float(np.sqrt(np.mean(x ** 2))) + 1e-12
        peak = float(np.max(np.abs(x))) + 1e-12
        rms_dbfs = round(20.0 * math.log10(rms), 1)
        crest_db = round(20.0 * math.log10(peak / rms), 1)

        # Live Room Reverb Index via Speech-Band (500–3500 Hz) Envelope Modulation Depth:
        # High reverb smears syllable valleys -> lower modulation depth (0.0 = cavern, 1.0 = bone dry)
        sos_v = butter(3, [500.0, 3500.0], btype="bandpass", fs=sr, output="sos")
        x_v = np.abs(sosfilt(sos_v, x))
        frame_n = max(1, int(0.050 * sr))  # 50ms syllable frames
        n_fr = len(x_v) // frame_n
        if n_fr >= 6:
            env = x_v[: n_fr * frame_n].reshape(n_fr, frame_n).mean(axis=1)
            p90 = float(np.percentile(env, 90)) + 1e-12
            p25 = float(np.percentile(env, 25))
            clarity_mod = round(float(np.clip((p90 - p25) / p90, 0.0, 1.0)), 2)
        else:
            clarity_mod = 0.65
        reverb_heavy = clarity_mod < 0.48

        win_n = 4096
        hop = 2048
        win = np.hanning(win_n)
        acc = np.zeros(win_n // 2 + 1, dtype=np.float64)
        cnt = 0
        for st in range(0, max(1, len(x) - win_n), hop):
            seg = x[st : st + win_n]
            if len(seg) < win_n:
                seg = np.pad(seg, (0, win_n - len(seg)))
            acc += np.abs(np.fft.rfft(seg * win)) ** 2
            cnt += 1
        psd = acc / max(cnt, 1)
        freqs = np.fft.rfftfreq(win_n, d=1.0 / sr)

        def _b(lo: float, hi: float) -> float:
            m = (freqs >= lo) & (freqs <= hi)
            return 10.0 * math.log10(float(np.mean(psd[m])) + 1e-15) if np.any(m) else -90.0

        ref_1k = _b(890, 1120)
        bands = {
            "sub_lfe_30_80": round(_b(30, 80) - ref_1k, 1),
            "punch_80_160": round(_b(80, 160) - ref_1k, 1),
            "mud_160_350": round(_b(160, 350) - ref_1k, 1),
            "dialogue_body_350_1200": round(_b(350, 1200) - ref_1k, 1),
            "dialogue_clarity_1200_4000": round(_b(1200, 4000) - ref_1k, 1),
            "sibilance_4000_8000": round(_b(4000, 8000) - ref_1k, 1),
            "air_8000_14000": round(_b(8000, 14000) - ref_1k, 1),
        }

        zones = [z for z in discover_sonos_zones(timeout=1.5) if getattr(z, "is_visible", True)]
        by_name = {z.player_name: z for z in zones}
        arc = by_name.get("Family Room 2")

        # Detect TRUE BONDED Discrete Dolby Atmos Home Theater (4-spk 9.1.4 or 6-spk w/ Front L/R Fives)
        is_bonded_atmos = bool(
            arc
            and (
                getattr(arc, "has_subwoofer", False)
                or getattr(arc, "has_satellites", False)
                or ("Family Room" not in by_name and "Family Room 6" not in by_name)
            )
        )

        if is_bonded_atmos and arc is not None:
            if rms_dbfs < -75.0:
                return {
                    "ts": time.strftime("%H:%M:%S"),
                    "mode": "DOLBY_ATMOS_9_1_4",
                    "skipped": True,
                    "scene": "QUIET",
                    "rms_dbfs": rms_dbfs,
                    "reverb_clarity": clarity_mod,
                    "dyn_trim": 0,
                    "ticks": self.ticks,
                    "spectral": {"convergence_pct": self.spectral_tuner._score(), "deltas": {}},
                    "zones": {},
                }

            cur_v = int(arc.volume)
            if "Family Room 2" not in self.base_volumes:
                self.base_volumes["Family Room 2"] = cur_v
            else:
                last_v = self.last_commanded.get("Family Room 2", cur_v)
                if abs(cur_v - last_v) >= 3:
                    self.base_volumes["Family Room 2"] = cur_v
                    self.target_rms_dbfs = rms_dbfs

            if self.target_rms_dbfs is None:
                self.target_rms_dbfs = rms_dbfs
            else:
                self.target_rms_dbfs = 0.94 * self.target_rms_dbfs + 0.06 * rms_dbfs

            self.ticks += 1
            scene, scores = self.classify_scene(bands, crest_db)
            scale = self.INTENSITY_SCALE.get(self.intensity, 1.0)

            # Ultra-smooth, harmonious Dynamic Volume (wider deadband, max ±1 step/cycle -> completely invisible)
            dyn_trim = 0
            if self.dynamic_vol_enabled:
                spl_err = self.target_rms_dbfs - rms_dbfs
                if spl_err > 4.5:
                    dyn_trim = int(np.clip(round((spl_err - 3.5) * 0.3 * scale), 1, 2))
                elif spl_err < -5.5:
                    dyn_trim = -int(np.clip(round((-spl_err - 4.5) * 0.3 * scale), 1, 2))

            base_v = self.base_volumes["Family Room 2"]
            desired_v = int(np.clip(base_v + dyn_trim, 8, 70))
            step_v = int(np.clip(desired_v - cur_v, -1, 1))
            new_v = int(np.clip(cur_v + step_v, 8, 70))
            self.last_commanded["Family Room 2"] = new_v
            if new_v != cur_v:
                arc.volume = new_v

            # Harmonious, cohesive 6-speaker Dolby Atmos balance:
            # Gentle ±1 step organic breathing on surrounds (+3 Dialogue / +4 Score / +5 Action)
            # instead of jarring swings, keeping all 6 speakers fused into one unified soundstage.
            sur_targets = {"DIALOGUE": 3, "SCORE_SPATIAL": 4, "ACTION_LFE": 5}
            desired_sur = sur_targets.get(scene, 4) - (1 if reverb_heavy else 0)
            desired_sur = int(np.clip(desired_sur, 2, 6))
            # Keep DialogLevel steady at 1 for natural vocal timbre; only engage 2 if genuinely reverberant
            desired_dlg = 2 if (reverb_heavy and clarity_mod < 0.42) else 1

            try:
                cur_sur = int(arc.renderingControl.GetEQ([("InstanceID", 0), ("EQType", "SurroundLevel")]).get("CurrentValue", 4))
                next_sur = cur_sur + int(np.clip(desired_sur - cur_sur, -1, 1))
                if next_sur != cur_sur:
                    arc.renderingControl.SetEQ([("InstanceID", 0), ("EQType", "SurroundLevel"), ("DesiredValue", next_sur)])
            except Exception:
                next_sur = desired_sur

            try:
                arc.renderingControl.SetEQ([("InstanceID", 0), ("EQType", "DialogLevel"), ("DesiredValue", desired_dlg)])
            except Exception:
                pass

            # Slow-loop cohesive spectral harmony (keeps Bass, Treble, and Sub 4 seamlessly blended)
            spectral = self.spectral_tuner.compute_step(bands, rms_dbfs)
            eq_deltas = dict(spectral.get("deltas") or {})
            if reverb_heavy and bands["mud_160_350"] > 16.0 and "bass" not in eq_deltas:
                eq_deltas["bass"] = -1

            if eq_deltas:
                if "bass" in eq_deltas:
                    arc.bass = int(np.clip(arc.bass + eq_deltas["bass"], -2, 2))
                if "treble" in eq_deltas:
                    arc.treble = int(np.clip(arc.treble + eq_deltas["treble"], 0, 3))
                if "sub_gain" in eq_deltas:
                    try:
                        cur_sg = int(arc.renderingControl.GetEQ([("InstanceID", 0), ("EQType", "SubGain")]).get("CurrentValue", 2))
                        new_sg = int(np.clip(cur_sg + eq_deltas["sub_gain"], 0, 3))
                        arc.renderingControl.SetEQ([("InstanceID", 0), ("EQType", "SubGain"), ("DesiredValue", new_sg)])
                    except Exception:
                        pass

            try:
                cur_sg_val = int(arc.renderingControl.GetEQ([("InstanceID", 0), ("EQType", "SubGain")]).get("CurrentValue", 1))
            except Exception:
                cur_sg_val = 1

            entry = {
                "ts": time.strftime("%H:%M:%S"),
                "mode": "DOLBY_ATMOS_9_1_4",
                "skipped": False,
                "ticks": self.ticks,
                "scene": scene,
                "scene_scores": scores,
                "rms_dbfs": rms_dbfs,
                "target_rms_dbfs": round(self.target_rms_dbfs, 1),
                "reverb_clarity": clarity_mod,
                "reverb_heavy": reverb_heavy,
                "dyn_trim": dyn_trim,
                "bands": bands,
                "crest_db": crest_db,
                "spectral": {**spectral, "deltas": eq_deltas},
                "zones": {
                    "Family Room 2": {
                        "vol": new_v,
                        "bass": arc.bass,
                        "treble": arc.treble,
                        "sub_gain": cur_sg_val,
                        "surround_level": next_sur,
                        "dialog_level": desired_dlg,
                    }
                },
            }
            self.history.append(entry)
            if len(self.history) % 2 == 0:
                ensure_dirs()
                AUTOTUNE_HISTORY_PATH.write_text(json.dumps({"atmos_9_1_4_rsi": self.history[-50:]}, indent=2) + "\n")
            return entry

        # Fallback: 4-zone grouped dynamic steering
        target_rooms = ("Family Room", "Family Room 6", "Family Room 3", "Family Room 2")
        by_target = {name: by_name[name] for name in target_rooms if name in by_name}
        cur_vols = {name: int(z.volume) for name, z in by_target.items()}

        plan = self.compute_dynamic_targets(cur_vols, bands, rms_dbfs, crest_db)
        eq_applied: dict[str, Any] = {}

        if not plan.get("skipped"):
            t_vols = plan["target_vols"]
            eq_deltas = (plan.get("spectral") or {}).get("deltas") or {}

            def _apply_zone(item: tuple[str, soco.SoCo]) -> tuple[str, dict[str, Any]]:
                rname, spk = item
                new_v = t_vols.get(rname)
                if new_v is not None and new_v != cur_vols.get(rname):
                    spk.volume = new_v
                if eq_deltas and rname != "Family Room 2":
                    b_lim = (-2, 0)
                    t_lim = (1, 3) if rname == "Family Room" else ((0, 2) if rname == "Family Room 6" else (-1, 1))
                    if "bass" in eq_deltas:
                        spk.bass = int(np.clip(spk.bass + eq_deltas["bass"], b_lim[0], b_lim[1]))
                    if "treble" in eq_deltas:
                        spk.treble = int(np.clip(spk.treble + eq_deltas["treble"], t_lim[0], t_lim[1]))
                    if "sub_gain" in eq_deltas and getattr(spk, "has_subwoofer", False):
                        try:
                            spk.sub_gain = int(np.clip(int(spk.sub_gain or 0) + eq_deltas["sub_gain"], 0, 2))
                        except Exception:
                            pass
                return rname, {
                    "vol": new_v if new_v is not None else cur_vols.get(rname),
                    "bass": spk.bass,
                    "treble": spk.treble,
                    "sub_gain": getattr(spk, "sub_gain", None),
                }

            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                for rname, st in ex.map(_apply_zone, by_target.items()):
                    eq_applied[rname] = st

        entry = {
            "ts": time.strftime("%H:%M:%S"),
            "mode": "GROUPED_MULTI_ZONE",
            "bands": bands,
            "crest_db": crest_db,
            "reverb_clarity": clarity_mod,
            **plan,
            "zones": eq_applied,
        }
        self.history.append(entry)
        if len(self.history) % 4 == 0:
            ensure_dirs()
            AUTOTUNE_HISTORY_PATH.write_text(json.dumps({"dynamic_rsi": self.history[-50:]}, indent=2) + "\n")
        return entry


_GLOBAL_DYNAMIC_RSI = DynamicSurroundRSI()


def get_dynamic_rsi() -> DynamicSurroundRSI:
    return _GLOBAL_DYNAMIC_RSI


def apply_theater_master_tune(
    front_vol: int = 36,
    arc_vol: int = 12,
    rear_five_vol: int = 12,
    rear_era300_vol: int = 24,
    include_sub_office: bool = False,
) -> dict[str, Any]:
    """Apply the Front-Heavy 7-Speaker Great Room Cinema Default.

    - Front Stage under TV (`Family Room`, stereo 2x Fives + 0ms Bonded Sub 4): vol=36, Bass -2,
      Treble +2, SubGain +1 — natural cinema midrange, crisp dialogue locked to TV, zero shelf boom.
    - Mid-Front Spatial (`Family Room 6`, stereo-paired Era 300 L+R): vol=24, Bass -1, Treble +1.
    - Side Fill (`Family Room 3`, Five): vol=12, Bass -1, Treble 0.
    - Behind-Couch Rear Surround (`Family Room 2`, Arc Ultra on eARC): proportionally balanced at
      vol=12 (~33% of Front Stage), Bass 0, Treble -4, Speech Enhancement OFF, TV Autoplay + Linked Zones.
    """
    zones = [z for z in discover_sonos_zones() if getattr(z, "is_visible", True)]
    by_name = {z.player_name: z for z in zones}
    arc = by_name.get("Family Room 2")
    if not arc:
        raise RuntimeError("Sonos Arc Ultra ('Family Room 2') not found on LAN")

    if not arc.is_coordinator:
        arc.unjoin()
    arc.mute = False
    arc.loudness = False
    arc.audio_delay = 0
    arc.night_mode = False
    arc.bass = 0
    arc.treble = -4
    try:
        arc.renderingControl.SetEQ([("InstanceID", 0), ("EQType", "SpeechEnhanceEnabled"), ("DesiredValue", 0)])
    except Exception:
        pass
    try:
        arc.deviceProperties.SetAutoplayRoomUUID([("RoomUUID", arc.uid), ("Source", "TV")])
        for src in ("TV", ""):
            arc.deviceProperties.SetAutoplayLinkedZones([("IncludeLinkedZones", 1), ("Source", src)])
        arc.switch_to_tv()
    except Exception:
        pass
    arc.volume = arc_vol

    core_plan: dict[str, dict[str, Any]] = {
        "Family Room": {"role": "Front Stage (2x Five + 0ms Sub 4 under TV)", "vol": front_vol, "bass": -2, "treble": 2, "sub_gain": 1},
        "Family Room 6": {"role": "Mid-Front Spatial (Paired Era 300 L+R)", "vol": rear_era300_vol, "bass": -1, "treble": 1},
    }
    if rear_five_vol > 0:
        core_plan["Family Room 3"] = {"role": "Side Fill (Five)", "vol": rear_five_vol, "bass": -1, "treble": 0}

    applied_members = [
        {"room": "Family Room 2", "role": "Balanced Rear Surround (Arc Ultra, Treble -4)", "vol": arc_vol, "bass": 0, "treble": -4}
    ]
    time.sleep(0.3)

    for z in zones:
        if z.uid == arc.uid:
            continue
        if z.player_name in core_plan:
            cfg_sp = core_plan[z.player_name]
            z.mute = False
            z.loudness = False
            z.bass = cfg_sp["bass"]
            z.treble = cfg_sp["treble"]
            if "sub_gain" in cfg_sp and getattr(z, "has_subwoofer", False):
                try:
                    z.sub_enabled = True
                    z.sub_gain = cfg_sp["sub_gain"]
                except Exception:
                    pass
            z.volume = cfg_sp["vol"]
            for _ in range(3):
                z.join(arc)
                time.sleep(0.35)
                if z.group and z.group.coordinator.uid == arc.uid:
                    break
            applied_members.append({"room": z.player_name, **cfg_sp})
        else:
            if z.group and z.group.coordinator.uid == arc.uid:
                try:
                    z.unjoin()
                except Exception:
                    pass

    try:
        arc.switch_to_tv()
    except Exception:
        pass

    actual_group = (
        sorted(m.player_name for m in arc.group.members if getattr(m, "is_visible", True))
        if arc.group
        else [arc.player_name]
    )
    return {
        "anchor": arc.player_name,
        "mode": "front_heavy_7spk_theater_default",
        "is_playing_tv": bool(arc.is_playing_tv),
        "verified_group": actual_group,
        "members": applied_members,
    }


def load_spatial_map() -> dict[str, Any]:
    ensure_dirs()
    if SPATIAL_MAP_PATH.exists():
        try:
            return json.loads(SPATIAL_MAP_PATH.read_text())
        except Exception:
            pass
    return {"updated_at": None, "speakers": {}, "cinema_tune": None}


def save_spatial_map(data: dict[str, Any]) -> None:
    ensure_dirs()
    SPATIAL_MAP_PATH.write_text(json.dumps(data, indent=2) + "\n")


def trigger_single_speaker_sweep(room: str, wav_url: str, volume: int = 38) -> dict[str, Any]:
    zones = discover_sonos_zones()
    z = next((x for x in zones if x.player_name.lower() == room.lower()), None)
    if not z:
        raise KeyError(f"Speaker not found: {room}")
    info = z.get_speaker_info()
    model = info.get("model_name", "Sonos")
    prev_vol = int(z.volume)
    if z.group and len(z.group.members) > 1:
        z.unjoin()
    vol = min(50, volume + (6 if "arc" in model.lower() else 0))
    z.mute = False
    z.volume = vol
    try:
        z.bass = 0
        z.treble = 0
        z.loudness = True
    except Exception:
        pass
    z.play_uri(wav_url, title="Great Room Spatial TV Probe")
    return {"room": z.player_name, "model": model, "prev_volume": prev_vol, "test_volume": vol}


def analyze_and_apply_browser_pcm(
    room: str,
    pcm_f32_bytes: bytes,
    sr: int = SAMPLE_RATE,
    prev_volume: int | None = None,
    apply_changes: bool = True,
    location: str | None = None,
    probe_mode: str = "tv",
) -> dict[str, Any]:
    """Analyze Float32 PCM from iPhone on the couch, classify Great Room presence & location,
    compute behind-TV / surround EQ, and persist to greatroom_spatial_map.json.
    """
    samples = np.frombuffer(pcm_f32_bytes, dtype=np.float32)
    if samples.size < int(sr * 1.5):
        raise ValueError("Recording too short (<1.5s)")

    if probe_mode == "tv":
        inv_filter, _ = get_cached_tv_probe(sr=sr)
    else:
        _, inv_filter, _ = get_cached_sweep_assets(sr=sr if sr in (44100, 48000) else SAMPLE_RATE)

    metrics = analyze_room_recording(samples, inv_filter, sr=sr)

    zones = discover_sonos_zones()
    z = next((x for x in zones if x.player_name.lower() == room.lower()), None)
    model = "Sonos"
    ip = ""
    if z:
        model = z.get_speaker_info().get("model_name", "Sonos")
        ip = z.ip_address
        try:
            z.stop()
        except Exception:
            pass

    # Determine resolved physical location
    if location and location != "auto":
        resolved_loc = location
    elif "arc" in model.lower():
        resolved_loc = "front_center_behind_tv"
    elif metrics["in_room_likely"]:
        resolved_loc = "open_adjacent"
    else:
        resolved_loc = "other_room"

    in_great_room = resolved_loc in GREAT_ROOM_POSITIONS
    rec_bass, rec_treble, notes = compute_eq_from_measurement(metrics, model, location=resolved_loc)

    snr_ok = metrics["snr_db"] >= 8.0
    applied = False
    if z and apply_changes and in_great_room and snr_ok:
        try:
            z.bass = rec_bass
            z.treble = rec_treble
            z.loudness = True
            if "arc" in model.lower():
                z.audio_delay = 0
                z.night_mode = False
                # Behind TV or live Great Room always benefits from DialogLevel=2
                dialog_lvl = 2 if (resolved_loc == "front_center_behind_tv" or metrics["rt60_sec"] >= 0.65) else 1
                z.renderingControl.SetEQ(
                    [("InstanceID", 0), ("EQType", "DialogLevel"), ("DesiredValue", dialog_lvl)]
                )
                notes.append(f"Arc Ultra DialogLevel={dialog_lvl}, AudioDelay=0ms")
            applied = True
        except Exception as exc:
            notes.append(f"EQ apply error: {exc}")
    elif not in_great_room:
        notes.append("Excluded from Great Room Cinema preset (tagged outside Great Room)")
    elif not snr_ok:
        notes.append(f"Low SNR ({metrics['snr_db']}dB) from couch — likely outside Great Room or muffled")

    if z and prev_volume is not None:
        try:
            z.volume = int(prev_volume)
        except Exception:
            pass

    record = {
        "room": room,
        "ip": ip,
        "model": model,
        "location": resolved_loc,
        "in_great_room": in_great_room,
        "sample_rate": sr,
        **metrics,
        "recommended_bass": rec_bass,
        "recommended_treble": rec_treble,
        "applied": applied,
        "notes": notes,
    }

    smap = load_spatial_map()
    smap["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    smap.setdefault("speakers", {})[room] = record
    save_spatial_map(smap)
    return record


def build_and_apply_greatroom_cinema_tune(
    anchor_volume: int = 34,
    group_great_room: bool = True,
) -> dict[str, Any]:
    """Build & apply the Great Room Spatial Cinema preset from the saved couch spatial map.

    - Uses ONLY speakers verified inside the Great Room (excludes bedrooms/office/hallway).
    - Calibrates per-speaker surround volumes relative to measured couch SPL so rear/side
      speakers create smooth cinema immersion without pulling TV dialogue behind the couch.
    - Applies behind-TV Arc Ultra compensation + 0ms HDMI eARC + TV Autoplay Linked Zones.
    - Detects any matching rear/side pair for true 0ms Sonos Dolby Atmos surround bonding.
    """
    smap = load_spatial_map()
    speakers: dict[str, dict[str, Any]] = smap.get("speakers", {})
    gr_speakers = [s for s in speakers.values() if s.get("in_great_room")]
    if not gr_speakers:
        raise RuntimeError("No Great Room speakers mapped yet. Run the couch spatial calibration first.")

    anchor_rec = next(
        (s for s in gr_speakers if "arc" in s.get("model", "").lower()),
        gr_speakers[0],
    )
    anchor_behind_couch = anchor_rec.get("location") == "rear_center_behind_couch"
    has_front_speakers = any(
        s.get("location") in ("front_left", "front_right", "front_center") and s["room"] != anchor_rec["room"]
        for s in gr_speakers
    )
    anchor_spl = float(anchor_rec.get("spl_rel_db", -30.0))

    zones = discover_sonos_zones()
    zone_by_name = {z.player_name.lower(): z for z in zones}
    anchor_z = zone_by_name.get(anchor_rec["room"].lower())
    if not anchor_z:
        raise RuntimeError(f"Anchor speaker '{anchor_rec['room']}' not reachable on LAN")

    # Configure anchor soundbar for HDMI eARC Dolby Atmos + behind-TV compensation
    if not anchor_z.is_coordinator:
        anchor_z.unjoin()
    anchor_z.volume = anchor_volume
    anchor_z.bass = int(anchor_rec.get("recommended_bass", 1))
    anchor_z.treble = int(anchor_rec.get("recommended_treble", 2))
    anchor_z.loudness = True
    if getattr(anchor_z, "is_soundbar", False) or "arc" in anchor_rec.get("model", "").lower():
        try:
            anchor_z.audio_delay = 0
            anchor_z.night_mode = False
            anchor_z.renderingControl.SetEQ([("InstanceID", 0), ("EQType", "DialogLevel"), ("DesiredValue", 2)])
            anchor_z.deviceProperties.SetAutoplayRoomUUID([("RoomUUID", anchor_z.uid), ("Source", "TV")])
            anchor_z.deviceProperties.SetAutoplayLinkedZones([("IncludeLinkedZones", 1), ("Source", "TV")])
            anchor_z.switch_to_tv()
        except Exception:
            pass

    active_layout: list[dict[str, Any]] = [
        {
            "room": anchor_rec["room"],
            "model": anchor_rec["model"],
            "location": anchor_rec["location"],
            "volume": anchor_volume,
            "bass": anchor_rec.get("recommended_bass", 1),
            "treble": anchor_rec.get("recommended_treble", 2),
        }
    ]

    gr_names = {s["room"].lower() for s in gr_speakers}
    for z in zones:
        if z.uid == anchor_z.uid:
            continue
        if z.player_name.lower() in gr_names:
            rec = speakers[z.player_name]
            loc = rec.get("location", "open_adjacent")
            if anchor_behind_couch and has_front_speakers and loc in ("front_left", "front_right", "front_center"):
                # Pull soundstage forward toward the TV when Arc Ultra sits behind the couch
                role_offset_db = +3.5
                max_vol = min(55, anchor_volume + 10)
            else:
                role_offset_db = SPATIAL_ROLE_OFFSET_DB.get(loc, -5.0)
                max_vol = max(12, anchor_volume - 4)
            measured_delta = float(rec.get("spl_rel_db", anchor_spl)) - anchor_spl
            desired_delta_db = role_offset_db - measured_delta
            vol_step_delta = int(round(desired_delta_db / 0.65))
            target_vol = int(np.clip(anchor_volume + vol_step_delta, 10, max_vol))

            try:
                z.bass = int(rec.get("recommended_bass", 0))
                z.treble = int(rec.get("recommended_treble", 0))
                z.loudness = True
                z.volume = target_vol
                if group_great_room:
                    z.join(anchor_z)
            except Exception:
                pass
            active_layout.append(
                {
                    "room": z.player_name,
                    "model": rec.get("model", ""),
                    "location": rec.get("location", ""),
                    "volume": target_vol,
                    "bass": rec.get("recommended_bass", 0),
                    "treble": rec.get("recommended_treble", 0),
                }
            )
        else:
            # Exclude non-Great-Room speakers from the cinema group
            if z.group and z.group.coordinator.uid == anchor_z.uid:
                try:
                    z.unjoin()
                except Exception:
                    pass

    # Detect matching physical surround pair in the Great Room for true 0ms Dolby Atmos bonding
    non_anchor = [s for s in gr_speakers if s["room"] != anchor_rec["room"]]
    by_model: dict[str, list[dict[str, Any]]] = {}
    for s in non_anchor:
        by_model.setdefault(s["model"], []).append(s)
    bonding_advice: list[str] = [
        "Move Sub 4 from 'Office' -> 'Family Room 2' (Arc Ultra) in Sonos App for 0ms wireless Dolby Atmos bass."
    ]
    for model_name, lst in by_model.items():
        if len(lst) >= 2:
            rears = [x for x in lst if "rear" in x.get("location", "") or "side" in x.get("location", "")]
            pair = (rears if len(rears) >= 2 else lst)[:2]
            bonding_advice.append(
                f"True 0ms Dolby Atmos Surrounds candidate: bond '{pair[0]['room']}' ({pair[0]['location']}) + "
                f"'{pair[1]['room']}' ({pair[1]['location']}) [{model_name}] to '{anchor_rec['room']}' in Sonos App -> Add Surrounds!"
            )
    if anchor_rec.get("location") == "rear_center_behind_couch":
        bonding_advice.append(
            "Arc Ultra is behind the couch: tuned softer close-ear highs and lifted front TV-wall speakers to pull voices forward toward the 65\" screen. "
            "For true front-anchored 0ms Dolby Atmos long-term, moving Arc Ultra under the front TV (or routing Wireless One Connect near the front wall) gives the biggest spatial jump."
        )

    tune = {
        "applied_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "anchor": anchor_rec["room"],
        "great_room_speakers": active_layout,
        "excluded_rooms": sorted(s["room"] for s in speakers.values() if not s.get("in_great_room")),
        "bonding_advice": bonding_advice,
    }
    smap["cinema_tune"] = tune
    save_spatial_map(smap)
    return tune


# Keep CLI Continuity/USB mic calibrator cleanly available too
class PersistentMicRecorder:
    def __init__(self, device_idx: int, samplerate: int = SAMPLE_RATE):
        self.device_idx = device_idx
        self.samplerate = samplerate
        self._q: queue.Queue[np.ndarray] = queue.Queue()
        self._capturing = False
        self._stream: sd.InputStream | None = None

    def _callback(self, indata: np.ndarray, _frames: int, _time_info: Any, _status: Any) -> None:
        if self._capturing:
            self._q.put(indata[:, 0].copy())

    def open_and_warmup(self, timeout: float = 8.0) -> float:
        self._stream = sd.InputStream(
            device=self.device_idx, samplerate=self.samplerate, channels=1,
            dtype="float32", blocksize=2048, callback=self._callback,
        )
        self._stream.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            sample = self.capture(0.4)
            rms = float(np.sqrt(np.mean(sample.astype(np.float64) ** 2)))
            if rms > 1e-6:
                return round(20.0 * math.log10(rms), 1)
            time.sleep(0.25)
        lan_ip = get_local_lan_ip()
        raise RuntimeError(f"Microphone returned silence. Use the Wi-Fi iPhone calibrator at https://{lan_ip}:8791/calibrate instead.")

    def capture(self, duration_sec: float) -> np.ndarray:
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        needed = int(round(duration_sec * self.samplerate))
        chunks: list[np.ndarray] = []
        got = 0
        self._capturing = True
        deadline = time.monotonic() + duration_sec + 3.0
        try:
            while got < needed and time.monotonic() < deadline:
                try:
                    blk = self._q.get(timeout=0.5)
                    chunks.append(blk)
                    got += len(blk)
                except queue.Empty:
                    continue
        finally:
            self._capturing = False
        return np.concatenate(chunks)[:needed] if chunks else np.zeros(needed, dtype=np.float32)

    def close(self) -> None:
        self._capturing = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


def find_input_device(mic_query: str | None = None) -> tuple[int, str, int]:
    devices = sd.query_devices()
    if mic_query:
        q = mic_query.lower()
        for idx, d in enumerate(devices):
            if d["max_input_channels"] > 0 and q in d["name"].lower():
                return idx, d["name"], int(d["default_samplerate"])
        raise RuntimeError(f"Microphone matching '{mic_query}' not found.")
    default_idx = sd.default.device[0]
    if default_idx is None or default_idx < 0:
        raise RuntimeError("No audio input microphone found.")
    d = devices[int(default_idx)]
    return int(default_idx), d["name"], int(d["default_samplerate"])


def calibrate_greatroom(
    rooms: list[str] | None = None,
    mic_name: str | None = None,
    test_volume: int = 36,
    apply_changes: bool = True,
    progress_cb=None,
) -> dict[str, Any]:
    dev_idx, resolved_mic, dev_sr = find_input_device(mic_name)
    sr = dev_sr if dev_sr in (44100, 48000) else SAMPLE_RATE
    zones = discover_sonos_zones()
    targets = [z for z in zones if (not rooms or z.player_name.lower() in {r.lower() for r in rooms})]
    saved_volumes = {z.player_name: int(z.volume) for z in targets}
    inv_filter, wav_bytes = get_cached_tv_probe(sr=sr)
    wav_srv, wav_url = _start_temp_wav_server(wav_bytes)
    mic = PersistentMicRecorder(dev_idx, samplerate=sr)
    results = []
    try:
        floor_db = mic.open_and_warmup(timeout=8.0)
        if progress_cb:
            progress_cb(0, len(targets), resolved_mic, f"{sr}Hz", f"mic live ({floor_db} dBFS)")
        for idx, z in enumerate(targets, start=1):
            info = z.get_speaker_info()
            model = info.get("model_name", "Sonos")
            if progress_cb:
                progress_cb(idx, len(targets), z.player_name, model, "playing TV probe")
            z.mute = False
            z.volume = min(48, test_volume)
            threading.Thread(target=lambda sp=z: (time.sleep(0.3), sp.play_uri(wav_url)), daemon=True).start()
            rec = mic.capture(6.5)
            z.stop()
            m = analyze_room_recording(rec, inv_filter, sr=sr)
            results.append({"room": z.player_name, "model": model, **m})
    finally:
        mic.close()
        wav_srv.shutdown()
        wav_srv.server_close()
        for z in targets:
            try:
                z.volume = saved_volumes.get(z.player_name, 15)
            except Exception:
                pass
    return {"microphone": resolved_mic, "results": results}
