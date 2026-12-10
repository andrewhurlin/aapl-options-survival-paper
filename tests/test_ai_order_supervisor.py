import json

from ai_order_supervisor import AIOrderSupervisor


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, content):
        self.content = content
        self.calls = []

    def post(self, url, headers, json, timeout):
        self.calls.append((url, headers, json, timeout))
        return FakeResponse({
            "choices": [{"message": {"content": self.content}}],
        })


def test_ai_recommendation_uses_configured_compatible_endpoint(tmp_path):
    session = FakeSession(json.dumps({
        "action": "replace",
        "quantity": 2,
        "limit_price": 2.45,
        "reason": "Reduce the unfilled entry quantity.",
    }))
    supervisor = AIOrderSupervisor(
        api_key="test-key",
        base_url="https://llm.example/v1",
        model="test-model",
        session=session,
        state_path=tmp_path / "supervisor.json",
    )

    recommendation = supervisor.recommend(
        {
            "id": 12,
            "class": "option",
            "option_symbol": "AAPL270115C00250000",
            "side": "buy_to_open",
            "quantity": 3,
            "exec_quantity": 0,
            "price": 2.5,
        },
        {"bid": 2.4, "ask": 2.5},
        0,
    )

    assert recommendation == {
        "action": "replace",
        "quantity": 2,
        "limit_price": 2.45,
        "reason": "Reduce the unfilled entry quantity.",
    }
    url, headers, payload, timeout = session.calls[0]
    assert url == "https://llm.example/v1/chat/completions"
    assert headers["Authorization"] == "Bearer test-key"
    assert payload["model"] == "test-model"
    assert timeout == 20


def test_ai_review_cooldown_is_per_order():
    supervisor = AIOrderSupervisor(
        api_key="test-key",
        model="test-model",
        review_cooldown_seconds=60,
        state_path="unused-ai-state.json",
    )

    assert supervisor.should_review(1, now=100)
    assert not supervisor.should_review(1, now=130)
    assert supervisor.should_review(2, now=130)
    assert supervisor.should_review(1, now=160)


def test_pending_replacement_survives_supervisor_restart(tmp_path):
    state_path = tmp_path / "supervisor.json"
    supervisor = AIOrderSupervisor(
        api_key="test-key",
        model="test-model",
        state_path=state_path,
    )
    supervisor.remember_replacement(
        {
            "id": 12,
            "class": "option",
            "option_symbol": "AAPL270115C00250000",
            "side": "buy_to_open",
            "type": "limit",
            "duration": "gtc",
        },
        {
            "action": "replace",
            "quantity": 2,
            "limit_price": 2.45,
            "reason": "Reduce unfilled quantity.",
        },
    )

    restarted = AIOrderSupervisor(
        api_key="test-key",
        model="test-model",
        state_path=state_path,
    )

    assert restarted.pending_replacements["12"]["stage"] == "cancel_pending"
    restarted.update_replacement_stage("12", "replacement_pending")
    restarted.clear_replacement("12")
    assert restarted.pending_replacements == {}


def test_ai_daily_summary_is_text_for_precomputed_metrics(tmp_path):
    session = FakeSession("Activity was modest, with one profitable partial exit.")
    supervisor = AIOrderSupervisor(
        api_key="test-key",
        base_url="https://llm.example/v1",
        model="test-model",
        session=session,
        state_path=tmp_path / "supervisor.json",
    )

    summary = supervisor.summarize_daily_report({
        "date": "2026-12-10",
        "filled_order_count": 2,
        "realized_pnl": 149.35,
    })

    assert summary == "Activity was modest, with one profitable partial exit."
    assert session.calls[0][2]["temperature"] == 0
