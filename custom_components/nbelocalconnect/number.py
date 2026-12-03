"""NBELocalConnect - Number platform for scan interval and boiler settings."""
import datetime
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers.restore_state import RestoreEntity
from .const import DOMAIN
from logging import getLogger

_LOGGER = getLogger(__name__)


# Settings handled by select, switch or button platform
SKIP_SETTINGS = {
    # Select: L-numbers
    'settings/cleaning/output_ash',
    'settings/cleaning/output_burner',
    'settings/cleaning/output_boiler1',
    'settings/cleaning/output_boiler2',
    'settings/fan/output_exhaust',
    'settings/pump/output',
    'settings/alarm/output',
    'settings/hot_water/output',
    'settings/weather/output_pump',
    'settings/weather2/output_pump',
    'settings/weather/output_down',
    'settings/weather2/output_down',
    'settings/weather/output_up',
    'settings/weather2/output_up',
    'settings/sun/output_pump',
    'settings/sun/output_excess',
    # Select: T-numbers
    'settings/weather/input_reference',
    'settings/weather2/input_reference',
    'settings/weather/input_forward',
    'settings/weather2/input_forward',
    'settings/sun/input_excess',
    'settings/sun/input_dhw',
    'settings/sun/input_collector',
    'settings/sun/input_collector_2',    
    # Select: specific
    'settings/oxygen/regulation',
    'settings/oxygen/lambda_type',
    'settings/hopper/distance_sensor',
    'settings/cleaning/pressure_t7',
    'settings/hot_water/dwh_weather',
    'settings/hot_water/dwh_weather2',
    # Switch: on/off
    'settings/auger/auto_calculation',
    'settings/fan/use_fan_rpm',
    'settings/fan/alarm_fan_rpm',
    'settings/fan/alarm_fan_current',
    'settings/weather/active',
    'settings/weather2/active',
    'settings/oxygen/lambda_expansion_module',
    'settings/misc/expansion_module',
    'settings/sun/excess_from_top',
    'settings/cleaning/trip_setpoint',
    'settings/boiler/ext_switch',
    'settings/boiler/timer',
    'settings/hot_water/timer',
    # Button
    'settings/ignition/clear_ignitions',
    'settings/auger/forced_run',
    # Read-only sensor (exposed as sensor instead)    
    'settings/ignition/ignition_number',
    'settings/oxygen/calibration_number',
    # Skjult: mulige nøgler, ingen entity    
    'settings/misc/rsa_key',
    'settings/misc/xtea_key',
    # Skip
    'settings/misc/dummy',
}


