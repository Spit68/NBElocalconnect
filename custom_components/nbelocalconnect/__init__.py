import asyncio
import re
import datetime
import threading
import json
import os
from homeassistant.const import CONF_PASSWORD, CONF_SCAN_INTERVAL, EVENT_CORE_CONFIG_UPDATE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.exceptions import HomeAssistantError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from datetime import timezone as dt_timezone
from .const import DOMAIN, NBE_BACKUP_DIR, CLOCK_SEND_MAX_LATE, CLOCK_SECOND_ADVANCE

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

STOKERCLOUD_BASE = "https://www.stokercloud.dk"
STOKERCLOUD_LOGIN = STOKERCLOUD_BASE + "/v2/dataout2/login.php"
STOKERCLOUD_CONSUMPTION = STOKERCLOUD_BASE + "/v2/dataout2/getconsumption.php"
ALARM_STATES = {8, 11, 12, 13, 15, 16, 17, 19, 20, 26, 27, 29, 30, 31, 36, 37, 38, 39, 41, 42, 44, 45}
ALARM_HISTORY_MAX = 25
SETTINGS_LOG_MAX = 1000
DRIFT_LOG_MAX = 1000
SKIP_FROM = datetime.time(23, 59, 50)
SKIP_TO = datetime.time(0, 0, 20)
MAX_DELTA_KG = 8.0

def _in_skip_window(t) -> bool:
    """True hvis klokkeslættet ligger i pausen omkring midnat (23:59:50-00:00:20)."""
    return t is not None and (t >= SKIP_FROM or t <= SKIP_TO)

def _settings_key_to_name(key: str) -> str:
    """Friendly name for a settings key path, e.g. 'settings/boiler/temp' -> 'Boiler Temp'."""
    if not key:
        return str(key)
    parts = key.replace('settings/', '').split('/')
    if len(parts) == 2:
        category, item = parts
        return f"{category.replace('_', ' ').title()} {item.replace('_', ' ').title()}"
    return key.replace('settings/', '').replace('_', ' ').replace('/', ' ').title()

from .rtbdata import RTBData
from .protocol import Proxy
from logging import getLogger

logger = getLogger(__name__)

BACKUP_SETTINGS = [
    # boiler
    ("boiler", "temp"),
    ("boiler", "diff_over"),
    ("boiler", "diff_under"),
    ("boiler", "min_return"),
    ("boiler", "reduction"),
    ("boiler", "ext_stop_temp"),
    ("boiler", "ext_stop_diff"),
    ("boiler", "ext_switch"),
    ("boiler", "ext_off_delay"),
    ("boiler", "ext_on_delay"),
    # alarm
    ("alarm", "output"),
    ("alarm", "min_boiler_temp"),
    ("alarm", "max_shaft_temp"),
    # oxygen
    ("oxygen", "regulation"),
    ("oxygen", "o2_low"),
    ("oxygen", "o2_medium"),
    ("oxygen", "o2_high"),
    ("oxygen", "block_time"),
    ("oxygen", "regulation_time"),
    ("oxygen", "fan_gain_p"),
    ("oxygen", "fan_gain_i"),
    ("oxygen", "corr_fan_10"),
    ("oxygen", "corr_fan_50"),
    ("oxygen", "corr_fan_100"),
    ("oxygen", "pellets_gain_p"),
    ("oxygen", "pellets_gain_i"),
    ("oxygen", "lambda_type"),
    ("oxygen", "lambda_expansion_module"),
    # cleaning
    ("cleaning", "fan_period"),
    ("cleaning", "fan_time"),
    ("cleaning", "fan_speed"),
    ("cleaning", "comp_period"),
    ("cleaning", "valve_period"),
    ("cleaning", "valve_time"),
    ("cleaning", "pellets_stop"),
    ("cleaning", "comp_fan_speed"),
    ("cleaning", "output_ash"),
    ("cleaning", "output_burner"),
    ("cleaning", "output_boiler1"),
    ("cleaning", "output_boiler2"),
    # regulation
    ("regulation", "boiler_gain_p"),
    ("regulation", "boiler_gain_i"),
    ("regulation", "power_per_minute"),
    ("regulation", "boiler_power_min"),
    ("regulation", "boiler_power_max"),
    ("regulation", "dhw_gain_p"),
    ("regulation", "dhw_gain_i"),
    ("regulation", "dhw_setpoint_addition"),
    ("regulation", "dhw_power_min"),
    ("regulation", "dhw_power_max"),
    # fan
    ("fan", "speed_10"),
    ("fan", "speed_50"),
    ("fan", "speed_100"),
    ("fan", "use_fan_rpm"),
    ("fan", "alarm_fan_rpm"),
    ("fan", "alarm_fan_current"),
    ("fan", "exhaust_10"),
    ("fan", "exhaust_50"),
    ("fan", "exhaust_100"),
    # ignition
    ("ignition", "pellets"),
    ("ignition", "power"),
    ("ignition", "fan_10"),
    ("ignition", "fan_50"),
    ("ignition", "fan_100"),
    ("ignition", "max_time"),
    ("ignition", "preheat_time"),
    ("ignition", "exhaust_speed"),
    # pump
    ("pump", "start_temp_run"),
    ("pump", "start_temp_idle"),
    ("pump", "flow_liters"),
    ("pump", "flow_freq"),
    ("pump", "output"),
    # hopper
    ("hopper", "auger_capacity"),
    ("hopper", "auger_consumption"),
    ("hopper", "auto_fill"),
    ("hopper", "distance_max"),
    ("hopper", "distance_sensor"),
    # auger
    ("auger", "kw_min"),
    ("auger", "kw_max"),
    ("auger", "min_dose"),
    # hot_water
    ("hot_water", "temp"),
    ("hot_water", "diff_under"),
    ("hot_water", "dhw_remain"),
    ("hot_water", "output"),
    # sun
    ("sun", "collector_temp"),
    ("sun", "pump_start_diff"),
    ("sun", "pump_stop_diff"),
    ("sun", "pump_min_speed"),
    ("sun", "dhw_max_temp"),
    ("sun", "flow_liters"),
    ("sun", "excess_from_top"),
    ("sun", "output_pump"),
    ("sun", "output_excess"),
    ("sun", "input_collector"),
    ("sun", "input_collector_2"),
    ("sun", "input_dhw"),
    ("sun", "input_excess"),
]


async def async_load_translations(hass, language: str) -> dict:
    """Load boiler message translations for given language, fallback to en.

    File I/O is run in executor to avoid blocking Home Assistant's event loop.
    """
    language = (language or "en").replace("_", "-").split("-")[0].lower()

    translations_dir = os.path.join(os.path.dirname(__file__), "boiler_messages")
    lang_file = os.path.join(translations_dir, f"{language}.json")

    if not os.path.exists(lang_file):
        logger.debug("No boiler message file for '%s', falling back to en", language)
        lang_file = os.path.join(translations_dir, "en.json")

    def _load_file():
        with open(lang_file, encoding="utf-8") as f:
            return json.load(f)

    try:
        return await hass.async_add_executor_job(_load_file)
    except Exception as e:
        logger.error("Error loading boiler messages from %s: %s", lang_file, e)
        return {"boiler_state": {}, "boiler_substate": {}, "boiler_info": {}}


async def async_fetch_stokercloud(hass, username: str) -> dict:
    """Login til StokerCloud og hent 12 aars forbrugsdata.
    Returnerer {'pellets': [...], 'dhw': [...]} eller None ved fejl.
    Data er sorteret nyeste aar foerst - samme format som andre consumption sensorer.
    Hvert element i raw data er [timestamp_ms, kg_value]."""
    session = async_get_clientsession(hass)
    try:

        async with session.get(STOKERCLOUD_LOGIN, params={"user": username}, timeout=15) as resp:
            if resp.status != 200:
                logger.error(f"StokerCloud login error: HTTP {resp.status}")
                return None
            login_data = await resp.json(content_type=None)

        token = login_data.get("token") or login_data.get("result")
        if not token or str(token).lower() in ("", "error", "false", "null"):
            logger.error(f"StokerCloud login failed: {login_data}")
            return None

        logger.info("StokerCloud login OK, fetching consumption...")


        async with session.get(STOKERCLOUD_CONSUMPTION, params={"token": token, "years": 12}, timeout=15) as resp:
            if resp.status != 200:
                logger.error(f"StokerCloud consumption error: HTTP {resp.status}")
                return None
            raw = await resp.json(content_type=None)


        pellets = []
        dhw = []
        timestamps = []
        for item in (raw if isinstance(raw, list) else []):
            label = item.get("label", "")
            entries = item.get("data", [])
            values = [round(float(e[1]), 3) for e in entries if e[1] is not None]
            if label == "graph_consume":
                pellets = values
                timestamps = [int(e[0]) for e in entries if e[1] is not None]
            elif "setup_vvb" in label:
                dhw = values

        logger.info(f"StokerCloud: {len(pellets)} pellet years, {len(dhw)} DHW years hentet")
        return {"pellets": pellets, "dhw": dhw, "timestamps": timestamps}

    except Exception as e:
        logger.error(f"StokerCloud fetch error: {e}", exc_info=True)
        return None


def _is_dhw_entity_enabled(hass, entry_id: str, suffix: str = "dhw_yearly") -> bool:
    """Tjek om en DHW-sensor (dhw_daily, dhw_monthly, dhw_yearly) er aktiveret i entity registry."""
    from homeassistant.helpers import entity_registry as er
    ent_reg = er.async_get(hass)
    uid = f"{entry_id}_v2_{suffix}"
    entity_id = ent_reg.async_get_entity_id("sensor", DOMAIN, uid)
    if not entity_id:
        return False
    entry = ent_reg.async_get(entity_id)
    return entry is not None and entry.disabled_by is None




async def _get_year_state_from_db(hass, statistic_id: str) -> float:
    """Laes indevaerende aars state-vaerdi fra HA statistics DB. Returnerer 0.0 hvis ingen data eller forkert år."""
    recorder_instance = get_instance(hass)

    def _do_get():
        return get_last_statistics(hass, 1, statistic_id, True, {"state"})

    try:
        result = await recorder_instance.async_add_executor_job(_do_get)
        if result and statistic_id in result:
            entries = result[statistic_id]
            if entries:
                entry = entries[0]
                entry_start = entry.get("start")
                if entry_start is not None:
                    from zoneinfo import ZoneInfo
                    tz = ZoneInfo(hass.config.time_zone)
                    current_year = datetime.datetime.now(tz=tz).year
                    if hasattr(entry_start, "year"):
                        if entry_start.tzinfo is None:
                            entry_start = entry_start.replace(tzinfo=dt_timezone.utc)
                        entry_local = entry_start.astimezone(tz)
                    else:
                        entry_local = datetime.datetime.fromtimestamp(entry_start, tz=tz)
                    if entry_local.year != current_year:
                        return 0.0
                return float(entry.get("state") or 0.0)
    except Exception as e:
        logger.debug(f"Could not read statistics for {statistic_id}: {e}")
    return 0.0




def _current_year_ts_ms(hass) -> int:
    """Returnerer Unix timestamp i ms for 1. jan indeværende år i HA's konfigurerede tidszone."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(hass.config.time_zone)
    now = datetime.datetime.now(tz=tz)
    year_start = datetime.datetime(now.year, 1, 1, tzinfo=tz)
    return int(year_start.timestamp() * 1000)


def _today_ts_ms(hass) -> int:
    """Returnerer Unix timestamp i ms for midnat i dag i HA's konfigurerede tidszone."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(hass.config.time_zone)
    now = datetime.datetime.now(tz=tz)
    today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(today_midnight.timestamp() * 1000)


