"""Explicit private UI origins; this never changes the native Runner transport."""

import re
from ipaddress import IPv4Address, ip_address, ip_network
from urllib.parse import urlsplit

from app.config import get_settings

PRIVATE_NETWORKS = tuple(
    ip_network(value)
    for value in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
    )
)
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "testserver"}
DEFAULT_PORT_SUFFIX = {"http": ":80", "https": ":443"}


def canonical_origin(value: str) -> str:
    """Compare HTTP origins by hostname case and their scheme's default port."""
    scheme, _, authority = value.partition("://")
    suffix = DEFAULT_PORT_SUFFIX.get(scheme)
    if suffix and authority.isascii():
        return f"{scheme}://{authority.lower().removesuffix(suffix)}"
    return value


def _matches_authority(origin: str, authority: str) -> bool:
    scheme, _, _ = origin.partition("://")
    return canonical_origin(f"{scheme}://{authority}") == canonical_origin(origin)


def private_ipv4(value: str) -> bool:
    try:
        address = ip_address(value)
    except ValueError:
        return False
    return isinstance(address, IPv4Address) and any(address in net for net in PRIVATE_NETWORKS)


def validated_tailnet_origin(value: str) -> str:
    if not isinstance(value, str) or not value.startswith("https://"):
        raise ValueError("Choose an exact private HTTPS origin")
    host = value[8:]
    labels = host.split(".")
    if (
        len(host) > 253
        or len(labels) < 4
        or labels[-2:] != ["ts", "net"]
        or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
    ):
        raise ValueError("Choose an exact private HTTPS origin")
    return value


def access_origins(session=None) -> set[str]:
    settings = get_settings()
    origins = set()
    if settings.lan_host:
        if not private_ipv4(settings.lan_host):
            raise ValueError("AI_STATION_LAN_HOST must be a specific private IPv4 address")
        origins.add(f"http://{settings.lan_host}:{settings.port}")
    for value in settings.access_origins.split(","):
        value = value.strip()
        if not value:
            continue
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        tailnet = host.endswith(".ts.net") and parsed.scheme == "https"
        if (
            parsed.scheme not in {"http", "https"}
            or not (private_ipv4(host) or tailnet)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
            or (parsed.port is not None and not 1 <= parsed.port <= 65535)
            or value != f"{parsed.scheme}://{parsed.netloc}"
        ):
            raise ValueError("Access origins must be exact private IP origins or HTTPS *.ts.net origins")
        origins.add(value)
    from app.private_ui_state import read

    managed = read(session)
    if managed.get("enabled") is True:
        origin = managed.get("origin")
        origins.add(validated_tailnet_origin(origin))
    return origins


def private_access_enabled(session=None) -> bool:
    from app.private_ui_state import read

    return bool(access_origins(session)) or read(session).get("password_required") is True


def valid_host(authority: str) -> bool:
    try:
        parsed = urlsplit("http://" + authority)
        if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            return False
        if parsed.hostname in LOCAL_HOSTS:
            return True
        return any(_matches_authority(origin, authority) for origin in access_origins())
    except ValueError:
        return False


def valid_origin(origin: str) -> bool:
    try:
        parsed = urlsplit(origin)
        # Vite and local API clients retain the existing loopback development policy.
        local = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname in LOCAL_HOSTS
            and not parsed.username
            and not parsed.password
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
        )
        return local or canonical_origin(origin) in {canonical_origin(value) for value in access_origins()}
    except ValueError:
        return False


def secure_cookie(authority: str, session=None) -> bool:
    return any(
        origin.startswith("https://") and _matches_authority(origin, authority)
        for origin in access_origins(session)
    )
