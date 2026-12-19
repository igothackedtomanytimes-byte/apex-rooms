"""Apex Sandbox. In-memory relay only, with no access to accounts or saves."""
import asyncio
import contextlib
import secrets
import struct
import time
from collections import deque
from aiohttp import WSMsgType, web

PATH = "/sandbox/v10"
CAPACITY = 4
CREATE, JOIN, QUICK = 1, 2, 3
WELCOME, MEMBERS, POSE, VIEW, SPEECH, ERROR, ALIVE = range(1, 8)
BAD, WRONG, FULL, LEFT, BUSY, STALE = range(1, 7)


class Peer:
    """Bound outbound work so a slow consumer cannot stall the room."""
    def __init__(self, ws):
        self.ws = ws
        self.pending = asyncio.Queue(maxsize=18)
        self.seat = -1
        self.room = None
        self.end = asyncio.Event()
        self.last_pose = self.last_ack = self.window = time.monotonic()
        self.voice = self.state = self.reason = 0

    def emit(self, data):
        if self.end.is_set():
            return
        if self.pending.full():
            self.stop(STALE)
        elif data[0] != SPEECH or self.pending.qsize() < 8:
            self.pending.put_nowait(data)

    async def sender(self):
        while True:
            data = await self.pending.get()
            await asyncio.wait_for(self.ws.send_bytes(data), timeout=4)

    def stop(self, reason):
        self.reason = reason
        self.end.set()


