"""One origin, no redirects, no cookies, no inherited proxies."""

import ipaddress
import json
import re
import socket
import time
from contextlib import asynccontextmanager

import aiohttp
from yarl import URL


class Failure(Exception):
    def __init__(self, code="invalid_data"):
        self.code = code
        super().__init__(code)


def require(ok, code="invalid_data"):
    if not ok:
        raise Failure(code)


def origin(value, allow_http=False):
    require(
        isinstance(value, str) and re.fullmatch(r"https?://[^/\\?#@%\s]+/?", value),
        "address",
    )
    try:
        url = URL(value)
        require(url.raw_host and url.port and url.user is None, "address")
        require(url.scheme == "https" or allow_http is True, "http")
        return str(url.origin())
    except (ValueError, UnicodeError):
        raise Failure("address") from None


NETWORKS = tuple(
    map(
        ipaddress.ip_network,
        (
            "10.0.0.0/8",
            "172.16.0.0/12",
            "192.168.0.0/16",
            "127.0.0.0/8",
            "fc00::/7",
            "::1/128",
        ),
    )
)


def private_socket(info):
    """Filter the resolved socket destination, including literal IPs and DNS changes."""
    family, kind, proto, _, addr = info
    ip = ipaddress.ip_address(addr[0])
    require(any(ip in net for net in NETWORKS), "http")
    return socket.socket(family, kind, proto)


def integer(x):
    return type(x) is int and x >= 0


def identifier(x):
    return isinstance(x, str) and re.fullmatch("[a-zA-Z0-9_-]{1,128}", x)


def valid_text(x):
    return (
        isinstance(x, str)
        and x.strip()
        and not re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", x)
        and len(x.encode("utf-16-le")) <= 1024
    )


def validate(data, expected=None):
    require(
        isinstance(data, dict)
        and integer(data.get("apiVersion"))
        and data["apiVersion"] == 1
        and data.get("complete") is True
    )
    require(identifier(data.get("connectionId")) and integer(data.get("revision")))
    require(expected is None or expected == data["connectionId"], "identity")
    lists = set()
    seen = set()
    live = set()
    for group in ("lists", "items", "deleted"):
        require(isinstance(data.get(group), list))
        for row in data[group]:
            require(isinstance(row, dict))
            uid = row.get("itemId" if group == "deleted" else "id")
            require(identifier(uid))
            if group == "lists":
                require(uid not in lists and valid_text(row.get("name")))
                grant = row.get("grantRevision")
                require(integer(grant) and 0 < grant <= data["revision"])
                lists.add(uid)
                continue
            lid = row.get("listId")
            require(identifier(lid) and lid in lists and integer(row.get("version")))
            key = (lid, uid)
            require(key not in seen)
            seen.add(key)
            if group == "items":
                require(uid not in live)
                live.add(uid)
                require(
                    valid_text(row.get("name")) and type(row.get("isChecked")) is bool
                )
                require(
                    "quantityInfo" in row
                    and (row["quantityInfo"] is None or valid_text(row["quantityInfo"]))
                )
    return data


class Client:
    def __init__(self, config):
        self.url = origin(config["url"], config.get("allow_http", False)) + "/api/ha/v1"
        require(
            re.fullmatch(r"groly_ha_[a-zA-Z0-9_-]{43}", config["key"]), "invalid_auth"
        )
        self.key = config["key"]
        self.identity = config.get("connectionId")
        self.until = 0

    @asynccontextmanager
    async def request(self, path="", body=None):
        require(time.monotonic() >= self.until, "limited")
        stream = path == "/events"
        opts = (
            {"socket_factory": private_socket} if self.url.startswith("http:") else {}
        )
        try:
            async with (
                aiohttp.ClientSession(
                    connector=aiohttp.TCPConnector(**opts),
                    cookie_jar=aiohttp.DummyCookieJar(),
                    timeout=aiohttp.ClientTimeout(
                        total=None if stream else 15,
                        connect=10,
                        sock_read=40 if stream else 12,
                    ),
                ) as session,
                session.request(
                    "POST" if body is not None else "GET",
                    self.url + path,
                    json=body,
                    headers={
                        "Accept-Encoding": "identity",
                        "Authorization": "Bearer " + self.key,
                    },
                    allow_redirects=False,
                ) as response,
            ):
                if response.status == 429:
                    self.until = time.monotonic() + 61
                    raise Failure("limited")
                if response.status != 200:
                    if (
                        response.status in (400, 401, 403, 404, 409)
                        and response.content_type == "application/json"
                    ):
                        error = await response.json()
                        expected, code = {
                            400: ("invalid", "invalid"),
                            401: ("unauthorized", "invalid_auth"),
                            403: ("forbidden", "forbidden"),
                            404: ("missing", "missing"),
                            409: ("conflict", "conflict"),
                        }[response.status]
                        if isinstance(error, dict) and error.get("error") == expected:
                            raise Failure(code)
                    raise Failure("cannot_connect")
                require(
                    response.content_type
                    == ("text/event-stream" if stream else "application/json")
                )
                yield response
        except aiohttp.ClientSSLError:
            raise Failure("tls") from None
        except (aiohttp.ClientError, TimeoutError, OSError):
            raise Failure("cannot_connect") from None
        except (ValueError, RecursionError, UnicodeError):
            raise Failure() from None

    async def json(self, path="", body=None):
        async with self.request(path, body) as response:
            result = await response.json()
            require(isinstance(result, dict))
            return result

    async def snapshot(self):
        data = validate(await self.json(), self.identity)
        self.identity = data["connectionId"]
        return data

    async def status(self, data):
        """Acknowledge only a snapshot validated for this connection."""
        require(data["connectionId"] == self.identity, "identity")
        body = {k: data[k] for k in ("connectionId", "revision")}
        result = await self.json("/status", body)
        require(
            integer(result.get("apiVersion"))
            and result["apiVersion"] == 1
            and integer(result.get("revision"))
            and all(result.get(k) == v for k, v in body.items())
            and integer(result.get("lastConfirmedAt"))
            and 0 < result["lastConfirmedAt"] < 253402300800
        )
        return result["lastConfirmedAt"]

    async def confirm(self):
        for attempt in range(2):
            data = await self.snapshot()
            try:
                return data, await self.status(data)
            except Failure as exc:
                if attempt or exc.code != "conflict":
                    raise

    async def events(self):
        async with self.request("/events") as response:
            async for line in response.content:
                if not line.startswith(b"data:"):
                    continue
                event = json.loads(line[5:])
                require(isinstance(event, dict))
                if event.get("type") == "changed":
                    require(identifier(event.get("listId")))
                    yield event["listId"]
                else:
                    yield None
        raise Failure("cannot_connect")
