# ForkLab live dashboard

The dashboard runs the fixed PostgreSQL workload in [bin/forklab](../bin/forklab). All visitors share one run. A browser can leave, reload or join a run without affecting the worker. The last verified JSON is available during subsequent runs.

## How a run works

1. Nginx serves the files in `public/` over HTTPS. Only `GET /api/state`, `GET /api/events` (server-sent events) and `POST /api/run` reach the public coordinator.
2. The start request has an empty body, the configured origin and an `X-ForkLab: run` header. The Python coordinator accepts one run at a time. Nginx limits starts per IP. A 45-second shared cooldown follows each attempt.
3. A worker in the Virtax guest polls the host's loopback listener through QEMU user networking. Its only action is to run the preconfigured Ruby experiment. It accepts no commands, SQL, disk IDs or environment values from the browser.
4. The Ruby callback sends measured observations over a dedicated file descriptor. The worker forwards the accumulated events. Raw stdout, stderr and the Virtax credential stay inside the guest.
5. The ordinary branch can take 60 seconds to time out. Both recovery strategies run independently of that timeout. The dashboard can show their results while the original migration is still waiting.
6. The worker runs cleanup even after a failure. The coordinator compares the graphs and outcomes before atomically replacing the saved report. If cleanup fails, the worker retries on restart before accepting another run.

## Deployment layout

The example service units target a Linux host with a QEMU guest. Both use a dedicated unprivileged `forklab` account with state in `/var/lib/forklab`. Install the source files as root in `/opt/forklab` with read access for the services. Use separate state directories from manual CLI runs. The guest must already have a working Virtax cluster, reusable point and network as described in the [project README](../README.md).

### Host

- Install Nginx with SSL, connection and request limiting modules, plus Python 3.10 or later. Create a virtual environment at `/opt/forklab-venv` and install `web/requirements.txt` there.
- Install `web/server.py` and `web/public/`. Configure `PUBLIC_ORIGIN=https://YOUR_IP` in `/etc/forklab/web.env` without a trailing slash. The sample Nginx config uses an IPv4 address. Replace every PUBLIC_IP placeholder in the file.
- Generate a random shared secret with `openssl rand -hex 32`. Put the same value in `/etc/forklab/worker.key` on both machines using a private transfer. Keep both files root-only. systemd delivers each service its own copy.
- For an IP certificate, serve the HTTP challenge directory from `/var/www/html` first. Use [Certbot with the shortlived profile](https://letsencrypt.org/2026/03/11/shorter-certs-certbot) and certificate name `forklab-demo`. The timer assumes Certbot is installed in the host virtual environment. Check renewal with `certbot renew --cert-name forklab-demo --dry-run`.
- Install `deploy/nginx.conf` with the correct address as the default virtual host on a dedicated machine. Check for conflicts first. Use `nginx -t` before reloading. Only ports 80 and 443 are needed for the dashboard. Both coordinator sockets bind to 127.0.0.1. Never route the worker listener through the public proxy.
- Copy `deploy/forklab-web.service`, `deploy/forklab-cert.service` and `deploy/forklab-cert.timer` into `/etc/systemd/system/`. Run `systemctl daemon-reload` then `systemctl enable --now forklab-web.service forklab-cert.timer`.

### Guest

- Install Ruby 3.2+, Python 3.10+, the matching `vx` binary in `/opt/forklab/bin/`, `bin/forklab`, `web/worker.py` and `web/run.rb`. The guest needs no additional Python packages.
- Copy the two ID files `golden-point-id` and `golden-net-id` into the guest's `/var/lib/forklab`. Set `VIRTAX_API` to the guest's control plane address and `COORDINATOR=http://10.0.2.2:9877` in `/etc/forklab/worker.env`. This address assumes a private QEMU user network with the host at 10.0.2.2. Use a private, authenticated transport if splitting the services across physical hosts.
- Set the `LoadCredential=virtax` source path in `deploy/forklab-worker.service` to the existing API key file. Install that unit in `/etc/systemd/system/`, reload systemd and enable it with `systemctl enable --now forklab-worker.service`. The worker runs a single fixed experiment at a time under a file lock.
- Keep the outer VM running during judging. Its lifecycle is managed independently from these services.

## Operations

Check coordinator health with `curl -fsS https://YOUR_IP/api/state`. The response contains the worker's online status, active run, cooldown timestamp and latest verified report. A newly deployed coordinator has no report until the first successful run. Check `journalctl -u forklab-web` on the host and `journalctl -u forklab-worker` in the guest if a run fails.

To pause new experiments, wait for the run and cleanup to finish, then stop the guest worker. The hosted report stays available. To resume, start the worker. The service retries cleanup of its own manifest on startup. If a VM command times out during resource creation, compare the cluster inventory with the worker manifest before manually intervening. Preserve the golden point, network and machine.

## Tests

From the repository root in an isolated Python environment:

```sh
python3 -m pip install -r web/requirements.txt
PYTHONPATH=web python3 -m unittest discover -s web/tests -v
ruby -c bin/forklab
ruby -c web/run.rb
node --check web/public/app.js
```

The coordinator tests use the committed report and temporary state. They do not create VMs. For a live check, start an experiment from a browser, join from a second tab, compare the run IDs, inspect the graph and download the JSON after cleanup. Verify that only the starting inventory remains in the cluster.
