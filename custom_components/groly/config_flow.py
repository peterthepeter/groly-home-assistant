"""Native setup and optional per-list sharing."""

import asyncio
import re
from datetime import UTC, datetime

import probatio as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.selector import SelectSelector, TextSelector

from . import DOMAIN, alexa, sync
from .api import Client, Failure, origin, require


def stamp(ts):
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M UTC") if ts else "—"


def plain(text):
    return re.sub(r"([^\w ·])", r"\\\1", text)


def choose(options):
    return SelectSelector(
        {
            "options": [
                {"value": key, "label": label} for key, label in options.items()
            ],
            "mode": "dropdown",
        }
    )


class GrolyFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1
    existing = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return Options()

    async def async_step_reauth(self, entry_data):
        self.existing = self._get_reauth_entry()
        return await self.async_step_user()

    async def async_step_reconfigure(self, user_input=None):
        self.existing = self._get_reconfigure_entry()
        return await self.async_step_user(user_input)

    async def async_step_user(self, user_input=None):
        errors = {}
        defaults = self.existing.data if self.existing else {}
        if user_input is not None:
            try:
                url = origin(user_input["url"], user_input.get("allow_http"))
                if self.existing:
                    require(url == defaults["url"], "identity")
                self.settings = {
                    "url": url,
                    "allow_http": user_input.get("allow_http", False),
                    "key": user_input["key"].strip(),
                    "connectionId": defaults.get("connectionId"),
                }
                self.client = Client(self.settings)
                snapshot = await self.client.snapshot()
                self.settings["connectionId"] = snapshot["connectionId"]
                self.count = len(snapshot["lists"])
                if not self.existing:
                    await self.async_set_unique_id(url + "|" + snapshot["connectionId"])
                    self._abort_if_unique_id_configured()
                return await self.async_step_confirm()
            except Failure as err:
                errors["base"] = err.code
        return self.async_show_form(
            step_id="user",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required("url", default=defaults.get("url", "https://")): str,
                    vol.Required("key"): TextSelector({"type": "password"}),
                    vol.Optional(
                        "allow_http", default=defaults.get("allow_http", False)
                    ): bool,
                }
            ),
        )

    async def async_step_confirm(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                data, last = await self.client.confirm()
                self.settings["last"] = last
                if self.existing:
                    return self.async_update_reload_and_abort(
                        self.existing, data=self.settings
                    )
                return self.async_create_entry(
                    title="Groly",
                    data=self.settings,
                    description="connected",
                    description_placeholders={
                        "last": stamp(last),
                        "count": str(len(data["lists"])),
                    },
                )
            except Failure as err:
                errors["base"] = err.code
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"count": str(self.count)},
        )