# Faste units fra StokerCloud (getusermenu.php, unittxt).
# Nøgle i tabellen = den unit der bruges. None = bevidst ingen unit.
# Nøgle der IKKE står her, får ingen unit.
# Tilføj, slet eller ret nøgler her.
UNIT_TABLE = {
    'settings/cleaning/trip_countdown': "kg",
    'settings/cleaning/comp_period': "kg",
    'settings/cleaning/valve_period': "s",
    'settings/cleaning/pellets_stop': "s",
    'settings/cleaning/fan_period': "min",
    'settings/cleaning/fan_time': "s",
    'settings/cleaning/fan_speed': "%",
    'settings/cleaning/valve_time': "s",
    'settings/cleaning/comp_fan_speed': "%",
    # Regulation
    'settings/regulation/boiler_gain_p': None,
    'settings/regulation/boiler_gain_i': None,
    'settings/regulation/power_per_minute': "%",
    'settings/regulation/boiler_power_min': "%",
    'settings/regulation/boiler_power_max': "%",
    'settings/regulation/dhw_gain_p': None,
    'settings/regulation/dhw_gain_i': None,
    'settings/regulation/dhw_setpoint_addition': "°C",
    'settings/regulation/dhw_power_min': "%",
    'settings/regulation/dhw_power_max': "%",
    # Fan
    'settings/fan/speed_10': "%",
    'settings/fan/speed_50': "%",
    'settings/fan/speed_100': "%",
    'settings/fan/exhaust_10': "%",
    'settings/fan/exhaust_50': "%",
    'settings/fan/exhaust_100': "%",
    # Ignition
    'settings/ignition/pellets': "g",
    'settings/ignition/power': "%",
    'settings/ignition/fan_10': "%",
    'settings/ignition/fan_50': "%",
    'settings/ignition/fan_100': "%",
    'settings/ignition/max_time': "min",
    'settings/ignition/preheat_time': "s",
    'settings/ignition/exhaust_speed': "%",
    'settings/fan/airflow_10': None,
    'settings/fan/airflow_50': None,
    'settings/fan/airflow_100': None,
    'settings/fan/airflow_max': None,
    'settings/fan/airflow_cold_0': None,
    'settings/fan/airflow_cold_100': None,
    'settings/fan/airflow_warm_0': None,
    'settings/fan/airflow_warm_100': None,
    'settings/fan/airflow_reg_time': None,
    # Pump
    'settings/pump/start_temp_run': "°C",
    'settings/pump/start_temp_idle': "°C",
    'settings/pump/flow_liters': None,
    'settings/pump/flow_freq': None,
    # Auger
    'settings/auger/auger_capacity': "g",
    'settings/auger/auger_10': "%",
    'settings/auger/auger_50': "%",
    'settings/auger/auger_100': "%",
    'settings/auger/kw_min': "kW",
    'settings/auger/kw_max': "kW",
    'settings/auger/runs_minute': "min",
    'settings/auger/min_dose': "g",
    # Hopper
    'settings/hopper/auger_consumption': "g",
    'settings/hopper/auger_capacity': "g",    
    'settings/hopper/distance_max': "cm",
    'settings/hopper/distance_top': "cm",
    'settings/hopper/distance_bottom': "cm",
    'settings/hopper/content': "kg",
    'settings/hopper/min_content': "kg",
    'settings/hopper/trip1': "kg",
    'settings/hopper/trip2': "kg",
    'settings/hopper/auto_fill': "s",    
    # Hot water
    'settings/hot_water/temp': "°C",
    'settings/hot_water/diff_under': "°C",
    'settings/hot_water/dhw_remain': "min",
    # Weather (zone 1)
    'settings/weather/avg_out_time': "h",
    'settings/weather/chill_weight': "%",
    'settings/weather/gain_p': None,
    'settings/weather/ref_1': "°C",
    'settings/weather/ref_2': "°C",
    'settings/weather/ref_3': "°C",
    'settings/weather/ref_4': "°C",
    'settings/weather/ref_5': "°C",
    'settings/weather/ref_6': "°C",
    'settings/weather/ref_7': "°C",
    'settings/weather/temp_1': "°C",
    'settings/weather/temp_2': "°C",
    'settings/weather/temp_3': "°C",
    'settings/weather/temp_4': "°C",
    'settings/weather/temp_5': "°C",
    'settings/weather/temp_6': "°C",
    'settings/weather/temp_7': "°C",
    'settings/weather/pow_1': "%",
    'settings/weather/pow_2': "%",
    'settings/weather/pow_3': "%",
    'settings/weather/pow_4': "%",
    'settings/weather/pow_5': "%",
    'settings/weather/pow_6': "%",
    'settings/weather/pow_7': "%",
    # Weather (zone 2)
    'settings/weather2/avg_out_time': "h",
    'settings/weather2/chill_weight': "%",
    'settings/weather2/gain_p': None,
    'settings/weather2/ref_1': "°C",
    'settings/weather2/ref_2': "°C",
    'settings/weather2/ref_3': "°C",
    'settings/weather2/ref_4': "°C",
    'settings/weather2/ref_5': "°C",
    'settings/weather2/ref_6': "°C",
    'settings/weather2/ref_7': "°C",
    'settings/weather2/temp_1': "°C",
    'settings/weather2/temp_2': "°C",
    'settings/weather2/temp_3': "°C",
    'settings/weather2/temp_4': "°C",
    'settings/weather2/temp_5': "°C",
    'settings/weather2/temp_6': "°C",
    'settings/weather2/temp_7': "°C",
    'settings/weather2/pow_1': "%",
    'settings/weather2/pow_2': "%",
    'settings/weather2/pow_3': "%",
    'settings/weather2/pow_4': "%",
    'settings/weather2/pow_5': "%",
    'settings/weather2/pow_6': "%",
    'settings/weather2/pow_7': "%",
    # Sun
    'settings/sun/collector_temp': "°C",
    'settings/sun/pump_start_diff': "°C",
    'settings/sun/pump_stop_diff': "°C",
    'settings/sun/pump_min_speed': "%",
    'settings/sun/dhw_max_temp': "°C",
    'settings/sun/flow_liters': None,
    # Boiler
    'settings/boiler/ext_on_delay': "min",
    'settings/boiler/ext_off_delay': "min",
    'settings/boiler/temp': "°C",
    'settings/boiler/diff_under': "°C",
    'settings/boiler/diff_over': "°C",
    'settings/boiler/min_return': "°C",
    'settings/boiler/reduction': "°C",
    'settings/boiler/ext_stop_temp': "°C",
    'settings/boiler/ext_stop_diff': "°C",
    'settings/boiler/boost_temp': "°C",
    'settings/boiler/boost_period': None,
    # Alarm
    'settings/alarm/max_shaft_temp': "°C",
    'settings/alarm/min_boiler_temp': "°C",
    # Oxygen
    'settings/oxygen/block_time': "min",
    'settings/oxygen/regulation_time': "s",
    'settings/oxygen/o2_low': "%",
    'settings/oxygen/o2_medium': "%",
    'settings/oxygen/o2_high': "%",
    'settings/oxygen/calibration_number': None,
    'settings/oxygen/start_calibrate': None,    
    'settings/oxygen/fan_gain_p': None,
    'settings/oxygen/fan_gain_i': None,
    'settings/oxygen/corr_fan_10': "%",
    'settings/oxygen/corr_fan_50': "%",
    'settings/oxygen/corr_fan_100': "%",
    'settings/oxygen/pellets_gain_p': None,
    'settings/oxygen/pellets_gain_i': None,
}

