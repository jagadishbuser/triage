"""The fault library: plant a known fault in a sandbox and make the pipeline fail.

Each fault lives in faults/<nn>_<name>/ with three files:

    fault.yml        what it simulates and where it comes from
    answer_key.yml   the right category, culprit and action, for grading
    plant.py         plant(ws) -> run options; edits the repo and/or upstream

A scenario starts from a base workspace with two green runs and an unrelated
commit between them (so "what changed" is never trivially the fault), plants
the fault, and runs the pipeline. If the run does not fail, the fault is broken
and inject raises.
"""

from __future__ import annotations

import importlib.util
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from triage.sandbox.pipeline import Workspace, create_workspace, run_pipeline
from triage.settings import REPO_ROOT

FAULTS_DIR = REPO_ROOT / "faults"
TEMPLATE = REPO_ROOT / "sandbox" / "grainflow"


@dataclass(frozen=True)
class Fault:
    name: str
    number: int
    folder: Path
    title: str
    description: str
    provenance: str
    answer: dict[str, Any]

    def plant(self, ws: Workspace) -> dict[str, Any]:
        spec = importlib.util.spec_from_file_location(f"fault_{self.name}", self.folder / "plant.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.plant(ws) or {}


@dataclass
class Scenario:
    fault: Fault
    ws: Workspace
    run_id: int
    summary: dict[str, Any]


def list_faults() -> list[Fault]:
    faults = []
    for folder in sorted(p for p in FAULTS_DIR.iterdir() if (p / "fault.yml").exists()):
        meta = yaml.safe_load((folder / "fault.yml").read_text())
        answer = yaml.safe_load((folder / "answer_key.yml").read_text())
        number, _, name = folder.name.partition("_")
        faults.append(
            Fault(
                name=name,
                number=int(number),
                folder=folder,
                title=meta["title"],
                description=" ".join(meta["description"].split()),
                provenance=meta.get("provenance", "planted"),
                answer=answer,
            )
        )
    return faults


def get_fault(name: str) -> Fault:
    for fault in list_faults():
        if name in (fault.name, str(fault.number), f"{fault.number:02d}_{fault.name}"):
            return fault
    known = ", ".join(f.name for f in list_faults())
    raise KeyError(f"No fault {name!r}. Faults: {known}.")


def prepare_base(root: Path, template: Path = TEMPLATE) -> Workspace:
    """Two green runs with an unrelated commit between them."""
    ws = create_workspace(root, template)
    first = run_pipeline(ws)
    if first["conclusion"] != "success":
        raise RuntimeError(f"The sandbox baseline run failed: {first['jobs'][0]['steps']}")
    ops = ws.repo / "docs" / "ops.md"
    ops.parent.mkdir(exist_ok=True)
    ops.write_text(
        "# Operations\n\nNASS publishes Crop Progress on Mondays at 4pm ET; the crop_condition load runs after it.\n"
    )
    ws.commit_all("Note when NASS publishes Crop Progress in the ops doc")
    second = run_pipeline(ws)
    if second["conclusion"] != "success":
        raise RuntimeError("The sandbox baseline run failed after the docs commit.")
    return ws


def inject(fault: Fault, root: Path, base: Path | None = None) -> Scenario:
    """Copy a prepared base (or build one), plant the fault, run the pipeline until it fails."""
    if base is not None:
        if root.exists():
            shutil.rmtree(root)
        shutil.copytree(base, root)
        ws = Workspace(root)
    else:
        ws = prepare_base(root)
    options = fault.plant(ws)
    summary = run_pipeline(ws, event=options.get("event", "schedule"), inputs=options.get("inputs"))
    if summary["conclusion"] != "failure":
        raise RuntimeError(f"Fault {fault.name} was planted but the pipeline did not fail.")
    return Scenario(fault, ws, summary["run_id"], summary)


def copy_scenario(scenario: Scenario, root: Path) -> Scenario:
    """An independent copy, so each eval trial can open branches and re-run freely."""
    if root.exists():
        shutil.rmtree(root)
    shutil.copytree(scenario.ws.root, root)
    return Scenario(scenario.fault, Workspace(root), scenario.run_id, scenario.summary)
