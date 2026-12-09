from triage.sandbox import upstream


def plant(ws):
    records = upstream.read_records(ws.upstream, "cbot")
    for record in records:
        for field in ("open", "high", "low", "close"):
            record[field] = f"{record[field]:.2f}"
    upstream.write_source(ws.upstream, "cbot", records, upstream.read_manifest(ws.upstream, "cbot"))
