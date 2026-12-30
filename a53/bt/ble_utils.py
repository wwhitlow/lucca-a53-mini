from bleak import BleakScanner
from a53.common.logging import get_logger

L = get_logger(__name__)

# The firmware version is part of the advertised name, e.g. "S1 v.02.07" or
# "S1 v.01.23", so match on the prefix only.
S1_NAME_PREFIX = "S1 v."


async def discover_s1_devices():
    L.info(f"Scanning for '{S1_NAME_PREFIX}*'")
    devices = await BleakScanner.discover()
    s1_devices = [d for d in devices if d.name and d.name.startswith(S1_NAME_PREFIX)]
    if not s1_devices:
        L.info("No S1 devices found.")
        return []
    L.info("Found devices:")
    for idx, d in enumerate(s1_devices):
        L.info(f"  [{idx}] {d.name} ({d.address})")
    return s1_devices
