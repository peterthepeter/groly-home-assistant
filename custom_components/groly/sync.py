"""Reconcile one list at a time. Never infer a Groly deletion from absence."""

from time import time
from uuid import uuid4

from . import alexa
from .api import Failure, identifier, require


def value(item):
    require(" · " not in item["name"], "ambiguous")
    return [
        item["name"] + (" · " + item["quantityInfo"] if item["quantityInfo"] else ""),
        item["isChecked"],
    ]


def fields(text):
    name, _, detail = text.partition(" · ")
    return {"name": name, "quantityInfo": detail or None}


def opened(rows):
    result = {}
    for uid, (text, done) in rows.items():
        if not done:
            require(text not in result, "ambiguous")
            result[text] = uid
    return result


def preview(items, remote):
    local = opened({k: value(v) for k, v in items.items()})
    other = opened(remote)
    # Alexa Devices can normalize casing on read. Only exact matches may
    # merge. Refuse distinct variants that cannot round-trip independently.
    union = local.keys() | other.keys()
    require(len({x.capitalize() for x in union}) == len(union), "ambiguous")
    require(len(remote) + len(local.keys() - other.keys()) < 100, "capacity")
    return (sorted(local), sorted(other), sorted(local.keys() & other.keys()))


def new_pair(target, items, remote):
    preview(items, remote)
    other = opened(remote)
    links = {}
    for gid, item in items.items():
        text, done = value(item)
        if not done and text in other:
            links[gid] = [other[text], item["version"], text, done]
    return {"target": target, "links": links, "missing": {}, "empty_ok": not remote}


async def mutate(hub, lid, action, source=None, **changes):
    require("pending" not in hub.state, "pending")
    require(lid in hub.lists, "forbidden")
    body = dict(
        action=action,
        requestId=uuid4().hex,
        listId=lid,
        revision=hub.data["revision"],
        **changes,
    )
    hub.state["pending"] = {"body": body, "source": source}
    await replay(hub)


async def replay(hub):
    pending = hub.state.get("pending")
    if not pending:
        return
    body = pending["body"]
    lid = body["listId"]
    require(lid in hub.lists, "forbidden")
    await hub.save()
    try:
        receipt = await hub.client.json(body=body)
        uid = receipt.get("id")
        require(
            identifier(uid)
            and type(receipt.get("replay")) is bool
            and uid == body.get("itemId", uid)
        )
    except Failure as err:
        if err.code in ("invalid", "missing", "conflict", "forbidden"):
            del hub.state["pending"]
            await hub.save()
            await hub.refresh()
        raise
    if source := pending["source"]:
        # Keep the receipt even if cleanup has already removed the item.
        links = hub.pairs[lid]["links"]
        require(uid not in links or links[uid][0] == source[0], "ambiguous")
        links[uid] = [source[0], None, *source[1]]
    del hub.state["pending"]
    await hub.save()
    await hub.refresh()
    if source and lid in hub.pairs:
        item = hub.items(lid).get(uid)
        # A status-only edit must not rename mixed-case Groly text to the
        # sentence case exposed by Alexa Devices on the following pass.
        if item and (
            value(item) == source[1]
            or (
                "name" not in body
                and [value(item)[0].capitalize(), item["isChecked"]] == source[1]
            )
        ):
            links[uid][1] = item["version"]
            await hub.save()


async def outbound(hub, lid, remote, action, gid, aid, item):
    pair = hub.pairs[lid]
    desired = value(item) if item else None
    if action == "add":
        require(len(remote) < 99, "capacity")
        require(remote or pair.get("empty_ok"), "empty")
    if desired and not desired[1]:
        require(
            not any(
                k != aid and not done and text.capitalize() == desired[0].capitalize()
                for k, (text, done) in remote.items()
            ),
            "ambiguous",
        )
    pair["out"] = {
        "action": action,
        "gid": gid,
        "aid": aid,
        "value": desired,
        "version": item["version"] if item else None,
    }
    await hub.save()
    # Revalidate the exact grant and object after journaling, before export.
    previous = hub.data
    await hub.refresh()
    if (
        hub.pairs.get(lid) is not pair
        or previous["revision"] != hub.data["revision"]
        or item != hub.items(lid).get(gid)
        or (
            action == "delete"
            and not any(
                x["itemId"] == gid
                and x["listId"] == lid
                and x["version"] == pair["links"][gid][1]
                for x in hub.data["deleted"]
            )
        )
    ):
        del pair["out"]
        await hub.save()
        raise Failure("changed")
    await alexa.send(hub.hass, pair["target"], remote, action, aid, desired)
    hub.schedule(lid)


def resolve(pair, remote):
    op = pair["out"]
    aid = op["aid"]

    def matches_intent(row):
        return (
            row
            and row[1] == op["value"][1]
            and row[0] in (op["value"][0], op["value"][0].capitalize())
        )

    if op["action"] == "retire":
        # A dropped reply is not proof of deletion. Keep normal missing-item
        # safeguards, and never retry a delete against a reopened item.
        if aid in remote:
            if remote[aid][1]:
                raise Failure("pending")
        elif op["ack"]:
            del pair["links"][op["gid"]]
            pair["missing"].pop(op["gid"], None)
            if (
                op["last"]
                and not remote
                and not any(not link[3] for link in pair["links"].values())
            ):
                pair["empty_ok"] = True
        del pair["out"]
        return

    if op["action"] == "add":
        matches = [uid for uid, row in remote.items() if matches_intent(row)]
        require(
            len(matches) == 1
            and matches[0] not in {v[0] for v in pair["links"].values()},
            "pending",
        )
        aid = matches[0]
    if op["action"] == "delete":
        require(aid not in remote, "pending")
        del pair["links"][op["gid"]]
    else:
        require(matches_intent(remote.get(aid)), "pending")
        pair["links"][op["gid"]] = [aid, op["version"], *remote[aid]]
    del pair["out"]


