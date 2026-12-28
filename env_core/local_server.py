"""Shared Local HTTP Server Binding & LAN IP Utilities (`env_core.local_server`).

Prevents Windows `SO_REUSEADDR` silent dual-bind port hijacking via `SO_EXCLUSIVEADDRUSE`
+ active TCP connect probing before stepping to the next free port.
"""

from __future__ import annotations

import http.server
import socket
from typing import Any, Optional, Tuple


class ExclusiveThreadingHTTPServer(http.server.ThreadingHTTPServer):
    """ThreadingHTTPServer that prevents Windows dual-bind silent port hijacking."""

    allow_reuse_address = False
    request_queue_size = 128

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


def is_port_listening(host: str, port: int, timeout: float = 0.15) -> bool:
    """Active IPv4 TCP connect probe catching older servers bound with SO_REUSEADDR."""
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "", "::", "localhost") else host
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((probe_host, port)) == 0
    except OSError:
        return False
    finally:
        sock.close()


def bind_local_server(
    host: str,
    port: int,
    handler_cls: Any,
    *,
    auto_port: bool = True,
    max_tries: int = 25,
    label: str = "Local Studio",
) -> Tuple[http.server.ThreadingHTTPServer, int, Optional[int]]:
    """Bind a local HTTP studio exclusively, stepping to a free port if occupied.

    Returns:
        (httpd, bound_port, occupied_requested_port_or_None)
    """
    attempts = range(port, port + max_tries) if auto_port else [port]
    occupied_original: Optional[int] = None
    last_err: Optional[Exception] = None
    has_exclusive = hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    for cand in attempts:
        # On Windows, SO_EXCLUSIVEADDRUSE rejects already-bound ports synchronously without a 200ms connect probe
        if not has_exclusive and is_port_listening(host, cand):
            if cand == port:
                occupied_original = port
            last_err = OSError(f"Port {cand} on {host} is already listening (another server is active).")
            continue
        try:
            httpd = ExclusiveThreadingHTTPServer((host, cand), handler_cls)
            bound_port = int(httpd.server_address[1])
            return httpd, bound_port, occupied_original
        except OSError as exc:
            if cand == port:
                occupied_original = port
            last_err = exc
            continue

    raise OSError(
        f"Could not bind {label} on {host}:{port}"
        + (f"..{port + max_tries - 1}" if auto_port else " (--strict-port)")
        + f": {last_err}"
    )


def detect_lan_ip() -> str:
    """Best-effort detection of the primary local network IPv4 address (no packets sent)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        sock.close()

    try:
        hostname_ip = socket.gethostbyname(socket.gethostname())
        if hostname_ip and not hostname_ip.startswith("127."):
            return hostname_ip
    except OSError:
        pass
    return "127.0.0.1"