async def _get_today_state_from_db(hass, statistic_id: str) -> float:
    """Laes dagens state-vaerdi fra HA statistics DB. Returnerer 0.0 hvis ingen data eller forkert dag."""
    recorder_instance = get_instance(hass)

    def _do_get():
        return get_last_statistics(hass, 1, statistic_id, True, {"state"})

    try:
        result = await recorder_instance.async_add_executor_job(_do_get)
        if result and statistic_id in result:
            entries = result[statistic_id]
            if entries:
                entry = entries[0]
                entry_start = entry.get("start")
                if entry_start is not None:
                    from zoneinfo import ZoneInfo
                    tz = ZoneInfo(hass.config.time_zone)
                    today = datetime.datetime.now(tz=tz).date()
                    if hasattr(entry_start, "year"):
                        if entry_start.tzinfo is None:
                            entry_start = entry_start.replace(tzinfo=dt_timezone.utc)
                        entry_local = entry_start.astimezone(tz)
                    else:
                        entry_local = datetime.datetime.fromtimestamp(entry_start, tz=tz)
                    if entry_local.date() != today:
                        return 0.0
                return float(entry.get("state") or 0.0)
    except Exception as e:
        logger.debug(f"Could not read daily statistics for {statistic_id}: {e}")
    return 0.0


def _current_month_ts_ms(hass) -> int:
    """Returnerer Unix timestamp i ms for den 1. i indeværende måned (lokal midnat)."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(hass.config.time_zone)
    now = datetime.datetime.now(tz=tz)
    month_start = datetime.datetime(now.year, now.month, 1, tzinfo=tz)
    return int(month_start.timestamp() * 1000)


async def _get_month_state_from_db(hass, statistic_id: str) -> float:
    """Læs indeværende måneds state fra HA statistics DB. Returnerer 0.0 hvis ingen data eller forkert måned."""
    recorder_instance = get_instance(hass)

    def _do_get():
        return get_last_statistics(hass, 1, statistic_id, True, {"state"})

    try:
        result = await recorder_instance.async_add_executor_job(_do_get)
        if result and statistic_id in result:
            entries = result[statistic_id]
            if entries:
                entry = entries[0]
                entry_start = entry.get("start")
                if entry_start is not None:
                    from zoneinfo import ZoneInfo
                    tz = ZoneInfo(hass.config.time_zone)
                    now = datetime.datetime.now(tz=tz)
                    if hasattr(entry_start, "year"):
                        if entry_start.tzinfo is None:
                            entry_start = entry_start.replace(tzinfo=dt_timezone.utc)
                        entry_local = entry_start.astimezone(tz)
                    else:
                        entry_local = datetime.datetime.fromtimestamp(entry_start, tz=tz)
                    if (entry_local.year, entry_local.month) != (now.year, now.month):
                        return 0.0
                return float(entry.get("state") or 0.0)
    except Exception as e:
        logger.debug(f"Could not read monthly statistics for {statistic_id}: {e}")
    return 0.0


async def async_inject_daily_statistics(hass, entry_id: str, stat_suffix: str, timestamp_ms: int, value: float):
    """Injicer/opdater en enkelt dags forbrugsdata i HA statistics DB."""
    statistic_id = _yearly_statistic_id(entry_id, stat_suffix)
    metadata = StatisticMetaData(
        source=DOMAIN,
        statistic_id=statistic_id,
        unit_of_measurement="kg",
        unit_class=None,
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=f"NBE {stat_suffix.replace('_', ' ').title()}",
    )
    start_dt = datetime.datetime.fromtimestamp(timestamp_ms / 1000, tz=dt_timezone.utc)
    stats = [StatisticData(start=start_dt, state=value, sum=value)]
    async_add_external_statistics(hass, metadata, stats)


def _sort_daily_for_import(raw_data_str: str, current_day: int, last_month_days: int) -> list:
    """Sorterer boilerens daglige array til korrekt rækkefølge (nyeste først).
    Filtrerer stale data fra måneder med færre end 31 dage."""
    try:
        values_str = raw_data_str.split('=')[1] if '=' in raw_data_str else raw_data_str
        values = [float(v.strip()) for v in values_str.split(',') if v.strip()]
        this_month = list(reversed(values[:current_day]))
        last_month = list(reversed(values[current_day:last_month_days]))
        return this_month + last_month
    except (ValueError, IndexError):
        return []


async def async_import_daily_from_boiler(hass, coordinator):
    """Importer boilerens daglige data til HA statistics DB og koordinator hukommelse.
    Køres kun ved setup hvis ingen daglig data findes i DB.
    Filtrerer stale data og bruger korrekte dag-timestamps."""
    import calendar
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(hass.config.time_zone)
    today = datetime.datetime.now(tz=tz)
    current_day = today.day
    today_midnight = today.replace(hour=0, minute=0, second=0, microsecond=0)

    if today.month == 1:
        last_month_days = calendar.monthrange(today.year - 1, 12)[1]
    else:
        last_month_days = calendar.monthrange(today.year, today.month - 1)[1]

    def _build_stats(sorted_values, stat_suffix):
        statistic_id = _yearly_statistic_id(coordinator.statistic_identifier, stat_suffix)
        metadata = StatisticMetaData(
            source=DOMAIN,
            statistic_id=statistic_id,
            unit_of_measurement="kg",
            unit_class=None,
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=f"NBE {stat_suffix.replace('_', ' ').title()}",
        )
        stats = []
        for i, value in enumerate(sorted_values):
            day_midnight = today_midnight - datetime.timedelta(days=i)
            start_dt = day_midnight.astimezone(dt_timezone.utc)
            stats.append(StatisticData(start=start_dt, state=value, sum=value))
        async_add_external_statistics(hass, metadata, stats)

    def _build_timestamps(n):
        return [int((today_midnight - datetime.timedelta(days=i)).timestamp() * 1000) for i in range(n)]

    raw_pellets = coordinator.rtbdata.get("consumption_data/total_days")
    if raw_pellets:
        sorted_pellets = _sort_daily_for_import(raw_pellets, current_day, last_month_days)
        if sorted_pellets:
            _build_stats(sorted_pellets, "pellets_daily")
            coordinator.stokercloud_daily_pellets = sorted_pellets
            coordinator.stokercloud_daily_timestamps = _build_timestamps(len(sorted_pellets))
            logger.info(f"Daglig pellets import: {len(sorted_pellets)} dage importeret")

    raw_dhw = coordinator.rtbdata.get("consumption_data/dhw_days")
    if raw_dhw:
        sorted_dhw = _sort_daily_for_import(raw_dhw, current_day, last_month_days)
        if sorted_dhw:
            if _is_dhw_entity_enabled(hass, coordinator.entry_id, "dhw_daily"):
                _build_stats(sorted_dhw, "dhw_daily")
            coordinator.stokercloud_daily_dhw = sorted_dhw
            logger.info(f"Daglig DHW import: {len(sorted_dhw)} dage importeret")

    coordinator._last_known_day = current_day


async def async_load_daily_from_db(hass, coordinator):
    """Loader de seneste 31 dages daglige data fra HA statistics DB ind i koordinator hukommelse."""
    stat_identifier = coordinator.statistic_identifier
    stat_id = _yearly_statistic_id(stat_identifier, "pellets_daily")
    stat_id_dhw = _yearly_statistic_id(stat_identifier, "dhw_daily")
    recorder_instance = get_instance(hass)

    def _do_get_pellets():
        return get_last_statistics(hass, 31, stat_id, True, {"state"})

    def _do_get_dhw():
        return get_last_statistics(hass, 31, stat_id_dhw, True, {"state"})

    # Pellets
    try:
        result = await recorder_instance.async_add_executor_job(_do_get_pellets)
        if result and stat_id in result and result[stat_id]:
            entries = result[stat_id]
            pellets_values = []
            pellets_timestamps = []
            for entry in entries:
                pellets_values.append(float(entry.get("state") or 0.0))
                entry_start = entry.get("start")
                if entry_start is not None:
                    if hasattr(entry_start, "timestamp"):
                        if entry_start.tzinfo is None:
                            entry_start = entry_start.replace(tzinfo=dt_timezone.utc)
                        ts_ms = int(entry_start.timestamp() * 1000)
                    else:
                        ts_ms = int(float(entry_start) * 1000)
                    pellets_timestamps.append(ts_ms)
            coordinator.stokercloud_daily_pellets = pellets_values
            coordinator.stokercloud_daily_timestamps = pellets_timestamps
            logger.info(f"Daglig pellets loadet fra DB: {len(pellets_values)} dage")
    except Exception as e:
        logger.debug(f"Kunne ikke loade daglig pellets fra DB: {e}")
        coordinator.stokercloud_daily_pellets = []
        coordinator.stokercloud_daily_timestamps = []

    # DHW
    try:
        result = await recorder_instance.async_add_executor_job(_do_get_dhw)
        dhw_by_ts = {}
        for entry in (result or {}).get(stat_id_dhw, []):
            entry_start = entry.get("start")
            if entry_start is None:
                continue
            if hasattr(entry_start, "timestamp"):
                if entry_start.tzinfo is None:
                    entry_start = entry_start.replace(tzinfo=dt_timezone.utc)
                ts_ms = int(entry_start.timestamp() * 1000)
            else:
                ts_ms = int(float(entry_start) * 1000)
            dhw_by_ts[ts_ms] = float(entry.get("state") or 0.0)
        coordinator.stokercloud_daily_dhw = [
            dhw_by_ts.get(ts, 0.0) for ts in coordinator.stokercloud_daily_timestamps
        ]
        logger.info(f"Daglig DHW loadet fra DB: {len(coordinator.stokercloud_daily_dhw)} dage")
    except Exception as e:
        logger.debug(f"Kunne ikke loade daglig DHW fra DB: {e}")
        coordinator.stokercloud_daily_dhw = []

    from zoneinfo import ZoneInfo
    tz = ZoneInfo(hass.config.time_zone)
    coordinator._last_known_day = datetime.datetime.now(tz=tz).day


async def async_load_monthly_from_db(hass, coordinator):
    """Loader de seneste 12 måneder fra HA statistics DB.
    Index 0 = indeværende måned, derefter månederne bagud. Manglende måneder = 0.0."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(hass.config.time_zone)
    now = datetime.datetime.now(tz=tz)
    recorder_instance = get_instance(hass)

    def _read(suffix):
        stat_id = _yearly_statistic_id(coordinator.statistic_identifier, suffix)
        res = get_last_statistics(hass, 12, stat_id, True, {"state"})
        found = {}
        for e in res.get(stat_id, []):
            start = e.get("start")
            if start is None:
                continue
            if hasattr(start, "year"):
                if start.tzinfo is None:
                    start = start.replace(tzinfo=dt_timezone.utc)
                loc = start.astimezone(tz)
            else:
                loc = datetime.datetime.fromtimestamp(float(start), tz=tz)
            found.setdefault((loc.year, loc.month), float(e.get("state") or 0.0))
        values = []
        for i in range(12):
            year = now.year
            month = now.month - i
            while month < 1:
                month += 12
                year -= 1
            values.append(round(found.get((year, month), 0.0), 3))
        return values

    try:
        coordinator.monthly_pellets = await recorder_instance.async_add_executor_job(_read, "pellets_monthly")
        coordinator.monthly_dhw = await recorder_instance.async_add_executor_job(_read, "dhw_monthly")
        logger.info("Månedlig forbrug loadet fra DB: 12 måneder")
    except Exception as e:
        logger.debug(f"Kunne ikke loade månedlig forbrug fra DB: {e}")
        coordinator.monthly_pellets = []
        coordinator.monthly_dhw = []


def _clean_statistic_part(value: str) -> str:
    """Make statistic_id part Home Assistant safe."""
    value = value.lower().replace("-", "_")
    value = re.sub(r"[^a-z0-9_]", "_", value)
    value = re.sub(r"_+", "_", value).strip("_")
    return value


def _yearly_statistic_id(identifier: str, stat_suffix: str) -> str:
    """Build valid Home Assistant statistic_id.

    The identifier should be the boiler serial number when available.
    This keeps statistics stable if the integration is deleted/re-added,
    and makes Lovelace examples easier to use than config-entry ULIDs.
    """
    safe_domain = _clean_statistic_part(DOMAIN)
    safe_suffix = _clean_statistic_part(stat_suffix)
    safe_identifier = _clean_statistic_part(str(identifier))
    return f"{safe_domain}:{safe_suffix}_{safe_identifier}"

