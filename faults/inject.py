"""Plant a fault in a sandbox copy of Grainflow, run the pipeline so it really
fails, then (unless --no-triage) run Triage on that failure.

    uv run python faults/inject.py --fault spark_oom_backfill
    uv run python faults/inject.py --list
"""

from triage.cli import inject_main

if __name__ == "__main__":
    inject_main()
