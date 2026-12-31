import asyncio
from bleak import BleakClient
from bleak.exc import BleakCharacteristicNotFoundError, BleakError
from a53.bt.ble_utils import discover_s1_devices
from a53.parsers.characteristic_parsers import get_parser
from a53.parsers.schedule_coder import ScheduleCoder
from datetime import datetime, timedelta
from a53.common.logging import get_logger
from a53.common.power_state_estimator import PowerStateEstimator, PowerState

L = get_logger(__name__)


class VerificationError(Exception):
    """The machine did not report back the value that was just written."""


class CoffeeMachine:
    """
    A high-level API for controlling the coffee machine via Bluetooth LE.
    """

    from a53.parsers.constants import (
        UUID_TIMER_STATE,
        UUID_SCHEDULE,
        UUID_CURRENT_TIME,
        UUID_LAST_SYNC_TIME,
        UUID_BREW_BOILER,
        UUID_STEAM_BOILER,
    )

    POWER_ON = True
    POWER_OFF = False

    # Seconds. On a weak signal, aborted attempts that bleak retries can take
    # close to its 10s default.
    CONNECT_TIMEOUT = 30.0
    VERIFY_ATTEMPTS = 5  # One second apart
    CLOCK_TOLERANCE = timedelta(minutes=3)

    def __init__(self, address: str, auto_reconnect: bool = True):
        """
        Initializes the CoffeeMachine with the BLE device address.

        Args:
            address: The BLE address of the coffee machine.
            auto_reconnect: Reconnect in the background after an unexpected drop.
        """
        self._address = address
        self._client = BleakClient(
            address,
            disconnected_callback=self._on_disconnect,
            timeout=self.CONNECT_TIMEOUT,
        )
        self._is_connected = False
        self._connection_lock = asyncio.Lock()
        self._auto_reconnect = auto_reconnect
        self.brew_boiler_estimator = PowerStateEstimator()
        self.steam_boiler_estimator = PowerStateEstimator()

    def _on_disconnect(self, client):
        self._is_connected = False
        if self._auto_reconnect:
            L.info(f"Disconnected from {client.address}. Attempting to reconnect...")
            asyncio.create_task(self.connect())

    async def connect(self):
        """
        Establishes a connection to the coffee machine.
        """
        async with self._connection_lock:
            if self._is_connected:
                return

            L.info(f"Attempting to connect to {self._address}...")
            try:
                await self._client.connect()
                self._is_connected = self._client.is_connected
                if self._is_connected:
                    L.info(f"Connected to {self._address}.")
                else:
                    L.warning(f"Failed to connect to {self._address}.")
            except Exception as e:
                L.error(f"Failed to connect to {self._address}: {e}")
                self._is_connected = False

    async def disconnect(self):
        """
        Closes the connection to the coffee machine.
        """
        async with self._connection_lock:
            if self._is_connected:
                self._auto_reconnect = False  # Disable auto-reconnect
                await self._client.disconnect()
                self._is_connected = False
                L.info(f"Disconnected from {self._address}.")

    async def get_brew_boiler_temp(self) -> dict:
        """
        Retrieves the brew boiler temperature and state.

        Returns:
            A dictionary with "temp" and "state".
        """
        return await self._get_boiler_data(self.UUID_BREW_BOILER, "Brew")

    async def get_steam_boiler_temp(self) -> dict:
        """
        Retrieves the steam boiler temperature and state.

        Returns:
            A dictionary with "temp" and "state".
        """
        return await self._get_boiler_data(self.UUID_STEAM_BOILER, "Steam")

    @property
    def is_on(self) -> bool:
        """
        Checks if either boiler is estimated to be ON.

        Returns:
            True if either boiler is ON, False otherwise.
        """
        return self.brew_boiler_estimator.is_on

    def brew_boiler_power_state(self) -> PowerState:
        """
        Gets the estimated power state of the brew boiler.
        """
        return self.brew_boiler_estimator.power_state

    def steam_boiler_power_state(self) -> PowerState:
        """
        Gets the estimated power state of the steam boiler.
        """
        return self.steam_boiler_estimator.power_state

    async def _get_boiler_data(self, uuid: str, name: str) -> dict:
        """
        Reads and parses boiler data from a given characteristic.
        """
        if not self._is_connected:
            raise ConnectionError("Not connected to the coffee machine.")

        L.info(f"Fetching {name} boiler data...")
        try:
            raw_data = await self._client.read_gatt_char(uuid)
        except BleakCharacteristicNotFoundError:
            # Older firmware (e.g. S1 v.01.23) has no boiler service.
            L.warning(f"{name} boiler temperature is not supported by this device.")
            return {"name": name, "state": "Unsupported", "temp": None}

        parser = get_parser(uuid)
        if parser:
            parsed_data = parser.parse_value(raw_data)
            if parsed_data and len(parsed_data) >= 2:
                state_str = parsed_data[0][1]
                temp_value = parsed_data[1][1]
                if name == "Brew":
                    self.brew_boiler_estimator.temperature_updated(temp_value)
                elif name == "Steam":
                    self.steam_boiler_estimator.temperature_updated(temp_value)
                return {"name": name, "state": state_str, "temp": temp_value}
        return {"name": name, "state": "Unknown", "temp": "Unknown"}

    async def enable_schedule(self, enabled: bool):
        """
        Enables or disables the schedule timer.

        Args:
            enabled: True to enable, False to disable.
        """
        async with self._connection_lock:
            await self._enable_schedule_unlocked(enabled)

    async def _enable_schedule_unlocked(self, enabled: bool):
        """
        Enables or disables the schedule timer.

        Args:
            enabled: True to enable, False to disable.
        """
        if not self._is_connected:
            raise ConnectionError("Not connected to the coffee machine.")

        parser = get_parser(self.UUID_TIMER_STATE)
        if not parser:
            raise Exception(f"No parser found for UUID {self.UUID_TIMER_STATE}")

        value = parser.encode_value(enabled)
        L.info(
            f"Setting timer state to {'Enabled' if enabled else 'Disabled'} (writing {value.hex()} to {self.UUID_TIMER_STATE})..."
        )
        await self._client.write_gatt_char(self.UUID_TIMER_STATE, value)
        await self._verify_value("schedule timer", self.UUID_TIMER_STATE, value)

    async def _verify(self, name: str, check):
        """
        Polls `check()` until it returns True, or raises VerificationError.
        """
        for attempt in range(self.VERIFY_ATTEMPTS):
            if attempt:
                await asyncio.sleep(1)
            if await check():
                L.info(f"Confirmed by the machine: {name}.")
                return
        raise VerificationError(f"The machine did not confirm the {name}.")

    async def _verify_value(self, name: str, uuid: str, expected):
        async def check():
            return bytes(await self._client.read_gatt_char(uuid)) == bytes(expected)

        await self._verify(name, check)

    async def _verify_clock(self, expected: datetime):
        async def check():
            try:
                actual = await self._get_current_time_unlocked()
            except ValueError:  # Not a valid date
                return False
            return abs(actual - expected) <= self.CLOCK_TOLERANCE

        await self._verify("clock", check)

    async def get_timer_state(self) -> bool:
        """
        Retrieves the current state of the schedule timer (enabled/disabled).

        Returns:
            True if enabled, False if disabled.
        """
        async with self._connection_lock:
            if not self._is_connected:
                raise ConnectionError("Not connected to the coffee machine.")

            L.info("Fetching timer state...")
            raw_data = await self._client.read_gatt_char(self.UUID_TIMER_STATE)

            parser = get_parser(self.UUID_TIMER_STATE)
            if parser:
                parsed_data = parser.parse_value(raw_data)
                # Assuming the parser for UUID_TIMER_STATE returns a boolean or a value that can be interpreted as boolean
                # The enable_schedule method encodes a boolean, so parsing should return a boolean or similar.
                if parsed_data and len(parsed_data) > 0:
                    # The parser returns a list of (description, value) tuples. We need the value.
                    return bool(parsed_data[0][1])
            raise Exception("Failed to parse timer state.")

    async def get_schedule(self) -> dict:
        """
        Retrieves the current weekly schedule from the machine.

        Returns:
            A dictionary representing the weekly schedule.
        """
        async with self._connection_lock:
            return await self._get_schedule_unlocked()

    async def _get_schedule_unlocked(self) -> dict:
        """
        Retrieves the current weekly schedule from the machine.

        Returns:
            A dictionary representing the weekly schedule.
        """
        if not self._is_connected:
            raise ConnectionError("Not connected to the coffee machine.")

        L.info("Fetching schedule...")
        raw_schedule_data = await self._client.read_gatt_char(self.UUID_SCHEDULE)
        if len(raw_schedule_data) != ScheduleCoder.SCHEDULE_LENGTH:
            # Don't treat an unknown format as an empty schedule: power on/off
            # writes back what it read here and would erase the real schedule.
            raise ValueError(
                f"Unexpected schedule format: got {len(raw_schedule_data)} bytes, "
                f"expected {ScheduleCoder.SCHEDULE_LENGTH} ({raw_schedule_data.hex()})"
            )

        parser = get_parser(self.UUID_SCHEDULE)
        if parser:
            parsed_schedule = parser.parse_value(raw_schedule_data)
            return parsed_schedule
        return {}

    async def set_schedule(self, schedule_data: dict):
        """
        Sets the weekly schedule on the machine.

        Args:
            schedule_data: A dictionary representing the weekly schedule.
                           Example: { "Monday": [{"start": "06:00", "end": "09:00", "boiler_on": True}], ... }
        """
        async with self._connection_lock:
            await self._set_schedule_unlocked(schedule_data)

    async def _set_schedule_unlocked(self, schedule_data: dict):
        """
        Sets the weekly schedule on the machine.

        Args:
            schedule_data: A dictionary representing the weekly schedule.
                           Example: { "Monday": [{"start": "06:00", "end": "09:00", "boiler_on": True}], ... }
        """
        if not self._is_connected:
            raise ConnectionError("Not connected to the coffee machine.")

        parser = get_parser(self.UUID_SCHEDULE)
        if not parser:
            raise Exception(f"No parser found for UUID {self.UUID_SCHEDULE}")

        encoded_schedule = parser.encode_value(schedule_data)

        L.info(
            f"Setting schedule (writing {encoded_schedule.hex()} to {self.UUID_SCHEDULE})..."
        )
        await self._client.write_gatt_char(self.UUID_SCHEDULE, encoded_schedule)
        await self._verify_value("schedule", self.UUID_SCHEDULE, encoded_schedule)

    async def get_current_time(self) -> datetime:
        """
        Retrieves the current time from the machine.

        Returns:
            A datetime object representing the current time.
        """
        async with self._connection_lock:
            return await self._get_current_time_unlocked()

    async def _get_current_time_unlocked(self) -> datetime:
        """
        Retrieves the current time from the machine.

        Returns:
            A datetime object representing the current time.
        """
        if not self._is_connected:
            raise ConnectionError("Not connected to the coffee machine.")

        L.info("Fetching current time...")
        raw_time_data = await self._client.read_gatt_char(self.UUID_CURRENT_TIME)

        parser = get_parser(self.UUID_CURRENT_TIME)
        if parser:
            # The parser returns a list of (description, value) tuples. We need the value.
            parsed_values = parser.parse_value(raw_time_data)
            if parsed_values and len(parsed_values) > 0:
                # Assuming the DateTimeParser returns a string in "YYYY-MM-DD HH:MM:SS" format
                dt_str = parsed_values[0][1]
                return datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
        raise Exception("Failed to parse current time.")

    async def set_current_time(self, dt: datetime):
        """
        Sets the current time on the machine.

        Args:
            dt: A datetime object representing the time to set.
        """
        async with self._connection_lock:
            await self._set_current_time_unlocked(dt)

    async def _set_current_time_unlocked(self, dt: datetime):
        """
        Sets the current time on the machine.

        Args:
            dt: A datetime object representing the time to set.
        """
        try:
            await self._set_time_characteristic(
                dt, self.UUID_CURRENT_TIME, "current time"
            )
        except BleakError as e:
            # Known firmware exposes this as read-only (the clock is set through
            # the last sync time). macOS ignores the write but Linux rejects it.
            if not self._client.is_connected:
                raise
            L.info(f"Current time is not directly writable, continuing: {e}")

    async def set_last_sync_time(self, dt: datetime):
        """
        Sets the last sync time on the machine.

        Args:
            dt: A datetime object representing the time to set.
        """
        async with self._connection_lock:
            await self._set_last_sync_time_unlocked(dt)

    async def _set_last_sync_time_unlocked(self, dt: datetime):
        """
        Sets the last sync time on the machine.

        Args:
            dt: A datetime object representing the time to set.
        """
        await self._set_time_characteristic(
            dt, self.UUID_LAST_SYNC_TIME, "last sync time"
        )

    async def power_on(self) -> bool:
        """
        Powers on the machine by setting a specific schedule and manipulating time.

        Returns:
            True if the machine reported the temporary time that triggers the
            change. It has no way to report its actual power state.
        """
        L.info("Powering on the machine...")
        async with self._connection_lock:
            confirmed = await self._set_power_state(self.POWER_ON)
        self._log_power_result("on", confirmed)
        return confirmed

    async def power_off(self) -> bool:
        """
        Powers off the machine by setting a specific schedule and manipulating time.

        Returns:
            The same as power_on().
        """
        L.info("Powering off the machine...")
        async with self._connection_lock:
            confirmed = await self._set_power_state(self.POWER_OFF)
        self._log_power_result("off", confirmed)
        return confirmed

    def _log_power_result(self, word: str, confirmed: bool):
        if confirmed:
            L.info(f"The machine accepted the power {word} trigger.")
        else:
            L.warning(f"Power {word} was sent but not confirmed. Check the machine.")

    async def _set_power_state(self, power_state: bool, steam_boiler: bool = True):
        """
        Sets the power state of the machine by setting a specific schedule and manipulating time.
        """
        if not self._is_connected:
            raise ConnectionError("Not connected to the coffee machine.")

        self.brew_boiler_estimator.set_power_state(
            PowerState.ON if power_state else PowerState.OFF
        )
        self.steam_boiler_estimator.set_power_state(
            PowerState.ON if steam_boiler else PowerState.OFF
        )

        L.info("Reading current schedule...")
        original_schedule = await self._get_schedule_unlocked()
        self._backup_schedule(original_schedule)
        try:
            confirmed = await self._apply_temporary_schedule(power_state, steam_boiler)
        finally:
            # Always undo the temporary schedule and time, even after a failure.
            await self._restore_after_power_change(original_schedule)
        return confirmed

    async def _apply_temporary_schedule(self, power_state: bool, steam_boiler: bool):
        """
        Triggers a power change using a temporary schedule and machine time.
        """
        await self._enable_schedule_unlocked(True)

        L.info("Setting new schedule...")
        new_schedule = {
            "Monday": [{"start": "09:00", "end": "10:00", "boiler_on": steam_boiler}],
            "Tuesday": [],
            "Wednesday": [],
            "Thursday": [],
            "Friday": [],
            "Saturday": [],
            "Sunday": [],
        }
        await self._set_schedule_unlocked(new_schedule)
        L.info("New schedule set.")

        if power_state == self.POWER_ON:
            time = datetime(2024, 1, 1, 9, 5, 0)
            L.info("Setting machine time to Monday 9:05AM (within temp schedule).")
        else:
            time = datetime(2024, 1, 1, 10, 5, 0)
            L.info("Setting machine time to Monday 10:05AM (outside temp schedule).")

        last_sync_time = time - timedelta(minutes=1)
        await self._set_last_sync_time_unlocked(last_sync_time)
        await self._set_current_time_unlocked(time)
        await asyncio.sleep(1)
        try:
            await self._verify_clock(time)
            return True
        except VerificationError as e:
            # Not fatal: restoring the real time and schedule matters more.
            L.warning(str(e))
            return False

    async def _restore_after_power_change(self, original_schedule: dict):
        """
        Disables the timer, then restores the real time and original schedule.

        Each step is attempted even if an earlier one fails.
        """

        async def disable_timer():
            await self._enable_schedule_unlocked(False)
            await asyncio.sleep(1)

        async def restore_time():
            now = datetime.now()
            await self._set_last_sync_time_unlocked(now)
            await self._set_current_time_unlocked(now)
            await self._verify_clock(now)

        async def restore_schedule():
            await self._set_schedule_unlocked(original_schedule)

        failed = []
        for name, step in (
            ("disable timer", disable_timer),
            ("restore time", restore_time),
            ("restore schedule", restore_schedule),
        ):
            if not await self._retry_step(name, step):
                failed.append(name)
        if failed:
            raise RuntimeError(
                f"Machine was not fully restored; failed to: {', '.join(failed)}. "
                "The original schedule is in the latest schedule.*.json backup."
            )
        L.info("Original time and schedule restored; schedule timer is disabled.")

    async def _retry_step(self, name: str, step, attempts: int = 3) -> bool:
        """
        Runs a restore step, reconnecting and retrying if it fails.
        """
        for attempt in range(1, attempts + 1):
            try:
                if not self._client.is_connected:
                    # Connect directly: connect() needs the lock we already hold.
                    await self._client.connect()
                    self._is_connected = self._client.is_connected
                await step()
                return True
            except Exception as e:
                L.warning(f"Failed to {name} (attempt {attempt}/{attempts}): {e}")
                await asyncio.sleep(1)
        return False

    async def _set_time_characteristic(self, dt: datetime, uuid: str, description: str):
        """
        Sets a time-based characteristic on the machine.

        Args:
            dt: A datetime object representing the time to set.
            uuid: The UUID of the characteristic to write to.
            description: A human-readable description of the characteristic (e.g., "current time").
        """
        if not self._is_connected:
            raise ConnectionError("Not connected to the coffee machine.")

        parser = get_parser(uuid)
        if not parser:
            raise Exception(f"No parser found for UUID {uuid}")

        value = parser.encode_value(dt)

        L.info(
            f"Setting {description} to {dt.strftime('%Y-%m-%d %H:%M:%S')} (writing {value.hex()} to {uuid})..."
        )
        await self._client.write_gatt_char(uuid, value)
        L.info(f"{description.capitalize()} command sent.")

    def _backup_schedule(self, schedule_data: dict):
        """
        Saves the current schedule to a backup file.
        """
        try:
            import json

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_filename = f"schedule.{timestamp}.json"
            with open(backup_filename, "w") as f:
                json.dump(schedule_data, f)
            L.info(f"Original schedule saved to {backup_filename}")
        except Exception as e:
            L.warning(f"Warning: Could not save original schedule: {e}")