async def async_inject_yearly_statistics(hass, entry_id: str, stat_suffix: str,
                                          timestamps_ms: list, values: list):
    """Injicer/opdater aarlige forbrugsdata i HA statistics DB.
    timestamps_ms og values er sorteret nyeste foerst.
    Kalder async_add_external_statistics som er upsert."""
    if not timestamps_ms or not values:
        return

    statistic_id = _yearly_statistic_id(entry_id, stat_suffix)
    metadata = StatisticMetaData(
        source=DOMAIN,
        statistic_id=statistic_id,
        unit_of_measurement="kg",
        unit_class=None,
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=f"NBE {stat_suffix.replace('_', ' ').title()}",
    )

    pairs = list(reversed(list(zip(timestamps_ms, values))))
    stats = []
    cumsum = 0.0
    for ts_ms, val in pairs:
        cumsum += val
        start_dt = datetime.datetime.fromtimestamp(ts_ms / 1000, tz=dt_timezone.utc)
        stats.append(StatisticData(start=start_dt, state=val, sum=round(cumsum, 3)))

    async_add_external_statistics(hass, metadata, stats)


def _read_daily_from_rtbdata(rtbdata, key: str) -> float:
    """Læs indeværende dags værdi fra et månedligt array i rtbdata.
    Returnerer 0.0 hvis data ikke er tilgængelig."""
    raw = rtbdata.get(key)
    if not raw:
        return 0.0
    try:
        parts = [float(v.strip()) for v in str(raw).split("=")[-1].split(",") if v.strip()]
        current_d = datetime.datetime.now().day - 1
        return parts[current_d] if len(parts) > current_d else 0.0
    except (ValueError, IndexError):
        return 0.0


