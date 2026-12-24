import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from .const import DOMAIN
import asyncio
import calendar
import datetime
from logging import getLogger
from zoneinfo import ZoneInfo
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import (
    get_last_statistics,
    statistics_during_period,
)
from . import async_fetch_stokercloud, async_inject_daily_statistics, _is_dhw_entity_enabled, _yearly_statistic_id

logger = getLogger(__name__)

IMPORT_CHECK_TRIES = 5
IMPORT_CHECK_DELAY = 1.0
IMPORT_LABEL_DEFAULTS = {"boiler": "BOILER", "days": "DAYS", "months": "MONTHS", "sc": "SC"}

from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    BooleanSelector,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)


class NbeConnectConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow for NBELocalConnect custom integration."""

    VERSION = 2

    async def async_step_user(self, user_input=None):
        """Handle the initial step when setting up the integration."""
        errors = {}

        if user_input is not None:
            if not user_input.get("password"):
                errors["base"] = "missing_password"

            if user_input.get("stokercloud_enabled") and not user_input.get("stokercloud_username", "").strip():
                errors["stokercloud_username"] = "missing_stokercloud_username"

            if not errors:
                unique_id = user_input.get("serial") or user_input.get("ip_address") or "nbe_boiler"
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                user_input["serial"] = (user_input.get("serial") or "").strip()
                user_input["ip_address"] = (user_input.get("ip_address") or "").strip()
                user_input["stokercloud_username"] = (user_input.get("stokercloud_username") or "").strip()
                return self.async_create_entry(title="NBE Local Connect", data=user_input)

        ui = user_input or {}
        STEP_USER_DATA_SCHEMA = vol.Schema(
            {
                vol.Optional("serial", default=ui.get("serial", "")): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="serial")
                ),
                vol.Required("password", default=ui.get("password", "")): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
                ),
                vol.Optional("ip_address", default=ui.get("ip_address", "")): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="ip_address")
                ),
                vol.Optional("stokercloud_enabled", default=ui.get("stokercloud_enabled", False)): BooleanSelector(),
                vol.Optional("stokercloud_username", default=ui.get("stokercloud_username", "")): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="username")
                ),
            }
        )

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return NbeConnectOptionsFlowHandler()


class NbeConnectOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle NBELocalConnect options flow."""

    async def async_step_init(self, user_input=None):
        """Manage the options."""
        errors = {}

        if user_input is not None:
            if not user_input.get("password"):
                errors["base"] = "missing_password"

            if user_input.get("stokercloud_enabled") and not user_input.get("stokercloud_username", "").strip():
                errors["stokercloud_username"] = "missing_stokercloud_username"

            if not errors:
                go_daily = user_input.pop("import_days", False)
                self._go_months = user_input.pop("import_months", False)
                self._go_years = bool(user_input.get("stokercloud_enabled")) and bool(
                    (user_input.get("stokercloud_username") or "").strip()
                )
                user_input["stokercloud_enabled"] = False                
                user_input["serial"] = (user_input.get("serial") or "").strip()
                user_input["ip_address"] = (user_input.get("ip_address") or "").strip()
                user_input["stokercloud_username"] = (user_input.get("stokercloud_username") or "").strip()

                old_username = (self.config_entry.data.get("stokercloud_username") or "").strip()
                new_username = user_input["stokercloud_username"]
                if new_username != old_username:
                    user_input["stokercloud_imported"] = False
                else:
                    user_input["stokercloud_imported"] = self.config_entry.data.get("stokercloud_imported", False)

                self._new_data = user_input
                self._last_post = {}
                if go_daily:
                    return await self.async_step_daily()
                if self._go_months:
                    return await self.async_step_months()
                return await self._after_months()            

        current_data = self.config_entry.data

        OPTIONS_SCHEMA = vol.Schema(
            {
                vol.Optional("serial", default=current_data.get("serial") or ""): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="serial")
                ),
                vol.Required("password", default=current_data.get("password", "")): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
                ),
                vol.Optional("ip_address", default=current_data.get("ip_address") or ""): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="")
                ),
                vol.Optional("import_days", default=False): BooleanSelector(), 
                vol.Optional("import_months", default=False): BooleanSelector(),                  
                vol.Optional("stokercloud_enabled", default=current_data.get("stokercloud_enabled", False)): BooleanSelector(),
                vol.Optional("stokercloud_username", default=current_data.get("stokercloud_username") or ""): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="username")
                ),
            }
        )

        return self.async_show_form(
            step_id="init",
            data_schema=OPTIONS_SCHEMA,
            errors=errors
        )

    def _finish(self):
        """Gem indstillinger og afslut. Genindlæs kun hvis noget er ændret."""
        changed = self._new_data != dict(self.config_entry.data)
        if changed:
            self.hass.config_entries.async_update_entry(
                self.config_entry, data=self._new_data
            )
        if changed or getattr(self, "_db_written", False):
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        return self.async_create_entry(title="", data={})

    def _import_labels(self):
        """Ord til importlisterne (følger HA's sprog), med engelske standardværdier."""
        coordinator = self.hass.data.get(DOMAIN, {}).get(
            self.config_entry.entry_id + "_coordinator"
        )
        custom = getattr(coordinator, "translations", {}).get("import_labels", {})
        return {**IMPORT_LABEL_DEFAULTS, **custom}

    async def _build_day_rows(self):
        """En række pr. dag: day1 = i dag, day2 = i går ... day31."""
        coordinator = self.hass.data.get(DOMAIN, {}).get(
            self.config_entry.entry_id + "_coordinator"
        )
        if coordinator is None:
            return []
        tz = ZoneInfo(self.hass.config.time_zone)
        today = datetime.datetime.now(tz=tz).date()

        def _parse(key):
            raw = coordinator.rtbdata.get(key)
            if not raw:
                return []
            try:
                return [float(v.strip()) for v in str(raw).split("=")[-1].split(",") if v.strip()]
            except ValueError:
                return []

        boiler_p = _parse("consumption_data/total_days")
        boiler_d = _parse("consumption_data/dhw_days")

        range_start = datetime.datetime.combine(
            today - datetime.timedelta(days=31), datetime.time.min, tzinfo=tz
        )

        def _read_days(suffix):
            stat_id = _yearly_statistic_id(coordinator.statistic_identifier, suffix)
            res = statistics_during_period(
                self.hass, range_start, None, {stat_id}, "hour", None, {"state"}
            )
            out = {}
            for e in res.get(stat_id, []):
                start = e.get("start")
                if start is None or e.get("state") is None:
                    continue
                if hasattr(start, "year"):
                    if start.tzinfo is None:
                        start = start.replace(tzinfo=datetime.timezone.utc)
                    loc = start.astimezone(tz)
                else:
                    loc = datetime.datetime.fromtimestamp(float(start), tz=tz)
                out[loc.date()] = float(e["state"])
            return out

        recorder = get_instance(self.hass)
        db_p = await recorder.async_add_executor_job(_read_days, "pellets_daily")
        db_d = await recorder.async_add_executor_job(_read_days, "dhw_daily")

        rows = []
        used_slots = set()
        for n in range(1, 32):
            day = today - datetime.timedelta(days=n - 1)
            slot = day.day - 1
            # Fyrets array har én plads pr. dag i måneden. Er pladsen allerede
            # brugt af en nyere dag, er den ældre dags værdi overskrevet.
            available = slot not in used_slots and slot < len(boiler_p)
            used_slots.add(slot)
            rows.append({
                "n": n,
                "date": day,
                "available": available,
                "boiler_pellets": boiler_p[slot] if slot < len(boiler_p) else None,
                "boiler_dhw": boiler_d[slot] if slot < len(boiler_d) else None,
                "db_pellets": db_p.get(day),
                "db_dhw": db_d.get(day),
            })
        return rows

    async def async_step_daily(self, user_input=None):
        """Vælg dage. Valgte dage skrives til DB (lokal midnat)."""
        rows = await self._build_day_rows()
        if not rows:
            return await self._after_daily()

        def _f(v):
            return "-" if v is None else f"{v:.3f}"

        if user_input is not None:
            tz = ZoneInfo(self.hass.config.time_zone)
            coordinator = self.hass.data[DOMAIN][self.config_entry.entry_id + "_coordinator"]
            dhw_on = _is_dhw_entity_enabled(self.hass, self.config_entry.entry_id, "dhw_daily")
            chosen = {int(x) for x in user_input.get("days", [])}
            selected = [r for r in rows if r["available"] and r["n"] in chosen]
            for r in selected:
                start_local = datetime.datetime(
                    r["date"].year, r["date"].month, r["date"].day, tzinfo=tz
                )
                ts_ms = int(start_local.timestamp() * 1000)
                if r["boiler_pellets"] is not None:
                    await async_inject_daily_statistics(
                        self.hass, coordinator.statistic_identifier,
                        "pellets_daily", ts_ms, r["boiler_pellets"],
                    )
                    self._last_post["pellets_daily"] = (ts_ms, r["boiler_pellets"])
                if dhw_on and r["boiler_dhw"] is not None:
                    await async_inject_daily_statistics(
                        self.hass, coordinator.statistic_identifier,
                        "dhw_daily", ts_ms, r["boiler_dhw"],
                    )
                    self._last_post["dhw_daily"] = (ts_ms, r["boiler_dhw"])
                logger.info(
                    "Import dag %s: fyr pellets=%s dhw=%s skrevet til DB (før: pellets=%s dhw=%s), start %s UTC",
                    r["date"], _f(r["boiler_pellets"]), _f(r["boiler_dhw"]),
                    _f(r["db_pellets"]), _f(r["db_dhw"]),
                    start_local.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M"),
                )
            if selected:
                self._db_written = True
            return await self._after_daily()

        L = self._import_labels()
        options = [
            {
                "value": str(r["n"]),
                "label": (
                    f"{r['date'].strftime('%d/%m')}: "
                    f"{L['boiler']} {_f(r['boiler_pellets'])} - "
                    f"DB {_f(r['db_pellets'])} | "
                    f"DHW {_f(r['boiler_dhw'])} - "
                    f"DB {_f(r['db_dhw'])}"
                ),
            }
            for r in rows if r["available"]
        ]
        if not options:
            return await self._after_daily()        
        
        schema = vol.Schema({
            vol.Optional("days", default=[]): SelectSelector(
                SelectSelectorConfig(
                    options=options,
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                )
            )
        })
        return self.async_show_form(step_id="daily", data_schema=schema)
        
    async def db_import_chk(self, statistic_identifier, importtype, timestamp, lastpost):
        """Vent til den sidst skrevne række kan læses tilbage fra DB. True/False.

        statistic_identifier = kedlens serienummer (coordinator.statistic_identifier)
        importtype           = suffix, fx "pellets_daily"
        timestamp            = start (ms) på den sidst skrevne række
        lastpost             = værdien der blev skrevet
        """
        stat_id = _yearly_statistic_id(statistic_identifier, importtype)
        start = datetime.datetime.fromtimestamp(timestamp / 1000, tz=datetime.timezone.utc)
        window_start = start - datetime.timedelta(seconds=60)
        window_end = start + datetime.timedelta(hours=1)

        def _read():
            res = statistics_during_period(
                self.hass, window_start, window_end, {stat_id}, "hour", None, {"state"}
            )
            rows = res.get(stat_id, [])
            if not rows or rows[0].get("state") is None:
                return None
            return float(rows[0]["state"])

        recorder = get_instance(self.hass)
        found = None
        for attempt in range(1, IMPORT_CHECK_TRIES + 1):
            found = await recorder.async_add_executor_job(_read)
            if found is not None and abs(found - float(lastpost)) < 0.0005:
                logger.info(
                    "Import-tjek OK for %s efter forsøg %s/%s",
                    stat_id, attempt, IMPORT_CHECK_TRIES,
                )
                return True
            if attempt < IMPORT_CHECK_TRIES:
                await asyncio.sleep(IMPORT_CHECK_DELAY)
        logger.warning(
            "Import-tjek FEJLEDE for %s: forventet %s, fundet %s efter %s forsøg",
            stat_id, lastpost, found, IMPORT_CHECK_TRIES,
        )
        return False

    async def _chk_posts(self, suffixes):
        """Tjek sidste skrevne række for hver suffix. True hvis alt kan læses tilbage (eller intet blev skrevet)."""
        coordinator = self.hass.data[DOMAIN][self.config_entry.entry_id + "_coordinator"]
        for suffix in suffixes:
            post = getattr(self, "_last_post", {}).get(suffix)
            if post is None:
                continue
            ts_ms, value = post
            if not await self.db_import_chk(coordinator.statistic_identifier, suffix, ts_ms, value):
                return False
        return True

    async def _abort_chk(self):
        """Stop importen uden at skrive mere. Genindlæs hvis noget allerede er skrevet."""
        if getattr(self, "_db_written", False):
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        return self.async_abort(reason="import_check_failed")

    async def _after_daily(self):
        if getattr(self, "_go_months", False):
            if not await self._chk_posts(("pellets_daily", "dhw_daily")):
                return await self._abort_chk()
            return await self.async_step_months()
        return await self._after_months()

    async def _after_months(self):
        if getattr(self, "_go_years", False):
            if not await self._chk_posts(("pellets_monthly", "dhw_monthly")):
                return await self._abort_chk()
            return await self.async_step_years()
        return self._finish()

    async def _build_month_rows(self):
        """En række pr. måned: month1 = nuværende måned ... month12."""
        coordinator = self.hass.data.get(DOMAIN, {}).get(
            self.config_entry.entry_id + "_coordinator"
        )
        if coordinator is None:
            return []
        tz = ZoneInfo(self.hass.config.time_zone)
        today = datetime.datetime.now(tz=tz).date()

        def _parse(key):
            raw = coordinator.rtbdata.get(key)
            if not raw:
                return []
            try:
                return [float(v.strip()) for v in str(raw).split("=")[-1].split(",") if v.strip()]
            except ValueError:
                return []

        boiler_p = _parse("consumption_data/total_months")
        boiler_d = _parse("consumption_data/dhw_months")

        months = []
        for n in range(1, 13):
            year = today.year
            month = today.month - (n - 1)
            while month < 1:
                month += 12
                year -= 1
            months.append((n, year, month))
        range_start = datetime.datetime(months[-1][1], months[-1][2], 1, tzinfo=tz)

        def _to_local(start):
            if hasattr(start, "year"):
                if start.tzinfo is None:
                    start = start.replace(tzinfo=datetime.timezone.utc)
                return start.astimezone(tz)
            return datetime.datetime.fromtimestamp(float(start), tz=tz)

        def _read_month_db(suffix):
            stat_id = _yearly_statistic_id(coordinator.statistic_identifier, suffix)
            res = get_last_statistics(self.hass, 12, stat_id, True, {"state"})
            out = {}
            for e in res.get(stat_id, []):
                if e.get("start") is None:
                    continue
                loc = _to_local(e["start"])
                out.setdefault((loc.year, loc.month), float(e.get("state") or 0.0))
            return out

        def _read_day_sums(suffix):
            stat_id = _yearly_statistic_id(coordinator.statistic_identifier, suffix)
            res = statistics_during_period(
                self.hass, range_start, None, {stat_id}, "hour", None, {"state"}
            )
            sums = {}
            counts = {}
            for e in res.get(stat_id, []):
                if e.get("start") is None or e.get("state") is None:
                    continue
                loc = _to_local(e["start"])
                key = (loc.year, loc.month)
                sums[key] = sums.get(key, 0.0) + float(e["state"])
                counts[key] = counts.get(key, 0) + 1
            return sums, counts

        recorder = get_instance(self.hass)
        db_p = await recorder.async_add_executor_job(_read_month_db, "pellets_monthly")
        db_d = await recorder.async_add_executor_job(_read_month_db, "dhw_monthly")
        sum_p, cnt_p = await recorder.async_add_executor_job(_read_day_sums, "pellets_daily")
        sum_d, cnt_d = await recorder.async_add_executor_job(_read_day_sums, "dhw_daily")

        rows = []
        for n, year, month in months:
            key = (year, month)
            slot = month - 1  # slot 1 = januar ... slot 12 = december
            fyr_p = boiler_p[slot] if slot < len(boiler_p) else None
            fyr_d = boiler_d[slot] if slot < len(boiler_d) else None
            if (year, month) == (today.year, today.month):
                expected = today.day
            else:
                expected = calendar.monthrange(year, month)[1]
            found = cnt_p.get(key, 0)

            rows.append({
                "n": n,
                "year": year,
                "month": month,
                "has_fyr": (fyr_p is not None and fyr_p > 0) or (fyr_d is not None and fyr_d > 0),
                "has_days": key in sum_p,
                "boiler_pellets": fyr_p,
                "boiler_dhw": fyr_d,
                "db_pellets": db_p.get(key),
                "db_dhw": db_d.get(key),
                "sum_pellets": round(sum_p[key], 3) if key in sum_p else None,
                "sum_dhw": round(sum_d[key], 3) if key in sum_d and cnt_d.get(key, 0) >= expected else None,
                "found": found,
                "expected": expected,
                "complete": found >= expected,
            })
        return rows

    async def async_step_months(self, user_input=None):
        """Vælg måneder. Valgte måneder skrives til DB (1. i måneden, lokal midnat)."""
        rows = await self._build_month_rows()

        def _f(v):
            return "-" if v is None else f"{v:.3f}"

        L = self._import_labels()
        options = []
        for r in rows:
            if r["has_fyr"]:
                options.append({
                    "value": f"{r['n']}:fyr",
                    "label": (
                        f"{r['month']:02d}/{r['year']} {L['boiler']}: {_f(r['boiler_pellets'])} - "
                        f"DB {_f(r['db_pellets'])} | "
                        f"DHW {_f(r['boiler_dhw'])} - "
                        f"DB {_f(r['db_dhw'])}"
                    ),
                })
            if r["has_days"]:
                options.append({
                    "value": f"{r['n']}:dage",
                    "label": (
                        f"{r['month']:02d}/{r['year']} {L['days']}: {_f(r['sum_pellets'])} ({r['found']}/{r['expected']}) - DB {_f(r['db_pellets'])} "
                        f"{'' if r['complete'] else '!'} | "
                        f"DHW {_f(r['sum_dhw'])} - "
                        f"DB {_f(r['db_dhw'])}"
                    ),
                })

        if not options:
            return await self._after_months()

        def _schema(default):
            return vol.Schema({
                vol.Optional("months", default=default): SelectSelector(
                    SelectSelectorConfig(
                        options=options,
                        multiple=True,
                        mode=SelectSelectorMode.LIST,
                    )
                )
            })

        if user_input is not None:
            tz = ZoneInfo(self.hass.config.time_zone)
            coordinator = self.hass.data[DOMAIN][self.config_entry.entry_id + "_coordinator"]
            dhw_on = _is_dhw_entity_enabled(self.hass, self.config_entry.entry_id, "dhw_monthly")
            chosen = {}
            conflict = False
            for x in user_input.get("months", []):
                n_str, src = x.split(":")
                n = int(n_str)
                if n in chosen and chosen[n] != src:
                    conflict = True
                chosen[n] = src
            if conflict:
                return self.async_show_form(
                    step_id="months",
                    data_schema=_schema(list(user_input.get("months", []))),
                    errors={"base": "month_both_sources"},
                )
            selected = [r for r in rows if r["n"] in chosen]
            for r in selected:
                src = chosen[r["n"]]
                if src == "fyr":
                    value_p, value_d = r["boiler_pellets"], r["boiler_dhw"]
                else:
                    value_p, value_d = r["sum_pellets"], r["sum_dhw"]
                start_local = datetime.datetime(r["year"], r["month"], 1, tzinfo=tz)
                ts_ms = int(start_local.timestamp() * 1000)
                if value_p is not None:
                    await async_inject_daily_statistics(
                        self.hass, coordinator.statistic_identifier,
                        "pellets_monthly", ts_ms, value_p,
                    )
                    self._last_post["pellets_monthly"] = (ts_ms, value_p)
                if dhw_on and value_d is not None:
                    await async_inject_daily_statistics(
                        self.hass, coordinator.statistic_identifier,
                        "dhw_monthly", ts_ms, value_d,
                    )
                    self._last_post["dhw_monthly"] = (ts_ms, value_d)
                logger.info(
                    "Import måned %02d/%s (%s): pellets=%s dhw=%s skrevet til DB (før: pellets=%s dhw=%s), start %s UTC",
                    r["month"], r["year"], src, _f(value_p), _f(value_d),
                    _f(r["db_pellets"]), _f(r["db_dhw"]),
                    start_local.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M"),
                )
            if selected:
                self._db_written = True
            return await self._after_months()

        return self.async_show_form(step_id="months", data_schema=_schema([]))

    async def _build_year_rows(self):
        """En række pr. år: year1 = i år, year2 = sidste år ... year12."""
        coordinator = self.hass.data.get(DOMAIN, {}).get(
            self.config_entry.entry_id + "_coordinator"
        )
        username = (self._new_data.get("stokercloud_username") or "").strip()
        if coordinator is None or not username:
            return []
        result = await async_fetch_stokercloud(self.hass, username)
        if not result:
            result = {"pellets": [], "dhw": []}

        tz = ZoneInfo(self.hass.config.time_zone)
        now_local = datetime.datetime.now(tz=tz)
        this_year = now_local.year
        range_start = datetime.datetime(this_year - 11, 1, 1, tzinfo=tz)

        def _read_month_sums(stat_suffix):
            stat_id = _yearly_statistic_id(coordinator.statistic_identifier, stat_suffix)
            res = statistics_during_period(
                self.hass, range_start, None, {stat_id}, "hour", None, {"state"}
            )
            sums = {}
            counts = {}
            for e in res.get(stat_id, []):
                start = e.get("start")
                if start is None or e.get("state") is None:
                    continue
                if hasattr(start, "year"):
                    if start.tzinfo is None:
                        start = start.replace(tzinfo=datetime.timezone.utc)
                    loc = start.astimezone(tz)
                else:
                    loc = datetime.datetime.fromtimestamp(float(start), tz=tz)
                sums[loc.year] = sums.get(loc.year, 0.0) + float(e["state"])
                counts[loc.year] = counts.get(loc.year, 0) + 1
            return sums, counts

        def _read(stat_suffix):
            stat_id = _yearly_statistic_id(coordinator.statistic_identifier, stat_suffix)
            res = get_last_statistics(self.hass, 12, stat_id, True, {"state"})
            out = {}
            for e in res.get(stat_id, []):
                start = e.get("start")
                if start is None:
                    continue
                if hasattr(start, "year"):
                    if start.tzinfo is None:
                        start = start.replace(tzinfo=datetime.timezone.utc)
                    start_dt = start.astimezone(tz)
                else:
                    start_dt = datetime.datetime.fromtimestamp(float(start), tz=tz)
                out.setdefault(
                    start_dt.year,
                    (int(start_dt.timestamp() * 1000), float(e.get("state") or 0.0)),
                )
            return out

        recorder = get_instance(self.hass)
        db_p = await recorder.async_add_executor_job(_read, "pellets_yearly")
        db_d = await recorder.async_add_executor_job(_read, "dhw_yearly")
        msum_p, mcnt_p = await recorder.async_add_executor_job(_read_month_sums, "pellets_monthly")
        msum_d, mcnt_d = await recorder.async_add_executor_job(_read_month_sums, "dhw_monthly")

        rows = []
        for i in range(12):
            year = this_year - i
            expected = now_local.month if year == this_year else 12
            found = mcnt_p.get(year, 0)
            rows.append({
                "has_months": year in msum_p,
                "sum_pellets": round(msum_p[year], 3) if year in msum_p else None,
                "sum_dhw": round(msum_d[year], 3) if year in msum_d and mcnt_d.get(year, 0) >= expected else None,
                "found": found,
                "expected": expected,
                "complete": found >= expected,
                "n": i + 1,
                "year": year,
                "sc_pellets": result["pellets"][i] if i < len(result["pellets"]) else None,
                "sc_dhw": result["dhw"][i] if i < len(result["dhw"]) else None,
                "db_pellets": db_p[year][1] if year in db_p else None,
                "db_dhw": db_d[year][1] if year in db_d else None,
                "start_pellets_ms": db_p[year][0] if year in db_p else None,
                "start_dhw_ms": db_d[year][0] if year in db_d else None,
            })
        return rows

    async def async_step_years(self, user_input=None):
        """Vælg år og kilde (StokerCloud eller sum af måneder). Valgte år skrives til DB."""
        rows = await self._build_year_rows()

        def _f(v):
            return "-" if v is None else f"{v:.3f}"

        L = self._import_labels()
        options = []
        for r in rows:
            sc_p, sc_d = r["sc_pellets"], r["sc_dhw"]
            if (sc_p is not None and sc_p > 0) or (sc_d is not None and sc_d > 0):
                options.append({
                    "value": f"{r['n']}:sc",
                    "label": (
                        f"{r['year']} {L['sc']}: {_f(sc_p)} - DB {_f(r['db_pellets'])} | "
                        f"DHW {_f(sc_d)} - DB {_f(r['db_dhw'])}"
                    ),
                })
            if r["has_months"]:
                options.append({
                    "value": f"{r['n']}:maaneder",
                    "label": (
                        f"{r['year']} {L['months']}: {_f(r['sum_pellets'])} ({r['found']}/{r['expected']}) - DB {_f(r['db_pellets'])}"
                        f"{'' if r['complete'] else ' !'} | "
                        f"DHW {_f(r['sum_dhw'])} - DB {_f(r['db_dhw'])}"
                    ),
                })

        if not options:
            return self._finish()

        def _schema(default):
            return vol.Schema({
                vol.Optional("years", default=default): SelectSelector(
                    SelectSelectorConfig(
                        options=options,
                        multiple=True,
                        mode=SelectSelectorMode.LIST,
                    )
                )
            })

        if user_input is not None:
            tz = ZoneInfo(self.hass.config.time_zone)
            coordinator = self.hass.data[DOMAIN][self.config_entry.entry_id + "_coordinator"]
            dhw_on = _is_dhw_entity_enabled(self.hass, self.config_entry.entry_id, "dhw_yearly")
            chosen = {}
            conflict = False
            for x in user_input.get("years", []):
                n_str, src = x.split(":")
                n = int(n_str)
                if n in chosen and chosen[n] != src:
                    conflict = True
                chosen[n] = src
            if conflict:
                return self.async_show_form(
                    step_id="years",
                    data_schema=_schema(list(user_input.get("years", []))),
                    errors={"base": "year_both_sources"},
                )

            def _utc(ms):
                return datetime.datetime.fromtimestamp(
                    ms / 1000, tz=datetime.timezone.utc
                ).strftime("%Y-%m-%d %H:%M")

            selected = [r for r in rows if r["n"] in chosen]
            for r in selected:
                src = chosen[r["n"]]
                if src == "sc":
                    value_p, value_d = r["sc_pellets"], r["sc_dhw"]
                else:
                    value_p, value_d = r["sum_pellets"], r["sum_dhw"]
                new_ms = int(datetime.datetime(r["year"], 1, 1, tzinfo=tz).timestamp() * 1000)
                ms_p = r["start_pellets_ms"] or new_ms
                ms_d = r["start_dhw_ms"] or new_ms
                wrote_p = False
                wrote_d = False
                if value_p is not None and value_p > 0:
                    await async_inject_daily_statistics(
                        self.hass, coordinator.statistic_identifier,
                        "pellets_yearly", ms_p, round(value_p, 3),
                    )
                    wrote_p = True
                if dhw_on and value_d is not None and value_d > 0:
                    await async_inject_daily_statistics(
                        self.hass, coordinator.statistic_identifier,
                        "dhw_yearly", ms_d, round(value_d, 3),
                    )
                    wrote_d = True
                logger.info(
                    "Import år %s (%s): pellets %s (værdi %s, før DB %s, start %s UTC) | dhw %s (værdi %s, før DB %s, start %s UTC)",
                    r["year"], src,
                    "skrevet" if wrote_p else "ikke skrevet", _f(value_p), _f(r["db_pellets"]), _utc(ms_p),
                    "skrevet" if wrote_d else "ikke skrevet", _f(value_d), _f(r["db_dhw"]), _utc(ms_d),
                )
                if wrote_p or wrote_d:
                    self._db_written = True
            return self._finish()

        return self.async_show_form(step_id="years", data_schema=_schema([]))