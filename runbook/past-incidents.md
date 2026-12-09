# Past incidents

Real Grainflow incidents and what fixed them. Search this before guessing.

## 2026-10-23: Spark driver out of memory on a 10-year price backfill

Symptom: `stream_to_bronze` crash-looped on one micro-batch with
`java.lang.OutOfMemoryError: Java heap space`; the stack ran through
`org.apache.iceberg.io.FanoutWriter`. Only the price backfill was affected;
daily runs were fine.

Cause: unsorted micro-batches made Iceberg use its fanout writer, which keeps
one open Parquet file per partition. A 10-year backfill spans about 2,500 day
partitions, so the driver held thousands of writers.

Fix (commit a40db3c): sort rows by the partition column within each task and
write with the clustered writer (`fanout-enabled false`,
`distribution-mode none`); driver memory raised from 1g to 1.5g. Raising memory
alone only moves the limit.

## 2026-10-23: Corn belt mart averaged 41 states

Symptom: the weekly corn belt condition looked smoother than USDA's national
number; `states_reporting` went above 18.

Cause: NASS publishes corn condition for 41 states, including minor producers
(CT, RI, VT...). The mart averaged all of them with equal weight.

Fix (commit e7ba7ac): join `ref_crop_progress_states` so the mart only uses the
18 states in the national Crop Progress report; an `in_range` test caps
`states_reporting` at 18.

## 2026-10-23: CI red after adding the Crop Progress states seed

Symptom: `tests/test_orchestration.py::test_bronze_feeds_silver_feeds_gold`
failed with an extra `silver/ref_crop_progress_states` asset.

Cause: the lineage test listed the expected upstream assets by hand; the new
seed added one.

Fix (commit c2abe6e): update the expected set in the test.

## 2026-10-24: refresh-site failed with "Could not resolve host"

Symptom: the `redeploy` job's `curl -X POST "$HOOK"` failed with
`curl: (6) Could not resolve host: ***`.

Cause: the `VERCEL_DEPLOY_HOOK` secret held a malformed value.

Fix: a person re-created the deploy hook in Vercel and updated the secret. No
code change.

## 2026-11-01: site refresh skipped every run after daylight saving ended

Symptom: green runs, but the dashboard data froze on Nov 1.

Cause: the gate compared the Chicago hour at run time; GitHub starts
scheduled runs 0.5-2 h late, so after the clocks changed every run skipped
itself.

Fix (commit 3ad9024): one cron per clock and gate on which schedule fired.
