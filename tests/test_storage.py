from datetime import datetime, timedelta, timezone

import pytest

from proactive_agent import (
    CooldownPolicy,
    ProactiveEngine,
    RuleBasedLLM,
    SQLiteStore,
)


@pytest.mark.asyncio
async def test_sqlite_store_persists_across_engine_restarts(tmp_path):
    db_file = tmp_path / "state.db"
    clock = [datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)]

    store1 = SQLiteStore(db_file)
    engine1 = ProactiveEngine(
        llm=RuleBasedLLM(),
        policy=CooldownPolicy(min_idle_seconds=10, cooldown_seconds=0),
        store=store1,
        max_events_per_session=5,
        now_fn=lambda: clock[0],
    )
    engine1.record_message("s-persist", "user", "Hi there")
    engine1.record_message("s-persist", "proactive", "Need help?")
    for i in range(7):
        engine1.record_event("s-persist", f"ev_{i}", {"idx": i})
    store1.close()

    # Recreate engine from same SQLite DB
    store2 = SQLiteStore(db_file)
    engine2 = ProactiveEngine(
        llm=RuleBasedLLM(),
        policy=CooldownPolicy(min_idle_seconds=10, cooldown_seconds=0),
        store=store2,
        now_fn=lambda: clock[0] + timedelta(seconds=30),
    )
    assert "s-persist" in engine2.list_sessions()
    state = engine2.get_state("s-persist")
    assert state.consecutive_proactive_count == 1
    assert state.total_proactive_today == 1
    assert len(engine2.get_messages("s-persist")) == 2
    # Pruned to max_events_per_session=5
    events = engine2.get_events("s-persist")
    assert len(events) == 5
    assert events[-1].kind == "ev_6"
    store2.close()
