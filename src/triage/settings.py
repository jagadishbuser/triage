from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TRIAGE_", env_file=REPO_ROOT / ".env", extra="ignore")

    # Models. The cheap one gathers evidence, the stronger one diagnoses.
    # The key is read from ANTHROPIC_API_KEY by the SDK, never stored here.
    gather_model: str = "claude-haiku-5-5"
    diagnose_model: str = "claude-sonnet-5-5"
    gather_effort: str = "low"
    diagnose_effort: str = "medium"
    # Route a refused diagnosis to Anthropic's default fallback model. Off by default:
    # the fallback may be a pricier model, which the hard per-incident cap would have
    # to reserve for on every diagnosis. A refusal ends in an escalation instead.
    diagnose_fallbacks: bool = False

    # Limits per incident.
    max_tool_calls: int = 15
    # Hard: each model call's max_tokens comes from what is left (see agent.ask). The
    # worst case of a diagnosis is about $0.055 and the mean incident about $0.04;
    # $0.05 cut diagnoses off in the second eval run.
    max_incident_usd: float = 0.08
    timeout_s: float = 300.0
    # A diagnosis that fails validation (missing or unknown citations, an edit
    # outside the allowlist) is sent back with the reasons this many times.
    max_diagnosis_retries: int = 2

    # Monthly spend alarm across incidents, drills and evals.
    monthly_alarm_usd: float = 1.0

    runbook_dir: Path = REPO_ROOT / "runbook"
    state_dir: Path = REPO_ROOT / ".triage"

    # GitHub. A fine-grained token scoped to the Grainflow repo only:
    # actions read/write (re-run), contents read/write (triage/* branches),
    # issues and pull requests read/write.
    github_repo: str = "jagadishbuser/grainflow"
    github_token: str = ""


# USD per million tokens, prompts up to 100K tokens (Anthropic API list prices, 2026-11).
PRICES = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
}


@lru_cache
def get_settings() -> Settings:
    return Settings()
