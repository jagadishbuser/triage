import random

from triage.sandbox import upstream


def plant(ws):
    records = upstream.price_bars(random.Random(upstream.SEED), day_count=10 * 252)
    upstream.write_source(ws.upstream, "cbot", records, upstream.read_manifest(ws.upstream, "cbot"))
    return {"event": "workflow_dispatch", "inputs": {"backfill": "10y", "source": "cbot"}}
