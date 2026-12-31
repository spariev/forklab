# ForkLab

**Your migration passed CI. It passed staging. It passed against a copy of production data. It still caused an outage. ForkLab lets you discover that before deploying.**

ForkLab tests database migrations against a **live** PostgreSQL state using [Virtax](https://virtax.dev) memory-level VM forks — not disk-level restores.

**[Run the live experiment](https://163.172.104.190/)** · No installation required. Allow about 70 seconds. Select Point A or Point B, inspect the sessions and download the measured results. If a run is in progress, you can follow it or inspect the last verified report.

## The Problem

Disk-level database branching (Neon, FN2, ZFS snapshots, pg_basebackup) captures data at rest. A disk restore can reproduce lock contention if you recreate the workload — but it loses the *particular* in-flight transaction and lock queue present at capture time.

A migration that applies instantly against a restored backup can block every request on a live database because of lock contention from an open transaction. Disk-level tools structurally cannot capture this state.

## What Is New (Built During the Hackathon)

Everything in this repository was built during the Virtax Holiday Hackathon (Dec 21 – Jan 2):

- **Virtax CLI wrapper** (`bin/forklab`) — Ruby wrapper around `vx` for capture, fork, exec, and cleanup operations
- **Deterministic lock contention generator** — detached (`setsid`) background transactions with `application_name` tracking
- **Three-branch experiment engine** — disk-only cold boot vs. memory fork with ordinary migration vs. memory fork with guarded migration (`LOCK TABLE NOWAIT`)
- **Stage 2 recovery engine** — captures a second point mid-outage and tests recovery strategies on independent forks
- **Lock graph verification** — captures and compares `pg_locks` + `pg_blocking_pids()` graphs between source and forks, rather than asserting preservation
- **SQLSTATE error classification** — distinguishes lock errors (`55P03`), timeouts (`57014`), SQL failures, and infrastructure errors
- **HTML report generator** — visual comparison dashboard with SQLSTATE classification, source-vs-fork lock graph verdicts, and the verified blocking chain (pg_blocking_pids()) during the outage
- **Golden image pattern** — pre-captured Virtax point with PostgreSQL + test data for fast experiment startup
- **Resource manifest with failure tracking** — tracks all Virtax resources, retains failures, exits non-zero on incomplete cleanup
- **[Live dashboard](web/README.md)** — streams the Ruby runner's observations to all viewers, compares the lock graphs, and publishes a new result only after verification and cleanup

## How It Works

```
1. Fork from golden image (pre-loaded PostgreSQL + 10k rows)
2. Start checkout transaction (holds row lock on orders)
3. Capture Point A — checkout holding lock, NO migration queued yet
4. Stage 1 — Fork three ways from Point A:
   ┌─────────────────┐  ┌──────────────────┐  ┌──────────────────┐
   │ Disk-only       │  │ Ordinary         │  │ Guarded          │
   │ (cold boot from │  │ (memory fork +   │  │ (memory fork +   │
   │  disk copy, no  │  │  ALTER TABLE +   │  │  LOCK NOWAIT +   │
   │  memory state)  │  │  reader query)   │  │  reader query)   │
   ├─────────────────┤  ├──────────────────┤  ├──────────────────┤
   │ Checkout: GONE  │  │ Checkout: ALIVE  │  │ Checkout: ALIVE  │
   │ (crash recovery)│  │ (PID preserved)  │  │ (PID preserved)  │
   │ Migration:      │  │ Migration:       │  │ Migration:       │
   │ APPLIED         │  │ BLOCKED          │  │ DEFERRED         │
   │ Reader: OK      │  │ Reader: BLOCKED  │  │ Reader: OK       │
   │ Lock graph:     │  │ Lock graph:      │  │ Lock graph:      │
   │   LOST          │  │   PRESERVED      │  │   PRESERVED      │
   └─────────────────┘  └──────────────────┘  └──────────────────┘
5. Stage 2 — On the blocked ordinary branch, capture Point B mid-outage.
   Fork recovery strategies:
   ┌──────────────────────┐  ┌──────────────────────┐
   │ Terminate checkout   │  │ Cancel migration     │
   │ Recovery: ~200ms     │  │ Recovery: ~123ms     │
   │ Checkout: aborted    │  │ Checkout: preserved  │
   │ Blocked after: 0     │  │ Blocked after: 0     │
   └──────────────────────┘  └──────────────────────┘
```

The memory fork preserves the lock graph — verified by comparing `pg_locks` entries and `pg_blocking_pids()` relationships between source and fork. The disk-only cold boot loses it during crash recovery.

## Test Results

Tested on two environments with Virtax 0.1.25:

| Branch | GCP (nested KVM) | OneProvider (bare metal + VM) |
|---|---|---|
| Disk-only | APPLIED, lock graph lost | APPLIED (36.1ms), reader OK, lock graph lost |
| Ordinary | BLOCKED, lock graph preserved | BLOCKED (60.2s, SQLSTATE 57014), lock graph preserved, reader blocked, 2 waiting sessions |
| Guarded | DEFERRED, lock graph preserved | DEFERRED (25.9ms, SQLSTATE 55P03), reader OK, lock graph preserved |
| Terminate checkout | RECOVERED | RECOVERED (200.5ms), checkout aborted |
| Cancel migration | RECOVERED | RECOVERED (123.4ms), checkout preserved |

All durations are **end-to-end latency** (include Virtax CLI overhead, guest process startup, and PostgreSQL connection establishment). Recovery times are measured by polling for actual recovery (blocked sessions → 0), not fixed sleeps.

## Usage

### Prerequisites

- Ruby 3.2+
- `vx` CLI installed and authenticated against a running Virtax cluster
- Virtax 0.1.25 (tested); single-node cluster is sufficient

### Golden Image Setup (optional, for faster experiments)

The golden image is a pre-captured Virtax point with PostgreSQL and test data already loaded. To create one:

```bash
# Boot a PostgreSQL VM, set up testdb + orders table + 10k rows, then:
vx machine capture <machine-id> --name golden-image --json | jq -r .id > ~/golden-point-id
vx network list --json | jq -r '.[0].id' > ~/golden-net-id
```

If `~/golden-point-id` doesn't exist, ForkLab falls back to building from scratch (slower but works).

### Running the Experiment

```bash
export VIRTAX_API="10.0.2.15"        # Your Virtax control plane API
export VIRTAX_API_KEY="your-api-key"  # From .virtax-state/api-key

# Full experiment (Stage 1 + Stage 2)
bin/forklab demo

# Stage 1 only (faster)
bin/forklab demo --stage1

# Regenerate HTML report from last results
bin/forklab report

# Clean up all tracked Virtax resources
bin/forklab cleanup
```

## Example Output

```
Capturing Point A on mch_a1d060971c241952a38c
Running disk-only
Running guarded
Running ordinary
Capturing Point B on mch_90b454fd44205961203e
Running terminate-checkout
Running cancel-migration

disk-only — APPLIED
  End-to-end latency 36.1 ms
guarded — DEFERRED
  End-to-end latency 25.9 ms
ordinary — BLOCKED
  End-to-end latency 60221.8 ms
terminate-checkout — RECOVERED
  Recovery 200.5 ms
cancel-migration — RECOVERED
  Recovery 123.4 ms

UNSAFE — the queued migration blocked an unrelated read.
Disk-only restore missed the outage. NOWAIT deferred and the read succeeded.

Reports saved to results/report.json and results/report.html
```

## Project Structure

```
forklab/
├── bin/
│   └── forklab              # Single-file experiment runner (~600 lines)
├── web/                    # Live dashboard, coordinator, worker and service files
├── results/
│   ├── report.json          # Last experiment results (JSON with lock graphs)
│   └── report.html          # Last experiment report (HTML dashboard)
├── docs-architecture.md     # Full technical architecture document
├── docs-demo-script.md      # 3-minute demo video script
├── LICENSE                  # MIT
└── README.md                # This file
```

## Scope

ForkLab is a **controlled PostgreSQL migration experiment** with a built-in workload and migration. It demonstrates that memory-level VM forks preserve live transaction state that disk-level restores lose. It does not yet accept arbitrary user migrations or connect to arbitrary applications — that's the roadmap.

The committed report, video and live dashboard come from separate runs. Each uses its own timings and VM identifiers. The test compares lock state and reader outcomes. Single-run timings do not establish which recovery strategy is faster.

## Built For

[Virtax Holiday Hackathon](https://virtax.dev/hackathon) — December 2026