def get_number_config(key):
    """Return the unit of measurement from UNIT_TABLE (None if the key is not listed)."""
    return UNIT_TABLE.get(key.lower())

async def async_setup_entry(hass, config_entry, async_add_entities):
    coordinator = hass.data[DOMAIN][config_entry.entry_id + '_coordinator']
    entry_id = config_entry.entry_id

    entities = []

    # --- Scan Interval ---
    entities.append(
        RTBScanIntervalNumber(coordinator, f'{entry_id}_v2_scan_interval')
    )
    
    # --- Ash Countdown Reset Value ---
    entities.append(
        RTBAshResetNumber(coordinator, f'{entry_id}_v2_ash_reset_value')
    )    

    # --- Dynamic settings number entities ---
    all_keys = coordinator.rtbdata.get_all_keys()

    # Skip timer/day data and vacuum
    skip_days = {'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday', 'allweek'}

    for key in all_keys:
        if not key.startswith('settings/'):
            continue

        # Skip timer/day data
        if any(day in key for day in skip_days):
            continue

        # Skip vacuum
        if 'vacuum' in key:
            continue

        # Skip keys handled by select/switch/button platform
        if key in SKIP_SETTINGS:
            continue

        # Numeric values only
        raw = coordinator.rtbdata.get(key)
        try:
            float(raw)
        except (TypeError, ValueError):
            _LOGGER.debug(f"Skipping non-numeric setting: {key} = {raw}")
            continue

        # Name: "Boiler Temp", "Ignition Max Time" etc.
        parts = key.replace('settings/', '').split('/')
        if len(parts) == 2:
            category, item = parts
            name = f"{category.replace('_', ' ').title()} {item.replace('_', ' ').title()}"
        else:
            name = key.replace('settings/', '').replace('_', ' ').replace('/', ' ').title()

        metadata = coordinator.settings_metadata.get(key)
        if metadata is None:
            _LOGGER.warning("Skipping setting without NBE metadata: %s", key)
            continue

        unit = get_number_config(key)
        min_val = metadata["min"]
        max_val = metadata["max"]
        step = 10 ** -metadata["decimals"]

        uid = f"{entry_id}_v2_num_{key.replace('/', '_')}"
        entities.append(
            RTBSettingsNumber(coordinator, hass, name, key, uid, unit, min_val, max_val, step)
        )
        _LOGGER.debug(f"Created settings number: {name} ({key})")

    _LOGGER.info(f"✓ Total number entities created: {len(entities)}")
    async_add_entities(entities, True)


# =============================================================================
# SCAN INTERVAL
# =============================================================================

