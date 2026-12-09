from triage.sandbox import upstream


def plant(ws):
    upstream.update_manifest(ws.upstream, "usda", auth="expired")
