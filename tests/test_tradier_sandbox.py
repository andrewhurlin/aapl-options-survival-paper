import pytest

from tradier_sandbox import TradierSandbox


class FakeResponse:
    def __init__(self, payload=None):
        self.payload = payload or {"order": {"status": "ok"}}

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self):
        self.headers = {}
        self.calls = []
        self.put_calls = []
        self.get_calls = []
        self.delete_calls = []

    def post(self, url, data, timeout):
        self.calls.append((url, data, timeout))
        return FakeResponse()

    def get(self, url, timeout):
        self.get_calls.append((url, timeout))
        if url.endswith("/orders"):
            return FakeResponse({"orders": {"order": [{"id": 12, "status": "open"}]}})
        return FakeResponse({"positions": {"position": {"symbol": "AAPL"}}})

    def put(self, url, data, timeout):
        self.put_calls.append((url, data, timeout))
        return FakeResponse({"order": {"id": 12, "status": "open"}})

    def delete(self, url, timeout):
        self.delete_calls.append((url, timeout))
        return FakeResponse({"order": {"id": 12, "status": "ok"}})


def make_client():
    session = FakeSession()
    return TradierSandbox(
        token="sandbox-token",
        account_id="test-account",
        session=session,
    ), session


def test_preview_posts_limit_order_only_to_sandbox():
    client, session = make_client()

    result = client.preview_option_limit_order(
        "aapl", "AAPL270115C00250000", "buy_to_open", 1, 2.50
    )

    url, payload, timeout = session.calls[0]
    assert url == (
        "https://sandbox.tradier.com/v1/accounts/test-account/orders"
    )
    assert payload["class"] == "option"
    assert payload["symbol"] == "AAPL"
    assert payload["option_symbol"] == "AAPL270115C00250000"
    assert payload["side"] == "buy_to_open"
    assert payload["type"] == "limit"
    assert payload["price"] == "2.5"
    assert payload["preview"] == "true"
    assert timeout == 20
    assert result == {"order": {"status": "ok"}}


def test_submission_requires_explicit_method_and_disallows_open_short_side():
    client, session = make_client()

    client.submit_option_limit_order(
        "AAPL", "AAPL270115C00250000", "buy_to_open", 1, 2.50
    )

    assert session.calls[0][1]["preview"] == "false"
    with pytest.raises(ValueError, match="side must"):
        client.submit_option_limit_order(
            "AAPL", "AAPL270115C00250000", "sell_to_open", 1, 2.50
        )
    assert len(session.calls) == 1


def test_submission_can_use_gtc_duration():
    client, session = make_client()

    client.submit_option_limit_order(
        "AAPL",
        "AAPL270115C00250000",
        "buy_to_open",
        1,
        2.50,
        duration="gtc",
    )

    assert session.calls[0][1]["duration"] == "gtc"


def test_submit_equity_limit_order_is_long_only_and_sandbox_gtc():
    client, session = make_client()

    result = client.submit_equity_limit_order("aapl", 4, 250.25)

    url, payload, timeout = session.calls[0]
    assert url == (
        "https://sandbox.tradier.com/v1/accounts/test-account/orders"
    )
    assert payload == {
        "class": "equity",
        "symbol": "AAPL",
        "side": "buy",
        "quantity": 4,
        "type": "limit",
        "duration": "gtc",
        "price": "250.25",
        "preview": "false",
    }
    assert timeout == 20
    assert result == {"order": {"status": "ok"}}


def test_submit_equity_limit_order_can_close_long_shares():
    client, session = make_client()

    client.submit_equity_limit_order(
        "aapl",
        2,
        250.25,
        duration="day",
        side="sell",
    )

    assert session.calls[0][1] == {
        "class": "equity",
        "symbol": "AAPL",
        "side": "sell",
        "quantity": 2,
        "type": "limit",
        "duration": "day",
        "price": "250.25",
        "preview": "false",
    }


def test_account_orders_and_positions_are_available_for_duplicate_checks():
    client, session = make_client()

    orders = client.get_account_orders()
    positions = client.get_account_positions()

    assert orders == [{"id": 12, "status": "open"}]
    assert positions == [{"symbol": "AAPL"}]
    assert session.get_calls == [
        (
            "https://sandbox.tradier.com/v1/accounts/test-account/orders",
            20,
        ),
        (
            "https://sandbox.tradier.com/v1/accounts/test-account/positions",
            20,
        ),
    ]


def test_empty_position_sentinel_is_normalized_to_an_empty_collection():
    class EmptyPositionsSession(FakeSession):
        def get(self, url, timeout):
            self.get_calls.append((url, timeout))
            return FakeResponse({"positions": {"position": ""}})

    session = EmptyPositionsSession()
    client = TradierSandbox(
        token="sandbox-token",
        account_id="test-account",
        session=session,
    )

    assert client.get_account_positions() == []


def test_modify_order_changes_limit_price_without_changing_quantity():
    client, session = make_client()

    result = client.modify_order(12, 2.45)

    assert session.put_calls == [(
        "https://sandbox.tradier.com/v1/accounts/test-account/orders/12",
        {"order_id": 12, "price": "2.45"},
        20,
    )]
    assert result == {"order": {"id": 12, "status": "open"}}


def test_cancel_order_targets_only_the_sandbox_order_endpoint():
    client, session = make_client()

    result = client.cancel_order("12")

    assert session.delete_calls == [(
        "https://sandbox.tradier.com/v1/accounts/test-account/orders/12",
        20,
    )]
    assert result == {"order": {"id": 12, "status": "ok"}}


@pytest.mark.parametrize(
    "quantity,price",
    [(0, 2.5), (1.5, 2.5), (1, 0), (1, float("inf"))],
)
def test_invalid_order_values_are_rejected_without_request(quantity, price):
    client, session = make_client()

    with pytest.raises(ValueError):
        client.preview_option_limit_order(
            "AAPL", "AAPL270115C00250000", "buy_to_open", quantity, price
        )

    assert session.calls == []


def test_credentials_are_required():
    with pytest.raises(ValueError, match="TRADIER_SANDBOX_TOKEN"):
        TradierSandbox(token="", account_id="test-account")

    with pytest.raises(ValueError, match="TRADIER_SANDBOX_ACCOUNT_ID"):
        TradierSandbox(token="sandbox-token", account_id="")
