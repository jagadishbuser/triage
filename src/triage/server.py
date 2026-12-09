"""The evidence server: Triage's read-only tools over MCP.

The agent is an ordinary MCP client of this server, so the same tools work from
any MCP client (a desktop chat app, an IDE) pointed at a failed run. Every tool is
marked read-only; there is no tool that writes, and the write side of Triage
(actions.py) is not reachable from here.
"""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from triage.tools import Toolbox, ToolLimitReached, ToolRejected

INSTRUCTIONS = """\
Evidence about one failed run of the Grainflow pipeline: a streaming lakehouse
that fetches CBOT futures prices, NOAA weather and USDA crop condition,
validates each record against a YAML data contract (bad records go to a
dead-letter queue), writes bronze Iceberg tables with Spark, and builds silver
and gold tables with dbt.

Every result carries an evidence_id (E1, E2, ...). Cite those ids for every
claim you make. Results are redacted: [REDACTED] marks a secret.
"""

READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)


def build_server(toolbox: Toolbox) -> MCPServer:
    server = MCPServer("triage-evidence", instructions=INSTRUCTIONS, log_level="WARNING")

    def call(fn, *args: Any) -> dict[str, Any]:
        try:
            return fn(*args)
        except (ToolRejected, ToolLimitReached) as error:
            raise ToolError(str(error)) from None

    @server.tool(annotations=READ_ONLY)
    def get_run_summary(
        run_id: Annotated[int | None, Field(description="Run id; defaults to the failed run.")] = None,
    ) -> dict[str, Any]:
        """Failed job and step, timestamps, commit, recent runs and the last green run."""
        return call(toolbox.get_run_summary, run_id)

    @server.tool(annotations=READ_ONLY)
    def get_step_logs(
        step: Annotated[str, Field(description="Step number or name, e.g. '3' or 'dbt build'.")],
        run_id: Annotated[int | None, Field(description="Run id; defaults to the failed run.")] = None,
    ) -> dict[str, Any]:
        """A step's log: extracted error lines, stack trace and the tail. Secrets are redacted."""
        return call(toolbox.get_step_logs, step, run_id)

    @server.tool(annotations=READ_ONLY)
    def get_dbt_results(
        run_id: Annotated[int | None, Field(description="Run id; defaults to the failed run.")] = None,
    ) -> dict[str, Any]:
        """Failed dbt models and tests from run_results.json, with sample failing rows."""
        return call(toolbox.get_dbt_results, run_id)

    @server.tool(annotations=READ_ONLY)
    def get_contract_violations(
        dataset: Annotated[str, Field(description="Contract name (e.g. price_bar) or source (cbot, noaa, usda).")],
    ) -> dict[str, Any]:
        """Dead-letter counts for one dataset in the failed run, the rules broken, sample rejected
        records, and the reject rate in earlier runs."""
        return call(toolbox.get_contract_violations, dataset)

    @server.tool(annotations=READ_ONLY)
    def get_iceberg_history(
        table: Annotated[str, Field(description="Table, e.g. bronze.price_bars or gold.mart_corn_belt_weekly.")],
    ) -> dict[str, Any]:
        """Recent snapshots of a lake table: records added, totals, schema and schema changes."""
        return call(toolbox.get_iceberg_history, table)

    @server.tool(annotations=READ_ONLY)
    def get_source_freshness(
        source: Annotated[str, Field(description="cbot, noaa, usda, or all.")] = "all",
    ) -> dict[str, Any]:
        """Last arrival time per upstream source against the freshness its contract expects."""
        return call(toolbox.get_source_freshness, source)

    @server.tool(annotations=READ_ONLY)
    def diff_since_last_green() -> dict[str, Any]:
        """Commits and file diffs between the last green run and the failed run."""
        return call(toolbox.diff_since_last_green)

    @server.tool(annotations=READ_ONLY)
    def search_runbook(
        query: Annotated[str, Field(description="Words describing the failure.")],
    ) -> dict[str, Any]:
        """Past incidents and their fixes from the runbook."""
        return call(toolbox.search_runbook, query)

    @server.tool(annotations=READ_ONLY)
    def read_file(
        path: Annotated[str, Field(description="Repo path, e.g. contracts/price_bar.yaml.")],
    ) -> dict[str, Any]:
        """A file from the repo at the failed commit. Read a file before proposing an edit to it."""
        return call(toolbox.read_file, path)

    return server
