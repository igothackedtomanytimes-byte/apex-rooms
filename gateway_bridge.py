"""Small authenticated transport adapter for an existing Discord Gateway bot.

All mutations use V64's Console.discord command engine and its atomic audit /
deduplication transaction. No Discord command registration or Gateway session is
started here. New request records bind retry IDs to their exact payload, so an
HTTP retry cannot repeat a coin adjustment or change its meaning.
"""
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import time

from aiohttp import web
import discord_control as dc
from modes import FORMS
from playtest import TITLES
from badges import CATALOG as BADGES

LOG = logging.getLogger(__name__)
MAX_BODY = 16384
META_FIELDS = {"request_id", "guild_id", "actor_id", "action", "reason"}
MUTATIONS = {"grantmenu","revokemenu","give", "remove", "bundle", "role", "coins", "kick", "ban", "unban",
             "live", "announce", "room", "restart"}
TRANSIENT = {"kick", "live", "announce", "room", "restart"}


class BridgeError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def requested():
    """Partial bridge configuration must not fall back to legacy registration."""
    return any(os.environ.get(key, "").strip() for key in
               ("APEX_DISCORD_BRIDGE", "APEX_DISCORD_SECRET", "APEX_DISCORD_OWNER_IDS"))


class GatewayBridge:
    def __init__(self, room):
        self.room = room
        self.secret = os.environ.get("APEX_DISCORD_SECRET", "")
        self.guild = os.environ.get("APEX_DISCORD_GUILD_ID", "").strip()
        self.actors = {v.strip() for v in os.environ.get("APEX_DISCORD_OWNER_IDS", "").split(",") if v.strip()}
        mode = os.environ.get("APEX_DISCORD_BRIDGE", "1").strip().lower()
        secret_ok = (32 <= len(self.secret) <= 4096 and self.secret.isascii()
                     and self.secret == self.secret.strip() and all(32 <= ord(c) <= 126 for c in self.secret))
        self.enabled = bool(mode in {"1", "true", "yes", "on"} and secret_ok
                            and dc.ID.fullmatch(self.guild) and self.actors
                            and all(dc.ID.fullmatch(v) for v in self.actors))
        self.schema = {entry["name"]: entry for entry in dc.command_schema()["options"]}
        if self.enabled:
            with sqlite3.connect(room.database) as db:
                db.execute("""CREATE TABLE IF NOT EXISTS apex_gateway_requests (
                    request_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL, nonce TEXT NOT NULL,
                    created INTEGER NOT NULL, response_json TEXT, http_status INTEGER,
                    before_json TEXT, after_json TEXT)""")

    def validate(self, body):
        if not isinstance(body, dict):
            raise BridgeError("invalid_request", "Send a JSON command object")
        if body.get("guild_id") != self.guild or not isinstance(body.get("actor_id"), str) or body["actor_id"] not in self.actors:
            raise BridgeError("forbidden", "This Discord server or user is not authorized", 403)
        rid = body.get("request_id")
        if not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", rid, re.ASCII):
            raise BridgeError("invalid_request_id", "Use a stable request_id of 1–128 letters, digits, dots, colons, underscores or hyphens")
        action = body.get("action")
        if not isinstance(action, str) or action not in self.schema and action != "catalog_data":
            raise BridgeError("unknown_action", "Unknown V64 command")
        reason = body.get("reason", "")
        if not isinstance(reason, str) or len(reason) > 500 or any(ord(c) < 32 for c in reason):
            raise BridgeError("invalid_reason", "reason must be at most 500 characters without control characters")
        options = self.schema[action]["options"] if action != "catalog_data" else []
        fields = {("control" if option["name"] == "action" else option["name"]): option for option in options}
        if set(body) - META_FIELDS - set(fields):
            raise BridgeError("invalid_options", "Unsupported fields for this command")
        for field, option in fields.items():
            if field not in body:
                if option.get("required"):
                    raise BridgeError("missing_option", f"Missing {field}")
                continue
            value = body[field]
            kind = option["type"]
            if kind == 3 and (not isinstance(value, str) or len(value) > option.get("max_length", 120)):
                raise BridgeError("invalid_option", f"Invalid {field}")
            if kind == 4:
                minimum = 0 if action == "give" and field == "minutes" else option.get("min_value", -2147483648)
                if type(value) is not int or not minimum <= value <= option.get("max_value", 2147483647):
                    raise BridgeError("invalid_option", f"Invalid {field}")
            if kind == 5 and type(value) is not bool:
                raise BridgeError("invalid_option", f"{field} must be true or false")
            if "choices" in option and value not in {choice["value"] for choice in option["choices"]}:
                raise BridgeError("invalid_option", f"Choose a supported {field}")
        if "player_id" in body and not re.fullmatch(r"[0-9]{6,10}", body["player_id"], re.ASCII):
            raise BridgeError("invalid_player_id", "Use the permanent 6–10 digit APEX player ID")
        return body

    def _account(self, ident):
        with sqlite3.connect(self.room.database, timeout=.25) as db:
            row = db.execute("SELECT account FROM player_ids WHERE public_id=?", (ident,)).fetchone()
        if not row:
            raise BridgeError("player_not_found", "Unknown permanent ID on this host", 404)
        return row[0]

    def _state(self, ident):
        if not ident:
            return {}
        with sqlite3.connect(self.room.database, timeout=.25) as db:
            row = db.execute("SELECT account FROM player_ids WHERE public_id=?", (ident,)).fetchone()
            if row is None:
                return dict(player_id=ident, exists=False)
            account = row[0]
            wallet = db.execute("SELECT coins FROM wallets WHERE player=?", (account,)).fetchone()
            ban = db.execute("SELECT expiry FROM fern_bans WHERE account=?", (account,)).fetchone()
            awards = []
            for table in ("owner_awards", "test_access"):
                awards.extend(dict(item=item, enabled=bool(enabled), expires=expires, source=table)
                              for item, enabled, expires in db.execute(
                                  f"SELECT item,enabled,expires FROM {table} WHERE account=? ORDER BY item", (account,)))
        return dict(player_id=ident, coins=wallet[0] if wallet else 500,
                    ban_expires=ban[0] if ban else None, awards=awards)

    def _catalog(self):
        items = []
        for item in dc.available():
            kind = "monster" if item in FORMS else "title" if item in TITLES else "badge" if item in BADGES else "cosmetic"
            items.append(dict(id=item, name=dc.label(item), kind=kind, grantable=True,
                              revocable=item != "starter_monster"))
        entries = lambda keys: [dict(id=item, name=item.replace("_", " ")) for item in sorted(keys)]
        result = dict(items=items, roles=entries(dc.ROLE_OPS), bundles=entries(dc.BUNDLE_OPS),
                      controls=entries(dc.DISCORD_PLAYER_ACTIONS), room_controls=entries(dc.DISCORD_ROOM_FLAGS))
        result["version"] = dc.RELEASE + ":" + hashlib.sha256(encode(result).encode()).hexdigest()[:16]
        result.update(message=f"APEX {dc.RELEASE} catalog", status="read", release=dc.RELEASE)
        return result

    def _dispatch(self, body, nonce):
        h = self.room
        action, ident, actor = body["action"], body.get("player_id", ""), body["actor_id"]
        page = body.get("page", 1)
        if action == "catalog_data":
            return self._catalog()
        if action == "status":
            count = len(h.peers) - len(h.parked)
            return dict(message=f"APEX {dc.RELEASE} • {count} online • {len(dc.available())} grantable awards",
                        status="read", release=dc.RELEASE, online=count)
        if action == "players":
            players = sorted((dict(id=h.public_id(p), name=h.names[p], room=h.lobbies[p])
                              for p in h.peers if p not in h.parked), key=lambda p: p["id"])
            lines = [f"{p['id']}  {p['name']}  ({p['room']})" for p in players]
            rooms = [dict(id=room, players=sum(p["room"] == room for p in players))
                     for room in sorted({p["room"] for p in players})]
            return dict(message=dc.paged(lines, page, "Online players"), status="read", players=players, rooms=rooms)
        if action == "catalog":
            return dict(message=dc.paged([dc.label(item) for item in dc.available()], page,
                                        f"APEX {dc.RELEASE} awards"), status="read")
        if action == "inventory":
            account = self._account(ident)
            inv = h.playtest.wardrobe(account, h.lockers, h.badge_store,
                                     account == h.policy.owner and ident == h.owner_number)
            lines = [group + " / " + dc.label(item) for group in ("owned", "badges", "titles") for item in inv[group]]
            return dict(message=dc.paged(lines, page, f"Inventory for {ident}"), status="read", player_id=ident, **inv)

        op, value, item = action, 0, ""
        if action in {"give", "remove"}:
            item = body["item"]
            if item not in dc.available():
                raise BridgeError("unavailable_item", "Choose an award from the current game catalog", 403)
            if action == "remove" and item == "starter_monster":
                raise BridgeError("protected_item", "The starter monster is included for every player", 403)
            op = "grant" if action == "give" else "remove"
            value = body.get("minutes", 0) * 60
        elif action == "role":
            op, value = dc.ROLE_OPS[body["rank"]], body.get("minutes",0)*60
        elif action in {"grantmenu","revokemenu"}:
            item, value = body["menu"],body.get("minutes",0)*60
        elif action == "bundle":
            op = dc.BUNDLE_OPS[body["group"]]
        elif action == "coins":
            value = body["amount"]
        elif action == "ban":
            value = body["minutes"] * 60 if body["minutes"] else -1
        elif action == "live":
            op = body["control"]
            if "enabled" in body and op not in {"freeze", "mute"}:
                raise BridgeError("invalid_option", "enabled is only for freeze or mute")
            value = int(body.get("enabled", True)) if op in {"freeze", "mute"} else 0
        elif action == "room":
            op, value = body["setting"], body["value"]
        elif action == "announce":
            item = body["message"]
        # The V64 engine validates target existence, privilege protections,
        # room restrictions, duration/ranges, audit and duplicate mutation IDs.
        result = h.console.discord(actor, nonce, op, ident, value, item)
        result = dict(result)
        if action == "logs":
            result["message"] = "\n".join(result["history"]) or "No owner actions recorded"
        elif action == "bans":
            result["message"] = dc.paged(result["banned"], page, "Active game bans")
        result["status"] = "queued" if action in TRANSIENT else "applied" if action in MUTATIONS else "read"
        if action in MUTATIONS:
            result["durable"] = action not in TRANSIENT
        if ident:
            result["player_id"] = ident
        if result.get("message") == "Already applied":
            result["recovered"] = True
            result["message"] = "V64 already recorded this request; it was not applied a second time."
            if action in TRANSIENT:
                result["delivery"] = "unconfirmed_after_retry"
                result["message"] += " Delivery of the earlier temporary control is not confirmed."
        return result

    def execute(self, body):
        body = self.validate(body)
        payload = encode(body)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        nonce = hashlib.sha256(("apex-gateway:" + self.guild + ":" + body["request_id"]).encode()).hexdigest()[:32]
        before = self._state(body.get("player_id", "")) if body["action"] in MUTATIONS else {}
        with sqlite3.connect(self.room.database, timeout=.25) as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload_hash,response_json,http_status FROM apex_gateway_requests WHERE request_id=?",
                             (body["request_id"],)).fetchone()
            if old:
                if not secrets.compare_digest(old[0], digest):
                    raise BridgeError("idempotency_conflict", "This request_id was already used with different options", 409)
                if old[1] is not None:
                    response = json.loads(old[1])
                    response["replayed"] = True
                    return response, old[2]
            else:
                db.execute("INSERT INTO apex_gateway_requests(request_id,payload_hash,payload_json,nonce,created,before_json) VALUES(?,?,?,?,?,?)",
                           (body["request_id"], digest, payload, nonce, int(time.time()), encode(before)))
        # Do not hold a second SQLite write transaction around the existing
        # engine. Its own mutation + audit transaction is the source of truth.
        try:
            result = self._dispatch(body, nonce)
            response, status = dict(ok=True, result=result, replayed=bool(result.get("recovered"))), 200
        except ValueError as error:
            message = str(error)
            code, status = (("player_not_found", 404) if "Unknown permanent ID" in message
                            else ("protected_owner", 403) if "protected" in message or "bound to this account" in message
                            else ("command_rejected", 400))
            response = dict(ok=False, error=dict(code=code, message=message))
        except BridgeError as error:
            response, status = dict(ok=False, error=dict(code=error.code, message=error.message)), error.status
        after = self._state(body.get("player_id", "")) if body["action"] in MUTATIONS else {}
        with sqlite3.connect(self.room.database, timeout=.25) as db:
            db.execute("UPDATE apex_gateway_requests SET response_json=?,http_status=?,after_json=? WHERE request_id=?",
                       (encode(response), status, encode(after), body["request_id"]))
        return response, status

    async def handle(self, request):
        try:
            if not self.enabled:
                raise BridgeError("bridge_disabled", "Gateway bridge is not fully configured", 503)
            auth = request.headers.get("Authorization", "")
            if not auth.isascii() or not auth.startswith("Bearer ") or not secrets.compare_digest(auth[7:], self.secret):
                raise BridgeError("unauthorized", "A valid bridge credential is required", 401)
            if request.content_type != "application/json":
                raise BridgeError("invalid_content_type", "Use application/json", 415)
            if request.content_length is not None and request.content_length > MAX_BODY:
                raise BridgeError("request_too_large", "Command payload is too large", 413)
            raw = await request.read()
            if len(raw) > MAX_BODY:
                raise BridgeError("request_too_large", "Command payload is too large", 413)
            try:
                body = json.loads(raw)
            except (ValueError, UnicodeError):
                raise BridgeError("invalid_json", "Invalid JSON command")
            response, status = self.execute(body)
            return web.json_response(response, status=status, headers={"Cache-Control": "no-store"})
        except BridgeError as error:
            return web.json_response(dict(ok=False, error=dict(code=error.code, message=error.message)),
                                     status=error.status, headers={"Cache-Control": "no-store"})
        except (sqlite3.OperationalError, web.HTTPRequestEntityTooLarge) as error:
            too_large = isinstance(error, web.HTTPRequestEntityTooLarge)
            return web.json_response(dict(ok=False, error=dict(
                code="request_too_large" if too_large else "retry_same_request",
                message="Command payload is too large" if too_large else "Game storage is busy. Retry using the SAME request_id.")),
                status=413 if too_large else 503)
        except Exception:
            LOG.exception("APEX Gateway command failed")
            return web.json_response(dict(ok=False, error=dict(code="retry_same_request",
                                     message="The result is uncertain. Retry using the SAME request_id or inspect the game log.")), status=500)


BRIDGE_KEY = web.AppKey("apex_gateway_bridge", GatewayBridge)


def install(app, room):
    """Return true when bridge mode owns Discord transport, even if disabled."""
    if not requested():
        return False
    bridge = GatewayBridge(room)
    app[BRIDGE_KEY] = bridge
    app.router.add_post("/admin/v1/command", bridge.handle)
    if not bridge.enabled:
        LOG.error("APEX Gateway bridge disabled: check mode, secret length, guild ID and owner allowlist")
    return True
