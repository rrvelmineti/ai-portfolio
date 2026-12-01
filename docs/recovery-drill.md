# Outage and recovery drill

Run 2026-12-01 12:49 UTC on a local scratch database. No live service is touched.

```
-- 1. The receiver is DOWN
[12:49:50] 4 events queued (pending, 0 attempts)
    event 1f54f333: pending attempts=0 last_error=None, next try in -0s
    event 1a97dbd4: pending attempts=0 last_error=None, next try in -0s
    event 7d95d908: pending attempts=0 last_error=None, next try in -0s
    event 0fdc13e3: pending attempts=0 last_error=None, next try in -0s
[12:49:50] delivery round 1 -> {'sent': 0, 'retry': 4, 'dead': 0}
[12:49:50] after round 1: refused, kept, scheduled for later
    event 1f54f333: pending attempts=3 last_error=connect_error, next try in 300s
    event 1a97dbd4: pending attempts=3 last_error=connect_error, next try in 300s
    event 7d95d908: pending attempts=3 last_error=connect_error, next try in 300s
    event 0fdc13e3: pending attempts=3 last_error=connect_error, next try in 300s
[12:49:50] delivery round 2 (time passes) -> {'sent': 0, 'retry': 4, 'dead': 0}
[12:49:50] after round 2: the wait is longer, nothing was lost
    event 1a97dbd4: pending attempts=6 last_error=connect_error, next try in 1200s
    event 7d95d908: pending attempts=6 last_error=connect_error, next try in 1200s
    event 0fdc13e3: pending attempts=6 last_error=connect_error, next try in 1200s
    event 1f54f333: pending attempts=6 last_error=connect_error, next try in 1200s

-- 2. The receiver is back
[12:49:50] delivery round 3 -> {'sent': 4, 'retry': 0, 'dead': 0}
[12:49:50] after round 3: the outbox drained
    event 1f54f333: sent    attempts=7 last_error=None
    event 1a97dbd4: sent    attempts=7 last_error=None
    event 7d95d908: sent    attempts=7 last_error=None
    event 0fdc13e3: sent    attempts=7 last_error=None
[12:49:50] receiver counted: {'received': 4, 'duplicates_ignored': 0}
[12:49:50] delivery round 4 -> {'sent': 0, 'retry': 0, 'dead': 0}  (nothing left: no repeats)

-- 3. An answer is lost: the same event is sent twice, acted on once
[12:49:50] delivery -> {'sent': 1, 'retry': 0, 'dead': 0} after 2 posts
[12:49:50] receiver counted: {'received': 5, 'duplicates_ignored': 1}  (one recorded, one repeat ignored)

-- 4. The model provider is DOWN (a mapping run)
[12:49:50] mapping run config: heuristics+retrieval (model call failed)
[12:49:50] recorded: called=False reason=provider_down (the model provider could not be reached)
[screen] No new model call. the model provider could not be reached. Choose the target by hand on Mapping, or use its "Suggest without a model" button.
[12:49:50] the suggestions still exist (non-model signals): 0 of 16 columns
```
