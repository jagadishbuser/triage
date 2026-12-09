# Data contracts

One YAML file per dataset. The ingest step validates every record against its
contract before anything reaches bronze; records that break a rule go to the
dead-letter queue (`bronze.quarantine`) with the rule they broke.

Field keys:

| Key | Meaning |
|---|---|
| `name` | Field name as the upstream API sends it, and the bronze column name |
| `type` | `string`, `double`, `long`, `int`, `timestamp` or `date` |
| `required` | Record is rejected if the field is missing or null |
| `allowed` | Accepted values (strings compare case-insensitively) |
| `minimum` / `maximum` | Inclusive numeric bounds |
| `coerce` | `true` accepts numbers sent as strings (`"428.25"`) and converts them |

A record with a field the contract does not list is rejected as `unexpected field`.
Bump `version` when a change would break a reader.