async def async_load_yearly_from_db(hass, coordinator):
    """Loader 12 års forbrug fra HA statistics DB.
    Index 0 = indeværende år, derefter år bagud. Året bestemmes af rækkens lokale dato.
    Manglende år = 0.0. DHW loades altid, uanset om entity er aktiveret."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(hass.config.time_zone)
    current_year = datetime.datetime.now(tz=tz).year
    recorder_instance = get_instance(hass)

    timestamps = []
    for i in range(12):
        year_start = datetime.datetime(current_year - i, 1, 1, tzinfo=tz)
        timestamps.append(int(year_start.timestamp() * 1000))

    def _read(suffix):
        stat_id = _yearly_statistic_id(coordinator.statistic_identifier, suffix)
        res = get_last_statistics(hass, 12, stat_id, True, {"state"})
        found = {}
        for e in res.get(stat_id, []):
            start = e.get("start")
            if start is None:
                continue
            if hasattr(start, "year"):
                if start.tzinfo is None:
                    start = start.replace(tzinfo=dt_timezone.utc)
                loc = start.astimezone(tz)
            else:
                loc = datetime.datetime.fromtimestamp(float(start), tz=tz)
            found.setdefault(loc.year, float(e.get("state") or 0.0))
        return [round(found.get(current_year - i, 0.0), 3) for i in range(12)]

    try:
        coordinator.stokercloud_pellets = await recorder_instance.async_add_executor_job(_read, "pellets_yearly")
        coordinator.stokercloud_dhw = await recorder_instance.async_add_executor_job(_read, "dhw_yearly")
        logger.info("Årligt forbrug loadet fra DB: 12 år")
    except Exception as e:
        logger.debug(f"Kunne ikke loade årligt forbrug fra DB: {e}")
        coordinator.stokercloud_pellets = [0.0] * 12
        coordinator.stokercloud_dhw = [0.0] * 12
    coordinator.stokercloud_timestamps = timestamps


BACKFILL_CHECK_TRIES = 5
BACKFILL_CHECK_DELAY = 1.0


def _start_to_local(start, tz):
    """Gør en rækkes start (datetime eller sekunder) til lokal datetime."""
    if hasattr(start, "year"):
        if start.tzinfo is None:
            start = start.replace(tzinfo=dt_timezone.utc)
        return start.astimezone(tz)
    return datetime.datetime.fromtimestamp(float(start), tz=tz)


async def _newest_row(hass, statistic_id, tz):
    """Returnerer (lokal starttid, state) for nyeste række, eller None."""
    recorder_instance = get_instance(hass)

    def _do_get():
        return get_last_statistics(hass, 1, statistic_id, True, {"state"})

    try:
        result = await recorder_instance.async_add_executor_job(_do_get)
        entries = (result or {}).get(statistic_id) or []
        if entries and entries[0].get("start") is not None:
            return (
                _start_to_local(entries[0]["start"], tz),
                float(entries[0].get("state") or 0.0),
            )
    except Exception as e:
        logger.debug(f"Kunne ikke læse nyeste række for {statistic_id}: {e}")
    return None


async def _row_confirmed(hass, statistic_id, ts_ms, value):
    """Vent til nyeste række har start ts_ms og værdien value. True/False."""
    recorder_instance = get_instance(hass)

    def _do_get():
        return get_last_statistics(hass, 1, statistic_id, True, {"state"})

    for attempt in range(1, BACKFILL_CHECK_TRIES + 1):
        try:
            result = await recorder_instance.async_add_executor_job(_do_get)
            entries = (result or {}).get(statistic_id) or []
            if entries and entries[0].get("start") is not None and entries[0].get("state") is not None:
                start = entries[0]["start"]
                if hasattr(start, "timestamp"):
                    start_ms = int(start.timestamp() * 1000)
                else:
                    start_ms = int(float(start) * 1000)
                if start_ms == ts_ms and abs(float(entries[0]["state"]) - float(value)) < 0.0005:
                    return True
        except Exception as e:
            logger.debug(f"Tjek af {statistic_id} fejlede: {e}")
        if attempt < BACKFILL_CHECK_TRIES:
            await asyncio.sleep(BACKFILL_CHECK_DELAY)
    return False


def _parse_boiler_array(coordinator, key):
    """Læs et array fra fyret som liste af tal. Tom liste hvis det mangler."""
    raw = coordinator.rtbdata.get(key)
    if not raw:
        return []
    try:
        return [float(v.strip()) for v in str(raw).split("=")[-1].split(",") if v.strip()]
    except ValueError:
        return []

async def async_backfill_new_month(hass, coordinator):
    """Fyld dage, måned og år fra fyret, hvis HA ikke kørte ved midnat til den 1.

    Dage: nyeste daglige række er fra før den 1. i denne måned.
    Måned: nyeste månedsrække er fra en tidligere måned.
    År: nyeste årsrække er fra et tidligere år og det er januar.
    Nedetid midt i en måned dækkes ikke (brug import i Configure).
    """
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(hass.config.time_zone)
    now = datetime.datetime.now(tz=tz)
    today = now.date()
    now_time = now.time()
    if _in_skip_window(now_time):
        return

    month_first = today.replace(day=1)
    ident = coordinator.statistic_identifier
    month_ts = int(datetime.datetime(today.year, today.month, 1, tzinfo=tz).timestamp() * 1000)
    year_ts = int(datetime.datetime(today.year, 1, 1, tzinfo=tz).timestamp() * 1000)

    kinds = [
        ("pellets", "total_days", "total_months", True, True, True),
        (
            "dhw", "dhw_days", "dhw_months",
            _is_dhw_entity_enabled(hass, coordinator.entry_id, "dhw_daily"),
            _is_dhw_entity_enabled(hass, coordinator.entry_id, "dhw_monthly"),
            _is_dhw_entity_enabled(hass, coordinator.entry_id, "dhw_yearly"),
        ),
    ]
    helper2 = {}

    for name, day_key, month_key, day_on, month_on, year_on in kinds:
        days = _parse_boiler_array(coordinator, f"consumption_data/{day_key}")
        months = _parse_boiler_array(coordinator, f"consumption_data/{month_key}")
        if len(days) < today.day or len(months) < today.month:
            continue

        day_values = days[:today.day]
        month_value = round(months[today.month - 1], 3)

        day_row = await _newest_row(hass, _yearly_statistic_id(ident, f"{name}_daily"), tz)
        month_row = await _newest_row(hass, _yearly_statistic_id(ident, f"{name}_monthly"), tz)
        year_row = await _newest_row(hass, _yearly_statistic_id(ident, f"{name}_yearly"), tz)

        need_days = day_on and day_row is not None and day_row[0].date() < month_first
        need_month = month_on and month_row is not None and (month_row[0].year, month_row[0].month) < (today.year, today.month)
        need_year = (
            year_on and year_row is not None and (
                (year_row[0].year < today.year and today.month == 1)
                or (need_month and year_row[0].year == today.year)
            )
        )

        if need_days:
            for i, value in enumerate(day_values):
                d = month_first + datetime.timedelta(days=i)
                ts_ms = int(datetime.datetime(d.year, d.month, d.day, tzinfo=tz).timestamp() * 1000)
                await async_inject_daily_statistics(hass, ident, f"{name}_daily", ts_ms, value)
            if not await _row_confirmed(
                hass, _yearly_statistic_id(ident, f"{name}_daily"), ts_ms, day_values[-1],
            ):
                logger.warning("Bagudfyldning %s: dage kunne ikke læses tilbage fra DB", name)
            helper2[name] = day_values[-1]

        ok_month = False
        if need_month:
            await async_inject_daily_statistics(hass, ident, f"{name}_monthly", month_ts, month_value)
            ok_month = await _row_confirmed(
                hass, _yearly_statistic_id(ident, f"{name}_monthly"), month_ts, month_value,
            )
            if not ok_month:
                logger.warning("Bagudfyldning %s: måned kunne ikke læses tilbage fra DB", name)
        elif need_year:
            ok_month = await _row_confirmed(
                hass, _yearly_statistic_id(ident, f"{name}_monthly"), month_ts, month_value,
            )

        if need_year and ok_month:
            if year_row[0].year == today.year:
                new_year = round(year_row[1] + month_value, 3)
            else:
                new_year = month_value
            await async_inject_yearly_statistics(hass, ident, f"{name}_yearly", [year_ts], [new_year])
            if not await _row_confirmed(
                hass, _yearly_statistic_id(ident, f"{name}_yearly"), year_ts, new_year,
            ):
                logger.warning("Bagudfyldning %s: år kunne ikke læses tilbage fra DB", name)
            helper2.setdefault(name, day_values[-1])
        elif need_year:
            logger.warning("Bagudfyldning %s: år ikke skrevet, måned ikke bekræftet", name)

    if helper2:
        if "pellets" in helper2:
            coordinator._helper2_pellets = helper2["pellets"]
        if "dhw" in helper2:
            coordinator._helper2_dhw = helper2["dhw"]
        await coordinator._helper2_store.async_save(
            {"helper2_pellets": coordinator._helper2_pellets, "helper2_dhw": coordinator._helper2_dhw}
        )
        await async_load_yearly_from_db(hass, coordinator)

CORRECTION_AFTER = datetime.time(0, 1, 0)
CORRECTION_MIN_DIFF = 0.0005


async def _find_row(hass, statistic_id, ts_ms):
    """Returnerer state for rækken med starttidspunkt ts_ms blandt de nyeste rækker, ellers None."""
    recorder_instance = get_instance(hass)

    def _do_get():
        return get_last_statistics(hass, 5, statistic_id, True, {"state"})

    try:
        result = await recorder_instance.async_add_executor_job(_do_get)
        for entry in (result or {}).get(statistic_id) or []:
            start = entry.get("start")
            if start is None or entry.get("state") is None:
                continue
            if hasattr(start, "timestamp"):
                start_ms = int(start.timestamp() * 1000)
            else:
                start_ms = int(float(start) * 1000)
            if start_ms == ts_ms:
                return float(entry["state"])
    except Exception as e:
        logger.debug(f"Kunne ikke finde række i {statistic_id}: {e}")
    return None


async def _wait_row(hass, statistic_id, ts_ms, value):
    """Vent til rækken med starttidspunkt ts_ms har værdien value. True/False."""
    for attempt in range(1, BACKFILL_CHECK_TRIES + 1):
        found = await _find_row(hass, statistic_id, ts_ms)
        if found is not None and abs(found - float(value)) < 0.0005:
            return True
        if attempt < BACKFILL_CHECK_TRIES:
            await asyncio.sleep(BACKFILL_CHECK_DELAY)
    return False


async def async_correct_yesterday(hass, coordinator):
    """Ret i går's dag, måned og år efter midnat, hvis fyret har mere end HA DB.

    Fyret lægger den sidste 5-minutters blok ind i gårsdagens slot lige efter
    midnat. Den blok når HA aldrig at læse, fordi HA efter midnat kun læser
    dagens nye slot. Kører højst en gang pr. dag, tidligst kl. 00:01.
    Rettes kun hvis fyrets tal er højere end HA DB.
    """
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(hass.config.time_zone)
    now = datetime.datetime.now(tz=tz)
    today = now.date()
    now_time = now.time()
    if now_time < CORRECTION_AFTER or now_time >= SKIP_FROM:
        return

    if not coordinator._correction_loaded:
        data = await coordinator._correction_store.async_load()
        if isinstance(data, dict):
            coordinator._correction_date = data.get("date")
        coordinator._correction_loaded = True
    if coordinator._correction_date == today.isoformat():
        return

    yday = today - datetime.timedelta(days=1)
    new_month = yday.month != today.month
    ident = coordinator.statistic_identifier
    y_ts = int(datetime.datetime(yday.year, yday.month, yday.day, tzinfo=tz).timestamp() * 1000)
    m_ts = int(datetime.datetime(yday.year, yday.month, 1, tzinfo=tz).timestamp() * 1000)
    yr_ts = int(datetime.datetime(yday.year, 1, 1, tzinfo=tz).timestamp() * 1000)

    kinds = [
        ("pellets", "total_days", "total_months", True, True, True),
        (
            "dhw", "dhw_days", "dhw_months",
            _is_dhw_entity_enabled(hass, coordinator.entry_id, "dhw_daily"),
            _is_dhw_entity_enabled(hass, coordinator.entry_id, "dhw_monthly"),
            _is_dhw_entity_enabled(hass, coordinator.entry_id, "dhw_yearly"),
        ),
    ]
    wrote_any = False
    all_ok = True

    for name, day_key, month_key, day_on, month_on, year_on in kinds:
        if not day_on:
            continue
        days = _parse_boiler_array(coordinator, f"consumption_data/{day_key}")
        months = _parse_boiler_array(coordinator, f"consumption_data/{month_key}")
        if len(days) < yday.day or len(months) < yday.month:
            continue

        b_day = round(days[yday.day - 1], 3)
        b_month = round(months[yday.month - 1], 3)

        day_id = _yearly_statistic_id(ident, f"{name}_daily")
        month_id = _yearly_statistic_id(ident, f"{name}_monthly")
        year_id = _yearly_statistic_id(ident, f"{name}_yearly")

        ha_day = await _find_row(hass, day_id, y_ts)
        if ha_day is None:
            continue
        diff = round(b_day - ha_day, 3)

        last = None
        if diff > CORRECTION_MIN_DIFF:
            await async_inject_daily_statistics(hass, ident, f"{name}_daily", y_ts, b_day)
            last = (day_id, y_ts, b_day)

        if month_on:
            ha_month = await _find_row(hass, month_id, m_ts)
            if ha_month is not None:
                if new_month:
                    fix_month = b_month if b_month > ha_month + CORRECTION_MIN_DIFF else None
                else:
                    fix_month = round(ha_month + diff, 3) if diff > CORRECTION_MIN_DIFF else None
                if fix_month is not None:
                    await async_inject_daily_statistics(hass, ident, f"{name}_monthly", m_ts, fix_month)
                    last = (month_id, m_ts, fix_month)

        fix_year = None
        if year_on and diff > CORRECTION_MIN_DIFF:
            ha_year = await _find_row(hass, year_id, yr_ts)
            if ha_year is not None:
                fix_year = round(ha_year + diff, 3)
                await async_inject_yearly_statistics(hass, ident, f"{name}_yearly", [yr_ts], [fix_year])
                last = (year_id, yr_ts, fix_year)

        if last is not None:
            wrote_any = True
            logger.info(
                "Korrektion %s for %s: fyr dag %.3f, HA dag %.3f (+%.3f)",
                name, yday.isoformat(), b_day, ha_day, max(diff, 0.0),
            )
            if not await _wait_row(hass, last[0], last[1], last[2]):
                all_ok = False
                logger.warning("Korrektion %s: sidste række kunne ikke læses tilbage fra DB", name)

    if not all_ok:
        return

    if wrote_any:
        await async_load_daily_from_db(hass, coordinator)
        await async_load_monthly_from_db(hass, coordinator)
        await async_load_yearly_from_db(hass, coordinator)

    coordinator._correction_date = today.isoformat()
    await coordinator._correction_store.async_save({"date": coordinator._correction_date})

async def async_setup(hass: HomeAssistant, config: dict):
    """Set up the NBE component."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(hass, entry):
    """Set up NBE from a config entry."""
    logger.info("Setting up NBELocalConnect integration...")

    from homeassistant.helpers import entity_registry as er
    ent_reg = er.async_get(hass)
    active_entry_ids = {e.entry_id for e in hass.config_entries.async_entries(DOMAIN)}
    orphaned = [
        e for e in ent_reg.entities.values()
        if e.platform == DOMAIN and e.config_entry_id not in active_entry_ids
    ]
    for orphan in orphaned:
        ent_reg.async_remove(orphan.entity_id)
        logger.info(f"Removed orphaned entity: {orphan.entity_id} (uid: {orphan.unique_id})")
    if orphaned:
        logger.info(f"Cleaned up {len(orphaned)} orphaned entities from previous installs")

    ip_address = entry.data.get('ip_address')
    password = entry.data.get(CONF_PASSWORD)
    port = entry.data.get('port', 8483)
    serialnumber = entry.data.get('serial', None)
    scan_interval = entry.data.get(CONF_SCAN_INTERVAL, 30)

    if serialnumber and not ip_address:
        ip_address = '<broadcast>'

    logger.info(f"Creating proxy connection to {ip_address}:{port}...")
    try:
        proxy = await hass.async_add_executor_job(
            Proxy,
            password,
            port,
            ip_address,
            serialnumber
        )
        logger.info("✅ Proxy connection established!")
    except Exception as e:
        logger.error(f"❌ Failed to create proxy connection: {e}", exc_info=True)
        raise ConfigEntryNotReady(f"Cannot connect to boiler: {e}") from e

    device_registry = dr.async_get(hass)
    device_identifier = proxy.serial if hasattr(proxy, 'serial') and proxy.serial else ip_address
    device_name = f"NBE Boiler {device_identifier}"
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name=device_name,
        manufacturer="NBE",
        model="Pellet Boiler",
    )

    proxy_lock = threading.Lock()

    coordinator = RTBDataCoordinator(
        hass,
        entry.entry_id,
        proxy,
        scan_interval,
        proxy_lock,
        device_identifier
    )

    coordinator.translations = await async_load_translations(hass, hass.config.language)
    
    await coordinator.async_fetch_settings_metadata()    
    
    if not coordinator.settings_metadata_answered:
        proxy.s.close()
        raise ConfigEntryNotReady(
            "Boiler did not answer the settings metadata requests, will retry"
        )    

    await coordinator.async_load_alarm_history()
    await coordinator.async_load_settings_log()
    await coordinator.async_load_drift_log()
    await coordinator.async_load_ash_reset()    
    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id + '_coordinator'] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, ["sensor", "button", "number", "select", "switch"])

    stokercloud_enabled = entry.data.get("stokercloud_enabled", False)
    stokercloud_username = entry.data.get("stokercloud_username", "").strip()

    if stokercloud_enabled and stokercloud_username:
        new_data = dict(entry.data)
        new_data["stokercloud_enabled"] = False
        new_options = dict(entry.options) if entry.options else {}
        if "stokercloud_enabled" in new_options:
            new_options["stokercloud_enabled"] = False
        hass.config_entries.async_update_entry(entry, data=new_data, options=new_options)
        logger.info("StokerCloud toggle reset to OFF")

        logger.info(f"StokerCloud import: fetching data for '{stokercloud_username}'...")
        result = await async_fetch_stokercloud(hass, stokercloud_username)
        if result:
            coordinator.stokercloud_pellets = result["pellets"]
            coordinator.stokercloud_timestamps = result["timestamps"]
            coordinator._helper2_pellets = None
            coordinator._helper2_dhw = None
            await async_inject_yearly_statistics(
                hass, coordinator.statistic_identifier, "pellets_yearly",
                result["timestamps"], result["pellets"]
            )
            coordinator.stokercloud_dhw = result["dhw"]
            await async_inject_yearly_statistics(
                hass, coordinator.statistic_identifier, "dhw_yearly",
                result["timestamps"], result["dhw"]
            )
            logger.info(f"StokerCloud: {len(result['pellets'])} pellet years, {len(result['dhw'])} DHW years importeret")
            await coordinator._history_store.async_save({
                "pellets": result["pellets"],
                "dhw": result["dhw"],
                "timestamps": result["timestamps"]
            })
            logger.info("Importerer daglige data fra fyret (overskriver seneste 31 dage i DB)...")
            await async_import_daily_from_boiler(hass, coordinator)
            h1_pellets = _read_daily_from_rtbdata(coordinator.rtbdata, "consumption_data/total_days")
            h1_dhw = _read_daily_from_rtbdata(coordinator.rtbdata, "consumption_data/dhw_days")
            await coordinator._helper2_store.async_save({"helper2_pellets": h1_pellets, "helper2_dhw": h1_dhw})
            await coordinator.async_load_helper2()
            coordinator.async_update_listeners()
        else:
            logger.warning("StokerCloud import failed - loading from HA DB instead")
            await async_load_yearly_from_db(hass, coordinator)
            await coordinator.async_load_helper2()
    else:
        await async_load_yearly_from_db(hass, coordinator)
        await coordinator.async_load_helper2()

    stat_id_daily_check = _yearly_statistic_id(coordinator.statistic_identifier, "pellets_daily")
    recorder_instance_check = get_instance(hass)

    def _check_daily_exists():
        result = get_last_statistics(hass, 1, stat_id_daily_check, True, {"state"})
        return bool(result and stat_id_daily_check in result and result[stat_id_daily_check])

    daily_exists = await recorder_instance_check.async_add_executor_job(_check_daily_exists)

    if not daily_exists:
        logger.info("Ingen daglig statistik fundet i DB - importerer fra fyret...")
        await async_import_daily_from_boiler(hass, coordinator)
    else:
        logger.info("Daglig statistik fundet i DB - loader...")
        await async_backfill_new_month(hass, coordinator)
        await async_load_daily_from_db(hass, coordinator)

    await async_load_monthly_from_db(hass, coordinator)

    coordinator.async_update_listeners()

    async def handle_language_change(event):
        """Reload translations when HA language changes."""
        new_language = hass.config.language
        logger.info(f"Language changed to '{new_language}', reloading translations...")
        coordinator.translations = await async_load_translations(hass, new_language)
        coordinator.async_update_listeners()

    entry.async_on_unload(
        hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, handle_language_change)
    )


    async def handle_set_setting(call):
        """Handle set_setting service call."""
        entity_id = call.data.get("entity_id")
        key = call.data.get("key")
        value = call.data.get("value")

        if entity_id and not key:
            state = hass.states.get(entity_id)
            if state and state.attributes:
                key = state.attributes.get("datapoint_path")
                is_writable = state.attributes.get("writable", False)

                if not is_writable:
                    raise HomeAssistantError(
                        f"{entity_id} is read-only and cannot be changed. "
                        f"Please select a boiler setting sensor instead."
                    )

            if not key:
                raise HomeAssistantError(f"Could not find datapoint_path for {entity_id}")

        if not key:
            raise HomeAssistantError("Must provide either entity_id or key parameter")

        logger.info(f"Setting {key} to {value}")

        def locked_set(k, v):
            with proxy_lock:
                return proxy.set(k, v)

        try:
            fvalue = float(value)
            str_value = str(int(fvalue)) if fvalue == int(fvalue) else str(fvalue)
        except (ValueError, TypeError):
            str_value = str(value)

        try:
            result = await hass.async_add_executor_job(
                locked_set, key, str_value
            )
        except TimeoutError as e:
            message = (
                f"No response from boiler when setting {key}. "
                "The command may have been applied. "
                "Check the boiler state before trying again."
            )
            logger.warning(message)
            raise HomeAssistantError(message) from e

        except Exception as e:
            logger.error("Error setting %s: %s", key, e)
            raise HomeAssistantError(
                f"Could not confirm setting {key}: {e}"
            ) from e

        if result != ('OK',):
            logger.warning(
                "Setting %s was not confirmed: %r", key, result
            )
            raise HomeAssistantError(
                f"Boiler did not confirm setting {key}: {result!r}"
            )

        logger.info("Successfully set %s = %s", key, str_value)

    hass.services.async_register(DOMAIN, "set_setting", handle_set_setting)

    async def handle_backup_settings(call):
        """Save all boiler settings to backup file."""
        timestamp = datetime.datetime.now().strftime("%d-%m-%Y-%H-%M")

        def get_next_num_and_makedirs():
            os.makedirs(NBE_BACKUP_DIR, exist_ok=True)
            next_num = 1
            nums = []
            for fname in os.listdir(NBE_BACKUP_DIR):
                m = re.match(r'backup(\d+)_', fname)
                if m:
                    nums.append(int(m.group(1)))
            if nums:
                next_num = max(nums) + 1
            return next_num

        next_num = await hass.async_add_executor_job(get_next_num_and_makedirs)
        filename = f"backup{next_num}_{timestamp}.json"
        filepath = os.path.join(NBE_BACKUP_DIR, filename)

        categories = list(dict.fromkeys(cat for cat, key in BACKUP_SETTINGS))

        def locked_get_all():
            results = {}
            with proxy_lock:
                for category in categories:
                    try:
                        data = proxy.get(f"settings/{category}/")
                        for item in (data or []):
                            s = str(item)
                            if "=" in s and s.startswith("settings/"):
                                path, value = s.rsplit("=", 1)
                                results[path] = value
                    except Exception as e:
                        logger.warning(f"Backup: could not fetch settings/{category}/: {e}")
            return results

        settings_lookup = await hass.async_add_executor_job(locked_get_all)

        backup_data = {
            "version": 1,
            "created": datetime.datetime.now().isoformat(),
            "name": filename,
            "settings": {}
        }

        missing = []
        for category, key in BACKUP_SETTINGS:
            path = f"settings/{category}/{key}"
            if path in settings_lookup:
                backup_data["settings"][path] = settings_lookup[path]
            else:
                missing.append(path)
                logger.warning(f"Backup: {path} not found in cached data")

        def write_backup():
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(backup_data, f, indent=2, ensure_ascii=False)

        await hass.async_add_executor_job(write_backup)
        logger.info(f"✅ Backup saved: {filepath} ({len(backup_data['settings'])} settings)")

        select_key = entry.entry_id + '_backup_select'
        if select_key in hass.data[DOMAIN]:
            await hass.data[DOMAIN][select_key].async_refresh_options()

        msg = f"NBE backup saved: **{filename}**\n{len(backup_data['settings'])} settings saved."
        if missing:
            msg += f"\nℹ️ {len(missing)} settings not available on this boiler."
        await hass.services.async_call("persistent_notification", "create", {"message": msg, "title": "NBE Backup", "notification_id": "nbe_backup"})

    hass.services.async_register(DOMAIN, "backup_settings", handle_backup_settings)

    async def handle_restore_settings(call):
        """Restore boiler settings from selected backup file."""
        select_key = entry.entry_id + '_backup_select'
        select_entity = hass.data[DOMAIN].get(select_key)

        if select_entity is None:
            raise HomeAssistantError("Backup select entity not found")

        filename = select_entity.current_option
        if not filename or filename == "(no backups)":
            await hass.services.async_call("persistent_notification", "create", {"message": "No backup file selected - please choose a file in the Restore dropdown first.", "title": "NBE Restore", "notification_id": "nbe_restore_error"})
            return

        filepath = os.path.join(NBE_BACKUP_DIR, filename)

        def read_backup():
            if not os.path.exists(filepath):
                return None
            with open(filepath, encoding="utf-8") as f:
                return json.load(f)

        backup_data = await hass.async_add_executor_job(read_backup)
        if backup_data is None:
            raise HomeAssistantError(f"Backup file not found: {filepath}")

        settings = backup_data.get("settings", {})
        if not settings:
            raise HomeAssistantError(f"Backup file contains no settings: {filename}")

        def locked_set(k, v):
            with proxy_lock:
                return proxy.set(k, str(v))

        ok = 0
        errors = 0
        total = len(settings)

        # Send start notification
        await hass.services.async_call("persistent_notification", "create", {
            "message": f"Restoring **{filename}**...\nThis will take a few minutes. Progress updates every 10 settings.",
            "title": "NBE Restore",
            "notification_id": "nbe_restore"
        })

        for path, value in settings.items():
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    await hass.async_add_executor_job(locked_set, path, value)
                    ok += 1
                    if attempt > 0:
                        logger.info(f"Restore retry succeeded for {path} (attempt {attempt + 1})")
                    break
                except OSError as e:
                    if attempt < max_retries - 1:
                        logger.warning(f"Restore timeout for {path}, retrying ({attempt + 1}/{max_retries - 1})...")
                        await asyncio.sleep(1)
                    else:
                        logger.error(f"Restore error for {path}: {e}")
                        errors += 1
                except Exception as e:
                    logger.error(f"Restore error for {path}: {e}")
                    errors += 1
                    break

            if (ok + errors) % 10 == 0:
                await hass.services.async_call("persistent_notification", "create", {
                    "message": f"Restoring... {ok + errors} of {total} settings done.",
                    "title": "NBE Restore",
                    "notification_id": "nbe_restore"
                })

        logger.info(f"✅ Restore complete from {filename}: {ok} ok, {errors} errors")

        msg = f"NBE restore from **{filename}** complete.\n✅ {ok} settings restored."
        if errors:
            msg += f"\n❌ {errors} settings failed - check log."
        await hass.services.async_call("persistent_notification", "create", {"message": msg, "title": "NBE Restore", "notification_id": "nbe_restore"})

        await coordinator.async_request_refresh()

    hass.services.async_register(DOMAIN, "restore_settings", handle_restore_settings)

    async def handle_delete_backup(call):
        """Delete selected backup file."""
        select_key = entry.entry_id + '_backup_select'
        select_entity = hass.data[DOMAIN].get(select_key)

        if select_entity is None:
            raise HomeAssistantError("Backup select entity not found")

        filename = select_entity.current_option
        if not filename or filename == "(no backups)":
            await hass.services.async_call("persistent_notification", "create", {
                "message": "No backup file selected - please choose a file in the Restore dropdown first.",
                "title": "NBE Delete Backup",
                "notification_id": "nbe_delete_error"
            })
            return

        filepath = os.path.join(NBE_BACKUP_DIR, filename)
        def check_and_delete():
            if not os.path.exists(filepath):
                return False
            os.remove(filepath)
            return True

        deleted = await hass.async_add_executor_job(check_and_delete)
        if not deleted:
            raise HomeAssistantError(f"Backup file not found: {filepath}")
        logger.info(f"Deleted backup file: {filename}")

        if select_key in hass.data[DOMAIN]:
            await hass.data[DOMAIN][select_key].async_refresh_options()

        await hass.services.async_call("persistent_notification", "create", {
            "message": f"Backup file deleted: **{filename}**",
            "title": "NBE Delete Backup",
            "notification_id": "nbe_delete"
        })

    async def handle_import_stokercloud(call):
        """Hent og gem StokerCloud forbrugsdata."""
        username = entry.data.get("stokercloud_username", "").strip()
        if not username:
            await hass.services.async_call("persistent_notification", "create", {
                "message": "StokerCloud username not configured. Go to Configure on the integration.",
                "title": "NBE StokerCloud",
                "notification_id": "nbe_stokercloud_error"
            })
            return

        result = await async_fetch_stokercloud(hass, username)
        if result:
            coordinator.stokercloud_pellets = result["pellets"]
            coordinator.stokercloud_timestamps = result["timestamps"]
            coordinator._helper2_pellets = None
            await async_inject_yearly_statistics(
                hass, coordinator.statistic_identifier, "pellets_yearly",
                result["timestamps"], result["pellets"]
            )
            if _is_dhw_entity_enabled(hass, entry.entry_id):
                coordinator.stokercloud_dhw = result["dhw"]
                coordinator._helper2_dhw = None
                await async_inject_yearly_statistics(
                    hass, coordinator.statistic_identifier, "dhw_yearly",
                    result["timestamps"], result["dhw"]
                )
                dhw_msg = f", {len(result['dhw'])} DHW years"
            else:
                dhw_msg = " (DHW not enabled)"
            coordinator.async_update_listeners()
            h1_pellets = _read_daily_from_rtbdata(coordinator.rtbdata, "consumption_data/total_days")
            h1_dhw = _read_daily_from_rtbdata(coordinator.rtbdata, "consumption_data/dhw_days")
            await coordinator._helper2_store.async_save({"helper2_pellets": h1_pellets, "helper2_dhw": h1_dhw})
            await coordinator.async_load_helper2()
            await hass.services.async_call("persistent_notification", "create", {
                "message": f"StokerCloud import completed: {len(result['pellets'])} pellet years{dhw_msg}.",
                "title": "NBE StokerCloud",
                "notification_id": "nbe_stokercloud_ok"
            })
            logger.info("StokerCloud import completed via service")
        else:
            await hass.services.async_call("persistent_notification", "create", {
                "message": "StokerCloud import failed. Check username and internet connection.",
                "title": "NBE StokerCloud",
                "notification_id": "nbe_stokercloud_error"
            })

    hass.services.async_register(DOMAIN, "import_stokercloud", handle_import_stokercloud)

    hass.services.async_register(DOMAIN, "delete_backup", handle_delete_backup)



    logger.info("NBELocalConnect setup complete!")
    return True


