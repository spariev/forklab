"""ForkLab coordinator. Public and worker routes use separate loopback listeners."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import time

from aiohttp import web

COOLDOWN = 45
STALE = 360


def valid_chain(graph):
    sessions = {row["application_name"]: row for row in graph}
    checkout, migration, reader = (sessions["forklab-" + name] for name in
                                    ("checkout", "migration", "reader"))
    return (
        len({row["pid"] for row in graph}) == 3
        and all(row["relation"] == "orders" and row["locktype"] == "relation" for row in graph)
        and checkout["mode"] == "RowShareLock" and checkout["granted"] and not checkout["blockers"]
        and migration["mode"] == "AccessExclusiveLock" and not migration["granted"]
        and migration["blockers"] == [checkout["pid"]]
        and reader["mode"] == "AccessShareLock" and not reader["granted"]
        and reader["blockers"] == [migration["pid"]]
    )


def verified(report):
    """Publish only complete, consistent observations from all five branches."""
    try:
        disk, guard, normal = report["branches"]
        kill, cancel = report["stage2_branches"]
        a, b = normal["source_graph"], normal["outage_graph"]
        return (
            [v["name"] for v in (disk, guard, normal, kill, cancel)] ==
            ["disk-only", "guarded", "ordinary", "terminate-checkout", "cancel-migration"]
            and disk["point_id"] == guard["point_id"] == normal["point_id"]
            and kill["point_id"] == cancel["point_id"] != normal["point_id"]
            and len({v["fork_id"] for v in (disk, guard, normal, kill, cancel)}) == 5
            and len(a) == 1 and a[0]["granted"] and len(b) == 3 and a[0] in b and valid_chain(b)
            and disk["source_graph"] == guard["source_graph"] == a
            and disk["fork_graph"] == [] and guard["fork_graph"] == normal["fork_graph"] == a
            and [v["lock_graph_preserved"] for v in (disk, guard, normal, kill, cancel)] ==
            [False, True, True, True, True]
            and all(v["source_graph"] == v["fork_graph"] == b for v in (kill, cancel))
            and [v["result"]["column_present"] for v in (disk, guard, normal)] == [True, False, False]
            and all(v["result"]["blocked_sessions"] == 0 for v in (disk, guard))
            and disk["result"]["status"] == "APPLIED" and disk["result"]["reader"] == "OK"
            and guard["result"]["status"] == "DEFERRED" and guard["result"]["reader"] == "OK"
            and guard["result"]["sqlstate"] == "55P03"
            and normal["result"]["status"] == "BLOCKED" and normal["result"]["reader_resumed"]
            and normal["result"]["sqlstate"] == "57014"
            and normal["result"]["blocked_sessions"] == 2 and normal["result"]["reader"] == "BLOCKED"
            and all(v["result"]["status"] == "RECOVERED" and v["result"]["blocked_sessions"] == 0
                    for v in (kill, cancel))
            and [v["result"]["checkout_status"] for v in (kill, cancel)] == ["aborted", "preserved"]
        )
    except (TypeError, KeyError, ValueError, IndexError):
        return False


class Coordinator:
    def __init__(self, path, origin, token):
        self.path, self.origin, self.token = path, origin, token
        self.latest = json.loads(path.read_text()) if path.exists() else None
        self.run = None
        self.issue = None
        self.last_seen = 0
        self.cooldown = self.latest["finished"] + COOLDOWN if self.latest else 0
        self.listeners = set()

    def notify(self):
        for wake in self.listeners:
            wake.set()

    def state(self):
        now = time.time()
        if self.run and now - self.run["started"] > STALE:
            self.run = None
            self.issue = "Worker timed out. The last verified result is still available."
            self.last_seen = 0
            self.notify()
        return dict(now=now, online=now-self.last_seen<12, availableAt=self.cooldown,
                    run=self.run, latest=self.latest, issue=self.issue)

    async def current(self, request):
        return web.json_response(self.state())

    async def start(self, request):
        if request.headers.get("Origin") != self.origin or request.headers.get("X-ForkLab") != "run":
            raise web.HTTPForbidden()
        if request.can_read_body or request.query_string:
            raise web.HTTPBadRequest()
        state = self.state()
        if self.run:
            return web.json_response(state, status=409)
        if not state["online"]:
            return web.json_response(state, status=503)
        if state["now"] < self.cooldown:
            return web.json_response(state, status=429)
        self.issue = None
        self.run = dict(id=secrets.token_hex(6), started=state["now"], events=[], claimed=False)
        self.notify()
        return web.json_response(self.state(), status=202)

    async def worker(self, request):
        if not secrets.compare_digest(request.headers.get("Authorization", ""), "Bearer "+self.token):
            raise web.HTTPForbidden()
        msg = await request.json()
        state = self.state()
        self.last_seen = state["now"]
        if not state["online"]:
            self.notify()
        if msg.get("ready"):
            if self.run and not self.run["claimed"]:
                self.run["claimed"] = True
                self.notify()
                return web.json_response({"id": self.run["id"]})
            return web.json_response({})
        if not self.run or msg.get("id") != self.run["id"]:
            return web.json_response({})
        if msg["events"] != self.run["events"]:
            self.run["events"] = msg["events"]
            self.notify()
        if "clean" in msg:
            self.cooldown = time.time() + COOLDOWN
            if msg["clean"] and verified(msg.get("report")):
                latest = dict(**self.run, finished=time.time(), report=msg["report"])
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(latest))
                tmp.replace(self.path)
                self.latest = latest
            else:
                self.issue = "The run could not be verified. Showing the previous result."
                if not msg["clean"]:
                    self.last_seen = 0
                    self.issue = "Cleanup is pending. New runs are paused."
            self.run = None
            self.notify()
        return web.json_response({})

    async def stream(self, request):
        if len(self.listeners) >= 128:
            raise web.HTTPServiceUnavailable()
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream",
                                               "Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        await response.prepare(request)
        wake = asyncio.Event()
        self.listeners.add(wake)
        try:
            while True:
                wake.clear()
                frame = "data: " + json.dumps(self.state(), separators=(",", ":")) + "\n\n"
                await asyncio.wait_for(response.write(frame.encode()), 8)
                try:
                    await asyncio.wait_for(wake.wait(), 10)
                except asyncio.TimeoutError:
                    pass
        except (ConnectionError, asyncio.TimeoutError):
            pass
        finally:
            self.listeners.discard(wake)
        return response

    def apps(self):
        public = web.Application(client_max_size=1024)
        public.add_routes([web.get("/api/state", self.current), web.get("/api/events", self.stream),
                           web.post("/api/run", self.start)])
        private = web.Application(client_max_size=128*1024)
        private.add_routes([web.post("/worker", self.worker)])
        return public, private


async def serve():
    token = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "worker").read_text().strip()
    if not token:
        raise RuntimeError("Missing worker secret")
    coordinator = Coordinator(Path("latest.json"), os.environ["PUBLIC_ORIGIN"], token)
    for app, port in zip(coordinator.apps(), (9876, 9877)):
        runner = web.AppRunner(app, access_log=None, handler_cancellation=True)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(serve())
