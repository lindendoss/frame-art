"""Samsung Smart TV anti-spyware / ACR DNS sinkhole & privacy hardening guide."""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dnslib import A, AAAA, QTYPE, RCODE, RR, DNSRecord

from frame_art.config import DNS_LOG_PATH, FrameConfig, ensure_dirs, get_local_lan_ip

# Never block NTP / time sync so TLS certificates & TV clock stay healthy
ALLOWLIST_SUFFIXES: tuple[str, ...] = (
    "time.samsungcloudsolution.com",
    "pool.ntp.org",
    "time.google.com",
    "time.apple.com",
    "time.cloudflare.com",
)

# Curated Samsung TV ACR (Automatic Content Recognition), telemetry, analytics & ad domains
# (consolidated from Firebog SamsungSmart, Perflyst SmartTV, and NextDNS Samsung tracking lists)
SAMSUNG_SPYWARE_SUFFIXES: tuple[str, ...] = (
    # ACR / Viewing Information Services (screen fingerprinting)
    "samsungacr.com",
    "acr0.samsungcloudsolution.com",
    "acr-us-prd.samsungcloud.tv",
    "acr-eu-prd.samsungcloud.tv",
    "acr-ap-prd.samsungcloud.tv",
    "dpu.samsungelectronics.com",
    "tvx.adgrx.com",
    # Samsung Ads & AdHub
    "samsungads.com",
    "samsungadhub.com",
    "ads.samsung.com",
    "ad.samsungadhub.com",
    "rd.samsungadhub.com",
    "config.samsungads.com",
    "events.samsungads.com",
    "gpm.samsungqbe.com",
    "samsungqbe.com",
    "scs.samsungqbe.com",
    "osb-apps.samsungqbe.com",
    "osb-v2.samsungqbe.com",
    "osb-ussvc.samsungqbe.com",
    # Telemetry, crash logs, diagnostics & analytics
    "analytics.samsung.com",
    "smetrics.samsung.com",
    "nmetrics.samsung.com",
    "log.samsungcloud.tv",
    "events.samsungcloud.tv",
    "metrics.samsungcloud.tv",
    "config.samsungcloud.tv",
    "urs.samsungcloud.tv",
    "musicid.samsungcloud.tv",
    "yosemite.samsungcloud.tv",
    "us-api.samsungyosemite.com",
    "prderrordumphsm.samsungcloudplatform.com",
    "notice.samsungcloudsolution.com",
    "noticecdn.samsungcloudsolution.com",
    "noticefile.samsungcloudsolution.com",
    "oempprd.samsungcloudsolution.com",
    "oempprd.samsungcloudsolution.net",
    "configprd.samsungcloudsolution.net",
    "lcprd1.samsungcloudsolution.net",
    "vdterms.samsungcloudsolution.com",
    "kpu.samsungelectronics.com",
    "samsungrm.net",
    "game.internetat.tv",
    "samsungtvplus.com",
    "vd.emp.prd.s3.amazonaws.com",
    "az43064.vo.msecnd.net",
    "d179kwmlpc4o47.cloudfront.net",
    "d1jwpcr0q4pcq0.cloudfront.net",
    "d2tnx644ijgq6i.cloudfront.net",
    "d3mjsomixevyw7.cloudfront.net",
    "d37ju0xanoz6gh.cloudfront.net",
    # Third-party Smart TV ad & tracking networks
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "scorecardresearch.com",
    "demdex.net",
    "omtrdc.net",
    "innovid.com",
    "spotxchange.com",
    "freewheel.tv",
    "tremorhub.com",
    "moatads.com",
    "pubmatic.com",
    "rubiconproject.com",
    "openx.net",
)

FIRMWARE_UPDATE_SUFFIXES: tuple[str, ...] = (
    "otn.samsungcloudcdn.com",
    "otnprd10.samsungcloudsolution.net",
    "otnprd11.samsungcloudsolution.net",
    "otnprd8.samsungcloudsolution.net",
    "otnprd9.samsungcloudsolution.net",
)


