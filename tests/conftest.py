"""Shared fixtures. Sandboxes are built once per test session: a base with two
green runs, then each fault planted on a copy of it."""

from pathlib import Path

import pytest

from triage.faults import get_fault, inject, prepare_base
from triage.settings import Settings


@pytest.fixture(scope="session")
def sandbox_root(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("sandbox")


@pytest.fixture(scope="session")
def base(sandbox_root):
    return prepare_base(sandbox_root / "base")


@pytest.fixture(scope="session")
def scenario(sandbox_root, base):
    """scenario("mart_all_states") -> a failed run with that fault, built once per session."""
    built = {}

    def get(name):
        if name not in built:
            built[name] = inject(get_fault(name), sandbox_root / "faults" / name, base=base.root)
        return built[name]

    return get


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(state_dir=tmp_path / "state", diagnose_fallbacks=False)
