from datetime import datetime, timedelta

from triage.sandbox import upstream


def plant(ws):
    records = upstream.read_records(ws.upstream, "usda")
    latest = max(r["week_ending"] for r in records)
    revisions = []
    for record in records:
        if record["week_ending"] == latest and record["condition_class"] in ("GOOD", "EXCELLENT"):
            revised = dict(record)
            revised["condition_class"] = record["condition_class"].title()
            revised["pct"] = record["pct"] + (1.0 if record["condition_class"] == "GOOD" else -1.0)
            loaded = datetime.fromisoformat(record["nass_load_time"]) + timedelta(days=2)
            revised["nass_load_time"] = loaded.isoformat()
            revisions.append(revised)
    upstream.write_source(ws.upstream, "usda", records + revisions, upstream.read_manifest(ws.upstream, "usda"))