class Table:
    def __init__(self, code, pvp, public, version=10):
        self.version = version
        self.code, self.pvp, self.public = code, pvp, public
        self.players = {}
        self.epoch = 0
        self.accepted = {}

    def seat(self, peer):
        index = next(n for n in range(CAPACITY) if n not in self.players)
        self.players[index] = peer
        peer.room, peer.seat = self, index
        peer.emit(struct.pack("<BBBBI", WELCOME, index, self.pvp, self.public, self.code))
        if index:
            self.changed(index, True)

    def changed(self, index, present):
        self.epoch = (self.epoch + 1) & 0xffffffff
        self.players[0].emit(struct.pack("<BBBI", MEMBERS, index, present, self.epoch))

    def broadcast(self, origin, data):
        for p in self.players.values():
            if p is not origin:
                p.emit(data)

    def valid_frame(self, data):
        # The sender cannot assign a new seat or change the queue's PvP mode.
        if len(data) < 13 or data[5] != self.pvp:
            return False
        actors = {}
        pos = 10 if self.version >= 12 else 6
        for i in range(7 if self.version == 10 else 11):
            if pos >= len(data) or data[pos] not in (0, 1):
                return False
            if i < CAPACITY and bool(data[pos]) != (i in self.players):
                return False
            if self.version == 14 and data[pos]:
                if pos + 96 > len(data):
                    return False
                # Host cannot assert arbitrary health, holder slots or modes.
                if (not data[pos+1] or data[pos+2] > 100 or data[pos+4] > 3 or data[pos+5] > 19
                        or data[pos+6] > 4 or data[pos+7] > 1 or data[pos+8] > 7
                        or data[pos+11] > 7 or data[pos+12] > 7 or data[pos+88] > 8 or data[pos+89] > 7):
                    return False
                # The relay owns admission, mode, kit rights and damage
                # continuity. Hits themselves require the host's posed mesh.
                life, hp, lost = data[pos+1:pos+4]
                flags = data[pos+5]
                role, monster = flags >> 2, flags & 1
                if i < CAPACITY:
                    if self.pvp == 0 and (hp != 100 or lost or data[pos+4]):
                        return False
                    if self.pvp < 2 and role:
                        return False
                    if self.pvp >= 2:
                        if monster and role != 2:
                            return False
                        if data[pos+74] and (role != 4 or data[pos+74] != 1):
                            return False
                old = self.accepted.get(i)
                if old is not None and old[0] == life:
                    if hp > old[1] or (lost & old[2]) != old[2] or role != old[3]:
                        return False
                holder = data[pos+6] - 1
                actors[i] = (life,hp,lost,role,monster,holder)
                if holder >= 0 and (holder == i or holder not in self.players or
                                    (self.pvp == 0 and (i < CAPACITY or i >= 7))):
                    return False
            pos += ({10: 79, 11: 87, 12: 96, 14: 96}[self.version]) if data[pos] else 1
        if self.version != 14:
            return pos == len(data)
        for slot, state in actors.items():
            carrier = state[5]
            if carrier >= 0 and not actors[carrier][4]:
                return False
        if self.pvp >= 2:
            roles = [x[3] for i,x in actors.items() if i < CAPACITY]
            if roles.count(2) > 1 or roles.count(4) > int(self.pvp == 3):
                return False
        if pos+4 > len(data) or len(data)-pos > 1120 or data[pos] > 1:
            return False
        pos += 4
        while pos < len(data):
            op = data[pos]
            if op < 11:
                if pos+14 > len(data) or data[pos+13] > 16:
                    return False
                size = 14 + data[pos+13]*14
                if pos+size > len(data) or any(data[k] > 63 for k in range(pos+14, pos+size, 14)):
                    return False
            elif 32 <= op <= 44:
                if pos+5 > len(data):
                    return False
                tile = struct.unpack_from("<H", data, pos+2)[0]
                n = data[pos+4]
                if tile >= (16384 if op == 43 else 768) or n >= 128:
                    return False
                if n and sum((x >> 4)+1 for x in data[pos+5:pos+5+n]) != 256:
                    return False
                size = 5 + (n or 128)
            else:
                return False
            pos += size
        if pos != len(data):
            return False
        self.accepted = actors
        return True

    def forward(self, peer, data):
        now = time.monotonic()
        if now - peer.window >= 1:
            peer.window = now
            peer.voice = peer.state = 0
        if not data:
            return False
        op = data[0]
        if op == SPEECH and len(data) == 321:
            peer.voice += 1
            if peer.voice > 80:
                return False
            self.broadcast(peer, bytes((SPEECH, peer.seat)) + data[1:])
            return True
        peer.state += 1
        if peer.state > 85:
            return False
        if peer.seat and op == POSE and len(data) == (69 if self.version >= 12 else 60) and 0 in self.players:
            if self.version == 14:
                # A peer submits only tracked input. Reject impossible tool,
                # reach and action IDs before delivery to the simulation.
                if data[55] > 3 or data[59] > 5:
                    return False
                coords = struct.unpack_from("<9h", data, 1)
                if not -700 <= coords[1] < 15000 or sum(x*x for x in coords[:3]) > 27010**2:
                    return True
                for base in (3, 6):
                    if sum((coords[base+i]-coords[i])**2 for i in range(3)) > 2310**2:
                        return True
            self.players[0].emit(bytes((POSE, peer.seat)) + data[1:])
        elif not peer.seat and op == VIEW and 13 <= len(data) <= ({10: 559, 11: 963, 12: 1066, 14: 2186}[self.version]):
            # Drop in-flight frames from before the latest join or departure.
            if struct.unpack_from("<I", data, 1)[0] != self.epoch:
                return True
            if not self.valid_frame(data):
                return False
            self.broadcast(peer, data)
            if now - peer.last_ack >= 1.5:
                peer.emit(bytes((ALIVE,)))
                peer.last_ack = now
        else:
            return False
        peer.last_pose = now
        return True


