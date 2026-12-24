"""NBELocalConnect - Switch platform for boolean boiler settings."""
import datetime
from zoneinfo import ZoneInfo
from homeassistant.components.switch import SwitchEntity
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import DOMAIN, CLOCK_SYNC_HOURS, CLOCK_PREP_LEAD
from logging import getLogger

_LOGGER = getLogger(__name__)

# Boolean settings: (key, name, enabled_default)
SWITCH_SETTINGS = [
    ('settings/fan/use_fan_rpm',               'Fan Use Fan RPM',               False),
    ('settings/fan/alarm_fan_rpm',             'Fan Alarm Fan RPM',             False),
    ('settings/fan/alarm_fan_current',         'Fan Alarm Fan Current',         False),
    ('settings/auger/auto_calculation',        'Auger Auto Calculation',        False),
    ('settings/weather/active',                'Weather Active',                False),
    ('settings/weather2/active',               'Weather 2 Active',              False),
    ('settings/oxygen/lambda_expansion_module','Oxygen Lambda Expansion Module',False),
    ('settings/misc/expansion_module',         'Misc Expansion Module',         False),
    ('settings/sun/excess_from_top',           'Sun Excess From Top',           False),
    ('settings/cleaning/trip_setpoint',        'Cleaning Trip Setpoint',        True),    
    ('settings/boiler/ext_switch',             'Boiler Ext Switch',             False),
    ('settings/boiler/timer',                  'Boiler Timer',                  False),
    ('settings/hot_water/timer',               'Hot Water Timer',               False),
]   


async def async_setup_entry(hass, config_entry, async_add_entities):
    coordinator = hass.data[DOMAIN][config_entry.entry_id + '_coordinator']
    entry_id = config_entry.entry_id

    entities = []
    all_keys = set(coordinator.rtbdata.get_all_keys())

    for key, name, enabled in SWITCH_SETTINGS:
        if key not in all_keys:
            _LOGGER.debug(f"Switch key not found on this boiler: {key}")
            continue
        uid = f"{entry_id}_v2_sw_{key.replace('/', '_')}"
        entities.append(NBESettingsSwitch(coordinator, hass, name, key, uid, enabled))

    if 'settings/misc/clock_changed' in all_keys:
        entities.append(NBEClockSyncSwitch(coordinator, hass, f"{entry_id}_v2_clock_sync"))

    _LOGGER.info(f"✓ Switch entities created: {len(entities)}")
    async_add_entities(entities)


class NBESettingsSwitch(CoordinatorEntity, SwitchEntity):
    """Switch entity for a boolean boiler setting (0/1)."""

    def __init__(self, coordinator, hass, name, client_key, uid, enabled_default):
        super().__init__(coordinator)
        self._hass = hass
        self._name = name
        self.client_key = client_key
        self.uid = uid
        self._enabled_default = enabled_default
        self._pending_state = None  # Snap-back fix

    @property
    def name(self):
        return self._name

    @property
    def unique_id(self):
        return self.uid

    @property
    def is_on(self) -> bool:
        if self._pending_state is not None:
            return self._pending_state
        raw = self.coordinator.rtbdata.get(self.client_key)
        try:
            return int(float(raw)) != 0
        except (TypeError, ValueError):
            return False

    def _handle_coordinator_update(self) -> None:
        """Clear pending state when coordinator updates."""
        self._pending_state = None
        super()._handle_coordinator_update()

    @property
    def entity_category(self):
        return EntityCategory.CONFIG

    @property
    def extra_state_attributes(self):
        return {
            "datapoint_path": self.client_key,
            "writable": True,
        }

    async def async_turn_on(self, **kwargs) -> None:
        self._pending_state = True
        self.async_write_ha_state()
        await self._hass.services.async_call(
            DOMAIN, "set_setting",
            {"key": self.client_key, "value": 1},
        )
        _LOGGER.info(f"Switch ON: {self.client_key}")

    async def async_turn_off(self, **kwargs) -> None:
        self._pending_state = False
        self.async_write_ha_state()
        await self._hass.services.async_call(
            DOMAIN, "set_setting",
            {"key": self.client_key, "value": 0},
        )
        _LOGGER.info(f"Switch OFF: {self.client_key}")

    @property
    def device_info(self):
        return {"identifiers": {(DOMAIN, self.coordinator.entry_id)}}

    @property
    def entity_registry_enabled_default(self):
        return self._enabled_default


def _next_sync_target(now, hours=CLOCK_SYNC_HOURS, lead=CLOCK_PREP_LEAD):
    """Næste klokkeslæt (aware datetime), hvor forberedelsen endnu ikke er overskredet."""
    tz = now.tzinfo
    best = None
    for day in (0, 1):
        d = (now + datetime.timedelta(days=day)).date()
        for hour in hours:
            target = datetime.datetime(d.year, d.month, d.day, hour, 0, 0, tzinfo=tz)
            if target - datetime.timedelta(seconds=lead) > now and (best is None or target < best):
                best = target
    return best


class NBEClockSyncSwitch(CoordinatorEntity, SwitchEntity, RestoreEntity):
    """Sætter fyrets ur fra HA's tid kl. 11 og 23. Slået fra som standard.

    Til fyr, der er spærret fra internettet og derfor ikke får tiden selv.
    Felterne skrives ca. 90 sekunder før, og clock_changed sendes på selve klokkeslættet.
    """

    def __init__(self, coordinator, hass, uid):
        super().__init__(coordinator)
        self._hass = hass
        self.uid = uid
        self._on = False
        self._unsub = []
        self._next_target = None

    @property
    def name(self):
        return "Boiler Clock Sync"

    @property
    def unique_id(self):
        return self.uid

    @property
    def is_on(self) -> bool:
        return self._on

    @property
    def entity_category(self):
        return EntityCategory.CONFIG

    @property
    def extra_state_attributes(self):
        return {
            "next_sync": self._next_target.isoformat() if self._next_target else None,
            "last_result": self.coordinator._clock_last_result,
        }

    @property
    def device_info(self):
        return {"identifiers": {(DOMAIN, self.coordinator.entry_id)}}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state == "on":
            self._on = True
            self._arm()

    async def async_will_remove_from_hass(self) -> None:
        self._disarm()
        await super().async_will_remove_from_hass()

    async def async_turn_on(self, **kwargs) -> None:
        self._on = True
        self._arm()
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        self._on = False
        self._disarm()
        self.async_write_ha_state()

    def _disarm(self):
        for unsub in self._unsub:
            try:
                unsub()
            except Exception:
                pass
        self._unsub = []
        self._next_target = None

    def _arm(self):
        self._disarm()
        tz = ZoneInfo(self._hass.config.time_zone)
        target = _next_sync_target(datetime.datetime.now(tz=tz))
        if target is None:
            return
        self._next_target = target
        prep_at = target - datetime.timedelta(seconds=CLOCK_PREP_LEAD)

        async def _prepare(_now):
            await self.coordinator.async_clock_prepare(target)

        async def _send(_now):
            await self.coordinator.async_clock_send()
            self._unsub = []
            if self._on:
                self._arm()
            self.async_write_ha_state()

        self._unsub = [
            async_track_point_in_time(self._hass, _prepare, prep_at),
            async_track_point_in_time(self._hass, _send, target),
        ]