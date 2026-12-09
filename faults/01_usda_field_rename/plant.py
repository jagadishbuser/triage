from triage.sandbox import upstream


def plant(ws):
    records = upstream.read_records(ws.upstream, "usda")
    for record in records:
        record["condition_category"] = record.pop("condition_class")
    upstream.write_source(ws.upstream, "usda", records, upstream.read_manifest(ws.upstream, "usda"))
