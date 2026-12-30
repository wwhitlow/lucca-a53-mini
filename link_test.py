"""Read-only S1 connection test: never writes to the machine."""

import asyncio
import time

from bleak import BleakClient, BleakScanner

CLOCK = "acab0005-67f5-479e-8711-b3b99198ce6c"
SHORT_RUNS = 10
SHORT_HOLD = 8  # seconds
LONG_HOLD = 90  # seconds


async def run(device, label, hold):
    """Connects, reads the clock every 2s for `hold` seconds. Returns success."""
    disconnects = 0
    dropped = asyncio.Event()

    def on_disconnect(_):
        nonlocal disconnects
        disconnects += 1
        dropped.set()

    t0 = time.monotonic()
    try:
        async with BleakClient(device, disconnected_callback=on_disconnect) as c:
            start = time.monotonic()
            # On Linux, bleak fires the callback for aborted attempts that it then
            # retries itself. Those are not drops if we are connected now.
            retries = disconnects
            if c.is_connected:
                dropped.clear()
            reads = errors = 0
            while time.monotonic() - start < hold and not dropped.is_set():
                try:
                    await c.read_gatt_char(CLOCK)
                    reads += 1
                except Exception as e:
                    errors += 1
                    print(f"    read error: {e!r}")
                try:
                    await asyncio.wait_for(dropped.wait(), 2)
                except asyncio.TimeoutError:
                    pass
            held = time.monotonic() - start
            ok = not dropped.is_set() and errors == 0
            print(
                f"  {label}: {'OK' if ok else 'PROBLEM'}; "
                f"connect {start - t0:.1f}s, aborted attempts {retries}, "
                f"{'DROPPED' if dropped.is_set() else 'held'} at {held:.1f}s, "
                f"reads={reads} errors={errors}"
            )
            return ok
    except Exception as e:
        print(f"  {label}: FAILED after {time.monotonic() - t0:.1f}s: {e!r}")
        return False


async def main():
    found = await BleakScanner.discover(timeout=10, return_adv=True)
    matches = [
        (d, a)
        for d, a in found.values()
        if (a.local_name or d.name or "").startswith("S1 v.")
    ]
    if not matches:
        print("No S1 found. Is another app connected to it?")
        return
    device, adv = matches[0]
    print(f"Found {(adv.local_name or device.name).strip()}, signal {adv.rssi} dBm")

    good = 0
    for n in range(1, SHORT_RUNS + 1):
        good += await run(device, f"Short {n}/{SHORT_RUNS}", SHORT_HOLD)
        await asyncio.sleep(2)
    long_ok = await run(device, "Long", LONG_HOLD)
    print(f"\nShort runs OK: {good}/{SHORT_RUNS}; long run OK: {long_ok}")


if __name__ == "__main__":
    asyncio.run(main())
