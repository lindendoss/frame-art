"""Configuration, local state paths, and LAN discovery for Samsung The Frame TV."""

from __future__ import annotations

import json
import socket
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
GALLERY_DIR = PROJECT_ROOT / "gallery"
CUSTOM_DIR = GALLERY_DIR / "custom"
CONFIG_PATH = DATA_DIR / "config.json"
TOKEN_PATH = DATA_DIR / "tv_token.txt"
STATE_PATH = DATA_DIR / "art_state.json"
DNS_LOG_PATH = DATA_DIR / "dns_shield_log.json"

DEFAULT_TV_IP = ""
DEFAULT_TV_PORT = 8002
DEFAULT_TV_NAME = "FrameArtGallery"


@dataclass
class FrameConfig:
    tv_ip: str = DEFAULT_TV_IP
    tv_port: int = DEFAULT_TV_PORT
    tv_mac: str = ""
    tv_model: str = "Samsung The Frame"
    tv_name: str = '65" The Frame'
    client_name: str = DEFAULT_TV_NAME
    token_file: str = str(TOKEN_PATH)
    matte: str = "none"
    framing_mode: str = "parchment"  # parchment | cover | smart | matte
    matte_color: str = "#C5B89F"
    rotation_minutes: int = 30
    mood_schedule: bool = True
    max_tv_uploads: int = 16
    upstream_dns: str = "1.1.1.1"
    dns_bind_host: str = "0.0.0.0"
    dns_port: int = 53
    web_host: str = "0.0.0.0"
    web_port: int = 8790
    block_firmware_updates: bool = False
    extra_blocked_domains: list[str] = field(default_factory=list)
    sonos_anchor_room: str = "Family Room 2"  # Sonos Arc Ultra
    sonos_tv_preset: str = "whole_home"  # arc_only | family_room | whole_home
    sonos_audio_mode: str = "earc"  # earc | bluetooth
    sonos_custom_rooms: list[str] = field(default_factory=list)


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    GALLERY_DIR.mkdir(parents=True, exist_ok=True)
    CUSTOM_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> FrameConfig:
    ensure_dirs()
    if CONFIG_PATH.exists():
        raw = json.loads(CONFIG_PATH.read_text())
        valid = {k: v for k, v in raw.items() if k in FrameConfig.__dataclass_fields__}
        return FrameConfig(**valid)
    cfg = FrameConfig()
    save_config(cfg)
    return cfg


def save_config(cfg: FrameConfig) -> None:
    ensure_dirs()
    CONFIG_PATH.write_text(json.dumps(asdict(cfg), indent=2) + "\n")


def get_local_lan_ip() -> str:
    """Return the primary LAN IP of this host."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("1.1.1.1", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def discover_samsung_tvs(timeout: float = 2.5) -> list[dict[str, Any]]:
    """Discover Samsung Smart TVs on the LAN via SSDP + REST API v2 inspection."""
    ssdp_req = (
        "M-SEARCH * HTTP/1.1\r\n"
        "HOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 2\r\n"
        "ST: ssdp:all\r\n\r\n"
    ).encode()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.settimeout(timeout)
    candidate_ips: set[str] = set()
    try:
        sock.sendto(ssdp_req, ("239.255.255.250", 1900))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                break
            text = data.decode(errors="ignore").lower()
            if "samsung" in text or ":7678/" in text or ":9197/" in text:
                candidate_ips.add(addr[0])
    finally:
        sock.close()

    tvs: list[dict[str, Any]] = []
    with httpx.Client(timeout=3.0, verify=False) as client:
        for ip in sorted(candidate_ips):
            info = fetch_tv_rest_info(ip, client=client)
            if info:
                tvs.append(info)
    return tvs


def fetch_tv_rest_info(ip: str, client: httpx.Client | None = None) -> dict[str, Any] | None:
    """Query Samsung TV REST API v2 on port 8001 (fallback 8002)."""
    owns_client = client is None
    client = client or httpx.Client(timeout=3.0, verify=False)
    try:
        for url in (f"http://{ip}:8001/api/v2/", f"https://{ip}:8002/api/v2/"):
            try:
                r = client.get(url)
                if r.status_code == 200:
                    payload = r.json()
                    dev = payload.get("device", {})
                    return {
                        "ip": ip,
                        "name": dev.get("name", payload.get("name", "Samsung TV")).replace("&quot;", '"'),
                        "model": dev.get("modelName", dev.get("model", "Unknown")),
                        "model_code": dev.get("model", ""),
                        "resolution": dev.get("resolution", "Unknown"),
                        "mac": dev.get("wifiMac", ""),
                        "os": dev.get("OS", "Tizen"),
                        "frame_support": str(dev.get("FrameTVSupport", "")).lower() == "true",
                        "token_auth": str(dev.get("TokenAuthSupport", "")).lower() == "true",
                        "power_state": dev.get("PowerState", "unknown"),
                        "smart_hub_agreement": str(dev.get("smartHubAgreement", "")).lower() == "true",
                        "raw": payload,
                    }
            except Exception:
                continue
        return None
    finally:
        if owns_client:
            client.close()
