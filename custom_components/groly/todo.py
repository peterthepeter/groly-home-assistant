"""One native entity for each owner grant."""

from homeassistant.components.todo import TodoItem, TodoListEntity
from homeassistant.components.todo import TodoItemStatus as Status
from homeassistant.components.todo import TodoListEntityFeature as Feature
from homeassistant.exceptions import HomeAssistantError

from .api import Failure, require
from .sync import mutate

PARALLEL_UPDATES = 0


async def async_setup_entry(hass, entry, async_add_entities):
    hub = entry.runtime_data
    entities = {}

    async def publish():
        lists = hub.lists
        for lid in entities.keys() - lists.keys():
            obj = entities.pop(lid)
            if obj.hass:
                obj.async_write_ha_state()
                await obj.async_remove()
        for lid in lists:
            if lid not in entities:
                entities[lid] = ShoppingList(hub, lid)
                async_add_entities([entities[lid]])
            elif entities[lid].hass:
                entities[lid].async_write_ha_state()

    hub.publish = publish
    await publish()


class ShoppingList(TodoListEntity):
    _attr_should_poll = False
    _attr_supported_features = (
        Feature.CREATE_TODO_ITEM
        | Feature.UPDATE_TODO_ITEM
        | Feature.DELETE_TODO_ITEM
        | Feature.SET_DESCRIPTION_ON_ITEM
    )

    def __init__(self, hub, lid):
        self.hub = hub
        self.lid = lid
        self._attr_device_info = hub.device_info
        self._attr_unique_id = f"{hub.entry.unique_id}:{lid}"

    @property
    def name(self):
        return self.hub.lists.get(self.lid, "Groly")

    @property
    def available(self):
        return not self.hub.error and not self.hub.stale and self.lid in self.hub.lists

    @property
    def todo_items(self):
        return [
            TodoItem(
                uid=uid,
                summary=row["name"],
                description=row["quantityInfo"],
                status=Status.COMPLETED if row["isChecked"] else Status.NEEDS_ACTION,
            )
            for uid, row in self.hub.items(self.lid).items()
        ]

    async def write(self, action, uids, **patch):
        hub = self.hub
        before = hub.items(self.lid)
        revision = hub.data.get("revision")
        try:
            async with hub.lock:
                await hub.refresh()
                require(revision == hub.data["revision"], "conflict")
                require(self.lid in hub.lists, "forbidden")
                for uid in uids:
                    if action != "add":
                        require(
                            uid in before
                            and before[uid] == hub.items(self.lid).get(uid),
                            "conflict",
                        )
                        patch.update(itemId=uid, version=before[uid]["version"])
                    await mutate(hub, self.lid, action, **patch)
                hub.schedule(self.lid)
        except Failure as err:
            hub.schedule(self.lid)
            raise HomeAssistantError(
                translation_domain="groly", translation_key=err.code
            ) from None

    async def async_create_todo_item(self, item):
        await self.write(
            "add", [None], name=item.summary, quantityInfo=item.description or None
        )

    async def async_update_todo_item(self, item):
        await self.write(
            "update",
            [item.uid],
            name=item.summary,
            quantityInfo=item.description or None,
            isChecked=item.status == Status.COMPLETED,
        )

    async def async_delete_todo_items(self, uids):
        await self.write("delete", uids, confirmed=True)
