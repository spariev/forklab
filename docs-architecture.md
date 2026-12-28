# ForkLab — Technical Architecture

> **Status: original design proposal.** This document describes the full envisioned
> architecture, including planned features not yet implemented (Rails gem interface,
> arbitrary user migrations, failed-request metrics, percentile latency, additional
> recovery branches). The **README defines the implemented scope** for the hackathon
> submission: a single-file Ruby runner (`bin/forklab`) executing a controlled
> PostgreSQL lock-contention experiment with Stage 1 (migration safety) and Stage 2
> (recovery) branches.

> "Your migration passed CI. It passed staging. It passed against a copy of production data. It still caused an outage. ForkLab lets you discover that before deploying."

---

## 1. System Overview

ForkLab is a Rails gem + host orchestrator that uses Virtax memory-level VM forks to test database migrations against a **live** application state — not a disk-level restore.

### Core insight

Disk-level database branching (Neon, FN2, ZFS snapshots) captures data at rest. They cannot capture:
- In-flight transactions and their locks
- Lock wait queues
- The postmaster's shared memory state
- Warm buffer caches

Virtax memory-level forks capture all of this because they snapshot the entire machine — memory, disk, CPU state — at one instant.

### Two-stage experiment

```
Stage 1: PREDICT                          Stage 2: RECOVER
─────────────────                         ─────────────────
Running Rails+PG              Outage happening
      │                            │
      ▼                            ▼
  [Point A]                    [Point B]
      │                            │
 ┌────┼────┐                  ┌────┼────┐
 ▼    ▼    ▼                  ▼    ▼    ▼
Disk  Mgln Guarded          Term  Cancel Wait
only  rate  migration       checkout mig.  checkout
 │    │    │                  │    │    │
 Pass Block Pass              Abort Preserve Extend
                              │    │    │
                              └────┼────┘
                                   ▼
                            Recovery report
```

---

## 2. Components

### 2.1 Host-side orchestrator (Ruby)

Runs on the Virtax host. Talks to the Virtax API.

```
forklab-orchestrator/
├── lib/
│   ├── forklab/
│   │   ├── virtax_client.rb      # Virtax API wrapper (capture, fork, cleanup)
│   │   ├── experiment.rb          # Experiment definition DSL
│   │   ├── branch.rb              # A single fork branch
│   │   ├── metrics_collector.rb   # Collects lock waits, latency, failures
│   │   ├── guest_agent_client.rb  # Talks to guest agent inside each fork
│   │   └── dashboard.rb           # Sinatra app for results visualization
│   └── forklab.rb
├── config/
│   └── forklab.yml               # Virtax API endpoint, credentials
└── bin/
    └── forklab                    # CLI entry point
```

### 2.2 Guest agent (runs inside each microVM)

Lightweight Ruby process inside the experimental VM. Reports metrics back to the orchestrator.

```
forklab-guest-agent/
├── lib/
│   ├── guest_agent/
│   │   ├── pg_metrics.rb          # Queries pg_stat_activity, pg_locks
│   │   ├── request_metrics.rb     # Tracks request latency, failures
│   │   ├── invariant_checker.rb   # Validates data invariants
│   │   └── reporter.rb            # HTTP client → orchestrator
│   └── guest_agent.rb
└── bin/
    └── guest-agent
```

### 2.3 Rails gem (developer-facing interface)

```ruby
# In a Rails app's Gemfile:
gem 'forklab'

# Usage:
bin/rails forklab:check db/migrate/20261226_add_fulfillment_note.rb

# Programmatic:
ForkLab.experiment "Adding fulfillment_note under load" do
  capture_when { active_transactions >= 5 }

  branch "disk-only restore" do
    restore_type :disk
    run_migration "20261226_add_fulfillment_note.rb"
  end

  branch "ordinary migration" do
    restore_type :memory
    run_migration "20261226_add_fulfillment_note.rb"
  end

  branch "guarded migration" do
    restore_type :memory
    run_migration "20261226_add_fulfillment_note.rb", lock_timeout: "5s"
  end

  measure :request_latency, :failed_requests, :lock_waits, :migration_duration
  assert "no lost orders" { orders_consistent? }
end
```

### 2.4 Experimental guest image

