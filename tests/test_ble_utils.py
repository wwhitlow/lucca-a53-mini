import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from a53.bt import ble_utils

S1 = SimpleNamespace(name="S1 v.01.23      ", address="AA")
OTHER = SimpleNamespace(name="Other", address="BB")
UNNAMED = SimpleNamespace(name=None, address="CC")


class TestDiscoverS1Devices(unittest.IsolatedAsyncioTestCase):
    async def _discover(self, scans):
        with patch.object(
            ble_utils.BleakScanner, "discover", AsyncMock(side_effect=scans)
        ) as discover:
            return await ble_utils.discover_s1_devices(), discover.await_count

    async def test_stops_at_first_scan_that_finds_device(self):
        found, scans = await self._discover([[OTHER, UNNAMED, S1]])
        self.assertEqual((found, scans), ([S1], 1))

    async def test_rescans_when_device_is_missed(self):
        found, scans = await self._discover([[], [OTHER], [S1]])
        self.assertEqual((found, scans), ([S1], 3))

    async def test_gives_up_after_all_attempts(self):
        found, scans = await self._discover([[]] * ble_utils.SCAN_ATTEMPTS)
        self.assertEqual((found, scans), ([], ble_utils.SCAN_ATTEMPTS))


if __name__ == "__main__":
    unittest.main()