class Lobby:
    def __init__(self, version=10):
        self.version = version
        self.tables = {}
        self.pending = 0
        self.handshakes = deque()

    def admit(self, peer, data):
        if len(data) != 10 or data[:4] != b"APX" + bytes((self.version,)):
            return BAD
        action, pvp, number = struct.unpack_from("<BBI", data, 4)
        if pvp > (3 if self.version >= 12 else 1) or action not in (CREATE, JOIN, QUICK):
            return BAD
        if action == JOIN:
            room = self.tables.get(number)
            if not room or 0 not in room.players:
                return WRONG
            if len(room.players) >= CAPACITY:
                return FULL
        else:
            room = None
            if action == QUICK:
                room = next((t for t in self.tables.values()
                             if t.public and t.pvp == pvp and 0 in t.players
                             and len(t.players) < CAPACITY and not t.players[0].end.is_set()), None)
            if not room:
                if len(self.tables) >= 48:
                    return BUSY
                number = 100000 + secrets.randbelow(900000)
                while number in self.tables:
                    number = 100000 + secrets.randbelow(900000)
                room = self.tables[number] = Table(number, pvp, action == QUICK, self.version)
        room.seat(peer)
        return 0

    def remove(self, peer):
        room = peer.room
        if not room or room.players.get(peer.seat) is not peer:
            return
        del room.players[peer.seat]
        if not peer.seat:
            if self.tables.get(room.code) is room:
                self.tables.pop(room.code)
            for guest in room.players.values():
                guest.stop(LEFT)
        elif 0 in room.players:
            room.changed(peer.seat, False)

    async def receive(self, peer):
        async for msg in peer.ws:
            if msg.type != WSMsgType.BINARY or not peer.room.forward(peer, msg.data):
                peer.stop(BAD)
                break

    async def monitor(self, peer):
        while not peer.end.is_set():
            if time.monotonic() - peer.last_pose > 14:
                peer.stop(STALE)
                return
            try:
                await asyncio.wait_for(peer.end.wait(), 2)
            except asyncio.TimeoutError:
                pass

    async def connect(self, request):
        if request.headers.get("Origin"):
            raise web.HTTPForbidden()
        now = time.monotonic()
        while self.handshakes and now - self.handshakes[0] > 10:
            self.handshakes.popleft()
        if len(self.handshakes) >= 120 or self.pending >= 32:
            raise web.HTTPTooManyRequests()
        self.handshakes.append(now)
        ws = web.WebSocketResponse(max_msg_size=2304 if self.version == 14 else 1152, compress=False, heartbeat=18, timeout=2)
        pending = True
        self.pending += 1
        peer = Peer(ws)
        workers = []
        try:
            await ws.prepare(request)
            msg = await asyncio.wait_for(ws.receive(), 8)
            self.pending -= 1
            pending = False
            reason = self.admit(peer, msg.data) if msg.type == WSMsgType.BINARY else BAD
            if reason:
                peer.stop(reason)
            else:
                workers = [asyncio.create_task(coro) for coro in
                           (self.receive(peer), peer.sender(), self.monitor(peer))]
                await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
        except (asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            if pending:
                self.pending -= 1
            self.remove(peer)
            for task in workers:
                task.cancel()
            if workers:
                await asyncio.gather(*workers, return_exceptions=True)
            if ws.prepared and not ws.closed:
                with contextlib.suppress(asyncio.TimeoutError, ConnectionError, RuntimeError):
                    if peer.reason:
                        await asyncio.wait_for(ws.send_bytes(bytes((ERROR, peer.reason))), 1)
                    await ws.close()
        return ws


def install_sandbox(app):
    # Keep incompatible snapshots and quick-play pools separate.
    def register(version):
        lobby = Lobby(version)
        path = f"/sandbox/v{version}"

        async def health(request):
            return web.json_response({"sandbox": version, "transport": "wss", "capacity": CAPACITY},
                                     headers={"Cache-Control": "no-store"})

        app.router.add_get(path + "/health", health)
        app.router.add_get(path, lobby.connect)
        return lobby

    register(14)
    register(12)
    register(11)
    return register(10)


if __name__ == "__main__":
    app = web.Application()
    install_sandbox(app)
    web.run_app(app, host="127.0.0.1", port=38170, access_log=None)
