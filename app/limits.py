"""Request limits per IP address. Kept in memory: the site runs as one process."""

import ipaddress
import time
from collections import OrderedDict
from threading import Lock

MAX_CALLERS = 50_000


class Limit:
    """Allows `count` requests at once, and then one more each time `per / count` has passed."""

    def __init__(self, count: int, per: float):
        self.count, self.step = count, per / count
        self._free_at: OrderedDict[str, float] = OrderedDict()
        self._lock = Lock()

    def wait(self, caller: str, now: float | None = None) -> int:
        """0 if the request is allowed, else after how many seconds to try again."""
        now = time.monotonic() if now is None else now
        with self._lock:
            used_until = max(self._free_at.pop(caller, now), now) + self.step
            over = used_until - now - self.count * self.step
            if over > 1e-6:
                self._free_at[caller] = used_until - self.step
                return int(over) + 1
            self._free_at[caller] = used_until
            if len(self._free_at) > MAX_CALLERS:
                self._free_at.popitem(last=False)
            return 0

    def forget(self, now: float | None = None) -> None:
        """Drops the addresses that no longer matter. The privacy page promises this."""
        now = time.monotonic() if now is None else now
        with self._lock:
            for name in [n for n, free_at in self._free_at.items() if free_at <= now]:
                del self._free_at[name]


def caller(address: str) -> str:
    """One IPv6 connection has a whole /64 network of addresses, so those count as one."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6 and not ip.ipv4_mapped:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return address
