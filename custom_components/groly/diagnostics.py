"""Allowlist operational metrics only."""


async def async_get_config_entry_diagnostics(hass, entry):
    hub = entry.runtime_data
    return {
        "grants": len(hub.lists),
        "pairs": len(hub.pairs),
        "errors": sorted(set(hub.issues.values())),
        "connection_error": hub.error,
        "stale": hub.stale,
        "pending": "pending" in hub.state
        or any("out" in p for p in hub.pairs.values()),
    }
