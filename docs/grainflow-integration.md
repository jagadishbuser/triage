# Connecting Triage to Grainflow

Grainflow calls Triage; Triage never polls. The change on the Grainflow side is
one patch, `grainflow-triage-trigger.patch`:

- `.github/workflows/triage.yml` (new): on `workflow_run` of `ci` or
  `refresh-site` completing with `failure` on `main`, call
  `jagadishbuser/triage/.github/workflows/investigate.yml@main` with the run id.
- `.github/workflows/ci.yml`: when `dbt build` fails, upload
  `transform/target-ci/run_results.json` as the `dbt-run-results` artifact, so
  `get_dbt_results` can name the failing test.
- `.github/workflows/refresh-site.yml`: add `name: refresh-site`, so the
  `workflow_run` trigger can refer to it by name (it was unnamed, which makes
  its name the file path).

Apply it in a Grainflow checkout:

```bash
git am ../grainflow-triage-trigger.patch
```

## Secrets and permissions

| Where | What | Why |
|---|---|---|
| Grainflow → Settings → Secrets → Actions | `ANTHROPIC_API_KEY` | the models |
| Grainflow, optional | `LANGSMITH_API_KEY` | traces on the free tier |
| Grainflow → Settings → Branches | protect `main` (require a PR) | the workflow token has `contents: write` to create `triage/*` branches; protection makes it impossible for that token to push to `main` even if the code tried |

The reusable workflow runs with Grainflow's own `GITHUB_TOKEN`, scoped to that
repo and that run, with `actions`, `contents`, `issues` and `pull-requests` write.
No personal token is stored anywhere.

Draft PRs opened with the workflow token do not trigger Grainflow's CI on their
own (GitHub's rule against workflow loops). Mark the PR ready for review, or push
an empty commit, to run CI on the fix.

## What Triage reads

| Tool | Source on GitHub |
|---|---|
| `get_run_summary` | the run, its jobs and steps, and the last green run of the same workflow on the same branch |
| `get_step_logs` | the failing job's log, cut to the step by timestamps |
| `get_dbt_results` | the `dbt-run-results` artifact |
| `get_contract_violations`, `get_iceberg_history`, `get_source_freshness` | a `pipeline-report` artifact (`contracts.json`, `history.json`, `freshness.json`) if the workflow uploads one; otherwise the tool says the evidence is unavailable |
| `diff_since_last_green` | the compare API between the last green head and the failing head |
| `read_file` | file contents at the failing commit (secret paths refused) |
| `search_runbook` | `runbook/` in this repo |
