"""Read-only diagnostics for each Groly connection."""

from datetime import timedelta

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.helpers import entity_registry as er

from . import DOMAIN, alexa

SCAN_INTERVAL = timedelta(seconds=15)
PARALLEL_UPDATES = 0


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(
        [
            Diagnostic(entry, key)
            for key in ("last_sync", "lists", "paired", "warnings")
        ],
        update_before_add=True,
    )

    hub = entry.runtime_data
    policies = {}
    registry = er.async_get(hass)
    prefix = f"{entry.entry_id}:auto_remove:"

    previous = None

    async def publish():
        nonlocal previous
        lists = hub.lists
        snapshot = (
            lists,
            {lid: pair.get("auto_remove", False) for lid, pair in hub.pairs.items()},
        )
        if previous == snapshot:
            return
        labels = alexa.labels(lists)
        for lid in list(policies):
            sensor = policies[lid]
            if lid not in hub.pairs or sensor.translation_placeholders[
                "list"
            ] != labels.get(lid):
                del policies[lid]
                if sensor.hass:
                    await sensor.async_remove(force_remove=True)
            elif sensor.hass and sensor.native_value != sensor.current():
                sensor.update_policy()
                sensor.async_write_ha_state()
        for lid in (hub.pairs.keys() & labels.keys()) - policies.keys():
            policies[lid] = RemovalPolicy(hub, lid, prefix + lid, labels[lid])
            async_add_entities([policies[lid]])
        # A grant can disappear while Home Assistant is stopped.
        for record in er.async_entries_for_config_entry(registry, entry.entry_id):
            if (
                record.platform == DOMAIN
                and record.unique_id.startswith(prefix)
                and record.unique_id.removeprefix(prefix) not in hub.pairs
            ):
                registry.async_remove(record.entity_id)
        previous = snapshot

    hub.publish_policies = publish
    await publish()


class RemovalPolicy(SensorEntity):
    """Report the saved setting, independently of Amazon connectivity."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_translation_key = "auto_remove"
    _attr_should_poll = False

    def __init__(self, hub, lid, unique_id, label):
        self.hub = hub
        self.lid = lid
        self._attr_options = ["enabled", "disabled"]
        self._attr_device_info = hub.device_info
        self._attr_unique_id = unique_id
        self._attr_translation_placeholders = {"list": label}
        self.update_policy()

    def current(self):
        return (
            "enabled"
            if self.hub.pairs.get(self.lid, {}).get("auto_remove", False)
            else "disabled"
        )

    def update_policy(self):
        self._attr_native_value = self.current()


class Diagnostic(SensorEntity):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry, key):
        self.hub = entry.runtime_data
        self._attr_device_info = self.hub.device_info
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}:{key}"
        if key == "last_sync":
            self._attr_device_class = SensorDeviceClass.TIMESTAMP

    async def async_update(self):
        hub = self.hub
        match self.translation_key:
            case "last_sync":
                self._attr_native_value = hub.last_sync
            case "lists":
                self._attr_native_value = len(hub.lists) if hub.connected else None
            case "paired":
                self._attr_native_value = len(hub.pairs) if hub.connected else None
            case "warnings":
                self._attr_native_value = len(hub.issues) if hub.connected else None
