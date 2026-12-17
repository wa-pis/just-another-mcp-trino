"""Canonical origins for coordinator and result storage requests."""

from urllib.parse import urlsplit

HttpOrigin = tuple[str, str, int]


def http_origin(url: str | None) -> HttpOrigin | None:
    try:
        parts = urlsplit(url or "")
        if (
            parts.scheme not in {"http", "https"}
            or parts.hostname is None
            or parts.username is not None
            or parts.password is not None
        ):
            return None
        hostname = parts.hostname.lower()
        if ":" in hostname:
            address, delimiter, zone = hostname.partition("%")
            if delimiter and zone.startswith("25"):
                # RFC 6874 encodes only the IPv6 zone delimiter as %25.
                # requests performs this encoding on prepared URLs, while the
                # configured origin may contain the raw % interface delimiter.
                hostname = f"{address}%{zone[2:]}"
        return (
            parts.scheme,
            hostname,
            parts.port or (443 if parts.scheme == "https" else 80),
        )
    except ValueError:
        return None
