# ForkLab — Demo Video Script (3 minutes)

All measurements below are from the actual recorded E2E run on OneProvider bare metal
(Virtax 0.1.25, PostgreSQL 16, committed in `results/report.json`). Do not substitute
older numbers. Leave 10 seconds of margin below the 3-minute limit.

---

### Shot 1: The Setup (0:00–0:15)

**Visual:** Terminal. The migration SQL, then the checkout transaction.

**Narration:**
> "This migration adds one nullable column to an orders table. It passes against a restored database. But on a live system it can take down your application — and disk-level tools structurally cannot see why."

**On screen:**
```sql
-- The migration
ALTER TABLE orders ADD COLUMN priority_shipping TEXT;

-- The live workload: a checkout transaction, still open
BEGIN;
SELECT * FROM orders WHERE id = 1 FOR UPDATE;
SELECT pg_sleep(900);  -- transaction remains open
COMMIT;
```

---

### Shot 2: Capture Point A (0:15–0:35)

**Visual:** `bin/forklab demo` running; the moment it prints `Capturing Point A`. Then the lock graph at capture time.

**Narration:**
> "At Point A, the checkout is holding a lock. No migration has started. Virtax captures the entire running machine — memory, disk, CPU state — so the point contains the same backend PID and the same held lock."

**On screen:** the Point A lock graph (one row):
```
 pid | application_name  |       mode       | granted | blocked by
-----+-------------------+------------------+---------+-----------
 100 | forklab-checkout  | RowShareLock     | t       | —
```

---

### Shot 3: Three Branches (0:35–0:55)

**Visual:** Terminal showing the three forks being created from Point A.

**Narration:**
> "We fork this exact state three ways. A disk-only cold boot, which loses memory state. A memory fork running the migration normally. And a memory fork with a guarded migration using LOCK NOWAIT."

**On screen:**
```
Branch 1: disk-only  → cold boot from disk copy (no memory)
Branch 2: ordinary   → memory fork + ALTER TABLE
Branch 3: guarded    → memory fork + LOCK TABLE ... NOWAIT
```

---

### Shot 4: Results — the Money Shot (0:55–1:40)

**Visual:** The HTML report (`results/report.html`), Stage 1 table, then scroll to the lock graph table.

**Narration:**
> "The disk-only restore applies the migration in 24 milliseconds — it lost the live transaction during crash recovery, so it never saw the contention. The memory forks preserve the lock graph: same backend PID 100, same held lock. On the ordinary fork the migration queues behind the checkout — and then an unrelated reader queues behind the migration. Two sessions blocked. The guarded fork detects the conflict in 31 milliseconds, defers with SQLSTATE 55P03, and the read succeeds."

**On screen — Stage 1 table:**
| Branch | Latency | Reader | Blocked | Lock graph | Result | SQLSTATE |
|---|---|---|---|---|---|---|
| disk-only | 24.0 ms | OK | 0 | Lost | APPLIED | — |
| guarded | 30.8 ms | OK | 0 | Preserved | DEFERRED | 55P03 |
| ordinary | 60.1 s | BLOCKED | 2 | Preserved | BLOCKED | 57014 |

**On screen — the outage lock graph (Point B, ordinary fork). Show this table; it is more persuasive than any performance number:**
| PID | Session | Lock mode | State | Blocked by |
|---|---|---|---|---|
| 100 | forklab-checkout | RowShareLock | granted | — |
| 136 | forklab-migration | AccessExclusiveLock | WAITING | 100 |
| 151 | forklab-reader | AccessShareLock | WAITING | 136 |

**Narration over the graph:**
> "This is the blocking chain, verified with pg_blocking_pids() inside the forked machine. Checkout holds the lock. The migration waits for the checkout. An unrelated customer read waits for the migration. One harmless-looking column add, and every request queues behind it."

---

### Shot 5: Stage 2 Recovery (1:40–2:25)

**Visual:** Terminal: `Capturing Point B` on the blocked ordinary branch, then the two recovery forks. HTML Stage 2 table.

**Narration:**
> "Now we capture the outage mid-flight as Point B and fork it again to test recovery strategies — while the original system keeps suffering. Fork one terminates the blocking checkout. Fork two cancels the migration. Both clear the lock queue in under 200 milliseconds. But only canceling the migration preserves the customer's checkout."

**On screen — Stage 2 table:**
| Strategy | Time to clear lock queue | Checkout | Blocked after | Result |
|---|---|---|---|---|
| terminate-checkout | 191.1 ms | aborted | 0 | RECOVERED |
| cancel-migration | 169.3 ms | preserved | 0 | RECOVERED |

**Caution:** do NOT claim canceling is faster — 169 vs 191 ms is a single observation with CLI overhead. The result that matters: both restore availability; only one preserves the checkout. Label the metric "time to clear the lock queue" (measured by polling blocked sessions to zero, not a fixed sleep).

---

### Shot 6: Close (2:25–2:50)

**Visual:** Terminal showing `bin/forklab cleanup` removing all resources. Then the GitHub repo URL.

**Narration:**
> "ForkLab tests migrations against the running state that ordinary database restores leave behind. Same database contents, different outcomes — the missing variable was live transaction state. Every resource is tracked and cleaned up. Built on Virtax for the holiday hackathon. Link in the description."

**On screen:**
```
$ bin/forklab cleanup
Removed machine mch_...
Removed point pnt_...
Removed network net_...
Cleanup complete.

github.com/spariev/forklab
```

---

## Recording Tips

- Record individual shots and edit together
- Pre-build the golden image before recording (`~/golden-point-id` on the guest)
- Skip installation and VM provisioning footage
- Use the real committed measurements above — re-run `bin/forklab demo` before recording if code changed, and update numbers from the fresh `results/report.json`
- Increase terminal font size
- Keep the dashboard to one screen per shot
- The lock graph table (Shot 4) is the centerpiece — linger on it
- Label any accelerated footage (the ordinary branch's 60 s timeout can be sped up; say so on screen)
- Do not claim "same transaction identity" — transaction IDs are not collected; claim PID and lock-graph preservation only, which is what the evidence shows
