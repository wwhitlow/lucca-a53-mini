import unittest
from unittest.mock import patch, AsyncMock
from datetime import datetime
from a53.coffee_machine import CoffeeMachine, VerificationError
from tests.fake_bleak_client import FakeBleakClient
from bleak.exc import BleakCharacteristicNotFoundError, BleakError
from a53.parsers.constants import (
    UUID_BREW_BOILER,
    UUID_CURRENT_TIME,
    UUID_LAST_SYNC_TIME,
    UUID_SCHEDULE,
    UUID_TIMER_STATE,
)


class TestCoffeeMachine(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        # Patch BleakClient to return our FakeBleakClient instance
        self.patcher = patch("a53.coffee_machine.BleakClient", new_callable=AsyncMock)
        self.MockBleakClient = self.patcher.start()

        self.fake_bleak_client = FakeBleakClient("test_address")
        self.MockBleakClient.return_value = self.fake_bleak_client

        self.machine = CoffeeMachine(address="test_address")
        # Ensure the machine's client is our fake client
        self.machine._client = self.fake_bleak_client
        # Connect the machine for tests that require it
        await self.machine.connect()

    async def asyncTearDown(self):
        self.patcher.stop()

    async def test_connect_and_disconnect(self):
        # The machine is already connected in asyncSetUp, so we disconnect first
        await self.machine.disconnect()
        self.assertFalse(self.fake_bleak_client.is_connected)
        await self.machine.connect()
        self.assertTrue(self.fake_bleak_client.is_connected)

    async def test_get_brew_boiler_temp(self):
        self.fake_bleak_client.set_brew_boiler_temp(90.0)
        data = await self.machine.get_brew_boiler_temp()
        self.assertEqual(data["name"], "Brew")
        self.assertEqual(data["temp"], 90.0)

    async def test_get_steam_boiler_temp(self):
        self.fake_bleak_client.set_steam_boiler_temp(130.0)
        data = await self.machine.get_steam_boiler_temp()
        self.assertEqual(data["name"], "Steam")
        self.assertEqual(data["temp"], 130.0)

    async def test_boiler_temp_unsupported(self):
        self.fake_bleak_client.read_gatt_char = AsyncMock(
            side_effect=BleakCharacteristicNotFoundError(UUID_BREW_BOILER)
        )
        data = await self.machine.get_brew_boiler_temp()
        self.assertEqual(
            data, {"name": "Brew", "state": "Unsupported", "temp": None}
        )

    async def test_power_on_with_unknown_schedule_format_writes_nothing(self):
        self.fake_bleak_client.set_characteristic_value(
            UUID_SCHEDULE, bytearray([0, 9, 30, 0x86] * 14)
        )
        self.fake_bleak_client.write_gatt_char = AsyncMock()
        with self.assertRaises(ValueError):
            await self.machine.power_on()
        self.fake_bleak_client.write_gatt_char.assert_not_called()

    async def test_enable_disable_schedule(self):
        # Enable schedule
        await self.machine.enable_schedule(True)
        # Access the boolean value from the tuple returned by get_parsed_characteristic_value
        timer_state = self.fake_bleak_client.get_parsed_characteristic_value(
            UUID_TIMER_STATE
        )
        self.assertTrue(timer_state[0][1])  # Check if the schedule is enabled

        # Disable schedule
        await self.machine.enable_schedule(False)
        # Access the boolean value from the tuple returned by get_parsed_characteristic_value
        timer_state = self.fake_bleak_client.get_parsed_characteristic_value(
            UUID_TIMER_STATE
        )
        self.assertFalse(timer_state[0][1])  # Check if the schedule is enabled

    async def test_get_timer_state(self):
        # Test when timer is enabled
        self.fake_bleak_client.set_schedule_status(True)
        state = await self.machine.get_timer_state()
        self.assertTrue(state)

        # Test when timer is disabled
        self.fake_bleak_client.set_schedule_status(False)
        state = await self.machine.get_timer_state()
        self.assertFalse(state)

    async def test_get_and_set_schedule(self):
        schedule = {"Monday": [{"start": "06:00", "end": "09:00", "boiler_on": True}]}

        # Set schedule
        await self.machine.set_schedule(schedule)

        # Get schedule
        decoded_schedule = await self.machine.get_schedule()
        self.assertEqual(decoded_schedule, schedule)

    async def test_get_and_set_current_time(self):
        now = datetime.now().replace(
            microsecond=0
        )  # Remove microseconds for exact comparison

        # Set current time
        await self.machine.set_current_time(now)

        # Get current time
        decoded_time = await self.machine.get_current_time()
        self.assertEqual(decoded_time, now)

    @patch("a53.coffee_machine.asyncio.sleep", return_value=None)
    async def test_power_on_and_off(self, mock_sleep):
        # Mock the necessary methods
        self.machine._backup_schedule = unittest.mock.MagicMock()

        # Test power on
        await self.machine.power_on()

        # Test power off
        await self.machine.power_off()

    @patch("a53.coffee_machine.asyncio.sleep", return_value=None)
    async def test_power_change_restores_machine_after_any_failed_write(self, _):
        self.machine._backup_schedule = unittest.mock.MagicMock()
        schedule = {"Friday": [{"start": "10:00", "end": "11:30", "boiler_on": True}]}
        real_write = self.fake_bleak_client.write_gatt_char

        for drop_connection in (False, True):
            for failing_write in range(1, 9):
                with self.subTest(write=failing_write, drop=drop_connection):
                    self.fake_bleak_client._is_connected = True
                    self.machine._is_connected = True
                    self.fake_bleak_client.set_schedule(schedule)
                    count = 0

                    async def flaky_write(uuid, data, **kwargs):
                        nonlocal count
                        count += 1
                        if count == failing_write:
                            if drop_connection:
                                self.fake_bleak_client._is_connected = False
                                self.machine._is_connected = False
                            raise OSError("write failed")
                        await real_write(uuid, data, **kwargs)

                    self.fake_bleak_client.write_gatt_char = flaky_write
                    try:
                        await self.machine.power_on()
                    except OSError:
                        pass

                    self.assertEqual(await self.machine.get_schedule(), schedule)
                    self.assertFalse(await self.machine.get_timer_state())
                    machine_time = await self.machine.get_current_time()
                    self.assertEqual(machine_time.date(), datetime.now().date())

    @patch("a53.coffee_machine.asyncio.sleep", return_value=None)
    async def test_power_change_when_current_time_write_is_rejected(self, _):
        # Linux (BlueZ) raises when writing to a read-only characteristic.
        self.machine._backup_schedule = unittest.mock.MagicMock()
        schedule = {"Friday": [{"start": "10:00", "end": "11:30", "boiler_on": True}]}
        self.fake_bleak_client.set_schedule(schedule)
        real_write = self.fake_bleak_client.write_gatt_char

        async def bluez_write(uuid, data, **kwargs):
            if uuid == UUID_CURRENT_TIME:
                raise BleakError("NotSupported")
            await real_write(uuid, data, **kwargs)

        self.fake_bleak_client.write_gatt_char = bluez_write
        await self.machine.power_on()
        await self.machine.power_off()

        self.assertEqual(await self.machine.get_schedule(), schedule)
        self.assertFalse(await self.machine.get_timer_state())
        synced = self.fake_bleak_client.get_parsed_characteristic_value(
            UUID_LAST_SYNC_TIME
        )
        self.assertTrue(synced[0][1].startswith(f"{datetime.now():%Y-%m-%d}"))

    @patch("a53.coffee_machine.asyncio.sleep", return_value=None)
    async def test_ignored_write_is_reported(self, _):
        self.fake_bleak_client.set_schedule_status(False)
        self.fake_bleak_client.write_gatt_char = AsyncMock()  # Accepted, no effect
        with self.assertRaises(VerificationError):
            await self.machine.enable_schedule(True)
        with self.assertRaises(VerificationError):
            await self.machine.set_schedule(
                {"Monday": [{"start": "06:00", "end": "09:00", "boiler_on": True}]}
            )

    @patch("a53.coffee_machine.asyncio.sleep", return_value=None)
    async def test_power_change_unconfirmed_when_clock_does_not_move(self, _):
        self.machine._backup_schedule = unittest.mock.MagicMock()
        self.assertTrue(await self.machine.power_on())
        real_write = self.fake_bleak_client.write_gatt_char

        async def clock_ignores_writes(uuid, data, **kwargs):
            if uuid not in (UUID_CURRENT_TIME, UUID_LAST_SYNC_TIME):
                await real_write(uuid, data, **kwargs)

        self.fake_bleak_client.write_gatt_char = clock_ignores_writes
        self.assertFalse(await self.machine.power_on())
