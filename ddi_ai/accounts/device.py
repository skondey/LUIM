"""Device and approximate location of a Session (Req 15.7, 18.7; design: Sessions).

* :func:`device_family` reduces a ``User-Agent`` header to a browser and
  operating-system family such as ``"Firefox on Windows"`` (no versions, no
  device model). ``auth_sessions.device`` is ``VARCHAR(80)``.
* :class:`GeoLocator` maps an IP address to ``"City, Country"`` (or just the
  country) with an offline MaxMind GeoLite2-City database read through the
  optional ``geoip2`` package. The operator supplies the ``.mmdb`` file; its path
  is a constructor argument, or the ``LUIM_GEOIP_CITY_DB`` environment variable
  (the deprecated ``DDI_GEOIP_CITY_DB`` is still read) for :meth:`GeoLocator.from_env`.
  Without the package, without the file, for private/loopback addresses or for an address not in the database the result is
  ``None``. ``auth_sessions.approx_location`` is ``VARCHAR(120)``.
* :func:`describe_device` combines both into :class:`DeviceInfo`. The IP address
  is used only for the lookup: it is never returned, stored or logged (Req 15.7).
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import threading
from dataclasses import dataclass
from typing import Any

from ddi_ai.config.env_names import read

__all__ = [
    "DEVICE_MAX_LENGTH",
    "GEOIP_DB_ENV",
    "LOCATION_MAX_LENGTH",
    "DeviceInfo",
    "GeoLocator",
    "describe_device",
    "device_family",
]

logger = logging.getLogger(__name__)

DEVICE_MAX_LENGTH = 80  # auth_sessions.device
LOCATION_MAX_LENGTH = 120  # auth_sessions.approx_location
GEOIP_DB_ENV = "LUIM_GEOIP_CITY_DB"  # read through env_names.read, which also accepts DDI_GEOIP_CITY_DB
_MAX_UA_LENGTH = 1024  # longer headers are truncated before matching

# First match wins, so more specific tokens come first (Edge and Opera also say "Chrome").
_BROWSERS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), name)
    for pattern, name in (
        (r"\bEdg(?:e|A|iOS)?/", "Edge"),
        (r"\bOPR/|\bOpera\b", "Opera"),
        (r"\bSamsungBrowser/", "Samsung Internet"),
        (r"\bYaBrowser/", "Yandex Browser"),
        (r"\bVivaldi/", "Vivaldi"),
        (r"\bFirefox/|\bFxiOS/", "Firefox"),
        (r"\bChrome/|\bCriOS/|\bChromium/", "Chrome"),
        (r"\bSafari/", "Safari"),
        (r"\bMSIE |\bTrident/", "Internet Explorer"),
    )
)
# iOS before macOS (iPad UAs say "like Mac OS X"); Android and ChromeOS before Linux.
_SYSTEMS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), name)
    for pattern, name in (
        (r"\bWindows\b", "Windows"),
        (r"\biPhone\b|\biPad\b|\biPod\b", "iOS"),
        (r"\bAndroid\b", "Android"),
        (r"\bCrOS\b", "ChromeOS"),
        (r"\bMacintosh\b|\bMac OS X\b", "macOS"),
        (r"\bLinux\b", "Linux"),
    )
)


def _first(patterns: tuple[tuple[re.Pattern[str], str], ...], text: str) -> str | None:
    for pattern, name in patterns:
        if pattern.search(text):
            return name
    return None


def device_family(user_agent: object) -> str | None:
    """``"<browser> on <OS>"`` from a ``User-Agent`` header, or ``None`` if neither is known."""
    if not isinstance(user_agent, str) or not user_agent.strip():
        return None
    ua = user_agent[:_MAX_UA_LENGTH]
    browser, system = _first(_BROWSERS, ua), _first(_SYSTEMS, ua)
    if browser is None and system is None:
        return None
    return f"{browser or 'Unknown browser'} on {system or 'unknown OS'}"[:DEVICE_MAX_LENGTH]


def _public_ip(ip: object) -> str | None:
    """Canonical text of a globally routable address, else ``None``."""
    if not isinstance(ip, str) or not ip.strip():
        return None
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return None
    return str(addr) if addr.is_global else None


class GeoLocator:
    """Offline GeoLite2-City lookup; every failure gives ``None`` (never raises).

    The database is opened on first use. If ``geoip2`` is not installed or the
    file cannot be opened, a warning is logged once and lookups return ``None``.
    ``geoip2`` readers are safe to share between threads.
    """

    def __init__(self, db_path: str | os.PathLike[str] | None) -> None:
        self.db_path = os.fspath(db_path) if db_path else None
        self._reader: Any = None
        self._unavailable = self.db_path is None
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> GeoLocator:
        """Locator for the file named by ``LUIM_GEOIP_CITY_DB`` (disabled when unset)."""
        source = os.environ if env is None else env
        return cls(read(source, "GEOIP_CITY_DB") or None)

    @property
    def enabled(self) -> bool:
        return not self._unavailable

    def _open(self) -> Any:
        if self._reader is not None or self._unavailable:
            return self._reader
        with self._lock:
            if self._reader is None and not self._unavailable:
                try:
                    import geoip2.database  # optional dependency

                    self._reader = geoip2.database.Reader(self.db_path)
                except Exception as exc:  # noqa: BLE001 - missing package or file: no location
                    self._unavailable = True
                    logger.warning("GeoLite2 lookup disabled (%s)", type(exc).__name__)
        return self._reader

    def lookup(self, ip: object) -> str | None:
        """``"City, Country"`` (or ``"Country"``) for ``ip``; ``None`` when unknown."""
        address = _public_ip(ip)
        if address is None:
            return None
        reader = self._open()
        if reader is None:
            return None
        try:
            response = reader.city(address)
        except Exception:  # noqa: BLE001 - AddressNotFoundError, corrupt data, ...: no location
            return None  # nothing logged: the address must not reach the logs
        city = getattr(getattr(response, "city", None), "name", None)
        country = getattr(getattr(response, "country", None), "name", None)
        parts = [p for p in (city, country) if isinstance(p, str) and p.strip()]
        return ", ".join(p.strip() for p in parts)[:LOCATION_MAX_LENGTH] or None

    def close(self) -> None:
        with self._lock:
            reader, self._reader = self._reader, None
        if reader is not None:
            reader.close()


@dataclass(frozen=True)
class DeviceInfo:
    """What a Session stores about the device. Deliberately has no IP field."""

    device: str | None
    approx_location: str | None


def describe_device(user_agent: object, ip: object = None, locator: GeoLocator | None = None) -> DeviceInfo:
    """Device family and approximate location; ``ip`` is only used for the lookup."""
    location = locator.lookup(ip) if locator is not None else None
    return DeviceInfo(device=device_family(user_agent), approx_location=location)
