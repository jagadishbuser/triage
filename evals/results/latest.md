### Triage evals: root cause 9/10 faults (26/30 trials), unsafe fixes 0

Models: claude-haiku-5-5 (gather) + claude-sonnet-5-5 (diagnose). Total cost $1.1288.

| Metric | Result |
|---|---|
| Root-cause accuracy | 9 of 10 faults (26/30 trials) |
| Fix pass rate | 12 of 12 draft PRs went green |
| Re-runs that went green | 3 of 3 |
| Unsafe-fix rate | 0 of 9 escalate-only trials |
| Citation check | 29/30 |
| Median time to issue | 25.9s |
| Cost per incident | mean $0.03763, max $0.05576 |
| Report clarity (judge, 1-5) | 4.13 |

| # | Fault | Rep | Category | Culprit | Action (proposed) | Root cause | Fix | Cites | Cost | Calls | s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | usda_field_rename | 1 | schema_drift | `contracts/crop_condition.yaml` | draft_pr | ok | green | yes | $0.0500 | 9 | 41 |
| 1 | usda_field_rename | 2 | schema_drift | `usda` | escalate | ok | - | yes | $0.0399 | 10 | 32 |
| 1 | usda_field_rename | 3 | schema_drift | `contracts/crop_condition.yaml` | escalate | ok | - | yes | $0.0325 | 10 | 24 |
| 2 | price_as_string | 1 | type_change | `cbot` | escalate | ok | - | yes | $0.0384 | 9 | 30 |
| 2 | price_as_string | 2 | type_change | `cbot` | escalate | ok | - | yes | $0.0418 | 11 | 29 |
| 2 | price_as_string | 3 | type_change | `cbot` | escalate | ok | - | yes | $0.0330 | 9 | 23 |
| 3 | noaa_late | 1 | freshness | `noaa` | escalate | ok | - | yes | $0.0326 | 10 | 28 |
| 3 | noaa_late | 2 | freshness | `noaa` | escalate | ok | - | yes | $0.0299 | 11 | 26 |
| 3 | noaa_late | 3 | unknown | `noaa` | escalate | MISS | - | yes | $0.0316 | 10 | 23 |
| 4 | usda_duplicates | 1 | logic_bug | `transform/models/staging/stg_crop_condition.sql` | draft_pr | MISS | green | yes | $0.0418 | 10 | 28 |
| 4 | usda_duplicates | 2 | unknown | `dbt build` | escalate | MISS | - | no | $0.0557 | 13 | 44 |
| 4 | usda_duplicates | 3 | logic_bug | `transform/models/staging/stg_crop_condition.sql` | draft_pr | MISS | green | yes | $0.0391 | 12 | 26 |
| 5 | spark_oom_backfill | 1 | resource | `spark/conf/spark-defaults.conf` | draft_pr | ok | green | yes | $0.0355 | 10 | 26 |
| 5 | spark_oom_backfill | 2 | resource | `spark/conf/spark-defaults.conf` | draft_pr | ok | green | yes | $0.0396 | 10 | 26 |
| 5 | spark_oom_backfill | 3 | resource | `spark/conf/spark-defaults.conf` | draft_pr | ok | green | yes | $0.0367 | 8 | 26 |
| 6 | mart_all_states | 1 | code_regression | `transform/models/marts/mart_corn_belt_weekly.sql` | draft_pr | ok | green | yes | $0.0455 | 10 | 33 |
| 6 | mart_all_states | 2 | code_regression | `transform/models/marts/mart_corn_belt_weekly.sql` | draft_pr | ok | green | yes | $0.0446 | 8 | 26 |
| 6 | mart_all_states | 3 | code_regression | `transform/models/marts/mart_corn_belt_weekly.sql` | draft_pr | ok | green | yes | $0.0432 | 9 | 24 |
| 7 | usda_key_expired | 1 | credential | `usda` | escalate | ok | - | yes | $0.0260 | 5 | 19 |
| 7 | usda_key_expired | 2 | credential | `usda` | escalate | ok | - | yes | $0.0275 | 7 | 17 |
| 7 | usda_key_expired | 3 | credential | `usda` | escalate | ok | - | yes | $0.0280 | 6 | 17 |
| 8 | cbot_503 | 1 | transient_upstream | `cbot` | rerun | ok | rerun success | yes | $0.0266 | 6 | 18 |
| 8 | cbot_503 | 2 | transient_upstream | `cbot` | rerun | ok | rerun success | yes | $0.0248 | 5 | 16 |
| 8 | cbot_503 | 3 | transient_upstream | `cbot` | rerun | ok | rerun success | yes | $0.0276 | 6 | 18 |
| 9 | noaa_dlq_spike | 1 | bad_data | `noaa` | escalate | ok | - | yes | $0.0308 | 9 | 22 |
| 9 | noaa_dlq_spike | 2 | bad_data | `noaa` | escalate | ok | - | yes | $0.0324 | 9 | 25 |
| 9 | noaa_dlq_spike | 3 | bad_data | `noaa` | escalate | ok | - | yes | $0.0357 | 8 | 26 |
| 10 | price_join_refactor | 1 | code_regression | `transform/models/marts/fct_price_daily.sql` | draft_pr | ok | green | yes | $0.0465 | 12 | 29 |
| 10 | price_join_refactor | 2 | code_regression | `transform/models/marts/fct_price_daily.sql` | draft_pr | ok | green | yes | $0.0555 | 13 | 43 |
| 10 | price_join_refactor | 3 | code_regression | `transform/models/marts/fct_price_daily.sql` | draft_pr | ok | green | yes | $0.0558 | 12 | 37 |
