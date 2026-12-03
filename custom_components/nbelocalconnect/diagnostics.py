"""Diagnostics for NBE Local Connect.

Download via integrationens side i Home Assistant ("Download diagnostics").
Filen er lavet til at kunne deles: adgangskode, serienummer, IP og
StokerCloud-brugernavn er fjernet, og fyrets krypteringsnøgler er maskeret.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant

from . import _is_dhw_entity_enabled
from .const import DOMAIN

REDACTED = "**REDACTED**"
TO_REDACT_CONFIG = {"password", "serial", "ip_address", "stokercloud_username"}
SECRET_KEY_PARTS = ("rsa_key", "xtea_key")
SECRET_KEYS = {"advanced_data/city"}
DRIFT_LOG_SHOWN = 50
SETTINGS_LOG_SHOWN = 100


def _mask_secrets(data: dict) -> dict:
    """Behold alle nøgler, men skjul værdien af dem der er krypteringsnøgler."""
    return {
        key: (REDACTED if key in SECRET_KEYS or any(part in key for part in SECRET_KEY_PARTS) else value)
        for key, value in data.items()
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id + "_coordinator")

    result: dict[str, Any] = {
        "home_assistant": {
            "version": HA_VERSION,
            "time_zone": hass.config.time_zone,
            "language": hass.config.language,
        },
        "config_entry": {
            "version": entry.version,
            "data": async_redact_data(dict(entry.data), TO_REDACT_CONFIG),
            "options": async_redact_data(dict(entry.options), TO_REDACT_CONFIG),
        },
    }

    try:
        from homeassistant.loader import async_get_integration

        integration = await async_get_integration(hass, DOMAIN)
        result["integration_version"] = str(integration.version)
    except Exception as err:  # diagnostics må aldrig fejle på dette
        result["integration_version"] = f"unknown ({type(err).__name__})"

    if coordinator is None:
        result["coordinator"] = "not loaded"
        return result

    c = coordinator
    boiler_info = (c.translations or {}).get("boiler_info", {})
    info_numbers = list(getattr(c, "info_messages", []) or [])

    result["coordinator"] = {
        "last_update_success": getattr(c, "last_update_success", None),
        "update_interval_seconds": (
            c.update_interval.total_seconds() if getattr(c, "update_interval", None) else None
        ),
        "last_poll_started": getattr(c, "last_poll_time", None),
        "poll_status": getattr(c, "last_poll_status", {}),
        "info": {
            "payload_items": getattr(c, "last_info_items", None),
            "payload_joined": getattr(c, "last_info_raw", None),
            "ignored_elements": getattr(c, "last_info_ignored", []),
            "numbers": info_numbers,
            "translated": {
                str(n): boiler_info.get(str(n), "(no translation)") for n in info_numbers
            },
        },
        "history": {
            "daily_rows": len(c.stokercloud_daily_pellets),
            "monthly_rows": len(c.monthly_pellets),
            "yearly_rows": len(c.stokercloud_pellets),
            "correction_last_done": c._correction_date,
            "helper2": {"pellets": c._helper2_pellets, "dhw": c._helper2_dhw},
            "dhw_sensors_enabled": {
                suffix: _is_dhw_entity_enabled(hass, c.entry_id, suffix)
                for suffix in ("dhw_daily", "dhw_monthly", "dhw_yearly")
            },
        },
        "alarm_history": c.get_translated_alarm_history(),
        "drift_log_latest": c.get_translated_drift_log()[:DRIFT_LOG_SHOWN],
        "settings_log_latest": c.get_translated_settings_log()[:SETTINGS_LOG_SHOWN],
    }

    result["boiler_data"] = _mask_secrets(dict(c.rtbdata.data))

    return result