class SpywareFilter:
    """Fast domain matcher for Samsung Smart TV spyware, ACR, and ad endpoints."""

    def __init__(
        self,
        block_firmware_updates: bool = False,
        extra_blocked: list[str] | None = None,
    ):
        blocked = list(SAMSUNG_SPYWARE_SUFFIXES)
        if block_firmware_updates:
            blocked.extend(FIRMWARE_UPDATE_SUFFIXES)
        if extra_blocked:
            blocked.extend(extra_blocked)
        self.blocked_suffixes = tuple(sorted({d.strip().lower().rstrip(".") for d in blocked if d.strip()}))
        self.allow_suffixes = ALLOWLIST_SUFFIXES

    def is_blocked(self, domain: str) -> bool:
        d = domain.strip().lower().rstrip(".")
        if not d:
            return False
        for allow in self.allow_suffixes:
            if d == allow or d.endswith("." + allow):
                return False
        for suffix in self.blocked_suffixes:
            if d == suffix or d.endswith("." + suffix):
                return True
        return False

    def export_hosts(self) -> str:
        lines = [
            "# Samsung The Frame TV Anti-Spyware / ACR / Telemetry Blocklist",
            "# Compatible with Pi-hole, AdGuard Home, NextDNS, and /etc/hosts",
            "",
        ]
        for dom in self.blocked_suffixes:
            lines.append(f"0.0.0.0 {dom}")
        return "\n".join(lines) + "\n"


@dataclass
class ShieldStats:
    started_at: float = field(default_factory=time.time)
    total_queries: int = 0
    blocked_queries: int = 0
    allowed_queries: int = 0
    recent_events: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=150))

    def snapshot(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "uptime_sec": int(time.time() - self.started_at),
            "total_queries": self.total_queries,
            "blocked_queries": self.blocked_queries,
            "allowed_queries": self.allowed_queries,
            "recent_events": list(self.recent_events),
        }


async def _forward_udp_dns(query_bytes: bytes, upstream_ip: str, timeout: float = 3.0) -> bytes | None:
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[bytes] = loop.create_future()

    class _ClientProto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            if not fut.done():
                fut.set_result(data)

        def error_received(self, exc: Exception) -> None:
            if not fut.done():
                fut.set_exception(exc)

    transport, _ = await loop.create_datagram_endpoint(
        _ClientProto, remote_addr=(upstream_ip, 53)
    )
    try:
        transport.sendto(query_bytes)
        return await asyncio.wait_for(fut, timeout=timeout)
    except Exception:
        return None
    finally:
        transport.close()


class DnsShieldServer:
    """Async UDP DNS proxy that sinkholes Samsung spyware/ACR domains and logs activity."""

    def __init__(self, cfg: FrameConfig, bind_host: str | None = None, port: int | None = None):
        self.cfg = cfg
        self.bind_host = bind_host or cfg.dns_bind_host
        self.port = port if port is not None else cfg.dns_port
        self.filter = SpywareFilter(
            block_firmware_updates=cfg.block_firmware_updates,
            extra_blocked=cfg.extra_blocked_domains,
        )
        self.stats = ShieldStats()
        self._transport: asyncio.DatagramTransport | None = None

    def build_blocked_reply(self, req: DNSRecord) -> bytes:
        reply = req.reply()
        qname = req.q.qname
        qtype = req.q.qtype
        if qtype == QTYPE.A:
            reply.add_answer(RR(qname, QTYPE.A, rdata=A("0.0.0.0"), ttl=300))
        elif qtype == QTYPE.AAAA:
            reply.add_answer(RR(qname, QTYPE.AAAA, rdata=AAAA("::"), ttl=300))
        else:
            reply.header.rcode = RCODE.NXDOMAIN
        return reply.pack()

    async def handle_datagram(self, data: bytes, addr: tuple[str, int]) -> bytes | None:
        try:
            req = DNSRecord.parse(data)
        except Exception:
            return None

        qname = str(req.q.qname).rstrip(".")
        qtype = QTYPE.get(req.q.qtype, str(req.q.qtype))
        blocked = self.filter.is_blocked(qname)

        self.stats.total_queries += 1
        if blocked:
            self.stats.blocked_queries += 1
        else:
            self.stats.allowed_queries += 1

        event = {
            "ts": time.strftime("%H:%M:%S"),
            "client": addr[0],
            "domain": qname,
            "qtype": qtype,
            "action": "BLOCKED" if blocked else "ALLOW",
        }
        self.stats.recent_events.appendleft(event)
        if self.stats.total_queries % 5 == 0 or blocked:
            self._persist_stats()

        if blocked:
            return self.build_blocked_reply(req)
        return await _forward_udp_dns(data, self.cfg.upstream_dns)

    def _persist_stats(self) -> None:
        try:
            ensure_dirs()
            DNS_LOG_PATH.write_text(json.dumps(self.stats.snapshot(), indent=2) + "\n")
        except Exception:
            pass

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        server = self

        class _ServerProto(asyncio.DatagramProtocol):
            def connection_made(self, transport: asyncio.BaseTransport) -> None:
                server._transport = transport  # type: ignore[assignment]

            def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
                asyncio.create_task(self._respond(data, addr))

            async def _respond(self, data: bytes, addr: tuple[str, int]) -> None:
                resp = await server.handle_datagram(data, addr)
                if resp and server._transport:
                    server._transport.sendto(resp, addr)

        await loop.create_datagram_endpoint(
            _ServerProto, local_addr=(self.bind_host, self.port)
        )
        self._persist_stats()

    def stop(self) -> None:
        if self._transport:
            self._transport.close()
            self._transport = None


