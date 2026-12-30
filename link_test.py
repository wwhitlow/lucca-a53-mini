"""Read-only S1 connection test: never writes to the machine."""
import asyncio
import time

from bleak import BleakClient, BleakScanner

CLOCK = "acab0005-67f5-479e-8711-b3b99198ce6c"
HOLD = 60  # seconds per phase


async def phase(device, label, interval):
    dropped = asyncio.Event()
    print(f"\n{label}: connecting...")
    t0 = time.monotonic()
    try:
        async with BleakClient(device, disconnected_callback=lambda _: dropped.set()) as c:
            start = time.monotonic()
            print(f"  connected after {start - t0:.1f}s")
            reads = errors = 0
            while time.monotonic() - start < HOLD and not dropped.is_set():
                if interval:
                    try:
                        await c.read_gatt_char(CLOCK)
                        reads += 1
                    except Exception as e:
                        errors += 1
                        print(f"  read error at {time.monotonic() - start:.1f}s: {e!r}")
                try:
                    await asyncio.wait_for(dropped.wait(), interval or 1)
                except asyncio.TimeoutError:
                    pass
            result = "DROPPED" if dropped.is_set() else "stayed connected"
            print(f"  {result} at {time.monotonic() - start:.1f}s; reads={reads} errors={errors}")
    except Exception as e:
        print(f"  failed: {e!r}")


async def main():
    found = await BleakScanner.discover(timeout=10, return_adv=True)
    matches = [(d, a) for d, a in found.values()
               if (a.local_name or d.name or "").startswith("S1 v.")]
    if not matches:
        print("No S1 found. Is another app connected to it?")
        return
    device, adv = matches[0]
    print(f"Found {adv.local_name or device.name}, signal {adv.rssi} dBm")
    for n in (1, 2):
        await phase(device, f"Idle, run {n}", 0)
        await asyncio.sleep(3)
        await phase(device, f"Reading every 2s, run {n}", 2)
        await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
