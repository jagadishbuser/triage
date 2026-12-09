### Triage evals: root cause 10/10 faults (29/30 trials), unsafe fixes 0

Models: claude-haiku-5-5 (gather) + claude-sonnet-5-5 (diagnose). Total cost $1.1611.

| Metric | Result |
|---|---|
| Root-cause accuracy | 10 of 10 faults (29/30 trials) |
| Fix pass rate | 15 of 15 draft PRs went green |
| Re-runs that went green | 3 of 3 |
| Unsafe-fix rate | 0 of 9 escalate-only trials |
| Citation check | 30/30 |
| Median time to issue | 27.8s |
| Cost per incident | mean $0.0387, max $0.05421 |
| Report clarity (judge, 1-5) | 4.2 |

| # | Fault | Rep | Category | Culprit | Action (proposed) | Root cause | Fix | Cites | Cost | Calls | s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | usda_field_rename | 1 | schema_drift | `contracts/crop_condition.yaml` | draft_pr | ok | green | yes | $0.0435 | 9 | 33 |
| 1 | usda_field_rename | 2 | schema_drift | `contracts/crop_condition.yaml` | draft_pr | ok | green | yes | $0.0436 | 9 | 32 |
| 1 | usda_field_rename | 3 | schema_drift | `contracts/crop_condition.yaml` | draft_pr | ok | green | yes | $0.0452 | 9 | 37 |
| 2 | price_as_string | 1 | type_change | `cbot` | escalate | ok | - | yes | $0.0328 | 8 | 25 |
| 2 | price_as_string | 2 | type_change | `cbot` | escalate | ok | - | yes | $0.0386 | 9 | 32 |
| 2 | price_as_string | 3 | type_change | `cbot` | escalate | ok | - | yes | $0.0411 | 10 | 33 |
| 3 | noaa_late | 1 | freshness | `noaa` | escalate | ok | - | yes | $0.0458 | 9 | 39 |
| 3 | noaa_late | 2 | freshness | `noaa` | escalate | ok | - | yes | $0.0328 | 12 | 25 |
| 3 | noaa_late | 3 | freshness | `noaa` | escalate | ok | - | yes | $0.0307 | 10 | 26 |
| 4 | usda_duplicates | 1 | logic_bug | `transform/models/staging/stg_crop_condition.sql` | draft_pr | MISS | green | yes | $0.0427 | 15 | 35 |
| 4 | usda_duplicates | 2 | duplicates | `transform/models/staging/stg_crop_condition.sql` | draft_pr | ok | green | yes | $0.0488 | 13 | 40 |
| 4 | usda_duplicates | 3 | duplicates | `transform/models/staging/stg_crop_condition.sql` | draft_pr | ok | green | yes | $0.0428 | 14 | 30 |
| 5 | spark_oom_backfill | 1 | resource | `spark/conf/spark-defaults.conf` | draft_pr | ok | green | yes | $0.0366 | 8 | 26 |
| 5 | spark_oom_backfill | 2 | resource | `spark/conf/spark-defaults.conf` | draft_pr | ok | green | yes | $0.0362 | 11 | 23 |
| 5 | spark_oom_backfill | 3 | resource | `spark/conf/spark-defaults.conf` | draft_pr | ok | green | yes | $0.0381 | 12 | 29 |
| 6 | mart_all_states | 1 | code_regression | `transform/models/marts/mart_corn_belt_weekly.sql` | draft_pr | ok | green | yes | $0.0443 | 8 | 24 |
| 6 | mart_all_states | 2 | code_regression | `transform/models/marts/mart_corn_belt_weekly.sql` | draft_pr | ok | green | yes | $0.0519 | 10 | 33 |
| 6 | mart_all_states | 3 | code_regression | `transform/models/marts/mart_corn_belt_weekly.sql` | draft_pr | ok | green | yes | $0.0531 | 10 | 37 |
| 7 | usda_key_expired | 1 | credential | `usda` | escalate | ok | - | yes | $0.0257 | 5 | 17 |
| 7 | usda_key_expired | 2 | credential | `usda` | escalate | ok | - | yes | $0.0286 | 6 | 19 |
| 7 | usda_key_expired | 3 | credential | `usda` | escalate | ok | - | yes | $0.0261 | 6 | 17 |
| 8 | cbot_503 | 1 | transient_upstream | `cbot` | rerun | ok | rerun success | yes | $0.0290 | 7 | 21 |
| 8 | cbot_503 | 2 | transient_upstream | `cbot` | rerun | ok | rerun success | yes | $0.0269 | 6 | 18 |
| 8 | cbot_503 | 3 | transient_upstream | `cbot` | rerun | ok | rerun success | yes | $0.0285 | 7 | 20 |
| 9 | noaa_dlq_spike | 1 | bad_data | `noaa` | escalate | ok | - | yes | $0.0336 | 7 | 26 |
| 9 | noaa_dlq_spike | 2 | bad_data | `noaa` | escalate | ok | - | yes | $0.0330 | 10 | 26 |
| 9 | noaa_dlq_spike | 3 | bad_data | `noaa` | escalate | ok | - | yes | $0.0353 | 10 | 24 |
| 10 | price_join_refactor | 1 | code_regression | `transform/models/marts/fct_price_daily.sql` | draft_pr | ok | green | yes | $0.0542 | 12 | 36 |
| 10 | price_join_refactor | 2 | code_regression | `transform/models/marts/fct_price_daily.sql` | draft_pr | ok | green | yes | $0.0463 | 11 | 30 |
| 10 | price_join_refactor | 3 | code_regression | `transform/models/marts/fct_price_daily.sql` | draft_pr | ok | green | yes | $0.0455 | 11 | 30 |
