"""Coordinator contract tests. No network outside the test listeners, no vx."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from aiohttp.test_utils import TestClient, TestServer

from server import Coordinator, STALE, verified

REPORT = json.loads((Path(__file__).resolve().parents[2] / "results/report.json").read_text())
ORIGIN = "https://demo.example"
HEADERS = {"Origin": ORIGIN, "X-ForkLab": "run"}


class Dashboard(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "latest.json"
        self.coordinator = Coordinator(self.path, ORIGIN, "internal")
        self.public, self.private = [TestClient(TestServer(app)) for app in self.coordinator.apps()]
        for client in (self.public, self.private):
            await client.start_server()
            self.addAsyncCleanup(client.close)

    async def worker(self, **data):
        response = await self.private.post("/worker", headers={"Authorization": "Bearer internal"}, json=data)
        self.assertEqual(response.status, 200)
        return await response.json()

    async def start(self):
        return await self.public.post("/api/run", headers=HEADERS)

    async def claim(self):
        await self.worker(ready=True)
        response = await self.start()
        self.assertEqual(response.status, 202)
        state = await response.json()
        job = await self.worker(ready=True)
        self.assertEqual(job["id"], state["run"]["id"])
        return job["id"]

    async def test_boundary(self):
        self.assertEqual((await self.public.post("/worker")).status, 404)
        self.assertEqual((await self.private.post("/worker", json={})).status, 403)
        self.assertEqual((await self.public.post("/api/run")).status, 403)
        self.assertEqual((await self.public.post("/api/run", headers=dict(HEADERS, Origin="null"))).status, 403)
        self.assertEqual((await self.public.post("/api/run", headers=HEADERS, json={"sql": "test"})).status, 400)
        self.assertEqual((await self.public.post("/api/run?input=foo", headers=HEADERS)).status, 400)
        self.assertEqual((await self.start()).status, 503)

    async def test_shared_queue_sse_download_and_restart(self):
        run = await self.claim()
        self.assertEqual((await self.start()).status, 409)
        self.assertEqual(await self.worker(ready=True), {})
        feed = await self.public.get("/api/events")
        self.assertEqual(json.loads((await feed.content.readline())[6:])["run"]["id"], run)
        await feed.content.readline()
        await self.worker(id=run, events=[{"kind": "observing"}])
        state = json.loads((await feed.content.readline())[6:])
        self.assertEqual(state["run"]["events"][0]["kind"], "observing")
        feed.close()
        await self.worker(id=run, events=[], report=REPORT, clean=True)
        self.assertEqual((await self.start()).status, 429)
        self.assertEqual(Coordinator(self.path, ORIGIN, "internal").latest["report"], REPORT)

    async def test_cleanup_failure_retains_last_verified_report(self):
        run = await self.claim()
        await self.worker(id=run, events=[], report=REPORT, clean=True)
        self.coordinator.cooldown = 0
        other = await self.claim()
        await self.worker(id=other, events=[], report=REPORT, clean=False)
        self.assertEqual(self.coordinator.state()["latest"]["id"], run)
        self.assertFalse(self.coordinator.state()["online"])
        self.assertIsNotNone(self.coordinator.issue)

    async def test_lost_worker_and_late_result(self):
        run = await self.claim()
        self.coordinator.run["started"] -= STALE + 1
        self.assertIsNone(self.coordinator.state()["run"])
        await self.worker(id=run, events=[], report=REPORT, clean=True)
        self.assertIsNone(self.coordinator.latest)

    def test_graph_changes_and_failed_interventions_rejected(self):
        self.assertTrue(verified(REPORT))
        self.assertFalse(verified(None))
        report = copy.deepcopy(REPORT)
        report["branches"][1]["fork_graph"] = []
        self.assertFalse(verified(report))
        report = copy.deepcopy(REPORT)
        report["stage2_branches"][1]["result"]["checkout_status"] = "aborted"
        self.assertFalse(verified(report))
        report = copy.deepcopy(REPORT)
        for row in report["stage2_branches"]:
            row["source_graph"][-1]["blockers"] = []
            row["fork_graph"][-1]["blockers"] = []
        report["branches"][2]["outage_graph"][-1]["blockers"] = []
        self.assertFalse(verified(report))
