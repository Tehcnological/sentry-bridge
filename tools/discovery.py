"""EFB announcements and the device sweep, without importing the Python traffic decoder or NumPy."""
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import json
import re
import socket

ANNOUNCE_TTL_S = 30.0
# A TCP knock on a port nothing listens on: a device answers at once, either refusing or accepting,
# while an unused address stays silent. Windows retries a refused connect for up to about two seconds.
PROBE_PORT, PROBE_TIMEOUT_S = 7, 3.0


def answers(address, port=PROBE_PORT, timeout=PROBE_TIMEOUT_S):
    """Whether a device is at this address: it accepted or refused a TCP connection."""
    try:
        with socket.create_connection((address, port), timeout=timeout):
            return True
    except ConnectionRefusedError:
        return True
    except OSError:
        return False


def sweep(local, exclude=(), probe=answers, cancelled=lambda: False):
    """Devices answering on local's /24 network, other than local and the excluded addresses. Every
    probe runs at once, so a sweep lasts one probe timeout; cancelled before or after it gives none."""
    network = ipaddress.IPv4Network(f"{local}/24", strict=False)
    skip = {local, *exclude}
    hosts = [str(host) for host in network.hosts() if str(host) not in skip]
    if cancelled():
        return []
    with ThreadPoolExecutor(max_workers=max(1, len(hosts))) as pool:
        found = [host for host, up in zip(hosts, pool.map(lambda host: not cancelled() and probe(host), hosts)) if up]
    return [] if cancelled() else found


def on_network(local, receiver):
    """Whether local is on the receiver's /24 network: a sweep never scans another network."""
    return ipaddress.IPv4Address(local) in ipaddress.IPv4Network(f"{receiver}/24", strict=False)


def answering(addresses, cancelled=lambda: False):
    """The listed addresses that answer, probed at once (one probe timeout); none when cancelled."""
    if not addresses or cancelled():
        return set()
    with ThreadPoolExecutor(max_workers=len(addresses)) as pool:
        up = list(pool.map(lambda address: not cancelled() and answers(address), addresses))
    return set() if cancelled() else {address for address, ok in zip(addresses, up) if ok}


def follow_choice(candidates, current, listed=()):
    """Where to send after the EFB at current missed its checks: current itself when it answers the
    sweep (it recovered), else the one other device that answers and is not already listed, or None for
    none or several (the user chooses then)."""
    if current in candidates:
        return current
    others = [address for address in candidates if address not in listed]
    return others[0] if len(others) == 1 else None


class _Members(list):
    """A JSON object as its (key, value) pairs, so a repeated key stays visible."""


def _depth(value):
    """Nesting of objects and arrays; deeper than 32 is rejected, as in bridge.py and the C core."""
    if isinstance(value, list):
        return 1 + max((_depth(v[1] if isinstance(value, _Members) else v) for v in value), default=0)
    return 0


def parse_announce(data):
    """Same reading as bridge.parse_announce and the C core: the top-level "GDL90" object's own "port" (a JSON
    integer or a string of its digits, 1-5 digits without a leading zero); a repeated "GDL90", "App" or "port" is
    ambiguous and rejected; the label is the top-level "App" string as printable ASCII without backslashes."""
    try:
        top = json.loads(data.decode("utf-8", "strict"), object_pairs_hook=_Members)
        if not isinstance(top, _Members) or _depth(top) > 32:
            return "", None
        gdl = [v for k, v in top if k == "GDL90"]
        app = [v for k, v in top if k == "App"]
        if len(gdl) != 1 or not isinstance(gdl[0], _Members) or len(app) > 1:
            return "", None
        ports = [v for k, v in gdl[0] if k == "port"]
        if len(ports) != 1:
            return "", None
        port = ports[0]
        if type(port) is int:
            port = str(port)
        if not isinstance(port, str) or not re.fullmatch(r"[1-9][0-9]{0,4}", port):
            return "", None
        port = int(port)
        label = app[0] if app and isinstance(app[0], str) else "?"
        label = "".join(c for c in label if " " <= c <= "~" and c != "\\")[:63]
        return label, port if port < 65536 else None
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, RecursionError):   # deep nesting: not an EFB
        return "", None
