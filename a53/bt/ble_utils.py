from bleak import BleakScanner
from a53.common.logging import get_logger

L = get_logger(__name__)

# The firmware version is part of the advertised name, e.g. "S1 v.02.07" or
# "S1 v.01.23", so match on the prefix only.
S1_NAME_PREFIX = "S1 v."

# A single 5s scan can miss the device on a weak signal.
SCAN_ATTEMPTS = 4


async def discover_s1_devices():
    L.info(f"Scanning for '{S1_NAME_PREFIX}*'")
    s1_devices = []
    for attempt in range(1, SCAN_ATTEMPTS + 1):
        devices = await BleakScanner.discover()
        s1_devices = [
            d for d in devices if d.name and d.name.startswith(S1_NAME_PREFIX)
        ]
        if s1_devices:
            break
        L.info(f"No S1 device seen (scan {attempt}/{SCAN_ATTEMPTS}).")
    if not s1_devices:
        L.info("No S1 devices found.")
        return []
    L.info("Found devices:")
    for idx, d in enumerate(s1_devices):
        L.info(f"  [{idx}] {d.name} ({d.address})")
    return s1_devices
