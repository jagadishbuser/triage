# Procedures

## A batch goes over the dead-letter limit

The contracts step fails when more than `dead_letter.max_reject_pct` of a
batch breaks its contract. Read the rules broken and the sample records
(`get_contract_violations`), and compare with earlier runs.

- Every record rejected for the same structural rule (a required field
  missing, an unexpected field, a type) usually means the upstream changed its
  shape. Update the contract (bump its version) and every model that reads the
  field, in one change.
- A share of records rejected for value rules (out of range, not allowed)
  usually means the upstream sent bad values. The contract is doing its job.
  Escalate with sample records to the data owner; do not raise the limit or
  widen the rule to get the run green.

## An upstream API returns 5xx or times out

The fetch step retries three times inside a run. If the whole attempt fails,
re-run the run once. If the re-run fails too, open an incident: the provider
has an outage or changed something.

## An upstream API returns 401 or 403

The credential is missing, expired or revoked. Only a person can issue a new
key and update the repository secret. Do not change code or config to skip the
source.

## A source is late

`Check source freshness` fails when a source's last arrival is older than
twice its contract's `freshness_minutes`. Check the provider's status page and
the fetch logs. Nothing in the repo fixes a late provider; escalate.

## A dbt uniqueness test fails

Find the duplicated key in the failing rows, then look at the source rows
behind it. Staging models deduplicate at-least-once bronze data with
`row_number()` over the natural key; duplicates that survive usually mean the
key used for dedup differs from the key the test checks (for example, before
and after normalising a value).

## A dbt test fails right after a commit

Read `diff_since_last_green`. If a commit in the window changed the failing
model or its parents, the fix is usually to restore what it removed or correct
the join it changed.