class RTBScanIntervalNumber(CoordinatorEntity, NumberEntity, RestoreEntity):
    """Number entity to control the scan interval."""

    def __init__(self, coordinator, uid):
        super().__init__(coordinator)
        self.uid = uid
        self._value = 30.0

    async def async_added_to_hass(self):
        """Restore last value on HA restart."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state and last_state.state not in ('unknown', 'unavailable'):
            try:
                restored = float(last_state.state)
                self._value = restored
                self.coordinator.update_interval = datetime.timedelta(seconds=int(restored))
                _LOGGER.info(f"Restored scan interval to {restored}s")
            except (ValueError, TypeError):
                pass

    @property
    def name(self):
        return "Scan Interval"

    @property
    def unique_id(self):
        return self.uid

    @property
    def native_value(self):
        return self._value

    @property
    def native_min_value(self):
        return 10.0

    @property
    def native_max_value(self):
        return 300.0

    @property
    def native_step(self):
        return 5.0

    @property
    def native_unit_of_measurement(self):
        return "s"

    @property
    def mode(self):
        return NumberMode.BOX

    async def async_set_native_value(self, value: float) -> None:
        """Update scan interval."""
        self._value = value
        self.coordinator.update_interval = datetime.timedelta(seconds=int(value))
        _LOGGER.info(f"Scan interval changed to {int(value)}s")
        self.async_write_ha_state()

    @property
    def device_info(self):
        return {"identifiers": {(DOMAIN, self.coordinator.entry_id)}}

    @property
    def entity_registry_enabled_default(self):
        return True

# =============================================================================
# ASH COUNTDOWN RESET VALUE
# =============================================================================

class RTBAshResetNumber(CoordinatorEntity, NumberEntity):
    """Stored ash countdown reset value for this boiler."""

    def __init__(self, coordinator, uid):
        super().__init__(coordinator)
        self.uid = uid

    @property
    def name(self):
        return "Cleaning Trip Reset Value"

    @property
    def unique_id(self):
        return self.uid

    @property
    def native_value(self):
        return self.coordinator._ash_reset_value

    @property
    def native_min_value(self):
        return 1

    @property
    def native_max_value(self):
        return 32500

    @property
    def native_step(self):
        return 1

    @property
    def native_unit_of_measurement(self):
        return "kg"

    @property
    def mode(self):
        return NumberMode.BOX

    @property
    def entity_category(self):
        return EntityCategory.CONFIG

    async def async_set_native_value(self, value: float) -> None:
        """Save reset value in Home Assistant without writing to boiler."""
        await self.coordinator.async_save_ash_reset(int(value))
        self.async_write_ha_state()

    @property
    def device_info(self):
        return {"identifiers": {(DOMAIN, self.coordinator.entry_id)}}

# =============================================================================
# SETTINGS NUMBER
# =============================================================================

class RTBSettingsNumber(CoordinatorEntity, NumberEntity):
    """Number entity for a writable boiler setting."""

    def __init__(self, coordinator, hass, name, client_key, uid, unit, min_val, max_val, step):
        super().__init__(coordinator)
        self._hass = hass
        self._name = name
        self.client_key = client_key
        self.uid = uid
        self._unit = unit
        self._min = min_val
        self._max = max_val
        self._step = step

    @property
    def name(self):
        return self._name

    @property
    def unique_id(self):
        return self.uid

    @property
    def native_value(self):
        raw = self.coordinator.rtbdata.get(self.client_key)
        try:
            fval = float(raw)
        except (TypeError, ValueError):
            return None
        # Vis som heltal i UI når step er et helt tal (fx 1.0), ikke "10.0"
        if self._step == int(self._step):
            return int(fval)
        return fval

    @property
    def native_min_value(self):
        return self._min

    @property
    def native_max_value(self):
        return self._max

    @property
    def native_step(self):
        return self._step

    @property
    def native_unit_of_measurement(self):
        return self._unit

    @property
    def mode(self):
        return NumberMode.BOX

    @property
    def entity_category(self):
        return EntityCategory.CONFIG

    async def async_set_native_value(self, value: float) -> None:
        """Write new value to boiler via set_setting service."""
        await self._hass.services.async_call(
            DOMAIN,
            "set_setting",
            {"key": self.client_key, "value": value},
        )
        _LOGGER.info(f"Set {self.client_key} = {value}")

    @property
    def extra_state_attributes(self):
        return {
            "datapoint_path": self.client_key,
            "writable": True,
        }

    @property
    def device_info(self):
        return {"identifiers": {(DOMAIN, self.coordinator.entry_id)}}

    @property
    def entity_registry_enabled_default(self):
        key_lower = self.client_key.lower()
        if 'dhw' in key_lower or 'sun' in key_lower:
            return False
        important = [
            'settings/boiler/temp',
            'settings/boiler/diff_over',
            'settings/boiler/diff_under',
            'settings/hopper/content',
            'settings/hopper/min_content',
            'settings/hot_water/temp',
            'settings/auger/kw_max',
            'settings/auger/kw_min',
            'settings/fan/speed_10',
            'settings/fan/speed_50',
            'settings/fan/speed_100',
        ]
        return self.client_key in important