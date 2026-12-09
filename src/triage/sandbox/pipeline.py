"""Run the sandbox Grainflow pipeline and record a run the way CI would.

A workspace holds four things:

    repo/       a git repo with Grainflow's contracts, dbt project and Spark settings
    upstream/   recorded API payloads (see upstream.py)
    lake/       the lake: one DuckDB file, Iceberg-style snapshot history, publish times
    runs/       one folder per run attempt: summary, step logs, dbt results, reports

Steps mirror Grainflow's refresh: fetch the sources, check freshness, validate
contracts (bad records to the dead-letter queue), stream to bronze, dbt build,
publish gold. The dbt build is real dbt on DuckDB. The Spark write is modelled:
it does not start a JVM, it computes the writer memory Iceberg would need from
the batch and the writer settings in spark-defaults.conf, and fails the way
Spark does when the batch would not fit.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import traceback
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import yaml

from triage.sandbox import upstream
from triage.sandbox.contracts import DUCKDB_TYPES, Contract, load_contracts, validate

STEPS = [
    ("fetch", "Fetch upstream sources"),
    ("freshness", "Check source freshness"),
    ("contracts", "Validate data contracts"),
    ("stream_to_bronze", "Stream to bronze (Iceberg)"),
    ("dbt_build", "dbt build"),
    ("publish", "Publish gold tables"),
]
FIRST_RUN_ID = 7001
# A sandbox credential: fake, but shaped like a real key so redaction is tested.
SANDBOX_SECRETS = {"NASS_API_KEY": "nass_sbx_4f9c2e71b0d84a6f93e1"}
GIT_IDENTITY = ["-c", "user.name=Grainflow sandbox", "-c", "user.email=sandbox@grainflow.invalid"]

# The writer-memory model. Iceberg's fanout writer keeps one open Parquet file
# (with its page and dictionary buffers) per partition in the batch; the
# clustered writer keeps one. Driver memory defaults to Spark's 1g.
BASE_MEMORY_MB = 256
OPEN_FILE_MB = 0.375
DEFAULT_DRIVER_MEMORY_MB = 1024


class StepFailed(Exception):
    pass


@dataclass
class Workspace:
    root: Path

    @property
    def repo(self) -> Path:
        return self.root / "repo"

    @property
    def upstream(self) -> Path:
        return self.root / "upstream"

    @property
    def lake(self) -> Path:
        return self.root / "lake"

    @property
    def runs(self) -> Path:
        return self.root / "runs"

    @property
    def lake_db(self) -> Path:
        return self.lake / "lake.duckdb"

    def git(self, *args: str, check: bool = True) -> str:
        result = subprocess.run(
            ["git", *GIT_IDENTITY, *args], cwd=self.repo, capture_output=True, text=True, check=False
        )
        if check and result.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
        return result.stdout.strip()

    def commit_all(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def index(self) -> list[dict[str, Any]]:
        path = self.runs / "index.json"
        return json.loads(path.read_text()) if path.exists() else []

    def run_dir(self, run_id: int, attempt: int) -> Path:
        return self.runs / str(run_id) / f"attempt-{attempt}"


def create_workspace(root: Path, template: Path) -> Workspace:
    """A fresh workspace: the template committed as main, healthy upstream payloads."""
    if root.exists():
        shutil.rmtree(root)
    ws = Workspace(root)
    shutil.copytree(template, ws.repo)
    for folder in (ws.lake, ws.runs):
        folder.mkdir(parents=True)
    ws.git("init", "-q", "-b", "main")
    ws.git("config", "core.autocrlf", "false")
    ws.commit_all("Grainflow at the last release")
    upstream.write_baseline(ws.upstream)
    return ws


@dataclass
class Run:
    ws: Workspace
    run_id: int
    attempt: int
    folder: Path
    started_at: datetime
    contracts: dict[str, Contract] = field(default_factory=dict)
    config: dict[str, Any] = field(default_factory=dict)
    batches: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    accepted: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    log_lines: list[str] = field(default_factory=list)

    def log(self, message: str) -> None:
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"
        for line in str(message).splitlines() or [""]:
            self.log_lines.append(f"{stamp} {line}")


def run_pipeline(
    ws: Workspace,
    *,
    event: str = "schedule",
    inputs: dict[str, Any] | None = None,
    rerun_of: int | None = None,
) -> dict[str, Any]:
    """Run the pipeline on the repo's current checkout. Returns the run summary.

    `rerun_of` re-runs an earlier run as its next attempt, on the same commit.
    """
    index = ws.index()
    if rerun_of is not None:
        attempts = [r["run_attempt"] for r in index if r["run_id"] == rerun_of]
        if not attempts:
            raise ValueError(f"no run {rerun_of} to re-run")
        run_id, attempt = rerun_of, max(attempts) + 1
    else:
        run_id, attempt = max([r["run_id"] for r in index], default=FIRST_RUN_ID - 1) + 1, 1

    folder = ws.run_dir(run_id, attempt)
    (folder / "logs").mkdir(parents=True, exist_ok=True)
    run = Run(ws, run_id, attempt, folder, started_at=datetime.now(UTC))
    head_sha = ws.git("rev-parse", "HEAD")
    branch = ws.git("rev-parse", "--abbrev-ref", "HEAD")

    steps = []
    failed = False
    for number, (slug, name) in enumerate(STEPS, start=1):
        step = {"number": number, "name": name, "slug": slug}
        if failed:
            steps.append({**step, "conclusion": "skipped", "started_at": None, "completed_at": None})
            continue
        run.log_lines = []
        started = datetime.now(UTC)
        run.log(f"##[group]Run {slug}")
        conclusion = "success"
        try:
            STEP_FUNCTIONS[slug](run)
        except StepFailed as error:
            run.log(f"##[error]{error}")
            run.log("##[error]Process completed with exit code 1.")
            conclusion, failed = "failure", True
        except Exception as error:
            for line in traceback.format_exception(error):
                run.log(line.rstrip())
            run.log("##[error]Process completed with exit code 1.")
            conclusion, failed = "failure", True
        (folder / "logs" / f"{number}_{slug}.log").write_text("\n".join(run.log_lines) + "\n")
        steps.append(
            {
                **step,
                "conclusion": conclusion,
                "started_at": _iso(started),
                "completed_at": _iso(datetime.now(UTC)),
            }
        )

    conclusion = "failure" if failed else "success"
    summary = {
        "run_id": run_id,
        "run_attempt": attempt,
        "workflow": "grainflow-refresh",
        "event": "rerun" if rerun_of else event,
        "inputs": inputs or {},
        "branch": branch,
        "head_sha": head_sha,
        "head_commit_message": ws.git("log", "-1", "--format=%s"),
        "status": "completed",
        "conclusion": conclusion,
        "started_at": _iso(run.started_at),
        "completed_at": _iso(datetime.now(UTC)),
        "jobs": [{"name": "pipeline", "conclusion": conclusion, "steps": steps}],
        "stale_outputs": _stale_outputs(ws) if failed else [],
    }
    (folder / "summary.json").write_text(json.dumps(summary, indent=2))
    index.append({k: summary[k] for k in ("run_id", "run_attempt", "branch", "head_sha", "conclusion", "completed_at")})
    (ws.runs / "index.json").write_text(json.dumps(index, indent=2))
    return summary


# --- steps --------------------------------------------------------------------


def fetch(run: Run) -> None:
    run.config = yaml.safe_load((run.ws.repo / "pipeline.yml").read_text())
    run.contracts = load_contracts(run.ws.repo / "contracts")
    for source, spec in run.config["sources"].items():
        manifest = upstream.read_manifest(run.ws.upstream, source)
        url = spec["url"].format(symbol="ZC=F", station="KDSM", **SANDBOX_SECRETS)
        if manifest["auth"] == "expired" and spec.get("secret"):
            run.log(f"GET {url}")
            run.log("HTTP 401 Unauthorized")
            run.log('{"error": "Invalid or expired API key. Request a new key at the Quick Stats site."}')
            raise StepFailed(f"Upstream {source} returned 401 Unauthorized; no records fetched.")
        if run.attempt <= manifest["fail_attempts"]:
            for tries in range(1, 4):
                run.log(f"GET {url} (try {tries}/3)")
                run.log(f"HTTP {manifest['fail_status']} {_reason(manifest['fail_status'])}")
                if manifest["fail_body"]:
                    run.log(manifest["fail_body"])
                if tries < 3:
                    run.log(f"retrying in {2**tries}s")
            raise StepFailed(f"Upstream {source} returned {manifest['fail_status']} on 3 tries; giving up on this run.")
        records = upstream.read_records(run.ws.upstream, source)
        run.batches[source] = records
        run.log(f"GET {url}")
        run.log(f"HTTP 200 OK: {len(records)} records from {source}")


def freshness(run: Run) -> None:
    report = []
    breaches = []
    for source, spec in run.config["sources"].items():
        contract = run.contracts[spec["dataset"]]
        minutes = upstream.read_manifest(run.ws.upstream, source)["last_arrival_minutes_ago"]
        warn_after, error_after = contract.freshness_minutes, contract.freshness_minutes * 2
        status = "error" if minutes > error_after else "warn" if minutes > warn_after else "pass"
        last = run.started_at - timedelta(minutes=minutes)
        report.append(
            {
                "source": source,
                "dataset": contract.name,
                "last_arrival": _iso(last),
                "age_minutes": minutes,
                "warn_after_minutes": warn_after,
                "error_after_minutes": error_after,
                "status": status,
            }
        )
        run.log(f"{source:5} {contract.name:20} last arrival {_iso(last)}  age {minutes} min  {status.upper()}")
        if status == "error":
            breaches.append(f"{source} ({contract.name}) last arrived {minutes} min ago; error after {error_after}")
    (run.folder / "freshness.json").write_text(json.dumps(report, indent=2))
    if breaches:
        raise StepFailed("Source freshness: " + "; ".join(breaches))


def contracts(run: Run) -> None:
    limit = float(run.config["dead_letter"]["max_reject_pct"])
    report: dict[str, Any] = {}
    quarantine = []
    problems = []
    for source, spec in run.config["sources"].items():
        contract = run.contracts[spec["dataset"]]
        records = run.batches[source]
        verdict = validate(contract, records)
        run.accepted[contract.name] = verdict.accepted
        rules = Counter(rule for _, broken in verdict.rejected for rule, _ in broken)
        pct = 100 * len(verdict.rejected) / len(records) if records else 0.0
        samples = [{"record": rec, "broke": [msg for _, msg in broken]} for rec, broken in verdict.rejected[:5]]
        report[contract.name] = {
            "dataset": contract.name,
            "source": source,
            "contract_version": contract.version,
            "received": len(records),
            "accepted": len(verdict.accepted),
            "rejected": len(verdict.rejected),
            "reject_pct": round(pct, 2),
            "max_reject_pct": limit,
            "rules_broken": dict(rules.most_common()),
            "samples": samples,
        }
        run.log(
            f"{contract.name}: {len(records)} received, {len(verdict.accepted)} accepted, "
            f"{len(verdict.rejected)} rejected ({pct:.1f}%)"
        )
        for rule, count in rules.most_common(3):
            run.log(f"  {count:5} x {rule}")
        for offset, (record, broken) in enumerate(verdict.rejected):
            quarantine.append(
                {
                    "contract": contract.name,
                    "topic": source,
                    "kafka_partition": 0,
                    "kafka_offset": offset,
                    "raw_value": json.dumps(record),
                    "reason": "; ".join(msg for _, msg in broken),
                }
            )
        if pct > limit:
            first = samples[0]["broke"][0] if samples else ""
            problems.append(
                f"{contract.name} rejected {len(verdict.rejected)}/{len(records)} records "
                f"({pct:.1f}% > {limit:g}%), e.g. {first}"
            )
    (run.folder / "contracts.json").write_text(json.dumps(report, indent=2, default=str))
    _write_quarantine(run, quarantine)
    if problems:
        run.log("ERROR ContractViolation: dead-letter rate over the limit")
        raise StepFailed("ContractViolation: " + "; ".join(problems))


def stream_to_bronze(run: Run) -> None:
    conf = _spark_conf(run.ws.repo / "spark" / "conf" / "spark-defaults.conf")
    driver_mb = _memory_mb(conf.get("spark.driver.memory", "1g"))
    fanout = conf.get("spark.grainflow.write.fanout-enabled", "true").lower() == "true"
    stamp = datetime.now(UTC).strftime("%y/%m/%d %H:%M:%S")
    for name, rows in run.accepted.items():
        contract = run.contracts[name]
        partitions = len({_partition(contract, row) for row in rows})
        open_files = partitions if fanout else 1
        needed = BASE_MEMORY_MB + open_files * OPEN_FILE_MB
        writer = f"fanout writer ({partitions} open partitions)" if fanout else "clustered writer (sorted)"
        run.log(f"{stamp} INFO SparkWrite: writing {len(rows)} rows to lake.{contract.table} with {writer}")
        if needed > driver_mb:
            run.log(f"{stamp} WARN TaskMemoryManager: Failed to allocate a page ({int(needed)}M needed)")
            run.log(f"{stamp} ERROR Executor: Exception in task 0.0 in stage 4.0 (TID 12)")
            run.log("java.lang.OutOfMemoryError: Java heap space")
            run.log("\tat org.apache.parquet.column.values.dictionary.IntList.initSlab(IntList.java:90)")
            run.log(
                "\tat org.apache.parquet.hadoop.ColumnChunkPageWriteStore.<init>(ColumnChunkPageWriteStore.java:388)"
            )
            run.log("\tat org.apache.iceberg.io.FanoutWriter.writer(FanoutWriter.java:57)")
            run.log("\tat org.apache.iceberg.spark.source.SparkWrite$PartitionedDataWriter.write(SparkWrite.java:734)")
            run.log(f"{stamp} ERROR MicroBatchExecution: Query stream_to_bronze terminated with error")
            raise StepFailed(
                "pyspark.errors.exceptions.captured.StreamingQueryException: [STREAM_FAILED] Query "
                f"stream_to_bronze terminated with exception: Job aborted due to stage failure: "
                f"java.lang.OutOfMemoryError: Java heap space (driver memory {driver_mb}m)"
            )
        _write_bronze(run, contract, rows)
        run.log(f"{stamp} INFO SparkWrite: committed snapshot for lake.{contract.table}")


def dbt_build(run: Run) -> None:
    target = run.folder / "dbt" / "target"
    env = {**os.environ, "GRAINFLOW_LAKE_DB": str(run.ws.lake_db), "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"}
    command = [
        sys.executable,
        "-c",
        "from dbt.cli.main import cli; cli()",
        "build",
        "--project-dir",
        str(run.ws.repo / "transform"),
        "--profiles-dir",
        str(run.ws.repo / "transform"),
        "--target-path",
        str(target),
        "--log-path",
        str(run.folder / "dbt" / "logs"),
        "--no-use-colors",
    ]
    result = subprocess.run(command, capture_output=True, text=True, env=env, check=False)
    for line in (result.stdout + result.stderr).splitlines():
        run.log(line)
    results_path = target / "run_results.json"
    if not results_path.exists():
        raise StepFailed(f"dbt build exited with code {result.returncode} before writing run_results.json")
    shutil.copy(results_path, run.folder / "dbt" / "run_results.json")
    results = json.loads(results_path.read_text())["results"]
    _record_dbt_failures(run, target, results)
    _record_model_snapshots(run, results)
    if result.returncode != 0:
        bad = [r for r in results if r["status"] in ("error", "fail")]
        raise StepFailed(f"dbt build failed: {len(bad)} of {len(results)} nodes errored or failed")


def publish(run: Run) -> None:
    path = run.ws.lake / "published.json"
    published = json.loads(path.read_text()) if path.exists() else {}
    for table in run.config["gold_tables"]:
        published[table] = {"published_at": _iso(datetime.now(UTC)), "run_id": run.run_id}
        run.log(f"published gold.{table}")
    path.write_text(json.dumps(published, indent=2))


STEP_FUNCTIONS = {
    "fetch": fetch,
    "freshness": freshness,
    "contracts": contracts,
    "stream_to_bronze": stream_to_bronze,
    "dbt_build": dbt_build,
    "publish": publish,
}


# --- lake ---------------------------------------------------------------------


def _write_bronze(run: Run, contract: Contract, rows: list[dict[str, Any]]) -> None:
    schema, table = contract.table.split(".")
    columns = {f.name: DUCKDB_TYPES[f.type] for f in contract.fields}
    columns |= {
        "_kafka_partition": "INTEGER",
        "_kafka_offset": "BIGINT",
        "_kafka_timestamp": "TIMESTAMPTZ",
        "_ingested_at": "TIMESTAMPTZ",
    }
    ingested = datetime.now(UTC).isoformat()
    staged = run.folder / f"_{table}.jsonl"
    with staged.open("w", newline="\n") as file:
        for offset, row in enumerate(rows):
            meta = {
                "_kafka_partition": offset % 3,
                "_kafka_offset": offset,
                "_kafka_timestamp": ingested,
                "_ingested_at": ingested,
            }
            file.write(json.dumps({**row, **meta}, default=str) + "\n")
    ddl = ", ".join(f'"{name}" {kind}' for name, kind in columns.items())
    spec = ", ".join(f"'{name}': '{kind}'" for name, kind in columns.items())
    with _connect(run.ws.lake_db) as con:
        con.execute(f"create schema if not exists {schema}")
        con.execute(f"create or replace table {schema}.{table} ({ddl})")
        if rows:
            path = staged.as_posix()
            con.execute(
                f"insert into {schema}.{table} by name select * from "
                f"read_json('{path}', columns={{{spec}}}, format='newline_delimited')"
            )
    staged.unlink()
    _snapshot(run, contract.table, "append", added=len(rows), schema=list(columns.items()))


def _write_quarantine(run: Run, rows: list[dict[str, Any]]) -> None:
    with _connect(run.ws.lake_db) as con:
        con.execute("create schema if not exists bronze")
        con.execute(
            "create table if not exists bronze.quarantine (contract varchar, topic varchar, "
            "kafka_partition integer, kafka_offset bigint, raw_value varchar, reason varchar, "
            "_ingested_at timestamptz)"
        )
        now = datetime.now(UTC)
        con.executemany(
            "insert into bronze.quarantine values (?, ?, ?, ?, ?, ?, ?)",
            [[r["contract"], r["topic"], 0, r["kafka_offset"], r["raw_value"], r["reason"], now] for r in rows],
        )
        total = con.execute("select count(*) from bronze.quarantine").fetchone()[0]
    if rows:
        _snapshot(
            run,
            "bronze.quarantine",
            "append",
            added=len(rows),
            total=total,
            schema=[
                ("contract", "VARCHAR"),
                ("topic", "VARCHAR"),
                ("raw_value", "VARCHAR"),
                ("reason", "VARCHAR"),
            ],
        )


def _snapshot(run: Run, table: str, operation: str, *, added: int, schema: list, total: int | None = None) -> None:
    path = run.ws.lake / "history.json"
    history = json.loads(path.read_text()) if path.exists() else {}
    snapshots = history.setdefault(table, [])
    parent = snapshots[-1]["snapshot_id"] if snapshots else None
    digest = hashlib.sha256(f"{table}:{run.run_id}:{run.attempt}".encode()).hexdigest()
    snapshots.append(
        {
            "snapshot_id": int(digest[:15], 16),
            "parent_id": parent,
            "committed_at": _iso(datetime.now(UTC)),
            "run_id": run.run_id,
            "operation": operation,
            "added_records": added,
            "total_records": total if total is not None else added,
            "schema": [{"name": n, "type": t} for n, t in schema],
        }
    )
    path.write_text(json.dumps(history, indent=2))


def _record_model_snapshots(run: Run, results: list[dict[str, Any]]) -> None:
    built = [r["unique_id"] for r in results if r["unique_id"].startswith("model.") and r["status"] == "success"]
    if not built:
        return
    manifest = json.loads((run.folder / "dbt" / "target" / "manifest.json").read_text())
    with _connect(run.ws.lake_db, read_only=True) as con:
        for unique_id in built:
            node = manifest["nodes"][unique_id]
            schema, name = node["schema"], node["alias"] or node["name"]
            rows = con.execute(f'select count(*) from {schema}."{name}"').fetchone()[0]
            columns = con.execute(
                "select column_name, data_type from information_schema.columns "
                "where table_schema = ? and table_name = ? order by ordinal_position",
                [schema, name],
            ).fetchall()
            _snapshot(run, f"{schema}.{name}", "overwrite", added=rows, total=rows, schema=columns)


def _record_dbt_failures(run: Run, target: Path, results: list[dict[str, Any]]) -> None:
    """Keep a few failing rows per failed test, like `dbt test --store-failures`.

    For a uniqueness failure on a staging model, also keep the bronze rows behind
    the first duplicate key, compared after the same normalisation staging does.
    """
    manifest_path = target / "manifest.json"
    if not manifest_path.exists():
        return
    manifest = json.loads(manifest_path.read_text())
    failures = []
    with _connect(run.ws.lake_db, read_only=True) as con:
        for result in results:
            if result["status"] not in ("fail", "error") or not result["unique_id"].startswith("test."):
                continue
            node = manifest["nodes"].get(result["unique_id"], {})
            entry = {
                "test": result["unique_id"],
                "status": result["status"],
                "failures": result.get("failures"),
                "message": result.get("message"),
                "model": next((d for d in node.get("depends_on", {}).get("nodes", []) if d.startswith("model.")), None),
                "rows": [],
                "source_rows": [],
            }
            sql = result.get("compiled_code") or node.get("compiled_code")
            if sql and result["status"] == "fail":
                cursor = con.execute(f"select * from ({sql}) as failing limit 5")
                names = [d[0] for d in cursor.description]
                entry["rows"] = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
                entry["source_rows"] = _source_rows(con, manifest, node, entry)
            failures.append(entry)
    (run.folder / "dbt" / "failures.json").write_text(json.dumps(failures, indent=2, default=str))


def _source_rows(con, manifest: dict, test: dict, entry: dict) -> list[dict[str, Any]]:
    kwargs = (test.get("test_metadata") or {}).get("kwargs") or {}
    columns = kwargs.get("columns") or ([kwargs["column_name"]] if kwargs.get("column_name") else [])
    model = manifest["nodes"].get(entry["model"] or "", {})
    sources = [d for d in model.get("depends_on", {}).get("nodes", []) if d.startswith("source.")]
    if not (columns and entry["rows"] and len(sources) == 1):
        return []
    source = manifest["sources"][sources[0]]
    table = f'{source["schema"]}."{source["name"]}"'
    present = {r[0] for r in con.execute(f"describe {table}").fetchall()}
    keys = [c for c in columns if c in present and c in entry["rows"][0]]
    if not keys:
        return []
    where = " and ".join(
        f"lower(replace(cast(\"{c}\" as varchar), ' ', '_')) = lower(replace(?, ' ', '_'))" for c in keys
    )
    values = [str(entry["rows"][0][c]) for c in keys]
    cursor = con.execute(f"select * from {table} where {where} limit 6", values)
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _stale_outputs(ws: Workspace) -> list[dict[str, Any]]:
    path = ws.lake / "published.json"
    published = json.loads(path.read_text()) if path.exists() else {}
    config = yaml.safe_load((ws.repo / "pipeline.yml").read_text())
    return [
        {"table": f"gold.{t}", "last_published_at": published.get(t, {}).get("published_at")}
        for t in config.get("gold_tables", [])
    ]


# --- helpers ------------------------------------------------------------------


def _connect(path: Path, read_only: bool = False):
    return duckdb.connect(str(path), read_only=read_only, config={"TimeZone": "UTC"})


def _spark_conf(path: Path) -> dict[str, str]:
    conf = {}
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            key, _, value = line.partition(" ")
            conf[key] = value.strip()
    return conf


def _memory_mb(value: str) -> int:
    value = value.strip().lower()
    if value.endswith("g"):
        return int(float(value[:-1]) * 1024)
    if value.endswith("m"):
        return int(float(value[:-1]))
    return int(value) // (1024 * 1024)


def _partition(contract: Contract, row: dict[str, Any]) -> Any:
    value = row.get(contract.partition_field)
    if contract.partition_transform == "day" and isinstance(value, datetime):
        return value.date()
    if contract.partition_transform == "month" and isinstance(value, datetime):
        return (value.year, value.month)
    return value


def _reason(status: int) -> str:
    return {
        500: "Internal Server Error",
        502: "Bad Gateway",
        503: "Service Unavailable",
        504: "Gateway Timeout",
    }.get(status, "Error")


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
