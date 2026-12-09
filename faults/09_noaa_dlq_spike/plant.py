import random

from triage.sandbox import upstream


def plant(ws):
    records = upstream.read_records(ws.upstream, "noaa")
    rng = random.Random(9)
    for record in rng.sample(records, int(len(records) * 0.15)):
        record["temperature_c"] = 999.9
    upstream.write_source(ws.upstream, "noaa", records, upstream.read_manifest(ws.upstream, "noaa"))
