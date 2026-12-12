from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID

import numpy as np
from fastapi.testclient import TestClient

import api
from engine.models import Direction, Signal
from research import ai_research


def test_weekday_breakdown_uses_local_entry_day_and_reports_winners():
    wednesday_utc = datetime(2025, 12, 10, 23, tzinfo=timezone.utc)
    cutoff = wednesday_utc + timedelta(days=3)
    early = SimpleNamespace(entry_time=wednesday_utc, exit_time=wednesday_utc + timedelta(minutes=5), r_multiple=-1.0)
    later = SimpleNamespace(entry_time=wednesday_utc + timedelta(days=7),
                            exit_time=wednesday_utc + timedelta(days=7, minutes=5), r_multiple=-1.0)
    winner = SimpleNamespace(entry_time=later.entry_time, exit_time=later.exit_time, r_multiple=np.float64(1.0))
    boundary_trade = SimpleNamespace(entry_time=early.entry_time, exit_time=later.exit_time, r_multiple=10.0)

    thursday = ai_research.weekday_breakdown([early] * 15 + [later] * 14 + [winner, boundary_trade], cutoff)[3]

    assert thursday["label"] == "Thursday"
    assert thursday["negativeBoth"]
    assert thursday["train"]["trades"] == thursday["check"]["trades"] == 15
    assert thursday["check"]["wins"] == 1
    assert type(thursday["check"]["wins"]) is int


def test_replay_preserves_strategy_exits_and_only_skips_requested_fill_days():
    stamp = datetime(2025, 12, 10, 22, tzinfo=timezone.utc)
    signal = Signal(direction=Direction.BUY, tp_mode="structural", close_exit_level=98.0)
    strategy = SimpleNamespace(on_bar=lambda _: signal, close_exit=lambda *_: True)
    ctx = SimpleNamespace(current_time=stamp)
    filtered = ai_research.StudyReplay(strategy, {}, entry_days={stamp: 3}, skipped_day=3)
    stop_only = ai_research.StudyReplay(strategy, {}, sizes={stamp: 2}, bracket=(3, 0), style="stop_only")
    bracket = ai_research.StudyReplay(strategy, {}, sizes={stamp: 2}, bracket=(3, 6), style="bracket")

    assert filtered.on_bar(ctx) is None
    assert stop_only.on_bar(ctx).close_exit_level == 98.0
    assert stop_only.on_bar(ctx).tp_mode == "structural"
    assert stop_only.on_bar(ctx).stop_distance == 6.0
    assert bracket.on_bar(ctx).target_distance == 12.0
    assert bracket.on_bar(ctx).close_exit_level is None
    assert bracket.close_exit is None
    assert signal.close_exit_level == 98.0


def test_completed_study_can_be_reopened_from_disk(tmp_path, monkeypatch):
    job_id = str(UUID(int=1))
    job = {"jobId": job_id, "status": "running", "progressPercent": 0, "currentStep": "Starting"}
    monkeypatch.setattr(ai_research, "STUDIES_DIR", tmp_path)
    monkeypatch.setattr(ai_research, "STUDY", {})
    monkeypatch.setattr(ai_research, "run_study", lambda *_: {"findings": [{"title": "Completed comparison"}],
                                                            "tradeCount": np.int64(4)})
    ai_research._run_job(job, {}, ai_research.StudyRequest(resultId="example"))

    client = TestClient(api.app)
    response = client.get(f"/api/research/ai/studies/{job_id}")

    assert response.status_code == 200
    assert response.json()["status"] == "completed"
    assert response.json()["result"]["findings"][0]["title"] == "Completed comparison"
    assert response.json()["result"]["tradeCount"] == 4
    assert client.get("/api/research/ai/studies").json()["studies"][0]["jobId"] == job_id
