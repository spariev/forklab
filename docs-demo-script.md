# ForkLab — Demo Video Script (3 minutes)

## Review-recommended structure

The review says: reverse the time allocation. Spend less time on problem setup, more time on the technology.

---

### Shot 1: The Setup (0:00–0:20)

**Visual:** Terminal showing psql connected to a running PostgreSQL. A checkout transaction is active.

**Narration:**
> "This migration adds one nullable column to an orders table. It passes against a restored database. But on a live system, it can take down your application."

**On screen:**
```sql
-- Running transaction (checkout)
BEGIN;
SELECT * FROM orders WHERE id = 1 FOR UPDATE;
-- ... transaction still open
```

---

### Shot 2: Capture Point A (0:20–0:40)

**Visual:** Terminal running `vx machine capture`. Show the point ID. Then show `pg_locks` output with the held lock.

**Narration:**
> "Virtax captures the entire running machine — memory, disk, CPU state. The point contains the same transaction, the same backend PID, the same held lock."

**On screen:**
```
$ vx machine capture mch_xxx --name point-a
Point: pnt_abc123 (ready)

$ vx machine exec mch_xxx -- psql -c "SELECT pid, mode, granted FROM pg_locks WHERE relation = 'orders'::regclass;"
 pid |       mode       | granted
-----+------------------+---------
  69 | RowShareLock     | t
  69 | AccessExclusiveLock (tuple) | t
```

---

### Shot 3: Three Branches (0:40–1:00)

**Visual:** Terminal showing three forks being created from Point A.

**Narration:**
> "We fork this exact state three ways. A disk-only cold boot. A memory fork running the migration normally. And a memory fork with a guarded migration."

**On screen:**
```
Branch 1: disk-only  → cold boot from disk copy (no memory)
Branch 2: ordinary   → memory fork + ALTER TABLE
Branch 3: guarded    → memory fork + LOCK TABLE NOWAIT
```

---

### Shot 4: Results Comparison (1:00–1:30)

**Visual:** Split screen or quick cuts showing each branch's outcome.

**Narration:**
> "The disk-only restore applies the migration in 18 milliseconds — it lost the transaction during crash recovery. The ordinary memory fork preserves the lock graph — same backend PID 69, same held lock — and the migration blocks. Requests queue behind it. The guarded fork detects the lock conflict immediately and defers."

**On screen:** HTML report dashboard showing:
- Disk-only: APPLIED (18ms), 0 blocked
- Ordinary: BLOCKED (10s timeout), 1 blocked, PIDs preserved
- Guarded: DEFERRED (22ms), normal reads continue

---

### Shot 5: Stage 2 Recovery (1:30–2:15)

**Visual:** Terminal showing Point B capture from the blocked ordinary branch, then two recovery forks.

**Narration:**
> "We can even capture the outage mid-flight and test recovery strategies. Fork one: terminate the blocking checkout. Fork two: cancel the migration. Both restore availability — but only one preserves the customer's checkout."

**On screen:**
```
Point B captured from blocked branch

Recovery fork 1: terminate-checkout
  → Recovery: 2.1s, checkout ABORTED, 0 blocked

Recovery fork 2: cancel-migration
  → Recovery: 2.1s, checkout PRESERVED, 0 blocked
```

---

### Shot 6: The Evidence (2:15–2:40)

**Visual:** HTML dashboard showing the PID comparison table — source vs disk-only vs memory fork.

**Narration:**
> "The evidence is in the lock graph. Same backend PID. Same transaction identity. Same blocking relationship — preserved across the VM fork. Lost in the disk-only restore."

**On screen:** Dashboard table:
| Observed state | Source | Disk-only | Memory fork |
|---|---|---|---|
| Checkout backend | PID 69 | Missing | PID 69 |
| Held lock | RowShareLock | Missing | RowShareLock |
| Blocking relationship | Verified | Lost | Preserved |

---

### Shot 7: Close (2:40–3:00)

**Visual:** Terminal showing `bin/forklab cleanup` removing all resources. Then the GitHub repo.

**Narration:**
> "ForkLab tests migrations against the running state that ordinary database restores leave behind. Same database contents, different outcomes — the missing variable was live transaction state. Built on Virtax. Link in the description."

**On screen:**
```
$ bin/forklab cleanup
  Removed machine: mch_xxx
  Removed point: pnt_xxx
  Removed network: net_xxx
Cleanup complete.

github.com/spariev/forklab
```

---

## Recording Tips (from review)

- Record individual shots and edit together
- Pre-build the golden image before recording
- Skip installation and VM provisioning footage
- Use real recorded measurements (not the old ones with sleep 2)
- Increase terminal font size
- Keep dashboard to one screen
- Show same PostgreSQL backend PIDs before and after fork
- Leave 10 seconds margin below the 3-minute limit
- Label any accelerated footage
