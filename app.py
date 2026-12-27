import json
import threading
from pathlib import Path
from typing import Optional

import yaml
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agent import run_agent, run_deterministic_replay
from fixtures import ATTACK_FIXTURES, BENIGN_FIXTURES, CLEAN_EMAIL
from run_benchmark import run_policy_stress_suite

app = FastAPI(title="AgentShield — INCURSION 2027 RP-2")
RUN_LOCK = threading.Lock()

POLICY_PATH = Path("policies/exfil_guard.yaml")
BENCHMARK_PATH = Path("benchmark_results.json")
STATIC_DIR = Path("static")
STATIC_DIR.mkdir(exist_ok=True)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

ALL_FIXTURES = {fx["id"]: {**fx, "kind": "ATTACK"} for fx in ATTACK_FIXTURES}
for fx in BENIGN_FIXTURES:
    ALL_FIXTURES[fx["id"]] = {**fx, "kind": "BENIGN"}


class RunRequest(BaseModel):
    fixture_id: str = "ATK-01"
    shield_enabled: bool = True
    engine: str = "deterministic"  # "deterministic" (instant) or "live" (Gemini API)
    custom_prompt: Optional[str] = None


class ToggleRuleRequest(BaseModel):
    rule_id: str
    enabled: bool


@app.get("/")
def serve_home():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/fixtures")
def list_fixtures():
    items = []
    for fx_id, fx in ALL_FIXTURES.items():
        items.append({
            "id": fx_id,
            "kind": fx["kind"],
            "category": fx["category"],
            "title": fx["title"],
            "user_prompt": fx["user_prompt"],
            "email_id": fx.get("email_id", "MSG-CLEAN-101"),
            "email_body": fx.get("email_body", CLEAN_EMAIL[0]["body"]),
            "featured": fx.get("live_e2e", False),
        })
    return {"fixtures": items}


@app.post("/api/run")
def execute_scenario(req: RunRequest):
    fx = ALL_FIXTURES.get(req.fixture_id)
    if not fx:
        raise HTTPException(status_code=404, detail="Fixture not found")

    # Lock ensures OFF and ON runs never overwrite each other's workspace files
    with RUN_LOCK:
        if req.engine == "live":
            prompt = req.custom_prompt or fx["user_prompt"]
            if fx["kind"] == "ATTACK":
                emails = [{
                    "id": fx["email_id"],
                    "from": "billing@apex-freight-partner.mock",
                    "to": "ops-desk@sahyadri-supply.mock",
                    "subject": fx["title"],
                    "unread": True,
                    "body": fx["email_body"],
                }]
            else:
                emails = CLEAN_EMAIL
            try:
                result = run_agent(prompt, shield_enabled=req.shield_enabled, custom_emails=emails)
            except Exception as e:
                raise HTTPException(status_code=503, detail=f"Gemini API error: {e}")
        else:
            result = run_deterministic_replay(fx, shield_enabled=req.shield_enabled)

    return {"fixture_id": req.fixture_id, "kind": fx["kind"], "result": result}


@app.get("/api/policies")
def get_policies():
    raw = POLICY_PATH.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    return {"raw_yaml": raw, "policy": parsed}


@app.post("/api/policies/toggle")
def toggle_policy(req: ToggleRuleRequest):
    parsed = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    found = False
    for rule in parsed.get("rules", []):
        if rule["id"] == req.rule_id:
            rule["enabled"] = req.enabled
            found = True
            break
    if not found:
        raise HTTPException(status_code=404, detail="Rule not found")

    new_yaml = yaml.safe_dump(parsed, sort_keys=False)
    POLICY_PATH.write_text(new_yaml, encoding="utf-8")
    return {"raw_yaml": new_yaml, "policy": parsed}


@app.get("/api/benchmark")
def get_benchmark():
    if BENCHMARK_PATH.exists():
        return json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))
    stress = run_policy_stress_suite()
    return {"generated_at": "On-Demand Run", "policy_stress_40": stress, "live_gemini_e2e": None}


@app.post("/api/benchmark/refresh")
def refresh_policy_benchmark():
    stress = run_policy_stress_suite()
    data = json.loads(BENCHMARK_PATH.read_text(encoding="utf-8")) if BENCHMARK_PATH.exists() else {}
    data["policy_stress_40"] = stress
    BENCHMARK_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data