"""Dashboard connectivity indicators. Read local HA state only."""

from datetime import timedelta

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory

from . import alexa

SCAN_INTERVAL = timedelta(seconds=15)
PARALLEL_UPDATES = 0


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(
        [Connection(entry, key) for key in ("groly", "alexa")], update_before_add=True
    )


class Connection(BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, entry, key):
        self.hub = entry.runtime_data
        self._attr_device_info = self.hub.device_info
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}:{key}"

    async def async_update(self):
        self._attr_is_on = (
            self.hub.connected
            if self.translation_key == "groly"
            else alexa.availability(self.hub) == "available"
        )
