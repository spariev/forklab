"""Private VM worker. Pull a single fixed task, never accept a command or URL."""
import fcntl
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
CREDENTIALS = Path(os.environ["CREDENTIALS_DIRECTORY"])
TOKEN = (CREDENTIALS / "worker").read_text().strip()
KEY = (CREDENTIALS / "virtax").read_text().strip()
HOME = Path(os.environ["HOME"])
ENV = {key: os.environ[key] for key in ("HOME", "PATH", "VIRTAX_API")}
ENV.update(VIRTAX_API_KEY=KEY, LANG="C.UTF-8")
HOST = os.environ["COORDINATOR"]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def send(data):
    request = urllib.request.Request(HOST + "/worker", json.dumps(data).encode(), {
        "Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
    with opener.open(request, timeout=4) as response:
        return json.load(response)


def command(args, seconds, events=None):
    """Bound even stuck vx subprocesses. No web input enters argv or the environment."""
    env = ENV.copy()
    descriptors = ()
    if events is not None:
        reader, writer = os.pipe()
        env["EVENT_FD"] = str(writer)
        descriptors = (writer,)
    try:
        proc = subprocess.Popen(["/usr/bin/ruby", *args], env=env, pass_fds=descriptors,
                                start_new_session=True, stdin=subprocess.DEVNULL)
    finally:
        if descriptors:
            os.close(writer)
    if events is not None:
        def drain():
            with os.fdopen(reader) as pipe:
                for line in pipe:
                    events.put(json.loads(line))
        thread = threading.Thread(target=drain, daemon=True)
        thread.start()
    try:
        return proc.wait(timeout=seconds) == 0
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        print("ForkLab command timed out", flush=True)
        return False
    finally:
        if events is not None:
            thread.join(2)


def cleanup():
    for delay in (0, 3):
        time.sleep(delay)
        if command([ROOT / "bin/forklab", "cleanup"], 60):
            manifest = json.loads((HOME / ".forklab/manifest.json").read_text())
            if not manifest["resources"]:
                return True
    return False


def execute(events):
    report = None
    path = HOME / "results/report.json"
    try:
        path.unlink(missing_ok=True)
        if command([ROOT / "web/run.rb"], 200, events):
            report = json.loads(path.read_text())
    finally:
        events.put(("cleanup", {}))
        clean = cleanup()
        events.put(("finished", {"clean": clean, "report": report if clean else None}))


def perform(run_id):
    events = queue.Queue()
    thread = threading.Thread(target=execute, args=(events,), daemon=True)
    thread.start()
    history = []
    start = time.monotonic()
    while True:
        try:
            kind, data = events.get(timeout=3)
        except queue.Empty:
            if not thread.is_alive() and events.empty():
                raise RuntimeError("Experiment thread stopped")
        else:
            if kind == "finished":
                break
            history.append(dict(kind=kind, elapsed=round(time.monotonic() - start, 2), data=data))
        try:
            send(dict(id=run_id, events=history))
        except OSError:
            pass  # The next update carries all observations, even after a network hiccup.
    for _ in range(6):
        try:
            send(dict(id=run_id, events=history, **data))
            break
        except OSError:
            time.sleep(2)
    if not data["clean"]:
        raise RuntimeError("Cleanup incomplete, withholding worker until cleanup succeeds")


def main():
    os.chdir(HOME)
    with open("worker.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name, prefix in [("golden-point-id", "pnt_"), ("golden-net-id", "net_")]:
            if not Path(name).read_text().strip().startswith(prefix):
                raise RuntimeError("Missing golden image configuration")
        if not cleanup():
            raise RuntimeError("Unresolved resources, refusing to start")
        while True:
            try:
                job = send({"ready": True})
            except OSError:
                time.sleep(4)
                continue
            if job.get("id"):
                perform(job["id"])
            else:
                time.sleep(1.5)


if __name__ == "__main__":
    main()
