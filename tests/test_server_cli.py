import json
import urllib.request

from proactive_agent import (
    CooldownPolicy,
    ProactiveEngine,
    ProactiveSidecarServer,
    RuleBasedLLM,
)
from proactive_agent.cli import main as cli_main


def test_sidecar_server_endpoints():
    engine = ProactiveEngine(
        llm=RuleBasedLLM(default_agent="followup"),
        policy=CooldownPolicy(min_idle_seconds=0, cooldown_seconds=0),
    )
    server = ProactiveSidecarServer(engine=engine, host="127.0.0.1", port=0)
    host, port = server.start(blocking=False)
    base = f"http://{host}:{port}"

    try:
        # /health
        with urllib.request.urlopen(f"{base}/health") as r:
            assert r.status == 200
            assert json.loads(r.read())["status"] == "ok"

        # POST /events
        req = urllib.request.Request(
            f"{base}/events",
            data=json.dumps({"session_id": "s9", "kind": "page_view"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as r:
            assert r.status == 201

        # POST /sessions/s9/evaluate
        req_eval = urllib.request.Request(
            f"{base}/sessions/s9/evaluate",
            data=json.dumps({"mode": "autonomous"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_eval) as r:
            data = json.loads(r.read())
            assert data["should_act"] is True
            assert data["target_agent"] == "followup"

        # GET /sessions/s9/state
        with urllib.request.urlopen(f"{base}/sessions/s9/state") as r:
            state = json.loads(r.read())
            assert state["session_id"] == "s9"
            assert state["total_proactive_today"] == 1
    finally:
        server.stop()


def test_cli_demos_exit_zero(capsys):
    assert cli_main(["demo", "chat"]) == 0
    assert cli_main(["demo", "autonomous"]) == 0
    out = capsys.readouterr().out
    assert "retention_agent" in out
