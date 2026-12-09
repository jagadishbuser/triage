from triage.sandbox import upstream

BODY = "<html><body><h1>503 Service Unavailable</h1>No server is available to handle this request.</body></html>"


def plant(ws):
    upstream.update_manifest(ws.upstream, "cbot", fail_attempts=1, fail_status=503, fail_body=BODY)
