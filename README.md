# ForkLab

**Your migration passed CI. It passed staging. It passed against a copy of production data. It still caused an outage. ForkLab lets you discover that before deploying.**

ForkLab tests database migrations against a **live** application state using [Virtax](https://virtax.dev) memory-level VM forks — not disk-level restores.

## The Problem

Disk-level database branching (Neon, FN2, ZFS snapshots, pg_basebackup) captures data at rest. They cannot capture:

- In-flight transactions and their locks
- Lock wait queues
- The postmaster's shared memory state
- Warm buffer caches

A migration that takes 0.29ms against a restored backup can block every request on a live database because of lock contention from an open transaction. Disk-level tools miss this entirely.

## What Is New (Built During the Hackathon)

Everything in this repository was built during the Virtax Holiday Hackathon (Dec 21 – Jan 2):

- **Virtax CLI wrapper** (`bin/forklab`) — Ruby wrapper around `vx` for capture, fork, exec, and cleanup operations
- **Lock contention generator** — deterministic creation of row-level lock contention using detached (`setsid`) background transactions
- **Three-branch experiment engine** — disk-only cold boot vs. memory fork with ordinary migration vs. memory fork with guarded migration (`LOCK TABLE NOWAIT`)
- **Stage 2 recovery engine** — captures a second point mid-outage and tests recovery strategies (terminate checkout, cancel migration) on independent forks
- **HTML report generator** — visual comparison dashboard generated from experiment results
- **Golden image pattern** — pre-captured Virtax point with PostgreSQL + test data for fast experiment startup
- **Crash-safe resource manifest** — tracks all Virtax resources for reliable cleanup even if the process is killed

## Smoke Test Results

Tested on two environments:

| | GCP (nested KVM) | OneProvider (bare metal + VM) |
|---|---|---|
| Virtax version | 0.1.22 | 0.1.25 |
| Disk-only | APPLIED (18.7ms) | APPLIED (17.9ms) |
| Ordinary | BLOCKED (10s) | BLOCKED (10s) |
| Guarded | DEFERRED (20.7ms) | DEFERRED (22.0ms) |
| Lock graph preserved | Yes | Yes |
| Backend PIDs preserved | Yes | Yes (69, 73, 79) |

### Stage 2 Recovery Results

| Strategy | Recovery Time | Checkout | Blocked After |
|---|---|---|---|
| Terminate checkout | 2,183ms | Aborted | 0 |
| Cancel migration | 2,182ms | **Preserved** | 0 |

## How It Works

```
1. Fork from golden image (pre-loaded PostgreSQL + 10k rows)
2. Create lock contention (detached checkout transaction + blocking ALTER TABLE)
3. Capture Virtax point mid-contention
4. Stage 1 — Fork three ways from the same point:
   ┌─────────────────┐  ┌──────────────────┐  ┌──────────────────┐
   │ Disk-only       │  │ Ordinary         │  │ Guarded          │
   │ (cold boot from │  │ (memory fork +   │  │ (memory fork +   │
   │  disk copy, no  │  │  ALTER TABLE)    │  │  LOCK NOWAIT)    │
   │  memory state)  │  │                  │  │                  │
   ├─────────────────┤  ├──────────────────┤  ├──────────────────┤
   │ Migration:      │  │ Migration:       │  │ Migration:       │
   │ APPLIED (18ms)  │  │ BLOCKED (10s)    │  │ DEFERRED (22ms)  │
   │ No lock queue   │  │ Lock queue forms │  │ No lock queue    │
   │ Checkout: gone  │  │ Checkout: alive  │  │ Checkout: alive  │
   └─────────────────┘  └──────────────────┘  └──────────────────┘
5. Stage 2 — Capture second point mid-outage, fork recovery strategies:
   ┌──────────────────────┐  ┌──────────────────────┐
   │ Terminate checkout   │  │ Cancel migration     │
   │ Recovery: 2,183ms    │  │ Recovery: 2,182ms    │
   │ Checkout: aborted    │  │ Checkout: preserved  │
   │ Blocked after: 0     │  │ Blocked after: 0     │
   └──────────────────────┘  └──────────────────────┘
```

The memory fork preserves the exact lock graph — same backend PIDs, same lock modes, same granted/ungranted states. The disk-only cold boot does not.

## Usage

```bash
# Set Virtax API credentials
export VIRTAX_API="10.0.2.15"
export VIRTAX_API_KEY="your-api-key"

# Run the full experiment (Stage 1 + Stage 2)
bin/forklab demo

# Run Stage 1 only (faster)
bin/forklab demo --stage1

# Regenerate HTML report from last results
bin/forklab report

# Clean up all Virtax resources
bin/forklab cleanup
```

## Requirements

- Ruby 3.2+
- `vx` CLI installed and authenticated
- A running Virtax cluster (single node is fine)
- Tested with Virtax 0.1.22 and 0.1.25
- Tested on GCP nested KVM and bare metal with QEMU/KVM guest VM

## Example Output

```
=== ForkLab: Migration safety experiment ===

[1/6] Setting up from golden image...
  Golden point: pnt_2e06d454811dfedf2dac
  Source machine: mch_66922eef0087ff9e2773 (from golden)
  PostgreSQL ready (pre-loaded)

[2/6] Creating lock contention...
  Ungranted locks: 1
  Sessions waiting: 1

[3/6] Capturing point mid-contention...
  Point: pnt_de903a5ff4a2a3f468ac (ready)

[4/6] Stage 1: Predict the outage...
  Branch: disk-only restore...
    Checkout transactions: 0 (expected: 0)
    Migration: APPLIED in 17.9ms
  Branch: ordinary (memory fork)...
    PIDs: 69,73,79 | Ungranted locks: 1
    Migration: BLOCKED (timeout 10050.3ms)
    Blocked sessions: 1
  Branch: guarded (memory fork)...
    PIDs: 69,73,79 | Ungranted locks: 1
    Migration: DEFERRED after 22.0ms
    Blocked sessions: 1

[5/6] Stage 2: Recovery strategies...
  Recovery point: pnt_10978cab305d932ebf57
  Recovery: terminate-checkout...
    Recovery: 2183.2ms | Blocked: 0 | Checkout: aborted
  Recovery: cancel-migration...
    Recovery: 2182.3ms | Blocked: 0 | Checkout: preserved

[6/6] Generating report...
  JSON: results/report.json
  HTML: results/report.html

=== Summary ===

  disk-only       APPLIED    (17.9ms) — 0 blocked
  ordinary        BLOCKED    (10050.3ms) — 1 blocked
  guarded         DEFERRED   (22.0ms) — 1 blocked

  Stage 2 — Recovery:
  terminate-checkout   RECOVERED       2183.2ms — checkout aborted
  cancel-migration     RECOVERED       2182.3ms — checkout preserved

  Verdict: UNSAFE — disk-only missed it, memory fork caught it, guarded deferred safely.
```

## Project Structure

```
forklab/
├── bin/
│   └── forklab          # Single-file experiment runner (~500 lines)
├── results/
│   ├── report.json      # Last experiment results (JSON)
│   └── report.html      # Last experiment report (HTML dashboard)
├── docs-architecture.md # Full technical architecture document
├── LICENSE              # MIT
└── README.md           # This file
```

## Built For

[Virtax Holiday Hackathon](https://virtax.dev/hackathon) — December 2026
