from datetime import datetime
from zoneinfo import ZoneInfo

from daily_email_report import DailyEmailReporter


class FakeMarket:
    def quotes(self, symbols):
        return {
            "quotes": {
                "quote": [
                    {"symbol": symbol, "bid": 5.5, "ask": 5.6}
                    for symbol in symbols
                ]
            }
        }


class FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.messages = []
        self.started_tls = False
        self.__class__.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def ehlo(self):
        pass

    def starttls(self, context):
        self.started_tls = context is not None

    def login(self, username, password):
        self.username = username
        self.password = password

    def send_message(self, message):
        self.messages.append(message)


def test_report_tracks_fill_deltas_and_sends_only_once_per_day(tmp_path):
    FakeSMTP.instances.clear()
    position_state = tmp_path / "position_exit_state.json"
    position_state.write_text(
        '{"version":1,"positions":{"AAPL270115C00250000":{'
        '"asset_type":"option","initial_quantity":2,'
        '"initial_cost_basis":1000,"closed_quantity":1,'
        '"realized_proceeds":650,"order_fills":{}}}}'
    )
    reporter = DailyEmailReporter(
        smtp_host="smtp.example.test",
        smtp_port=587,
        smtp_username="paper-user",
        smtp_password="paper-password",
        sender="paper@example.test",
        recipient="owner@example.test",
        state_path=tmp_path / "daily_report.json",
        exit_state_path=position_state,
        ai_summarizer=lambda _metrics: "One partial exit was profitable.",
        smtp_factory=FakeSMTP,
    )
    orders = [
        {
            "id": 1,
            "class": "option",
            "option_symbol": "AAPL270115C00250000",
            "side": "buy_to_open",
            "status": "filled",
            "exec_quantity": 2,
            "avg_fill_price": 5.0,
        },
        {
            "id": 2,
            "class": "option",
            "option_symbol": "AAPL270115C00250000",
            "side": "sell_to_close",
            "status": "partially_filled",
            "exec_quantity": 1,
            "avg_fill_price": 6.5,
        },
    ]
    now = datetime(2026, 12, 10, 16, 20, tzinfo=ZoneInfo("America/New_York"))
    positions = [{
        "class": "option",
        "option_symbol": "AAPL270115C00250000",
        "quantity": 1,
        "cost_basis": 500,
    }]
    reporter.observe(
        [
            {**order, "exec_quantity": 0, "avg_fill_price": None}
            for order in orders
        ],
        positions,
        now=datetime(2026, 12, 10, 9, 0, tzinfo=ZoneInfo("America/New_York")),
    )

    assert reporter.maybe_send(orders, positions, FakeMarket(), now=now)
    assert not reporter.maybe_send(orders, positions, FakeMarket(), now=now)

    message = FakeSMTP.instances[0].messages[0]
    body = message.get_content()
    assert message["To"] == "owner@example.test"
    assert "Filled orders: 2" in body
    assert "Estimated realized P&L: $149.35" in body
    assert "Estimated open-position P&L: $49.35" in body
    assert "AI summary:" in body
    assert len(FakeSMTP.instances[0].messages) == 1
    assert FakeSMTP.instances[0].started_tls


def test_report_does_not_send_before_configured_close_time(tmp_path):
    reporter = DailyEmailReporter(
        smtp_host="smtp.example.test",
        sender="paper@example.test",
        recipient="owner@example.test",
        state_path=tmp_path / "daily_report.json",
        exit_state_path=tmp_path / "position_exit_state.json",
        smtp_factory=FakeSMTP,
    )

    sent = reporter.maybe_send(
        [],
        [],
        FakeMarket(),
        now=datetime(
            2026,
            12,
            10,
            15,
            59,
            tzinfo=ZoneInfo("America/New_York"),
        ),
    )

    assert sent is False


def test_report_still_sends_if_open_position_quotes_are_unavailable(tmp_path):
    class BrokenMarket:
        def quotes(self, _symbols):
            raise RuntimeError("temporary quote outage")

    FakeSMTP.instances.clear()
    reporter = DailyEmailReporter(
        smtp_host="smtp.example.test",
        sender="paper@example.test",
        recipient="owner@example.test",
        state_path=tmp_path / "daily_report.json",
        exit_state_path=tmp_path / "position_exit_state.json",
        smtp_factory=FakeSMTP,
    )

    sent = reporter.maybe_send(
        [],
        [{
            "class": "equity",
            "symbol": "AAPL",
            "quantity": 1,
            "cost_basis": 100,
        }],
        BrokenMarket(),
        now=datetime(2026, 12, 10, 16, 20, tzinfo=ZoneInfo("America/New_York")),
    )

    assert sent is True
    assert "incomplete quote/basis data" in FakeSMTP.instances[0].messages[0].get_content()
