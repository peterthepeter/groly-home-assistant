"""Groly shopping lists."""

import asyncio
from time import monotonic, time

from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_loaded_integration
from homeassistant.util import dt as dt_util

from . import alexa, sync
from .api import Client, Failure, require

STATUS_INTERVAL = 10 * 60
STALE_AFTER = 25 * 60

DOMAIN = "groly"
PLATFORMS = ["todo", "binary_sensor", "sensor"]


def storage(hass, entry):
    return Store(hass, 1, f"groly.{entry.entry_id}", private=True, atomic_writes=True)


class Hub:
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.client = Client(entry.data)
        self.store = storage(hass, entry)
        self.state = {
            "connection": entry.unique_id,
            "pairs": {},
            "last": entry.data.get("last", 0),
        }
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.dirty = set()
        self.full = False
        self.next_status = 0
        self.needs_confirmation = False
        self.data = {"lists": [], "items": [], "deleted": []}
        self.error = None
        self.issues = {}
        self.publish = None
        self.publish_policies = None
        self.stopped = False
        self.listeners = {}
        self.last_sync = None

    @property
    def pairs(self):
        return self.state["pairs"]

    @property
    def lists(self):
        return {row["id"]: row["name"] for row in self.data["lists"]}

    def items(self, lid):
        return {row["id"]: row for row in self.data["items"] if row["listId"] == lid}

    @property
    def stale(self):
        return time() - self.state["last"] >= STALE_AFTER

    @property
    def connected(self):
        return not self.stopped and not self.error and not self.stale

    async def save(self):
        # HA Store logs some write failures without raising. Verify the journal
        # before allowing a network operation to leave this process.
        try:
            await self.store.async_save(self.state)
            require(await self.store.async_load() == self.state, "storage")
        except (OSError, ValueError) as err:
            raise Failure("storage") from err

        if self.publish_policies:
            await self.publish_policies()

    def schedule(self, lid=None):
        if lid is None:
            self.full = True
        else:
            self.dirty.add(lid)
        self.wake.set()

    def subscribe(self, lid, obj):
        # Alexa Devices broadcasts coordinator updates, including our own
        # refreshes. Compare a detached copy of this list only.
        def contents():
            try:
                return alexa.rows(obj) if obj.available else None
            except (Failure, AttributeError, KeyError):
                return None

        previous = contents()

        def updated(_):
            nonlocal previous
            current = contents()
            if current != previous:
                previous = current
                self.schedule(lid)

        return obj.async_subscribe_updates(updated)

    def subscriptions(self):
        for lid, (obj, unsubscribe) in list(self.listeners.items()):
            if lid not in self.pairs or lid not in self.lists or self.stopped:
                unsubscribe()
                del self.listeners[lid]
        if self.stopped:
            return
        for lid, pair in self.pairs.items():
            if lid not in self.lists:
                continue
            try:
                obj = alexa.entity(self.hass, pair["target"])
            except (Failure, KeyError):
                continue
            if lid in self.listeners:
                if self.listeners[lid][0] is obj:
                    continue
                self.listeners.pop(lid)[1]()
            self.listeners[lid] = (obj, self.subscribe(lid, obj))

    async def failed(self, err):
        self.needs_confirmation = True
        self.error = err.code
        if err.code in ("invalid_auth", "identity"):
            self.data = {"lists": [], "items": [], "deleted": []}
            self.subscriptions()
            if self.publish:
                self.entry.async_start_reauth(self.hass)
        if self.publish:
            await self.publish()

    async def refresh(self, confirm=False):
        require(not self.stopped, "cannot_connect")
        try:
            if confirm:
                data, last = await self.client.confirm()
                self.state["last"] = last
                self.next_status = monotonic() + STATUS_INTERVAL
                self.needs_confirmation = False
            else:
                data = await self.client.snapshot()
        except Failure as err:
            await self.failed(err)
            raise
        self.data = data
        self.last_sync = dt_util.utcnow()
        if confirm or self.error not in ("storage", "stale"):
            self.error = None
        # A removal and re-grant can both happen between two snapshots.
        grants = {row["id"]: row["grantRevision"] for row in data["lists"]}
        previous = self.state.get("grants", {})
        uninterrupted = {lid for lid, rev in grants.items() if previous.get(lid) == rev}
        self.state["grants"] = grants
        changed = previous != grants
        for lid in self.pairs.keys() - uninterrupted:
            del self.pairs[lid]
            self.issues.pop(lid, None)
            changed = True
        if (
            "pending" in self.state
            and self.state["pending"]["body"]["listId"] not in uninterrupted
        ):
            del self.state["pending"]
            changed = True
        self.subscriptions()
        if self.publish:
            await self.publish()
        if changed or confirm:
            await self.save()
        elif self.publish_policies:
            await self.publish_policies()

    async def heartbeat(self):
        # Check pending work locally every minute, independent of status POSTs.
        delay = 60
        due = monotonic() + 3600
        while True:
            await asyncio.sleep(delay)
            async with self.lock:
                try:
                    if self.needs_confirmation or self.error or self.stale:
                        await self.refresh(True)
                        self.schedule()
                    elif monotonic() >= self.next_status:
                        try:
                            self.state["last"] = await self.client.status(self.data)
                            self.next_status = monotonic() + STATUS_INTERVAL
                        except Failure as err:
                            if err.code != "conflict":
                                await self.failed(err)
                                raise
                            await self.refresh(True)
                            self.schedule()
                    if monotonic() >= due:
                        due = monotonic() + 3600
                        self.schedule()
                    # A lost write reply or an unavailable provider must not
                    # wait for the hourly sweep. Never re-send unresolved writes.
                    for lid, pair in self.pairs.items():
                        if "out" in pair or self.issues.get(lid) in (
                            "alexa",
                            "pending",
                            "conflict",
                            "missing",
                        ):
                            self.schedule(lid)
                    if pending := self.state.get("pending"):
                        self.schedule(pending["body"]["listId"])
                except Failure as err:
                    self.error = err.code
                    if err.code in ("invalid_auth", "identity"):
                        return
                    delay = 62 if err.code == "limited" else 60
                else:
                    # A reconnect can shift the next confirmation between ticks.
                    delay = max(0, min(60, min(due, self.next_status) - monotonic()))

    async def listen(self):
        delay = 2
        reconnecting = False
        while True:
            started = monotonic()
            try:
                async for lid in self.client.events():
                    if reconnecting:
                        self.needs_confirmation = True
                        reconnecting = False
                        self.schedule()
                    else:
                        self.schedule(lid)
            except Failure as err:
                reconnecting = True
                if err.code in ("invalid_auth", "identity"):
                    async with self.lock:
                        await self.failed(err)
                    return
                # Opening a stream always emits refresh. A proxy repeatedly
                # closing it immediately must not reset the backoff.
                if monotonic() - started >= 40:
                    delay = 2
                await asyncio.sleep(62 if err.code == "limited" else delay)
                delay = min(60, delay * 2)

    async def worker(self):
        delay = 2
        self.schedule()
        while True:
            await self.wake.wait()
            await asyncio.sleep(2)
            self.wake.clear()
            full, targets = self.full, self.dirty
            self.full, self.dirty = False, set()
            try:
                async with self.lock:
                    full |= self.needs_confirmation
                    await self.refresh(self.needs_confirmation)
                    if pending := self.state.get("pending"):
                        targets.add(pending["body"]["listId"])
                    await sync.replay(self)
                    if full:
                        targets.update(self.pairs)
                for lid in sorted(targets):
                    async with self.lock:
                        if lid not in self.pairs:
                            continue
                        try:
                            # A disabled entry can be re-enabled after pairing.
                            target = self.pairs[lid]["target"]
                            owners = sum(
                                pair["target"] == target
                                for entry in self.hass.config_entries.async_entries(
                                    DOMAIN
                                )
                                if hasattr(entry, "runtime_data")
                                for pair in entry.runtime_data.pairs.values()
                            )
                            require(owners == 1, "ambiguous")
                            await sync.reconcile(self, lid)
                            self.issues.pop(lid, None)
                        except Failure as err:
                            self.issues[lid] = err.code
                            if err.code not in (
                                "capacity",
                                "empty",
                                "waiting",
                                "alexa",
                                "ambiguous",
                                "pending",
                                "conflict",
                                "missing",
                                "invalid",
                            ):
                                raise
                delay = 2
            except Failure as err:
                if err.code in ("invalid_auth", "identity"):
                    return
                if err.code == "storage":
                    self.error = err.code
                await asyncio.sleep(62 if err.code == "limited" else delay)
                delay = min(60, delay * 2)
                self.full |= full
                self.dirty.update(targets)
                self.wake.set()


async def async_setup_entry(hass, entry):
    hub = Hub(hass, entry)
    hub.state = await hub.store.async_load() or hub.state
    try:
        require(hub.state["connection"] == entry.unique_id, "identity")
        await hub.refresh(True)
    except Failure as err:
        if err.code in ("invalid_auth", "identity"):
            raise ConfigEntryAuthFailed from None
        raise ConfigEntryNotReady(err.code) from None
    hub.device_info = DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        entry_type=DeviceEntryType.SERVICE,
        name="Groly",
        manufacturer="Groly",
        sw_version=str(async_get_loaded_integration(hass, DOMAIN).version),
        configuration_url=entry.data["url"],
    )
    entry.runtime_data = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    for task in (hub.heartbeat, hub.listen, hub.worker):
        entry.async_create_background_task(hass, task(), f"groly {task.__name__}")
    return True


async def async_unload_entry(hass, entry):
    hub = entry.runtime_data
    async with hub.lock:
        if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
            return False
        hub.stopped = True
        hub.subscriptions()
        hub.publish = None
        hub.publish_policies = None
        return True


async def async_remove_entry(hass, entry):
    await storage(hass, entry).async_remove()
