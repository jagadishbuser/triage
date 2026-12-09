from triage.sandbox import upstream


def plant(ws):
    upstream.update_manifest(ws.upstream, "noaa", last_arrival_minutes_ago=30 * 60)