async def retire(hub, lid, remote, gid, aid, item):
    """Only retire the Alexa copy after a confirmed two-way completion."""
    pair = hub.pairs[lid]
    require("pending" not in hub.state and "out" not in pair, "pending")
    revision = hub.data["revision"]
    op = {
        "action": "retire",
        "gid": gid,
        "aid": aid,
        "last": len(remote) == 1,
        "ack": False,
    }
    pair["out"] = op
    await hub.save()
    await hub.refresh()
    if (
        hub.pairs.get(lid) is not pair
        or not pair.get("auto_remove")
        or hub.data["revision"] != revision
        or hub.items(lid).get(gid) != item
        or not hub.connected
    ):
        del pair["out"]
        await hub.save()
        raise Failure("changed")
    await alexa.remove_completed(hub.hass, pair["target"], remote, aid)
    op["ack"] = True
    await hub.save()
    hub.schedule(lid)


async def reconcile(hub, lid):
    pair = hub.pairs[lid]
    try:
        remote = await alexa.read(hub.hass, pair["target"])
    except Failure:
        if pair["missing"]:
            pair["missing"].clear()
            await hub.save()
        raise
    # Permission or item versions may have changed during Amazon I/O.
    await hub.refresh()
    require(hub.pairs.get(lid) is pair, "forbidden")
    items = hub.items(lid)
    deleted = {
        x["itemId"]: x["version"] for x in hub.data["deleted"] if x["listId"] == lid
    }
    links = pair["links"]
    other = opened(remote)
    local = opened({gid: value(i) for gid, i in items.items()})
    if remote and pair.get("empty_ok"):
        pair["empty_ok"] = False
        await hub.save()
    if "out" in pair:
        resolve(pair, remote)
        await hub.save()
    # Do not let a second spelling attach itself to a newly purchased item.
    used = {v[0] for v in links.values()}
    require(len(used) == len(links), "ambiguous")

    dirty = False
    waiting = False
    for gid, (aid, version) in list(pair.get("restore", {}).items()):
        if (
            aid in remote
            or gid not in links
            or links[gid][0] != aid
            or gid not in items
            or items[gid]["version"] != version
            or items[gid]["isChecked"]
        ):
            del pair["restore"][gid]
            dirty = True
    if dirty:
        await hub.save()
        dirty = False
    for gid, (aid, version, text, done) in list(links.items()):
        item = items.get(gid)
        current = remote.get(aid)
        if item is None:
            # Unknown or cleaned-up IDs stay reserved, even after restart.
            if pair["missing"].pop(gid, None) is not None:
                dirty = True
            if gid in deleted and current is not None:
                require(
                    deleted[gid] == version and current == [text, done], "ambiguous"
                )
                return await outbound(hub, lid, remote, "delete", gid, aid, None)
            continue
        desired = value(item)
        if current is None:
            if desired[1]:
                if pair["missing"].pop(gid, None) is not None:
                    dirty = True
                continue
            require(
                all(desired[0].capitalize() != x.capitalize() for x in other),
                "ambiguous",
            )
            # Repeated partial pages never establish that an ID was deleted.
            # Only a verified empty-list recovery can authorize a replacement.
            if pair.get("restore", {}).get(gid) == [aid, item["version"]]:
                del pair["restore"][gid]
                pair["missing"].pop(gid, None)
                return await outbound(hub, lid, remote, "add", gid, None, item)
            if gid not in pair["missing"]:
                pair["missing"][gid] = time()
                dirty = True
            waiting = True
            continue
        if pair["missing"].pop(gid, None) is not None:
            dirty = True
        if version == item["version"] and current == [text, done]:
            if (
                pair.get("auto_remove")
                and done
                and desired[1]
                and text in (desired[0], desired[0].capitalize())
            ):
                return await retire(hub, lid, remote, gid, aid, item)
            continue
        if desired == current:
            if version != item["version"] or current != [text, done]:
                links[gid] = [aid, item["version"], *current]
                dirty = True
        elif version != item["version"]:
            require(desired[1] or other.get(desired[0], aid) == aid, "ambiguous")
            return await outbound(hub, lid, remote, "update", gid, aid, item)
        else:
            require(current[1] or local.get(current[0], gid) == gid, "ambiguous")
            patch = fields(current[0]) if current[0] != text else {}
            await mutate(
                hub,
                lid,
                "update",
                [aid, current],
                itemId=gid,
                version=version,
                isChecked=current[1],
                **patch,
            )
            hub.schedule(lid)
            return
    for text, gid in local.items():
        if gid in links:
            continue
        if aid := other.get(text):
            require(aid not in used, "ambiguous")
            links[gid] = [aid, items[gid]["version"], text, False]
            used.add(aid)
            dirty = True
        else:
            return await outbound(hub, lid, remote, "add", gid, None, items[gid])
    for text, aid in other.items():
        if aid not in used:
            require(
                all(text.capitalize() != x.capitalize() for x in local), "ambiguous"
            )
            await mutate(hub, lid, "add", [aid, remote[aid]], **fields(text))
            hub.schedule(lid)
            return
    if dirty:
        await hub.save()
    require(not waiting, "waiting" if remote or pair.get("empty_ok") else "empty")
