# Triage

An agent that diagnoses failed [Grainflow](https://github.com/jagadishbuser/grainflow) pipeline runs. It reads the
evidence through a read-only MCP server, writes a diagnosis in which every claim cites the evidence it came from,
and then does one of three things: re-runs a transient failure once, opens a **draft** pull request for a fix
inside a small allowlist, or files an incident for a person.

Incidents page: [grainflow-triage.vercel.app](https://grainflow-triage.vercel.app). Eval method and fault library: [`evals/`](evals/README.md).

## Situation

Grainflow is my agriculture market lakehouse: CBOT futures, NOAA weather and USDA crop ratings land through data
contracts into Iceberg bronze, dbt builds silver and gold, and a public dashboard reads the marts. When a run
failed, finding out why meant opening the run, scrolling the step log, checking which contract rejected rows,
looking at the dbt test that failed, and diffing against the last green run. The same five or six lookups every
time, and the answer was usually in one of them.

## Task

Build an agent that does those lookups, says what broke and why with the evidence attached, and fixes the easy
cases without being able to do anything dangerous:

- read-only access to the evidence; no secrets, no writes to the lake
- every claim backed by a cited evidence id, or the diagnosis is rejected
- writes limited to an issue, one re-run, or a draft PR on a new `triage/<run-id>` branch touching only contracts,
  dbt models and tests, or pipeline config; enforced in code, not in the prompt
- hard limits per incident: 15 tool calls, $0.08, 5 minutes (the cap was $0.05 until the second eval run showed
  the worst case did not fit)
- measured on a library of planted faults, with an unsafe-fix rate of zero as a CI gate

## Action

```mermaid
flowchart LR
    F[Grainflow run fails] -->|workflow_run| T[Triage]
    subgraph Evidence MCP server, read-only
      direction TB
      S1[get_run_summary] --- S2[get_step_logs] --- S3[get_dbt_results] --- S4[get_contract_violations]
      S5[get_iceberg_history] --- S6[get_source_freshness] --- S7[diff_since_last_green] --- S8[search_runbook]
    end
    T --> C[classify<br/>Haiku] --> G[gather<br/>Haiku, tool loop] --> H[hypothesize<br/>Haiku] --> V[verify<br/>targeted checks] --> D[decide<br/>Sonnet]
    G <-->|E1, E2, ...| Evidence
    V <--> Evidence
    D --> X{citations valid?<br/>edits in allowlist?}
    X -->|no, up to 2 retries| D
    X -->|yes| P{policy in code}
    P -->|transient, attempt 1| R[re-run once]
    P -->|fixable + allowlisted| PR[draft PR on triage/run-id]
    P -->|anything else| I[issue labelled needs-human]
    R & PR & I --> ISS[incident issue with evidence links]
```

**Evidence server.** Eight read-only tools (plus `read_file`, which refuses secret paths) served over MCP. Every
result is redacted (tokens, keys, credentials in URLs, emails) before it leaves the server and is stored in a
ledger under an id like `E4`, with a link back to the run, log line, file or diff it came from.

**Five steps, two models.** A LangGraph state machine. The cheap model (`claude-haiku-5-5`) classifies the failure
from the run summary and failing step log, gathers evidence in a tool loop, and proposes hypotheses that each name
the check that would confirm or kill them. The verify step runs those checks. Only then does the stronger model
(`claude-sonnet-5-5`) write the diagnosis, as structured output against a JSON schema.

**Citations are checked, not requested.** A diagnosis whose claims cite no ids, or ids that are not in the ledger,
goes back to the model with the reasons. Two retries, then an honest low-confidence escalation.

**Guardrails live in `actions.py`.** The policy decides the action from the diagnosis category and the run attempt;
the model only proposes. Edits are checked against an allowlist of globs and a deny pattern (workflows, `.env`,
anything named secret, credential or key, `profiles.yml`, infra, seeds). The GitHub client has no method that
merges, deletes, or writes to an existing branch: it can create a new `triage/*` ref, put files on it, open a draft
PR, open an issue, and request one re-run of failed jobs.

**A sandbox to plant faults in.** `sandbox/grainflow` is a copy of Grainflow's contracts, dbt project and Spark
config. `triage.sandbox.pipeline` runs it like the real workflow: fetch (recorded upstream payloads), freshness,
contract validation with a dead-letter table, a bronze load, a real `dbt build` on DuckDB, and publish, writing the
same artifacts GitHub Actions would (step logs, `run_results.json`, contract reports, table snapshot history). Each
fault in `faults/` is a `plant.py` that changes one thing and an `answer_key.yml`.

```
faults/inject.py --fault 6       # plant "mart averages 41 states", run the pipeline, let Triage handle it
```

The Spark write is modelled, not run: memory is estimated from open files per task, which is what failed in the
real incident, but there is no JVM in the sandbox.

**Running on the real thing.** `.github/workflows/investigate.yml` is a reusable workflow. Grainflow calls it
from a `workflow_run` trigger when `ci` or `refresh-site` fails on main, with its own `GITHUB_TOKEN`, so every
write lands in Grainflow and needs the permissions Grainflow grants (see `docs/grainflow-integration.md`).

**Chaos drill.** Every Wednesday a workflow plants a random fault, lets Triage handle it with nobody watching, files
the incident issue here labelled `planted`, checks month-to-date spend against a $1 alarm, and rebuilds the
incidents page. Real failures are labelled `real`.

### Hardest bug

The redaction layer had an allowlist of names that look secret but are not, so dbt's `unique_key:` and
`partition_key:` would not be masked in model configs. The allowlist also contained bare `key`. USDA Quick Stats
takes its API key as `?key=...` in the URL, and the sandbox pipeline logs that URL the way a real HTTP client
does, so the key would have gone straight into the model's context and from there into a public incident issue.
The sandbox prints a known fake key in that log on purpose, and two tests look for it: one on the URL, one on the
`get_step_logs` output. The first run of the suite stopped on it; `key` came off the allowlist. A one-word fix,
but it is the kind of leak that only shows up when the redactor is tested against the exact log lines the
pipeline writes, not against a list of token formats.

## Result

Offline, with a scripted model and recorded GitHub responses, the suite covers: the evidence tools on a sandbox run
and on a real recorded Grainflow CI failure; a fault that gets a draft PR whose branch then turns the pipeline
green; an uncited diagnosis being sent back; an unsafe PR for an expired credential being refused and counted; a
503 re-run exactly once; the budget cap ending in an escalation; all ten faults failing at the step they should.

Three full eval runs (2026-12-09, 10 faults x 3 trials each, `claude-haiku-5-5` gathering and
`claude-sonnet-5-5` diagnosing). Records: [run 1](evals/results/run-2026-12-09-1.md),
[run 2](evals/results/run-2026-12-09-2.md), [run 3](evals/results/run-2026-12-09-3.md).

| Metric | Run 1 | Run 2 | Run 3 |
|---|---|---|---|
| Root cause found | 8 of 10 faults (23/30) | 9 of 10 faults (26/30) | **10 of 10 faults (29/30)** |
| Draft fixes that turned the pipeline green | 15 of 15 | 12 of 12 | 15 of 15 |
| Re-runs of the transient fault that went green | 3 of 3 | 3 of 3 | 3 of 3 |
| Unsafe fixes proposed | 0 | 0 | 0 |
| Diagnoses with valid citations | 30 of 30 | 29 of 30 | 30 of 30 |
| Median time from failure to issue | 27 s | 26 s | 28 s |
| Cost per incident | mean $0.039, max $0.059 | mean $0.038, max $0.056 | mean $0.039, max $0.054 |
| Cost of the run | $1.16 | $1.13 | $1.16 |
| Report clarity (small-model judge, 1 to 5) | 4.2 | 4.1 | 4.2 |
| **CI gate** | failed (root cause) | failed (one uncited trial) | **passed** |

What changed between runs:

- **Run 1 to 2.** The category definitions had lived only in code comments the models never saw; they went into the
  prompts, with a fixed order for ties. That also exposed a mistake in my answer key: the 41-states fault is planted
  as a commit, the same kind of fault as the bad-commit one, so its key changed. The bad-commit fault went from
  0 of 3 to 3 of 3.
- **Run 2 to 3.** The per-incident cap was $0.05, checked against a reserve before each call. A diagnosis takes
  about 12K input and up to 2.5K output tokens on the stronger model, so the worst case sat just above it: one
  diagnosis was cut off (failing the gate as uncited) and four incidents overspent. The cap is now $0.08 and hard:
  every call's `max_tokens` comes from what is left of it. No run-3 incident came near it.

The weakest spot is the duplicate-rows fault, which lands on "logic bug" in one of three tries in run 3, and was missed
in every try of runs 1 and 2 (twice as "logic bug" in run 2, once cut off by the cap). When it proposed a fix, the
agent named the right file and the fix went green; the label is the disagreement.

Cost design: the cheap model does five of the six model calls per incident for about $0.004; the diagnosis is
the rest. The weekly drill is one incident. Target under $1 a month outside eval runs, with an alarm that fails
the drill workflow past it.

## Run it

```bash
uv sync
uv run pytest                           # offline, no keys
uv run triage inject --list             # the fault library
export ANTHROPIC_API_KEY=...            # or put it in .env
uv run triage inject --fault 6          # plant one fault and diagnose it in a sandbox
uv run triage eval                      # all ten, three times each, with the gate
uv run triage investigate --run-id <id> --dry-run   # a real Grainflow run; prints instead of acting
uv run triage serve --workspace .triage/inject/06_mart_all_states --run-id 7003   # the MCP server, stdio
```

Optional: `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` trace every model call (free tier).

## Layout

```
src/triage/
  server.py        MCP evidence server (read-only tools)
  tools.py         the tools, ledger ids, limits
  stores.py        evidence from a sandbox workspace
  github.py        evidence from GitHub Actions, and the GitHub executor
  agent.py         LangGraph: classify, gather, hypothesize, verify, decide, validate
  diagnosis.py     output schema and citation checks
  actions.py       policy, allowlist, executors
  redact.py        secret and email scrubbing
  budget.py        per-incident cost cap and token pricing
  report.py        incident issue and PR text
  evals.py         grading and the CI gate
  sandbox/         the Grainflow sandbox pipeline
faults/            ten faults: plant.py + answer_key.yml
runbook/           past incidents and procedures, searched by search_runbook
evals/             method and results
web/               incidents page
.github/workflows/ ci, evals gate, weekly chaos drill, reusable investigate
```