A pre-built Virtax disk image containing:
- Ubuntu 24.04 (or Alpine)
- Ruby 3.3 + Rails 8
- PostgreSQL 16
- Redis (optional, for Sidekiq)
- ForkLab guest agent
- Traffic generator (pgbench or custom Ruby script)
- A sample Rails app with an `orders` table

---

## 3. Virtax API operations used

| Operation | Virtax command | Purpose |
|---|---|---|
| Create network | `vx network create` | Isolated network for experiment |
| Create disk from image | `vx disk from-image` | Boot disk for guest VM |
| Create machine | `vx machine create` | Start the experimental VM |
| Execute in machine | `vx machine exec` | Run commands inside guest |
| Capture point | `vx machine capture` | Snapshot mid-flight |
| Wait for point | `vx point wait` | Wait until point is ready |
| Copy disk | `vx disk copy` | COW copy of boot disk for fork |
| Create fork | `vx machine create --point` | Fork from point |
| Remove machine | `vx machine remove` | Cleanup |
| Remove point | `vx point remove` | Cleanup |

---

## 4. Experiment lifecycle

```
1. SETUP
   ├── Create isolated network
   ├── Boot experimental VM from guest image
   ├── Wait for Rails + PG to be ready
   ├── Start traffic generator (synthetic load)
   └── Start guest agent (metrics reporting)

2. CAPTURE (Stage 1)
   ├── Wait for capture condition (e.g., active_transactions >= 5)
   ├── Open a long-running transaction (simulated checkout)
   ├── Capture Virtax point
   └── Record baseline metrics

3. FORK (Stage 1 branches)
   ├── Branch A: Disk-only restore
   │     ├── Create new disk from pg_basebackup
   │     ├── Boot new VM from that disk
   │     ├── Run migration → measure (expected: passes quickly)
   │     └── Cleanup
   ├── Branch B: Memory fork, ordinary migration
   │     ├── Copy boot disk from point
   │     ├── Fork from point
   │     ├── Run migration → measure (expected: blocks)
   │     └── Cleanup
   └── Branch C: Memory fork, guarded migration
         ├── Copy boot disk from point
         ├── Fork from point
         ├── Run migration with lock_timeout → measure (expected: passes)
         └── Cleanup

4. CAPTURE (Stage 2)
   ├── On Branch B (where outage is happening)
   ├── Capture second point while requests are blocked
   └── Record incident metrics

5. FORK (Stage 2 branches)
   ├── Branch D: Terminate blocking checkout
   ├── Branch E: Cancel migration
   ├── Branch F: Wait for checkout to complete
   └── Measure recovery time, failed requests, data impact for each

6. REPORT
   ├── Aggregate metrics from all branches
   ├── Generate comparison dashboard
   ├── Highlight: "disk-only restore missed the outage"
   └── Cleanup all resources
```

---

## 5. Metrics collected

### Per-branch metrics

| Metric | Source | What it tells you |
|---|---|---|
| Migration duration | Guest agent | How long the migration took |
| Lock waits | `pg_locks` (ungranted count) | Lock contention severity |
| Lock queue depth | `pg_stat_activity` (wait_event) | How many queries blocked |
| Request latency (p50, p99) | Guest agent / traffic gen | User-visible impact |
| Failed requests | Guest agent / traffic gen | Error rate during migration |
| Active connections | `pg_stat_activity` | Connection pool behavior |
| Data invariant checks | Guest agent | Correctness verification |

### Comparison metrics

| Comparison | What it proves |
|---|---|
| Disk-only vs memory fork | Disk-only misses the outage |
| Ordinary vs guarded migration | Guarded migration avoids the outage |
| Recovery strategy A vs B vs C | Which recovery is fastest/safest |

---

## 6. Dashboard design

Single-page Sinatra app showing:

```
┌─────────────────────────────────────────────────────────────┐
│ ForkLab — Experiment: Add fulfillment_note to orders        │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  Stage 1: Predict                                          │
│  ┌──────────────┬──────────────┬──────────────┐            │
│  │ Disk-only    │ Ordinary     │ Guarded      │            │
│  │ restore      │ migration    │ migration    │            │
│  ├──────────────┼──────────────┼──────────────┤            │
│  │ 0.29ms       │ BLOCKED      │ 1.2s         │            │
│  │ 0 blocked    │ 6 blocked    │ 0 blocked    │            │
│  │ 0 failed     │ 143 failed   │ 0 failed     │            │
│  │     ✓        │     ✗        │     ✓        │            │
│  └──────────────┴──────────────┴──────────────┘            │
│                                                             │
│  Stage 2: Recovery (from blocked state)                    │
│  ┌──────────────┬──────────────┬──────────────┐            │
│  │ Terminate    │ Cancel       │ Wait         │            │
│  │ checkout     │ migration    │ checkout     │            │
│  ├──────────────┼──────────────┼──────────────┤            │
│  │ 0.4s recover │ 1.1s recover │ 18.2s recover│            │
│  │ checkout     │ checkout     │ extended     │            │
│  │ aborted      │ preserved    │ outage       │            │
│  │ 7 failed     │ 2 failed     │ 43 failed    │            │
│  └──────────────┴──────────────┴──────────────┘            │
│                                                             │
│  Request latency during migration                          │
│  Disk-only:  ────────────────────────────  (flat)         │
│  Ordinary:   ────████████████────────────  (spike)         │
│  Guarded:    ────▂▃▂▂▃▂──────────────────  (minor blip)   │
│                                                             │
│  Lock queue depth                                          │
│  Ordinary:   ▁▂▃▄▅▆▇█▇▆▅▄▃▂▁  (builds up, drains)         │
│  Guarded:    ▁▂▃▂▁  (brief, resolves)                      │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

---

## 7. Demo video script (3 minutes)

| Time | Shot |
|---|---|
| 0:00–0:20 | "Your migration passed CI. It passed staging. It passed against a copy of production data." Show green CI checks. |
| 0:20–0:40 | "It still caused an outage." Cut to a Rails app with blocked requests, users seeing errors. |
| 0:40–1:00 | "ForkLab lets you discover that before deploying." Show terminal: `bin/rails forklab:check db/migrate/...` |
| 1:00–1:30 | Show the experiment running: VM boots, traffic flows, transaction opens, point captured, forks created. |
| 1:30–2:00 | Dashboard appears: disk-only restore passes (0.29ms), ordinary migration blocks (6 requests stuck), guarded migration passes. |
| 2:00–2:30 | Stage 2: "We captured the outage mid-flight and tested three recovery strategies." Show recovery comparison. |
| 2:30–3:00 | "Disk-level tools test against a corpse. ForkLab tests against a living system." Show Virtax fork timing (87ms). |

---

## 8. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Fork networking: new IP breaks existing connections | Guest agent reconnects on new IP; traffic generator targets fork's IP |
| `/etc/machine-id` shared across forks | Guest agent regenerates it on fork detection |
| Egress rules not inherited | Configure `--egress eth0=none` on forks to prevent external side effects |
| 4c/8t server limits concurrent forks | Run 3-4 forks concurrently, sequential batches for more |
| PG postmaster.pid stale on fork | Proven NOT to be an issue by smoke test — PIDs resume correctly |
| Time constraint (7 days) | Scope to Stage 1 only if Stage 2 slips; Stage 1 alone is a strong demo |

---

## 9. File structure for the repo

```
forklab/
├── README.md
├── LICENSE
├── Gemfile
├── forklab.gemspec
├── lib/
│   ├── forklab.rb
│   └── forklab/
│       ├── version.rb
│       ├── virtax_client.rb
│       ├── experiment.rb
│       ├── branch.rb
│       ├── metrics_collector.rb
│       ├── guest_agent_client.rb
│       ├── dashboard.rb
│       └── rails/
│           ├── railtie.rb
│           └── tasks.rake
├── guest-agent/
│   ├── Gemfile
│   ├── lib/
│   │   └── guest_agent/
│   │       ├── pg_metrics.rb
│   │       ├── request_metrics.rb
│   │       ├── invariant_checker.rb
│   │       └── reporter.rb
│   └── bin/
│       └── guest-agent
├── guest-image/
│   ├── Dockerfile
│   ├── build.sh
│   └── README.md
├── dashboard/
│   ├── app.rb
│   ├── views/
│   │   └── index.erb
│   └── public/
│       └── style.css
├── examples/
│   └── sample_experiment.rb
├── docs/
│   ├── architecture.md
│   ├── virtax-primer.md
│   └── demo-script.md
└── video/
    └── demo.mp4
```
