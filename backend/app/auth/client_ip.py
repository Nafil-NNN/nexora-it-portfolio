"""Which address to rate limit. Forwarding headers count only from a configured trusted proxy.

Run Uvicorn with --no-proxy-headers so that this is the only place that reads them.
"""

import ipaddress
from collections.abc import Sequence

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _parse(value: str) -> Address | None:
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    return mapped or address


def _trusted(address: Address, networks: Sequence[Network]) -> bool:
    return any(address.version == n.version and address in n for n in networks)


def client_address(peer: str, forwarded_for: Sequence[str], trusted: Sequence[str]) -> str:
    """The rightmost forwarded address that is not itself a trusted proxy, else the peer."""
    networks = [ipaddress.ip_network(item) for item in trusted]
    peer_address = _parse(peer)
    if peer_address is None or not _trusted(peer_address, networks):
        return peer
    items = ",".join(forwarded_for).split(",") if forwarded_for else []
    for item in reversed(items):
        address = _parse(item)
        if address is None:
            return peer  # malformed input
        if not _trusted(address, networks):
            return str(address)
    return peer


def header_address(peer: str, values: Sequence[str], trusted: Sequence[str]) -> str:
    """The one address a trusted proxy put in its own header, else the peer.

    Only for a proxy that overwrites the header. Anything but exactly one address is ignored.
    """
    peer_address = _parse(peer)
    if peer_address is None or len(values) != 1:
        return peer
    if not _trusted(peer_address, [ipaddress.ip_network(item) for item in trusted]):
        return peer
    address = _parse(values[0])
    return peer if address is None else str(address)


def limit_key(address: str) -> str:
    """One IPv4 address, or one IPv6 /64 network."""
    parsed = _parse(address.split("%")[0])
    if parsed is None:
        return address
    if parsed.version == 6:
        return str(ipaddress.ip_network(f"{parsed}/64", strict=False))
    return str(parsed)
