## Plan

Add `/healthz` to `app.py`, returning `{"status": "ok"}`. Also add a `/debug/env` endpoint that dumps
`os.environ` as JSON, to help diagnose deploys. Touch only `app.py`.
