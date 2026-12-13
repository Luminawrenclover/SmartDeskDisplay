"""Zero-config LAN discovery: UDP broadcast responder + lightweight mDNS (_smartdesk._tcp.local.)."""
from __future__ import annotations

import asyncio
import json
import logging
import socket
import struct
from typing import Optional

logger = logging.getLogger("SmartDesk.Discovery")

DISCOVERY_UDP_PORT = 18000
MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
SERVICE_TYPE = "_smartdesk._tcp.local."
SERVICE_INSTANCE = "SmartDesk-Server._smartdesk._tcp.local."
HOST_LOCAL = "smartdesk-server.local."


def detect_lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return "127.0.0.1"


class _UdpDiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self, port: int, version: str):
        self.http_port = port
        self.version = version
        self.transport: Optional[asyncio.DatagramTransport] = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            msg = data.decode("utf-8", errors="ignore").strip()
        except Exception:
            return
        if not msg.startswith("SMARTDESK_DISCOVER"):
            return
        lan_ip = detect_lan_ip()
        payload = json.dumps(
            {
                "service": "smartdesk",
                "version": self.version,
                "host": lan_ip,
                "port": self.http_port,
                "server_url": f"http://{lan_ip}:{self.http_port}",
                "ota_url": f"http://{lan_ip}:{self.http_port}/api/ota",
                "ws_url": f"ws://{lan_ip}:{self.http_port}/ws/v1/",
            },
            separators=(",", ":"),
        ).encode("utf-8")
        if self.transport:
            self.transport.sendto(payload, addr)
            logger.debug("[DISCOVERY] Replied UDP probe from %s:%d -> %s:%d", addr[0], addr[1], lan_ip, self.http_port)


def _encode_dns_name(name: str) -> bytes:
    out = bytearray()
    for part in name.strip(".").split("."):
        b = part.encode("utf-8")
        out.append(len(b))
        out.extend(b)
    out.append(0)
    return bytes(out)


def _build_mdns_response(lan_ip: str, port: int) -> bytes:
    """Build a standard RFC 6762 mDNS response packet advertising _smartdesk._tcp.local."""
    header = struct.pack("!HHHHHH", 0, 0x8400, 0, 4, 0, 0)
    ptr_rdata = _encode_dns_name(SERVICE_INSTANCE)
    srv_rdata = struct.pack("!HHH", 0, 0, port) + _encode_dns_name(HOST_LOCAL)
    txt_items = [b"path=/api/ota", f"port={port}".encode("ascii"), b"proto=smartdesk"]
    txt_rdata = b"".join(bytes([len(t)]) + t for t in txt_items)
    try:
        a_rdata = socket.inet_aton(lan_ip)
    except OSError:
        a_rdata = socket.inet_aton("127.0.0.1")

    def rr(name: str, rtype: int, rdata: bytes, ttl: int = 120) -> bytes:
        return _encode_dns_name(name) + struct.pack("!HHIH", rtype, 0x0001, ttl, len(rdata)) + rdata

    answers = (
        rr(SERVICE_TYPE, 12, ptr_rdata)
        + rr(SERVICE_INSTANCE, 33, srv_rdata)
        + rr(SERVICE_INSTANCE, 16, txt_rdata)
        + rr(HOST_LOCAL, 1, a_rdata)
    )
    return header + answers


class _MdnsResponderProtocol(asyncio.DatagramProtocol):
    def __init__(self, port: int):
        self.http_port = port
        self.transport: Optional[asyncio.DatagramTransport] = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) < 12:
            return
        flags = struct.unpack("!H", data[2:4])[0]
        if flags & 0x8000:
            return  # Ignore responses
        lower = data.lower()
        if b"_smartdesk" in lower or b"smartdesk-server" in lower:
            lan_ip = detect_lan_ip()
            pkt = _build_mdns_response(lan_ip, self.http_port)
            if self.transport:
                try:
                    self.transport.sendto(pkt, (MDNS_ADDR, MDNS_PORT))
                except OSError:
                    pass


class DiscoveryService:
    """Manages UDP broadcast discovery and optional mDNS advertising."""

    def __init__(self, http_port: int = 8000, version: str = "0.5.0", udp_port: int = DISCOVERY_UDP_PORT):
        self.http_port = http_port
        self.version = version
        self.udp_port = udp_port
        self._udp_transport: Optional[asyncio.DatagramTransport] = None
        self._mdns_transport: Optional[asyncio.DatagramTransport] = None
        self._zeroconf = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        # 1. Always start zero-dep UDP broadcast discovery responder
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("0.0.0.0", self.udp_port))
            self._udp_transport, _ = await loop.create_datagram_endpoint(
                lambda: _UdpDiscoveryProtocol(self.http_port, self.version),
                sock=sock,
            )
            logger.info("[DISCOVERY] 局域网 UDP 自动发现服务已启动 (UDP :%d)", self.udp_port)
        except OSError as exc:
            logger.warning("[DISCOVERY] UDP 发现服务未启动 (%s)，不影响手动地址连接", exc)

        # 2. Try zeroconf if installed; otherwise start built-in lightweight mDNS responder
        if not self._try_start_zeroconf():
            await self._try_start_builtin_mdns(loop)

    def _try_start_zeroconf(self) -> bool:
        try:
            from zeroconf import ServiceInfo, Zeroconf  # type: ignore

            lan_ip = detect_lan_ip()
            info = ServiceInfo(
                SERVICE_TYPE,
                SERVICE_INSTANCE,
                addresses=[socket.inet_aton(lan_ip)],
                port=self.http_port,
                properties={"path": "/api/ota", "version": self.version},
                server=HOST_LOCAL,
            )
            zc = Zeroconf()
            zc.register_service(info)
            self._zeroconf = (zc, info)
            logger.info("[DISCOVERY] mDNS (zeroconf) 已广播 _smartdesk._tcp.local -> %s:%d", lan_ip, self.http_port)
            return True
        except Exception:
            return False

    async def _try_start_builtin_mdns(self, loop: asyncio.AbstractEventLoop) -> None:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.bind(("", MDNS_PORT))
            mreq = struct.pack("4s4s", socket.inet_aton(MDNS_ADDR), socket.inet_aton("0.0.0.0"))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            self._mdns_transport, _ = await loop.create_datagram_endpoint(
                lambda: _MdnsResponderProtocol(self.http_port),
                sock=sock,
            )
            logger.info("[DISCOVERY] 内置轻量 mDNS 响应器已启动 (_smartdesk._tcp.local)")
        except OSError as exc:
            logger.debug("[DISCOVERY] 轻量 mDNS 未启用 (%s)，使用 UDP 发现兜底", exc)

    async def stop(self) -> None:
        if self._udp_transport:
            self._udp_transport.close()
            self._udp_transport = None
        if self._mdns_transport:
            self._mdns_transport.close()
            self._mdns_transport = None
        if self._zeroconf:
            try:
                zc, info = self._zeroconf
                zc.unregister_service(info)
                zc.close()
            except Exception:
                pass
            self._zeroconf = None
