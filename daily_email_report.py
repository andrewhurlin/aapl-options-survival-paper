"""Deterministic end-of-day trading metrics with optional AI commentary."""

from datetime import datetime, time as datetime_time
from email.message import EmailMessage
import json
import math
import os
from pathlib import Path
import re
import smtplib
import ssl
import time
from zoneinfo import ZoneInfo

import requests


REPORT_STATE_FILE = "daily_email_report_state.json"
EXIT_STATE_FILE = "position_exit_state.json"
OPTION_MULTIPLIER = 100
OPTION_EXIT_FEE_ESTIMATE = 0.65
TERMINAL_ORDER_STATUSES = {
    "filled",
    "canceled",
    "cancelled",
    "rejected",
    "expired",
    "error",
    "failed",
}


def _number(value):
    if value is None:
        return None
    try:
        number = float(str(value).replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _symbol(record):
    return str(record.get("option_symbol") or record.get("symbol") or "").upper()


def _is_option(record):
    return (
        str(record.get("class", "")).lower() == "option"
        or bool(record.get("option_symbol"))
        or bool(re.fullmatch(r"[A-Z0-9.\-]+\d{6}[CP]\d{8}", _symbol(record)))
    )


def _load_json(path, default):
    state_path = Path(path)
    if not state_path.exists():
        return default
    value = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Invalid state file: {state_path}")
    return value


def _save_json(path, value):
    state_path = Path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = state_path.with_name(state_path.name + ".tmp")
    temporary_path.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(temporary_path, state_path)


class DailyEmailReporter:
    def __init__(
        self,
        smtp_host=None,
        smtp_port=None,
        smtp_username=None,
        smtp_password=None,
        sender=None,
        recipient=None,
        timezone_name=None,
        report_time=None,
        use_ssl=None,
        state_path=REPORT_STATE_FILE,
        exit_state_path=EXIT_STATE_FILE,
        ai_summarizer=None,
        smtp_factory=None,
        retry_seconds=900,
    ):
        self.smtp_host = smtp_host or os.getenv("EMAIL_SMTP_HOST")
        self.smtp_port = int(smtp_port or os.getenv("EMAIL_SMTP_PORT", "587"))
        self.smtp_username = smtp_username or os.getenv("EMAIL_SMTP_USERNAME")
        self.smtp_password = smtp_password or os.getenv("EMAIL_SMTP_PASSWORD")
        self.sender = sender or os.getenv("EMAIL_FROM")
        self.recipient = recipient or os.getenv("EMAIL_TO")
        self.timezone = ZoneInfo(
            timezone_name or os.getenv("DAILY_REPORT_TIMEZONE", "America/New_York")
        )
        self.report_time = datetime_time.fromisoformat(
            report_time or os.getenv("DAILY_REPORT_TIME", "16:15")
        )
        ssl_setting = os.getenv("EMAIL_SMTP_USE_SSL", "false").lower() == "true"
        self.use_ssl = ssl_setting if use_ssl is None else use_ssl
        if not self.smtp_host or not self.sender or not self.recipient:
            raise ValueError(
                "Set EMAIL_SMTP_HOST, EMAIL_FROM, and EMAIL_TO to enable reports"
            )
        self.state_path = state_path
        self.exit_state_path = exit_state_path
        self.ai_summarizer = ai_summarizer
        self.smtp_factory = smtp_factory
        self.retry_seconds = retry_seconds

    def _load_state(self):
        state = _load_json(
            self.state_path,
            {
                "version": 1,
                "orders": {},
                "days": {},
                "sent_dates": [],
                "last_attempts": {},
            },
        )
        if state.get("version") != 1:
            raise ValueError("Unsupported daily email report state version")
        state.setdefault("orders", {})
        state.setdefault("days", {})
        state.setdefault("sent_dates", [])
        state.setdefault("last_attempts", {})
        return state

    def observe(self, orders, positions, now=None):
        now = now or datetime.now(self.timezone)
        day = now.astimezone(self.timezone).date().isoformat()
        state = self._load_state()
        day_state = state["days"].setdefault(day, {
            "filled_order_ids": [],
            "filled_units": 0,
            "buy_notional": 0.0,
            "sell_notional": 0.0,
            "realized_pnl": 0.0,
            "realized_pnl_complete": True,
            "missing_basis_units": 0,
        })
        exit_state = _load_json(self.exit_state_path, {"positions": {}})
        exit_positions = exit_state.get("positions", {})
        position_by_symbol = {_symbol(position): position for position in positions}

        for order in orders:
            order_id = order.get("id")
            executed = _number(order.get("exec_quantity")) or 0
            average_fill = _number(
                order.get("avg_fill_price")
                or order.get("average_fill_price")
                or order.get("avg_price")
            )
            if order_id is None or executed < 0:
                continue
            symbol = _symbol(order)
            if not symbol:
                continue
            option = _is_option(order)
            multiplier = OPTION_MULTIPLIER if option else 1
            if executed > 0 and average_fill is None:
                continue
            notional = executed * (average_fill or 0) * multiplier
            key = str(order_id)
            previous = state["orders"].get(key, {})
            if key not in state["orders"]:
                state["orders"][key] = {
                    "exec_quantity": executed,
                    "notional": notional,
                }
                continue
            previous_quantity = _number(previous.get("exec_quantity")) or 0
            previous_notional = _number(previous.get("notional")) or 0
            if executed < previous_quantity or notional + 1e-8 < previous_notional:
                continue
            quantity_delta = executed - previous_quantity
            notional_delta = max(0.0, notional - previous_notional)
            state["orders"][key] = {
                "exec_quantity": executed,
                "notional": notional,
            }
            if quantity_delta <= 0:
                continue

            if key not in day_state["filled_order_ids"]:
                day_state["filled_order_ids"].append(key)
            day_state["filled_units"] += quantity_delta
            side = str(order.get("side", "")).lower()
            if side in {"buy", "buy_to_open"}:
                day_state["buy_notional"] += notional_delta
            elif side in {"sell", "sell_to_close"}:
                day_state["sell_notional"] += notional_delta
                entry = exit_positions.get(symbol, {})
                initial_quantity = _number(entry.get("initial_quantity"))
                initial_cost_basis = _number(entry.get("initial_cost_basis"))
                if (
                    initial_quantity is None
                    or initial_quantity <= 0
                    or initial_cost_basis is None
                    or initial_cost_basis <= 0
                ):
                    position = position_by_symbol.get(symbol, {})
                    position_quantity = _number(position.get("quantity"))
                    cost_basis = _number(position.get("cost_basis"))
                    if position_quantity and cost_basis and cost_basis > 0:
                        initial_quantity = abs(position_quantity)
                        initial_cost_basis = cost_basis
                if (
                    initial_quantity is None
                    or initial_quantity <= 0
                    or initial_cost_basis is None
                    or initial_cost_basis <= 0
                ):
                    day_state["realized_pnl_complete"] = False
                    day_state["missing_basis_units"] += quantity_delta
                else:
                    allocated_basis = (
                        initial_cost_basis * quantity_delta / initial_quantity
                    )
                    exit_fees = (
                        OPTION_EXIT_FEE_ESTIMATE * quantity_delta if option else 0
                    )
                    day_state["realized_pnl"] += (
                        notional_delta - allocated_basis - exit_fees
                    )

        _save_json(self.state_path, state)
        return state

    def _unrealized_summary(self, positions, market):
        if not positions:
            return 0.0, True
        symbols = [_symbol(position) for position in positions]
        payload = market.quotes(symbols).get("quotes") or {}
        raw_quotes = payload.get("quote")
        if isinstance(raw_quotes, dict):
            raw_quotes = [raw_quotes]
        if not isinstance(raw_quotes, list):
            return 0.0, False
        quotes = {
            _symbol(quote): quote
            for quote in raw_quotes
            if isinstance(quote, dict)
        }
        total = 0.0
        complete = True
        for position in positions:
            symbol = _symbol(position)
            quantity = _number(position.get("quantity"))
            basis = _number(position.get("cost_basis"))
            quote = quotes.get(symbol)
            bid = _number(quote.get("bid")) if quote else None
            if quantity is None or basis is None or bid is None:
                complete = False
                continue
            option = _is_option(position)
            multiplier = OPTION_MULTIPLIER if option else 1
            fees = OPTION_EXIT_FEE_ESTIMATE * abs(quantity) if option else 0
            total += bid * quantity * multiplier - basis - fees
        return total, complete

    def _format_metrics(self, metrics):
        realized_label = (
            "Estimated realized P&L"
            if metrics["realized_pnl_complete"]
            else "Estimated realized P&L (incomplete basis data)"
        )
        unrealized_label = (
            "Estimated open-position P&L"
            if metrics["unrealized_pnl_complete"]
            else "Estimated open-position P&L (incomplete quote/basis data)"
        )
        lines = [
            f"Daily sandbox trading report: {metrics['date']}",
            "",
            f"Filled orders: {metrics['filled_order_count']}",
            f"Contracts/shares filled: {metrics['filled_units']}",
            f"Buy premium/notional: ${metrics['buy_notional']:.2f}",
            f"Sell proceeds/notional: ${metrics['sell_notional']:.2f}",
            f"{realized_label}: ${metrics['realized_pnl']:.2f}",
            f"{unrealized_label}: ${metrics['unrealized_pnl']:.2f}",
            f"Open positions: {metrics['open_positions']}",
            f"Open orders: {metrics['open_orders']}",
            "",
            "P&L is estimated from fills and available cost basis. Option exits "
            "include an estimated $0.65 fee per contract. Fill changes are "
            "attributed when first observed by this runner; time offline can "
            "shift fills into the next report day. This is a sandbox report, "
            "not a tax or brokerage statement.",
        ]
        return "\n".join(lines)

    def _send(self, subject, body):
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = self.sender
        message["To"] = self.recipient
        message.set_content(body)

        factory = self.smtp_factory
        if self.use_ssl:
            factory = factory or smtplib.SMTP_SSL
            with factory(
                self.smtp_host,
                self.smtp_port,
                timeout=20,
                context=ssl.create_default_context(),
            ) as server:
                self._authenticate(server)
                server.send_message(message)
        else:
            factory = factory or smtplib.SMTP
            with factory(self.smtp_host, self.smtp_port, timeout=20) as server:
                server.ehlo()
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
                self._authenticate(server)
                server.send_message(message)

    def _authenticate(self, server):
        if self.smtp_username:
            if not self.smtp_password:
                raise ValueError("Set EMAIL_SMTP_PASSWORD when SMTP auth is enabled")
            server.login(self.smtp_username, self.smtp_password)

    def maybe_send(self, orders, positions, market, now=None):
        now = now or datetime.now(self.timezone)
        local_now = now.astimezone(self.timezone)
        state = self.observe(orders, positions, local_now)
        day = local_now.date().isoformat()
        if local_now.weekday() >= 5 or local_now.time() < self.report_time:
            return False
        if day in state["sent_dates"]:
            return False
        last_attempt = _number(state["last_attempts"].get(day))
        if last_attempt is not None and time.time() - last_attempt < self.retry_seconds:
            return False

        day_state = state["days"].get(day, {})
        try:
            unrealized_pnl, unrealized_complete = self._unrealized_summary(
                positions,
                market,
            )
        except Exception as exc:
            print(
                f"Open-position quote summary failed; sending realized fills "
                f"without unrealized P&L: {exc}"
            )
            unrealized_pnl, unrealized_complete = 0.0, False
        open_orders = sum(
            str(order.get("status", "")).lower() not in TERMINAL_ORDER_STATUSES
            for order in orders
        )
        metrics = {
            "date": day,
            "filled_order_count": len(day_state.get("filled_order_ids", [])),
            "filled_units": day_state.get("filled_units", 0),
            "buy_notional": day_state.get("buy_notional", 0.0),
            "sell_notional": day_state.get("sell_notional", 0.0),
            "realized_pnl": day_state.get("realized_pnl", 0.0),
            "realized_pnl_complete": day_state.get(
                "realized_pnl_complete",
                True,
            ),
            "unrealized_pnl": unrealized_pnl,
            "unrealized_pnl_complete": unrealized_complete,
            "open_positions": len(positions),
            "open_orders": open_orders,
        }
        body = self._format_metrics(metrics)
        if self.ai_summarizer is not None:
            try:
                narrative = self.ai_summarizer(metrics)
                if isinstance(narrative, str) and narrative.strip():
                    body += "\n\nAI summary:\n" + narrative.strip()[:2000]
            except Exception as exc:
                print(f"AI email summary failed; sending numeric report only: {exc}")

        state["last_attempts"][day] = time.time()
        _save_json(self.state_path, state)
        try:
            self._send(f"Sandbox trading report for {day}", body)
        except Exception as exc:
            print(f"Daily email report send failed; will retry later: {exc}")
            return False

        state["sent_dates"].append(day)
        _save_json(self.state_path, state)
        print(f"Sent daily sandbox trading report to {self.recipient} for {day}.")
        return True
