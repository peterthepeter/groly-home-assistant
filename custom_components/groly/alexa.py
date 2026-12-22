"""Restrict optional sharing to a stable Alexa Devices registry entry."""

import asyncio
from collections import Counter

from homeassistant.components.todo import TodoItem
from homeassistant.components.todo import TodoItemStatus as Status
from homeassistant.components.todo.const import DATA_COMPONENT
from homeassistant.helpers import entity_registry as er

from .api import Failure, require, valid_text


def _entries(hass):
    return {
        entry.id: entry
        for entry in er.async_get(hass).entities.values()
        if entry.platform == "alexa_devices"
        and entry.domain == "todo"
        and not entry.disabled
    }


def labels(names):
    counts = Counter(name.casefold() for name in names.values())
    return {
        key: name if counts[name.casefold()] == 1 else f"{name} ({key[-6:]})"
        for key, name in names.items()
    }


def targets(hass):
    # The entity ID can contain the account email and is only for routing.
    return labels(
        {
            key: entry.original_name or entry.name or "—"
            for key, entry in _entries(hass).items()
        }
    )


def entity(hass, target):
    entry = _entries(hass).get(target)
    result = hass.data[DATA_COMPONENT].get_entity(entry.entity_id) if entry else None
    require(result is not None and result.available, "alexa")
    return result


def rows(obj):
    result = {}
    items = obj.todo_items
    require(isinstance(items, list), "alexa")
    for item in items:
        require(
            isinstance(item.uid, str)
            and item.uid.strip()
            and item.uid not in result
            and item.status in (Status.COMPLETED, Status.NEEDS_ACTION),
            "alexa",
        )
        require(
            isinstance(item.summary, str)
            and all(valid_text(part) for part in item.summary.split(" · ", 1)),
            "alexa",
        )
        result[item.uid] = [item.summary, item.status == Status.COMPLETED]
    return result


class Page(dict):
    """Freeze provider versions with the visible rows for conditional removal."""

    def __init__(self, obj):
        super().__init__(rows(obj))
        records = obj.coordinator.todo_list_items[obj.entity_description.key]
        require(self.keys() == records.keys(), "alexa")
        self.versions = {
            uid: getattr(record, "version", None) for uid, record in records.items()
        }


async def read(hass, target, *, preview=False):
    # get_items alone can return [] after a failed initial fetch. Force a
    # list-specific refresh and check membership in the coordinator cache.
    try:
        obj = entity(hass, target)
        lid = obj.entity_description.key
        async with asyncio.timeout(20):
            await obj.coordinator.refresh_todo_list_items(lid)
        require(
            entity(hass, target) is obj and lid in obj.coordinator.todo_list_items,
            "alexa",
        )
        result = Page(obj)
        require(preview or len(result) < 100, "capacity")
        return result
    except Failure:
        raise
    except Exception:  # noqa: BLE001 - Alexa providers can include private data in errors
        raise Failure("alexa") from None


async def remove_completed(hass, target, page, uid):
    """Delete one confirmed completed ID. Never fall back to a title lookup."""
    try:
        obj = entity(hass, target)
        current = Page(obj)
        version = page.versions.get(uid)
        require(type(version) is int and version >= 0, "alexa")
        require(
            uid in current
            and current[uid][1]
            and current[uid] == page.get(uid)
            and current.versions[uid] == version,
            "changed",
        )
        async with asyncio.timeout(20):
            await obj.async_delete_todo_items([uid])
    except Failure:
        raise
    except Exception:  # noqa: BLE001 - suppress private provider details
        raise Failure("alexa") from None


async def send(hass, target, before, action, uid, value):
    try:
        obj = entity(hass, target)
        require(rows(obj) == before, "alexa")
        async with asyncio.timeout(20):
            if action == "delete":
                await obj.async_delete_todo_items([uid])
            else:
                item = TodoItem(
                    uid=uid,
                    summary=value[0],
                    status=Status.COMPLETED if value[1] else Status.NEEDS_ACTION,
                )
                if action == "add":
                    await obj.async_create_todo_item(item)
                else:
                    await obj.async_update_todo_item(item)
    except Exception:  # noqa: BLE001 - never expose provider exceptions
        raise Failure("alexa") from None


def availability(hub):
    """Check all paired targets, or any available list before pairing."""
    hass = hub.hass
    paired = {pair["target"] for pair in hub.pairs.values()}
    entries = _entries(hass)
    if not entries and not hass.config_entries.async_entries("alexa_devices"):
        return "missing"
    component = hass.data.get(DATA_COMPONENT)
    if component is None:
        return "unavailable"
    ready = {
        key
        for key, entry in entries.items()
        if (obj := component.get_entity(entry.entity_id)) is not None and obj.available
    }
    if paired:
        return "available" if paired <= ready else "unavailable"
    return "available" if ready else "unavailable"