def load_dns_shield_stats() -> dict[str, Any]:
    if DNS_LOG_PATH.exists():
        try:
            return json.loads(DNS_LOG_PATH.read_text())
        except Exception:
            pass
    return {"total_queries": 0, "blocked_queries": 0, "allowed_queries": 0, "recent_events": []}


def privacy_lockdown_guide(cfg: FrameConfig) -> str:
    mac_ip = get_local_lan_ip()
    return f"""
========================================================================
  SAMSUNG THE FRAME ({cfg.tv_model} @ {cfg.tv_ip}) — ANTI-SPYWARE GUIDE
========================================================================

1. TURN OFF BUILT-IN ACR & AD TRACKING (ON THE TV — 60 SECONDS)
   Using your Samsung remote:
   • Home -> Settings (gear) -> All Settings -> General & Privacy
     -> Terms & Privacy -> Privacy Choices:
       [OFF] Viewing Information Services     (disables ACR screen fingerprinting!)
       [OFF] Interest-Based Advertisements    (disables ad targeting/profiling)
       [OFF] Voice Recognition Services       (stops cloud voice recording)
       [OFF] Samsung Privacy Policy / Tailored Ads (opt out if listed)
   • Settings -> All Settings -> General & Privacy -> Start Screen Option:
       [OFF] Start with Smart Hub Home        (stops ad ribbon on power-on)
       [OFF] Autorun Last App
   • Settings -> All Settings -> Support -> Device Care / Self Diagnosis
       -> disable any diagnostic data / error reporting options.

2. NETWORK-LEVEL SPYWARE SHIELD (BLOCKS BACKGROUND TELEMETRY & ADS)
   Option A — Smart Apps + Spyware Blocked (Recommended):
     1) Start the local DNS Shield on this Mac:
          sudo uv run frame-art dns-shield --port 53
     2) On the TV: Settings -> All Settings -> Connection -> Network
        -> Network Status -> IP Settings -> DNS Setting -> Enter Manually
        -> Set DNS Server to: {mac_ip}
     3) Your TV keeps Netflix/YouTube/etc. while {len(SAMSUNG_SPYWARE_SUFFIXES)} Samsung ACR,
        telemetry, and ad domains are sinkholed locally in real time.

   Option B — 100% Air-Gapped Offline Art Frame (Maximum Privacy, Zero Cloud):
     If you use an Apple TV / external streamer and NEVER need TV apps:
     • On the TV: Settings -> Connection -> Network -> Network Status -> IP Settings:
         IP Setting: Enter Manually
         IP Address: {cfg.tv_ip or '<your-tv-ip>'}
         Subnet Mask: 255.255.255.0
         Gateway:     <unused-lan-ip>   (non-existent local gateway -> zero internet!)
         DNS Server:  127.0.0.1
     • Result: The TV CANNOT contact any Samsung server on the internet, yet
       our local Mac ({mac_ip}) STILL controls Art Mode and uploads 4K art
       directly over LAN port 8002!

   Option C — Export Blocklist for Eero / NextDNS / Pi-hole / AdGuard:
     Run: uv run frame-art privacy --export-blocklist data/samsung-spyware-blocklist.txt
""".strip()