class Options(config_entries.OptionsFlow):
    @property
    def hub(self):
        return self.config_entry.runtime_data

    async def async_step_init(self, user_input=None):
        if not hasattr(self.config_entry, "runtime_data"):
            return self.async_abort(reason="unloaded")
        hub = self.hub
        # HA renders the menu in each user's frontend language. Keep the
        # placeholders free of text translated in the server's language.
        targets = alexa.targets(self.hass)
        lists = alexa.labels(hub.lists)
        pairs = []
        unpaired = []
        for lid, name in lists.items():
            if pair := hub.pairs.get(lid):
                target = targets.get(pair["target"])
                warning = " ⚠️" if lid in hub.issues or not target else ""
                pairs.append(
                    f"{plain(name)} → {plain(target) if target else '—'}{warning}"
                )
            else:
                unpaired.append(plain(name))
        connection = "connected" if hub.connected else "offline"
        availability = alexa.availability(hub)
        menu = ["status", "pair"]
        if hub.pairs:
            menu.extend(["cleanup", "unpair", "remove", "restore"])
        menu.append("help")
        return self.async_show_menu(
            step_id=f"{connection}_{availability}",
            menu_options=menu,
            description_placeholders={
                "last": stamp(hub.state["last"]),
                "count": str(len(lists)),
                "paired": str(len(pairs)),
                "pairs": "  \n".join(pairs) or "—",
                "unpaired": ", ".join(unpaired) or "—",
                "warnings": str(len(hub.issues)),
            },
        )

    # HA validates each translated menu step and may reopen it after navigation.
    async_step_connected_missing = async_step_init
    async_step_connected_available = async_step_init
    async_step_connected_unavailable = async_step_init
    async_step_offline_missing = async_step_init
    async_step_offline_available = async_step_init
    async_step_offline_unavailable = async_step_init

    async def async_step_status(self, user_input=None):
        hub = self.hub
        if user_input is not None:
            async with hub.lock:
                try:
                    await hub.refresh(True)
                    hub.schedule()
                except Failure:
                    pass
        issue = next(iter(hub.issues.values()), None)
        error = hub.error or ("stale" if hub.stale else None) or issue
        return self.async_show_form(
            step_id="status",
            errors={"base": error} if error else {},
            description_placeholders={
                "last": stamp(hub.state["last"]),
                "warnings": str(len(hub.issues)),
            },
            data_schema=vol.Schema({}),
        )

    def available(self):
        used = {
            pair["target"]
            for entry in self.hass.config_entries.async_entries(DOMAIN)
            if hasattr(entry, "runtime_data")
            for pair in entry.runtime_data.pairs.values()
        }
        return {k: v for k, v in alexa.targets(self.hass).items() if k not in used}

    async def inspect_target(self):
        hub = self.hub
        remote = await alexa.read(self.hass, self.target, preview=True)
        await hub.refresh()
        require(
            self.lid in hub.lists
            and self.lid not in hub.pairs
            and self.target in self.available(),
            "changed",
        )
        require(hub.connected, "changed")
        return remote, hub.state["grants"][self.lid]

    async def snapshot(self):
        remote, grant = await self.inspect_target()
        items = self.hub.items(self.lid)
        return items, remote, sync.preview(items, remote), grant

    async def review(self):
        async with self.hub.lock:
            self.history, self.grant = await self.inspect_target()
            if any(row[1] for row in self.history.values()):
                return await self.async_step_history()
            items = self.hub.items(self.lid)
            self.before = (
                items,
                self.history,
                sync.preview(items, self.history),
                self.grant,
            )
        return await self.async_step_merge()

    async def async_step_history(self, user_input=None):
        completed = [uid for uid, row in self.history.items() if row[1]]
        if user_input is not None:
            if user_input["delete"]:
                self.clean_task = self.hass.async_create_task(
                    self.clear_history(completed)
                )
                return await self.async_step_cleaning()
            try:
                async with self.hub.lock:
                    self.before = await self.snapshot()
                    require(
                        self.before[3] == self.grant and self.before[1] == self.history,
                        "changed",
                    )
                return await self.async_step_merge()
            except Failure as err:
                return self.async_abort(reason=err.code)
        return self.async_show_form(
            step_id="history",
            description_placeholders={
                "target": plain(self.available().get(self.target, "—")),
                "active": str(len(self.history) - len(completed)),
                "done": str(len(completed)),
            },
            data_schema=vol.Schema({vol.Required("delete", default=False): bool}),
        )

    async def clear_history(self, completed):
        hub = self.hub
        expected = dict(self.history)
        try:
            for index, uid in enumerate(completed):
                if index:
                    await asyncio.sleep(1)
                async with hub.lock:
                    fresh, grant = await self.inspect_target()
                    require(
                        grant == self.grant
                        and all(fresh.get(k) == v for k, v in expected.items()),
                        "changed",
                    )
                    await alexa.remove_completed(
                        self.hass, self.target, self.history, uid
                    )
                    del expected[uid]
                self.async_update_progress((index + 1) / len(completed))
            async with hub.lock:
                fresh, grant = await self.inspect_target()
                require(
                    grant == self.grant
                    and all(fresh.get(k) == v for k, v in expected.items())
                    and fresh.keys().isdisjoint(completed),
                    "changed",
                )
        except Failure:
            return False
        return True

    async def async_step_cleaning(self, user_input=None):
        if self.clean_task.done():
            return self.async_show_progress_done(next_step_id="review")
        return self.async_show_progress(
            step_id="cleaning",
            progress_action="cleaning",
            progress_task=self.clean_task,
        )

    async def async_step_review(self, user_input=None):
        if not self.clean_task.result():
            return self.async_abort(reason="cleanup_failed")
        try:
            return await self.review()
        except Failure as err:
            return self.async_abort(reason=err.code)

    async def async_step_cleanup(self, user_input=None):
        hub = self.hub
        if user_input is None:
            if not hub.pairs:
                return self.async_abort(reason="no_pairs")
            self.policy_pairs = dict(hub.pairs)
            self.policy_enabled = {
                lid for lid, pair in hub.pairs.items() if pair.get("auto_remove", False)
            }
            labels = alexa.labels({lid: hub.lists.get(lid, "—") for lid in hub.pairs})
            return self.async_show_form(
                step_id="cleanup",
                data_schema=vol.Schema(
                    {
                        vol.Optional(
                            "enabled", default=sorted(self.policy_enabled)
                        ): SelectSelector(
                            {
                                "mode": "list",
                                "multiple": True,
                                "options": [
                                    {"value": lid, "label": name}
                                    for lid, name in labels.items()
                                ],
                            }
                        )
                    }
                ),
            )

        try:
            async with hub.lock:
                await hub.refresh()
                selected = set(user_input["enabled"])
                # Never apply an old form to a new pairing or overwrite another edit.
                require(
                    hub.connected
                    and self.policy_pairs.keys() == hub.pairs.keys()
                    and selected <= hub.pairs.keys()
                    and all(
                        pair is self.policy_pairs[lid]
                        and pair.get("auto_remove", False)
                        == (lid in self.policy_enabled)
                        for lid, pair in hub.pairs.items()
                    ),
                    "changed",
                )
                changes = selected ^ self.policy_enabled
                if changes:
                    previous = {lid: dict(hub.pairs[lid]) for lid in changes}
                    for lid in changes:
                        pair = hub.pairs[lid]
                        pair["auto_remove"] = lid in selected
                        op = pair.get("out", {})
                        if (
                            lid not in selected
                            and op.get("action") == "retire"
                            and not op["ack"]
                        ):
                            del pair["out"]
                    try:
                        await hub.save()
                    except Failure:
                        for lid, old in previous.items():
                            hub.pairs[lid].clear()
                            hub.pairs[lid].update(old)
                        raise
                    for lid in changes:
                        hub.schedule(lid)
            return self.async_create_entry(title="", data={})
        except Failure as err:
            return self.async_abort(reason=err.code)

    async def async_step_pair(self, user_input=None):
        hub = self.hub
        errors = {}
        if user_input is not None:
            try:
                self.lid = user_input["list"]
                self.target = user_input["target"]
                return await self.review()
            except Failure as err:
                errors["base"] = err.code
        lists = {k: v for k, v in alexa.labels(hub.lists).items() if k not in hub.pairs}
        if not lists:
            return self.async_abort(reason="no_lists")
        if not (options := self.available()):
            return self.async_abort(reason="no_targets")
        return self.async_show_form(
            step_id="pair",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required("list"): choose(lists),
                    vol.Required("target"): choose(options),
                }
            ),
        )

    async def async_step_merge(self, user_input=None):
        hub = self.hub
        if user_input is not None:
            if not user_input["approve"]:
                return await self.async_step_pair()
            try:
                async with hub.lock:
                    items, remote, preview, grant = await self.snapshot()
                    require((items, remote, preview, grant) == self.before, "changed")
                    hub.pairs[self.lid] = sync.new_pair(self.target, items, remote)
                    hub.pairs[self.lid]["auto_remove"] = user_input.get(
                        "auto_remove", True
                    )
                    try:
                        await hub.save()
                    except Failure:
                        del hub.pairs[self.lid]
                        raise
                    hub.schedule(self.lid)
                return self.async_create_entry(title="", data={})
            except Failure as err:
                return self.async_abort(reason=err.code)
        local, other, shared = self.before[2]

        def display(texts):
            return ", ".join(map(plain, texts)) or "—"

        return self.async_show_form(
            step_id="merge",
            description_placeholders={
                "list": plain(hub.lists.get(self.lid, "—")),
                "target": plain(alexa.targets(self.hass).get(self.target, "—")),
                "local": display(local),
                "other": display(other),
                "shared": display(shared),
            },
            data_schema=vol.Schema(
                {
                    vol.Required("approve", default=False): bool,
                    vol.Optional("auto_remove", default=True): bool,
                }
            ),
        )

    async def async_step_unpair(self, user_input=None):
        hub = self.hub
        if user_input is not None:
            async with hub.lock:
                lid = user_input["list"]
                if hub.state.get("pending", {}).get("body", {}).get("listId") == lid:
                    return self.async_abort(reason="pending")
                hub.pairs.pop(lid, None)
                hub.issues.pop(lid, None)
                hub.subscriptions()
                await hub.save()
            return self.async_create_entry(title="", data={})
        if not hub.pairs:
            return self.async_abort(reason="no_pairs")
        return self.async_show_form(
            step_id="unpair",
            data_schema=vol.Schema(
                {
                    vol.Required("list"): choose(
                        alexa.labels({k: hub.lists.get(k, "—") for k in hub.pairs})
                    )
                }
            ),
        )

    async def async_step_restore(self, user_input=None):
        hub = self.hub
        if user_input is not None:
            if not user_input["approve"]:
                return await self.async_step_init()
            try:
                lid = user_input["list"]
                async with hub.lock:
                    pair = hub.pairs.get(lid)
                    require(
                        pair
                        and pair["target"] == self.empty_targets.get(lid)
                        and "out" not in pair,
                        "changed",
                    )
                    require(not await alexa.read(self.hass, pair["target"]), "changed")
                    await hub.refresh()
                    require(
                        hub.pairs.get(lid) is pair
                        and self.empty_pairs[lid] is pair
                        and self.empty_items[lid] == hub.items(lid),
                        "changed",
                    )
                    old = dict(pair)
                    pair["restore"] = {
                        gid: [pair["links"][gid][0], item["version"]]
                        for gid, item in self.empty_items[lid].items()
                        if not item["isChecked"] and gid in pair["links"]
                    }
                    pair["empty_ok"] = True
                    try:
                        await hub.save()
                    except Failure:
                        pair.clear()
                        pair.update(old)
                        raise
                    hub.schedule(lid)
                return self.async_create_entry(title="", data={})
            except Failure as err:
                return self.async_abort(reason=err.code)
        self.empty_targets = {
            lid: p["target"]
            for lid, p in hub.pairs.items()
            if lid in hub.lists and hub.issues.get(lid) == "empty"
        }
        self.empty_pairs = {lid: hub.pairs[lid] for lid in self.empty_targets}
        self.empty_items = {lid: hub.items(lid) for lid in self.empty_targets}
        if not self.empty_targets:
            return self.async_abort(reason="no_missing")
        labels = {
            lid: f"{hub.lists[lid]} → {alexa.targets(self.hass).get(target, '—')}"
            for lid, target in self.empty_targets.items()
        }
        return self.async_show_form(
            step_id="restore",
            data_schema=vol.Schema(
                {
                    vol.Required("list"): choose(labels),
                    vol.Required("approve", default=False): bool,
                }
            ),
        )

    async def async_step_remove(self, user_input=None):
        """Only explicit confirmation of a known missing Alexa ID permits deletion."""
        hub = self.hub
        if user_input is not None:
            if not user_input["approve"]:
                return await self.async_step_init()
            try:
                lid, gid, version, target, aid = self.candidates[user_input["item"]]
                async with hub.lock:
                    remote = await alexa.read(self.hass, target)
                    await hub.refresh()
                    pair = hub.pairs.get(lid)
                    require(
                        pair
                        and pair["target"] == target
                        and "out" not in pair
                        and gid in pair["missing"]
                        and pair["links"][gid][:2] == [aid, version],
                        "changed",
                    )
                    require(
                        aid not in remote
                        and hub.items(lid).get(gid, {}).get("version") == version,
                        "changed",
                    )
                    require(
                        pair["links"][gid][2] not in sync.opened(remote), "ambiguous"
                    )
                    await sync.mutate(
                        hub, lid, "delete", itemId=gid, version=version, confirmed=True
                    )
                return self.async_create_entry(title="", data={})
            except (Failure, KeyError) as err:
                return self.async_abort(
                    reason=err.code if isinstance(err, Failure) else "changed"
                )
        self.candidates = {}
        labels = {}
        for lid, pair in hub.pairs.items():
            if lid not in hub.lists or "out" in pair:
                continue
            for gid in pair["missing"]:
                aid, version, text, done = pair["links"][gid]
                if not done and hub.items(lid).get(gid, {}).get("version") == version:
                    key = f"{lid}:{gid}"
                    self.candidates[key] = (lid, gid, version, pair["target"], aid)
                    labels[key] = f"{hub.lists[lid]} — {text}"
        if not labels:
            return self.async_abort(reason="no_missing")
        return self.async_show_form(
            step_id="remove",
            data_schema=vol.Schema(
                {
                    vol.Required("item"): choose(labels),
                    vol.Required("approve", default=False): bool,
                }
            ),
        )

    async def async_step_help(self, user_input=None):
        if user_input is not None:
            return await self.async_step_init()
        return self.async_show_form(step_id="help", data_schema=vol.Schema({}))