async def async_unload_entry(hass, entry):
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, ["sensor", "button", "number", "select", "switch"])

    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id + '_coordinator')
        hass.data[DOMAIN].pop(entry.entry_id + '_backup_select', None)
        hass.data[DOMAIN].pop(entry.entry_id + '_energy_kwh', None)
        hass.data[DOMAIN].pop(entry.entry_id + '_energy_wh', None)
        hass.services.async_remove(DOMAIN, "set_setting")
        hass.services.async_remove(DOMAIN, "backup_settings")
        hass.services.async_remove(DOMAIN, "restore_settings")
        hass.services.async_remove(DOMAIN, "delete_backup")
        hass.services.async_remove(DOMAIN, "import_stokercloud")

    return unload_ok


class RTBDataCoordinator(DataUpdateCoordinator):
    """Data coordinator der henter ALT fra fyret."""

    def __init__(self, hass, entry_id, proxy, scan_interval, proxy_lock, statistic_identifier):
        """Initialize coordinator."""
        self.hass = hass
        self.entry_id = entry_id
        self.statistic_identifier = str(statistic_identifier or entry_id)
        self.proxy = proxy
        self.rtbdata = RTBData([])
        self.settings_metadata = {}        
        self.info_message = 0
        self.info_messages = []
        self.translations = {"boiler_state": {}, "boiler_substate": {}, "boiler_info": {}}
        self.proxy_lock = proxy_lock
        self.last_raw_data = []
        self.last_poll_status = {}
        self.last_poll_time = None
        self.last_info_items = None
        self.last_info_raw = None
        self.last_info_ignored = []        
        self.stokercloud_pellets = [] 
        self.stokercloud_dhw = []
        self.stokercloud_timestamps = []
        self.stokercloud_daily_pellets = []
        self.stokercloud_daily_dhw = []
        self.stokercloud_daily_timestamps = []
        self.monthly_pellets = []
        self.monthly_dhw = []
        self._helper2_pellets = None
        self._helper2_dhw = None 
        self._last_known_day = None
        self._alarm_history = []
        self._last_alarm_state = None
        self._alarm_store = Store(hass, 1, f"{DOMAIN}_alarm_history_{entry_id}")
        self._helper2_store = Store(hass, 1, f"{DOMAIN}_helper2_{entry_id}")
        self._history_store = Store(hass, 1, f"{DOMAIN}_yearly_history_{entry_id}")
        self._correction_date = None
        self._correction_loaded = False
        self._last_poll_skipped = False
        self._clock_ready_for = None
        self._clock_last_result = None
        self._correction_store = Store(hass, 1, f"{DOMAIN}_correction_{entry_id}")
        self._ash_reset_value = 2000
        self._ash_reset_store = Store(hass, 1, f"{DOMAIN}_ash_reset_{entry_id}")        
        self._settings_log = []
        self._settings_log_sequence = 0
        self._last_poll_settings_snapshot = None
        self._settings_baseline_set = False
        self._settings_log_store = Store(hass, 1, f"{DOMAIN}_settings_log_{entry_id}")
        self._drift_log = []
        self._last_drift_state = None
        self._drift_baseline_set = False
        self._drift_log_store = Store(hass, 1, f"{DOMAIN}_drift_log_{entry_id}")

        update_interval = datetime.timedelta(seconds=scan_interval)
        super().__init__(hass, logger, name=DOMAIN, update_interval=update_interval)
    async def async_fetch_settings_metadata(self):
        """Fetch and parse settings metadata from this boiler."""

        def fetch():
            results = {}

            import time
            with self.proxy_lock:
                for index, group in enumerate(self.proxy.settings):
                    answered = False
                    for attempt in range(1, 4):
                        try:
                            response = self.proxy.make_request(3, f"{group}.*")
                            results[group] = response.payload
                            answered = True
                            break
                        except Exception as err:
                            logger.warning(
                                "NBE metadata failed for %s (attempt %s/3): %s",
                                group, attempt, err
                            )
                            if attempt < 3:
                                time.sleep(1)
                    if index == 0 and not answered:
                        logger.warning(
                            "NBE metadata: boiler did not answer the first group, "
                            "skipping the rest"
                        )
                        break

            return results

        results = await self.hass.async_add_executor_job(fetch)
        self.settings_metadata_answered = bool(results)
        metadata = {}

        for group, payload in results.items():
            if not isinstance(payload, str):
                logger.warning("Invalid NBE metadata response for %s", group)
                continue

            for item in payload.split(";"):
                if "=" not in item:
                    continue

                name, values = item.split("=", 1)
                parts = values.split(",")

                if len(parts) != 4:
                    continue

                try:
                    min_val = float(parts[0])
                    max_val = float(parts[1])
                    default = float(parts[2])
                    decimals = int(parts[3])
                except (ValueError, TypeError):
                    continue

                if min_val > max_val or not 0 <= decimals <= 6:
                    continue

                key = f"settings/{group}/{name.strip()}"

                metadata[key] = {
                    "min": min_val,
                    "max": max_val,
                    "default": default,
                    "decimals": decimals,
                }

        self.settings_metadata = metadata

        logger.debug(
            "NBE settings metadata loaded: %s entries",
            len(self.settings_metadata),
        )        

    async def async_load_alarm_history(self):
        """Load alarm history from persistent storage."""
        data = await self._alarm_store.async_load()
        if data and isinstance(data, list):
            self._alarm_history = data[-ALARM_HISTORY_MAX:]
            if self._alarm_history:
                self._last_alarm_state = self._alarm_history[-1].get("code")
            logger.debug(f"Loaded {len(self._alarm_history)} alarm history entries")

    async def async_load_settings_log(self):
        """Load settings change log from persistent storage."""
        data = await self._settings_log_store.async_load()
        if data and isinstance(data, list):
            self._settings_log = data[-SETTINGS_LOG_MAX:]

            # Assign IDs to existing entries in chronological order.
            for index, entry in enumerate(self._settings_log, start=1):
                entry["id"] = index

            self._settings_log_sequence = len(self._settings_log)
            logger.debug(f"Loaded {len(self._settings_log)} settings log entries")

    async def async_load_drift_log(self):
        """Load drift/operation log from persistent storage."""
        data = await self._drift_log_store.async_load()
        if data and isinstance(data, list):
            self._drift_log = data[-DRIFT_LOG_MAX:]
            logger.debug(f"Loaded {len(self._drift_log)} drift log entries")

    def get_translated_settings_log(self) -> list:
        """Return settings change log with friendly key names, newest first."""
        result = []
        for entry in reversed(self._settings_log):
            key = entry.get("key")
            result.append({
                "key": key,
                "name": _settings_key_to_name(key),
                "from": entry.get("from"),
                "to": entry.get("to"),
                "timestamp": entry.get("timestamp"),
            })
        return result

    def get_settings_log_summary(self) -> str | None:
        """Return the most recent settings change as a readable string."""
        if not self._settings_log:
            return None
        entry = self._settings_log[-1]
        name = _settings_key_to_name(entry.get("key"))
        return f"{name}: {entry.get('from')} -> {entry.get('to')}"

    def get_translated_drift_log(self) -> list:
        """Return state-transition log with translated state names, newest first."""
        result = []
        state_translations = self.translations.get("boiler_state", {})
        for entry in reversed(self._drift_log):
            from_code = entry.get("from")
            to_code = entry.get("to")
            result.append({
                "from_code": from_code,
                "from": state_translations.get(str(from_code), f"State {from_code}"),
                "to_code": to_code,
                "to": state_translations.get(str(to_code), f"State {to_code}"),
                "timestamp": entry.get("timestamp"),
            })
        return result

    def get_drift_log_summary(self) -> str | None:
        """Return the most recent state transition as a readable string."""
        if not self._drift_log:
            return None
        entry = self._drift_log[-1]
        state_translations = self.translations.get("boiler_state", {})
        from_txt = state_translations.get(str(entry.get("from")), f"State {entry.get('from')}")
        to_txt = state_translations.get(str(entry.get("to")), f"State {entry.get('to')}")
        return f"{from_txt} -> {to_txt}"
        
    async def async_load_ash_reset(self):
        """Load ash countdown reset value from persistent storage."""
        data = await self._ash_reset_store.async_load()
        if isinstance(data, dict):
            self._ash_reset_value = data.get("value")  

    async def async_save_ash_reset(self, value: int):
        """Save ash countdown reset value to persistent storage."""
        if value <= 0:
            raise ValueError("Ash countdown reset value must be positive")

        await self._ash_reset_store.async_save({"value": value})
        self._ash_reset_value = value
        self.async_update_listeners()            

    async def async_load_helper2(self):
        """Load helper2 values from persistent storage."""
        data = await self._helper2_store.async_load()
        if data and isinstance(data, dict):
            self._helper2_pellets = data.get("helper2_pellets")
            self._helper2_dhw = data.get("helper2_dhw")
            logger.debug(f"Loaded helper2: pellets={self._helper2_pellets}, dhw={self._helper2_dhw}")

    def get_translated_alarm_history(self) -> list:
        """Return alarm history with translated messages based on current language."""
        result = []
        state_translations = self.translations.get("boiler_state", {})
        for entry in reversed(self._alarm_history):
            code = entry.get("code")
            message = state_translations.get(str(code), f"State {code}")
            result.append({
                "code": code,
                "timestamp": entry.get("timestamp"),
                "message": message,
            })
        return result

    def _boiler_clock_time(self):
        """Fyrets klokkeslæt fra operating_data/time (format 'DD/MM-YY HH:MM:SS'), ellers None."""
        raw = self.rtbdata.get('operating_data/time')
        if not raw:
            return None
        try:
            text = str(raw).split("=")[-1].strip()
            return datetime.datetime.strptime(text, "%d/%m-%y %H:%M:%S").time()
        except ValueError:
            return None
 
    async def async_clock_prepare(self, target):
        """Skriv ur-felterne til fyret for tidspunktet target (lokal datetime) og tjek, at de står som skrevet.
 
        Felterne gør intet, før clock_changed sendes. Kun hvis alt står rigtigt, gemmes
        target i _clock_ready_for, så async_clock_send må sende.
        """
        self._clock_ready_for = None
        now = datetime.datetime.now(tz=target.tzinfo)
        if _in_skip_window(target.time()) or _in_skip_window(now.time()):
            self._clock_last_result = "Afvist: for tæt på midnat"
            logger.warning("Ur-sync: afvist, for tæt på midnat (mål %s)", target.strftime("%H:%M:%S"))
            return False
 
        def read_clock_before():
            with self.proxy_lock:
                return self.proxy.get("operating_data/time")

        try:
            got = await self.hass.async_add_executor_job(read_clock_before)
            before_txt = str(got[0]).split("=")[-1].strip()
            before_dt = datetime.datetime.strptime(before_txt, "%d/%m-%y %H:%M:%S")
            ha_before = datetime.datetime.now(tz=target.tzinfo).replace(tzinfo=None)
            logger.info(
                "Ur-sync: fyrets ur før rettelse: fyr %s, HA %s, afvigelse %+.0f s",
                before_dt.strftime("%H:%M:%S"), ha_before.strftime("%H:%M:%S"),
                (before_dt - ha_before).total_seconds(),
            )
        except Exception as e:
            logger.debug("Ur-sync: kunne ikke aflæse fyrets ur før rettelse: %s", e)

        field_dt = target + datetime.timedelta(seconds=CLOCK_SECOND_ADVANCE)
        values = {
            "clock_year": field_dt.year % 100,
            "clock_month": field_dt.month,
            "clock_date": field_dt.day,
            "clock_hour": field_dt.hour,
            "clock_minute": field_dt.minute,
            "clock_second": field_dt.second,
        }
 
        def write_and_read():
            for name, value in values.items():
                with self.proxy_lock:
                    result = self.proxy.set(f"settings/misc/{name}", str(value))
                if result != ('OK',):
                    raise HomeAssistantError(f"{name} blev ikke bekræftet: {result!r}")
            with self.proxy_lock:
                return self.proxy.get("settings/misc/")
 
        try:
            data = await self.hass.async_add_executor_job(write_and_read)
        except Exception as e:
            self._clock_last_result = f"Fejl ved skrivning af ur-felter: {e}"
            logger.warning("Ur-sync: felterne kunne ikke skrives, uret sættes ikke: %s", e)
            return False
 
        readback = {}
        for item in data or []:
            text = str(item)
            if text.startswith("settings/misc/") and "=" in text:
                path, val = text.rsplit("=", 1)
                readback[path.split("/")[-1]] = val.strip()
 
        for name, value in values.items():
            try:
                ok = int(float(readback.get(name))) == value
            except (TypeError, ValueError):
                ok = False
            if not ok:
                self._clock_last_result = f"Felt {name} stod ikke som skrevet ({readback.get(name)} i stedet for {value})"
                logger.warning(
                    "Ur-sync: %s stod ikke som skrevet (fyr: %s, skrevet: %s), uret sættes ikke",
                    name, readback.get(name), value,
                )
                return False
 
        self._clock_ready_for = target
        logger.info("Ur-sync: felterne står klar til %s", target.strftime("%d/%m-%y %H:%M:%S"))
        return True
 
    async def async_clock_send(self):
        """Send clock_changed=1, hvis felterne er klar og tidspunktet ikke er overskredet."""
        target = self._clock_ready_for
        self._clock_ready_for = None
        if target is None:
            self._clock_last_result = "Ikke sendt: felterne var ikke klar"
            logger.warning("Ur-sync: felterne var ikke klar, uret sættes ikke")
            return False
 
        now = datetime.datetime.now(tz=target.tzinfo)
        late = (now - target).total_seconds()
        if late > CLOCK_SEND_MAX_LATE or _in_skip_window(now.time()):
            self._clock_last_result = f"Ikke sendt: for sent ({late:.0f} s efter målet)"
            logger.warning("Ur-sync: for sent (%.0f s efter målet), uret sættes ikke", late)
            return False
 
        def send():
            with self.proxy_lock:
                waited = (datetime.datetime.now(tz=target.tzinfo) - target).total_seconds()
                if waited > CLOCK_SEND_MAX_LATE:
                    return ("TOO_LATE", waited)
                return self.proxy.set("settings/misc/clock_changed", "1")
 
        no_answer = False
        try:
            result = await self.hass.async_add_executor_job(send)
        except TimeoutError:
            result = None
            no_answer = True
            logger.warning("Ur-sync: intet svar på clock_changed, tjekker fyrets ur")
        except Exception as e:
            self._clock_last_result = f"Fejl ved clock_changed: {e}"
            logger.warning("Ur-sync: clock_changed fejlede: %s", e)
            return False
        if isinstance(result, tuple) and result and result[0] == "TOO_LATE":
            self._clock_last_result = f"Ikke sendt: ventede {result[1]:.1f} s på fyret (poll), uret sættes ikke"
            logger.warning("Ur-sync: ventede %.1f s på fyret, uret sættes ikke", result[1])
            return False
        if result is not None and result != ('OK',):
            self._clock_last_result = f"clock_changed ikke bekræftet: {result!r}"
            logger.warning("Ur-sync: clock_changed ikke bekræftet: %r", result)
            return False
 
        def read_clock():
            with self.proxy_lock:
                return self.proxy.get("operating_data/time")
 
        boiler_txt = None
        try:
            got = await self.hass.async_add_executor_job(read_clock)
            if got:
                boiler_txt = str(got[0]).split("=")[-1].strip()
        except Exception as e:
            logger.debug("Ur-sync: kunne ikke aflæse fyrets ur bagefter: %s", e)
 
        ha_now = datetime.datetime.now(tz=target.tzinfo).replace(tzinfo=None)
        try:
            boiler_dt = datetime.datetime.strptime(boiler_txt, "%d/%m-%y %H:%M:%S")
            offset = (boiler_dt - ha_now).total_seconds()
            msg = (
                f"Sat til {target.strftime('%H:%M:%S')}, sendt {late:+.1f} s fra målet, "
                f"fyr {boiler_dt.strftime('%H:%M:%S')}, HA {ha_now.strftime('%H:%M:%S')}, "
                f"afvigelse {offset:+.0f} s"
            )
        except (TypeError, ValueError):
            msg = f"Sendt {late:+.1f} s fra målet, fyrets ur kunne ikke aflæses efter"
        if no_answer:
            msg += " (intet svar på clock_changed)"
        self._clock_last_result = msg
        logger.info("Ur-sync: %s", msg)
        return True

    def _record_poll(self, endpoint, data=None, error=None):
        """Husk resultatet af en enkelt læsning, til diagnostics."""
        self.last_poll_status[endpoint] = {
            "ok": error is None,
            "items": len(data) if data else 0,
            "error": None if error is None else f"{type(error).__name__}: {error}",
        }

    async def _async_update_data(self):
        """Fetch ALLE data fra fyret."""

        class PollReadError(TimeoutError):
            """A poll read failed after all attempts."""

        def locked_get(path):
            is_info = path.rstrip('/') == 'info'
            attempts = 2 if is_info else 3

            for attempt in range(1, attempts + 1):
                try:
                    with self.proxy_lock:
                        data = self.proxy.get(path)

                    # Ordinary data must contain a non-empty value.
                    # An empty Info response is valid.
                    if not is_info and not (
                        data and any(
                            isinstance(item, str)
                            and '=' in item
                            and item.split('=', 1)[1].strip()
                            for item in data
                        )
                    ):
                        raise ValueError("Empty data response")

                    return data

                except (OSError, ValueError, IndexError) as err:
                    logger.debug(
                        "Read %s failed (attempt %s/%s): %s",
                        path, attempt, attempts, err,
                    )
                    if attempt == attempts:
                        raise PollReadError(
                            f"{path}: failed after {attempts} attempts"
                        ) from err

        try:
            logger.info("Fetching ALL data from boiler...")
            all_data = []

            from zoneinfo import ZoneInfo as _ZI
            _tz = _ZI(self.hass.config.time_zone)
            _poll_start = datetime.datetime.now(tz=_tz)
            _current_day = _poll_start.day
            self.last_poll_status = {}
            self.last_poll_time = _poll_start.isoformat(timespec="seconds")            
            if self._last_known_day is not None and _current_day != self._last_known_day:
                logger.info(f"Dag-skift detekteret: {self._last_known_day} → {_current_day}")
                _new_ts = _today_ts_ms(self.hass)
                if self.stokercloud_daily_pellets:
                    self.stokercloud_daily_pellets = [0.0] + self.stokercloud_daily_pellets[:30]
                    self.stokercloud_daily_timestamps = [_new_ts] + self.stokercloud_daily_timestamps[:30]
                if self.stokercloud_daily_dhw:
                    self.stokercloud_daily_dhw = [0.0] + self.stokercloud_daily_dhw[:30]
                await async_inject_daily_statistics(
                    self.hass, self.statistic_identifier, "pellets_daily",
                    _new_ts, 0.0
                )
                if _is_dhw_entity_enabled(self.hass, self.entry_id, "dhw_daily"):
                    await async_inject_daily_statistics(
                        self.hass, self.statistic_identifier, "dhw_daily",
                        _new_ts, 0.0
                    )
                self._helper2_pellets = 0.0
                self._helper2_dhw = 0.0
                await self._helper2_store.async_save({"helper2_pellets": 0.0, "helper2_dhw": 0.0})
                logger.info("Dag-skift: 0.0 skrevet til DB, helper2 reset til 0.0")
                if _current_day == 1:
                    _month_ts = _current_month_ts_ms(self.hass)
                    await async_inject_daily_statistics(
                        self.hass, self.statistic_identifier, "pellets_monthly", _month_ts, 0.0
                    )
                    if _is_dhw_entity_enabled(self.hass, self.entry_id, "dhw_monthly"):
                        await async_inject_daily_statistics(
                            self.hass, self.statistic_identifier, "dhw_monthly", _month_ts, 0.0
                        )
                    if _poll_start.month == 1:
                        _year_ts = _current_year_ts_ms(self.hass)
                        await async_inject_yearly_statistics(
                            self.hass, self.statistic_identifier, "pellets_yearly", [_year_ts], [0.0]
                        )
                        if _is_dhw_entity_enabled(self.hass, self.entry_id, "dhw_yearly"):
                            await async_inject_yearly_statistics(
                                self.hass, self.statistic_identifier, "dhw_yearly", [_year_ts], [0.0]
                            )
                    await async_load_monthly_from_db(self.hass, self)
                    if _poll_start.month == 1:
                        await async_load_yearly_from_db(self.hass, self)
            self._last_known_day = _current_day

            logger.debug("Fetching operating_data/...")
            try:
                data = await self.hass.async_add_executor_job(locked_get, 'operating_data/')
                self._record_poll('operating_data/', data)
                if data:
                    all_data.extend(data)
                    logger.debug(f"  ✓ Got {len(data)} operating_data items")
            except PollReadError as e:
                self._record_poll('operating_data/', error=e)
                raise
            except Exception as e:
                self._record_poll('operating_data/', error=e)
                logger.debug(f"  ✗ Error fetching operating_data: {e}")

            logger.debug("Fetching info/...")
            try:
                data = await self.hass.async_add_executor_job(locked_get, 'info/')
                raw = ','.join(data or [])
                self.last_info_items = list(data or [])
                self.last_info_raw = raw
                ignored = []
                nums = []
                for p in raw.split(','):
                    digits = re.sub(r'[^0-9]', '', p)
                    if not digits:
                        if p.strip():
                            logger.debug("Info: ignoring element %r (raw payload %r)", p, raw)
                            ignored.append(p.strip())
                        continue
                    n = int(digits)
                    if n != 0:
                        nums.append(n)
                self.info_messages = nums
                self.info_message = nums[0] if nums else 0
                self.last_info_ignored = ignored
                self._record_poll('info/', data)
                logger.debug(f"  ✓ Info messages: {self.info_messages}")
            except Exception as e:
                self._record_poll('info/', error=e)
                logger.warning(
                    "Info update failed - keeping last known Info: %s", e
                )

            logger.debug("Fetching advanced_data/...")
            try:
                data = await self.hass.async_add_executor_job(locked_get, 'advanced_data/')
                self._record_poll('advanced_data/', data)
                if data:
                    all_data.extend(data)
                    logger.debug(f"  ✓ Got {len(data)} advanced_data items")
            except PollReadError as e:
                self._record_poll('advanced_data/', error=e)
                raise
            except Exception as e:
                self._record_poll('advanced_data/', error=e)
                logger.debug(f"  ✗ Error fetching advanced_data: {e}")

            logger.debug("Fetching consumption_data individually...")
            for key in [
                'consumption_data/counter',
                'consumption_data/total_hours',
                'consumption_data/total_days',
                'consumption_data/total_months',
                'consumption_data/dhw_hours',
                'consumption_data/dhw_days',
                'consumption_data/dhw_months',
            ]:
                try:
                    data = await self.hass.async_add_executor_job(locked_get, key)
                    self._record_poll(key, data)
                    if data:
                        all_data.extend(data)
                        logger.debug(f"  ✓ Got {key}")
                except PollReadError as e:
                    self._record_poll(key, error=e)
                    raise
                except Exception as e:
                    self._record_poll(key, error=e)
                    logger.debug(f"  ✗ No data for {key}")
            for endpoint in [
                'settings/boiler/',
                'settings/hot_water/',
                'settings/regulation/',
                'settings/weather/',
                'settings/weather2/',
                'settings/oxygen/',
                'settings/cleaning/',
                'settings/hopper/',
                'settings/fan/',
                'settings/auger/',
                'settings/ignition/',
                'settings/pump/',
                'settings/sun/',
                'settings/misc/',
                'settings/alarm/',
                'settings/manual/',
            ]:
                logger.debug(f"Fetching {endpoint}...")
                try:
                    data = await self.hass.async_add_executor_job(locked_get, endpoint)
                    self._record_poll(endpoint, data)
                    if data:
                        all_data.extend(data)
                        logger.debug(f"  ✓ Got {len(data)} items from {endpoint}")
                except PollReadError as e:
                    self._record_poll(endpoint, error=e)
                    raise
                except Exception as e:
                    self._record_poll(endpoint, error=e)
                    logger.debug(f"  ✗ Error fetching {endpoint}: {e}")

            if all_data:
                self.rtbdata.set(all_data)
                self.last_raw_data = all_data
                logger.info(f"✅ Successfully fetched {len(all_data)} total data points!")
            else:
                logger.warning("Poll returned empty data - keeping last known values")

            state_raw = self.rtbdata.get('operating_data/state')
            try:
                current_state = int(state_raw) if state_raw else None
            except (ValueError, TypeError):
                current_state = None

            if current_state in ALARM_STATES and current_state != self._last_alarm_state:
                entry = {
                    "code": current_state,
                    "timestamp": datetime.datetime.now().isoformat(timespec='seconds'),
                }
                self._alarm_history.append(entry)
                if len(self._alarm_history) > ALARM_HISTORY_MAX:
                    self._alarm_history = self._alarm_history[-ALARM_HISTORY_MAX:]
                await self._alarm_store.async_save(self._alarm_history)
                logger.info(f"Alarm logged: state {current_state}")

            self._last_alarm_state = current_state

            excluded_settings_log_keys = {
                'settings/ignition/ignition_number',
                'settings/hopper/trip1',                
                'settings/hopper/trip2',
                'settings/hopper/content',
                'settings/cleaning/trip_countdown',
                'settings/misc/xtea_key',
                'settings/misc/rsa_key',
                'settings/misc/clock_year',
                'settings/misc/clock_month',
                'settings/misc/clock_date',
                'settings/misc/clock_hour',
                'settings/misc/clock_minute',
                'settings/misc/clock_second',
                'settings/misc/clock_changed',            
            }

            current_settings_snapshot = {
                k: v
                for k, v in self.rtbdata.data.items()
                if k.startswith('settings/')
                and k not in excluded_settings_log_keys
            }

            if self._settings_baseline_set:
                settings_changed = False
                for key, new_val in current_settings_snapshot.items():
                    old_val = self._last_poll_settings_snapshot.get(key)
                    if old_val != new_val:
                        self._settings_log_sequence += 1
                        self._settings_log.append({
                            "id": self._settings_log_sequence,
                            "key": key,
                            "from": old_val,
                            "to": new_val,
                            "timestamp": datetime.datetime.now().isoformat(timespec='seconds'),
                        })
                        settings_changed = True
                if settings_changed:
                    if len(self._settings_log) > SETTINGS_LOG_MAX:
                        self._settings_log = self._settings_log[-SETTINGS_LOG_MAX:]
                    await self._settings_log_store.async_save(self._settings_log)
                    logger.info("Settings log: change(s) detected and saved")
            else:
                self._settings_baseline_set = True
                logger.debug("Settings log: baseline captured, no diff on first poll")

            self._last_poll_settings_snapshot = current_settings_snapshot

            if self._drift_baseline_set:
                if current_state != self._last_drift_state:
                    self._drift_log.append({
                        "from": self._last_drift_state,
                        "to": current_state,
                        "timestamp": datetime.datetime.now().isoformat(timespec='seconds'),
                    })
                    if len(self._drift_log) > DRIFT_LOG_MAX:
                        self._drift_log = self._drift_log[-DRIFT_LOG_MAX:]
                    await self._drift_log_store.async_save(self._drift_log)
                    logger.info(f"Drift log: state {self._last_drift_state} -> {current_state}")
            else:
                self._drift_baseline_set = True
                logger.debug("Drift log: baseline captured, no diff on first poll")

            self._last_drift_state = current_state

            _poll_end = datetime.datetime.now(tz=_tz)
            if _poll_end.date() != _poll_start.date():
                logger.warning(
                    "Poll krydsede midnat (%s → %s). Springer delta over for at undgå forkert dag-slot.",
                    _poll_start.isoformat(timespec="seconds"),
                    _poll_end.isoformat(timespec="seconds"),
                )
                self._last_poll_skipped = True
                return all_data

            _boiler_t = self._boiler_clock_time()
            _skip_reasons = []
            if _in_skip_window(_poll_start.time()):
                _skip_reasons.append("HA start")
            if _in_skip_window(_poll_end.time()):
                _skip_reasons.append("HA slut")
            if _in_skip_window(_boiler_t):
                _skip_reasons.append("fyr")
            _skip_delta = bool(_skip_reasons)
            if _skip_delta:
                logger.info(
                    "Delta sprunget over (%s): HA start %s, HA slut %s, fyr %s",
                    ", ".join(_skip_reasons),
                    _poll_start.strftime("%H:%M:%S"),
                    _poll_end.strftime("%H:%M:%S"),
                    _boiler_t.strftime("%H:%M:%S") if _boiler_t else "ukendt",
                )

            def _read_daily_field(key: str) -> float | None:
                raw = self.rtbdata.get(key)
                if not raw:
                    return None
                try:
                    parts = [float(v.strip()) for v in str(raw).split("=")[-1].split(",") if v.strip()]
                    current_d = _current_day - 1
                    return parts[current_d] if len(parts) > current_d else None
                except (ValueError, IndexError):
                    return None

            if not _skip_delta and self._last_poll_skipped:
                logger.info(
                    "Første poll efter pause: fyr %s, helper1 pellets %s, helper2 pellets %s",
                    _boiler_t.strftime("%H:%M:%S") if _boiler_t else "ukendt",
                    _read_daily_field("consumption_data/total_days"),
                    self._helper2_pellets,
                )
            self._last_poll_skipped = _skip_delta

            if (
                self.stokercloud_daily_pellets
                and self.stokercloud_daily_timestamps
                and not _skip_delta
            ):
                _first_date = datetime.datetime.fromtimestamp(
                    self.stokercloud_daily_timestamps[0] / 1000, tz=_tz
                ).date()
                if _first_date != _poll_start.date():
                    _fix_pellets = _read_daily_field("consumption_data/total_days")
                    if _fix_pellets is not None:
                        _fix_ts = _today_ts_ms(self.hass)
                        logger.warning(
                            "Ingen daglig række for i dag (nyeste: %s) - opretter fra fyrets dagsværdi",
                            _first_date,
                        )
                        self.stokercloud_daily_pellets = [_fix_pellets] + self.stokercloud_daily_pellets[:30]
                        self.stokercloud_daily_timestamps = [_fix_ts] + self.stokercloud_daily_timestamps[:30]
                        await async_inject_daily_statistics(
                            self.hass, self.statistic_identifier, "pellets_daily",
                            _fix_ts, _fix_pellets
                        )
                        self._helper2_pellets = _fix_pellets
                        _fix_dhw = _read_daily_field("consumption_data/dhw_days")
                        if self.stokercloud_daily_dhw and _fix_dhw is not None:
                            self.stokercloud_daily_dhw = [_fix_dhw] + self.stokercloud_daily_dhw[:30]
                            if _is_dhw_entity_enabled(self.hass, self.entry_id, "dhw_daily"):
                                await async_inject_daily_statistics(
                                    self.hass, self.statistic_identifier, "dhw_daily",
                                    _fix_ts, _fix_dhw
                                )
                            self._helper2_dhw = _fix_dhw
                        await self._helper2_store.async_save(
                            {"helper2_pellets": self._helper2_pellets, "helper2_dhw": self._helper2_dhw}
                        )                    

            if self.stokercloud_pellets and self.stokercloud_timestamps:
                self.stokercloud_timestamps[0] = _current_year_ts_ms(self.hass)
                stat_id = _yearly_statistic_id(self.statistic_identifier, "pellets_yearly")
                helper1 = _read_daily_field("consumption_data/total_days")
                if helper1 is not None:
                    if self._helper2_pellets is None:
                        self._helper2_pellets = 0.0
                    if self._helper2_pellets > helper1:
                        self._helper2_pellets = 0.0
                    if helper1 - self._helper2_pellets > MAX_DELTA_KG and not _skip_delta:
                        logger.warning(
                            "Delta %.3f kg er over grænsen (%.1f kg) og ignoreres: "
                            "fyr %s, helper1 pellets %s, helper2 pellets %s",
                            helper1 - self._helper2_pellets, MAX_DELTA_KG,
                            _boiler_t.strftime("%H:%M:%S") if _boiler_t else "ukendt",
                            helper1, self._helper2_pellets,
                        )
                        self._helper2_pellets = helper1
                        await self._helper2_store.async_save(
                            {"helper2_pellets": self._helper2_pellets, "helper2_dhw": self._helper2_dhw}
                        )
                    elif helper1 > self._helper2_pellets and not _skip_delta:
                        delta = helper1 - self._helper2_pellets
                        db_sum = await _get_year_state_from_db(self.hass, stat_id)
                        new_sum = round(db_sum + delta, 3)
                        self.stokercloud_pellets[0] = new_sum
                        await async_inject_yearly_statistics(
                            self.hass, self.statistic_identifier, "pellets_yearly",
                            [self.stokercloud_timestamps[0]], [new_sum]
                        )
                        if self.stokercloud_daily_pellets and self.stokercloud_daily_timestamps:
                            stat_id_daily = _yearly_statistic_id(self.statistic_identifier, "pellets_daily")
                            db_sum_daily = await _get_today_state_from_db(self.hass, stat_id_daily)
                            new_sum_daily = round(db_sum_daily + delta, 3)
                            self.stokercloud_daily_pellets[0] = new_sum_daily
                            await async_inject_daily_statistics(
                                self.hass, self.statistic_identifier, "pellets_daily",
                                self.stokercloud_daily_timestamps[0], new_sum_daily
                            )
                        stat_id_month = _yearly_statistic_id(self.statistic_identifier, "pellets_monthly")
                        db_sum_month = await _get_month_state_from_db(self.hass, stat_id_month)
                        new_sum_month = round(db_sum_month + delta, 3)
                        await async_inject_daily_statistics(
                            self.hass, self.statistic_identifier, "pellets_monthly",
                            _current_month_ts_ms(self.hass), new_sum_month
                        )
                        if self.monthly_pellets:
                            self.monthly_pellets[0] = new_sum_month
                        self._helper2_pellets = helper1
                        await self._helper2_store.async_save({"helper2_pellets": self._helper2_pellets, "helper2_dhw": self._helper2_dhw})

            dhw_year_on = _is_dhw_entity_enabled(self.hass, self.entry_id, "dhw_yearly")
            dhw_day_on = _is_dhw_entity_enabled(self.hass, self.entry_id, "dhw_daily")
            dhw_month_on = _is_dhw_entity_enabled(self.hass, self.entry_id, "dhw_monthly")
            if (dhw_year_on or dhw_day_on or dhw_month_on) and self.stokercloud_dhw and self.stokercloud_timestamps:
                self.stokercloud_timestamps[0] = _current_year_ts_ms(self.hass)
                stat_id_dhw = _yearly_statistic_id(self.statistic_identifier, "dhw_yearly")
                helper1_dhw = _read_daily_field("consumption_data/dhw_days")
                if helper1_dhw is not None:
                    if self._helper2_dhw is None:
                        self._helper2_dhw = 0.0
                    if self._helper2_dhw > helper1_dhw:
                        self._helper2_dhw = 0.0
                    if helper1_dhw > self._helper2_dhw and not _skip_delta:
                        delta_dhw = helper1_dhw - self._helper2_dhw
                        if dhw_year_on:
                            db_sum_dhw = await _get_year_state_from_db(self.hass, stat_id_dhw)
                            new_sum_dhw = round(db_sum_dhw + delta_dhw, 3)
                            self.stokercloud_dhw[0] = new_sum_dhw
                            await async_inject_yearly_statistics(
                                self.hass, self.statistic_identifier, "dhw_yearly",
                                [self.stokercloud_timestamps[0]], [new_sum_dhw]
                            )
                        if dhw_day_on and self.stokercloud_daily_dhw and self.stokercloud_daily_timestamps:
                            stat_id_dhw_daily = _yearly_statistic_id(self.statistic_identifier, "dhw_daily")
                            db_sum_dhw_daily = await _get_today_state_from_db(self.hass, stat_id_dhw_daily)
                            new_sum_dhw_daily = round(db_sum_dhw_daily + delta_dhw, 3)
                            self.stokercloud_daily_dhw[0] = new_sum_dhw_daily
                            await async_inject_daily_statistics(
                                self.hass, self.statistic_identifier, "dhw_daily",
                                self.stokercloud_daily_timestamps[0], new_sum_dhw_daily
                            )
                        if dhw_month_on:
                            stat_id_dhw_month = _yearly_statistic_id(self.statistic_identifier, "dhw_monthly")
                            db_sum_dhw_month = await _get_month_state_from_db(self.hass, stat_id_dhw_month)
                            new_sum_dhw_month = round(db_sum_dhw_month + delta_dhw, 3)
                            await async_inject_daily_statistics(
                                self.hass, self.statistic_identifier, "dhw_monthly",
                                _current_month_ts_ms(self.hass), new_sum_dhw_month
                            )
                            if self.monthly_dhw:
                                self.monthly_dhw[0] = new_sum_dhw_month
                        self._helper2_dhw = helper1_dhw
                        await self._helper2_store.async_save({"helper2_pellets": self._helper2_pellets, "helper2_dhw": self._helper2_dhw})

            if all_data:
                try:
                    await async_correct_yesterday(self.hass, self)
                except Exception as e:
                    logger.warning("Korrektion af i går fejlede: %s", e)

            return all_data

        except PollReadError as e:
            logger.warning(
                "Poll aborted - keeping last known values: %s", e
            )
            return self.last_raw_data

        except TimeoutError:
            logger.debug("Timeout fetching data. Will retry next interval.")
            return None

        except Exception as e:
            logger.error(f"Error fetching data: {e}")
            return None          