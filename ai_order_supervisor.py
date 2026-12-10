"""Bounded OpenAI-compatible recommendations for stuck sandbox orders."""

import json
import math
import os
import time
from pathlib import Path

import requests


class AIOrderSupervisor:
    def __init__(
        self,
        api_key=None,
        base_url=None,
        model=None,
        review_cooldown_seconds=300,
        timeout_seconds=20,
        session=None,
        state_path="ai_order_supervisor_state.json",
    ):
        self.api_key = api_key or os.getenv("AI_SUPERVISOR_API_KEY")
        self.base_url = (
            base_url or os.getenv(
                "AI_SUPERVISOR_BASE_URL",
                "https://api.openai.com/v1",
            )
        ).rstrip("/")
        self.model = model or os.getenv("AI_SUPERVISOR_MODEL")
        if not self.api_key:
            raise ValueError("Set AI_SUPERVISOR_API_KEY to enable AI order supervision")
        if not self.model:
            raise ValueError("Set AI_SUPERVISOR_MODEL to enable AI order supervision")
        if (
            isinstance(review_cooldown_seconds, bool)
            or not isinstance(review_cooldown_seconds, (int, float))
            or not math.isfinite(review_cooldown_seconds)
            or review_cooldown_seconds < 0
        ):
            raise ValueError("review_cooldown_seconds must be finite and nonnegative")
        self.review_cooldown_seconds = review_cooldown_seconds
        self.timeout_seconds = timeout_seconds
        self.session = session or requests.Session()
        self.state_path = Path(state_path)
        self.last_reviewed = {}
        self.pending_replacements = self._load_pending_replacements()

    def _load_pending_replacements(self):
        if not self.state_path.exists():
            return {}
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        pending = state.get("pending_replacements")
        if not isinstance(pending, dict):
            raise ValueError("Invalid AI supervisor state file")
        return pending

    def _save_state(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = self.state_path.with_name(self.state_path.name + ".tmp")
        temporary_path.write_text(
            json.dumps({"pending_replacements": self.pending_replacements}, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary_path, self.state_path)

    def remember_replacement(self, order, recommendation):
        order_id = order.get("id")
        if order_id is None:
            raise ValueError("cannot queue replacement without an order ID")
        self.pending_replacements[str(order_id)] = {
            "order": {
                key: order.get(key)
                for key in (
                    "id",
                    "class",
                    "symbol",
                    "option_symbol",
                    "side",
                    "type",
                    "duration",
                )
            },
            "recommendation": recommendation,
            "stage": "cancel_pending",
        }
        self._save_state()

    def update_replacement_stage(self, order_id, stage):
        pending = self.pending_replacements.get(str(order_id))
        if pending is None:
            raise KeyError(f"unknown pending replacement {order_id}")
        pending["stage"] = stage
        self._save_state()

    def clear_replacement(self, order_id):
        if self.pending_replacements.pop(str(order_id), None) is not None:
            self._save_state()

    def should_review(self, order_id, now=None):
        now = time.monotonic() if now is None else now
        key = str(order_id)
        last_reviewed = self.last_reviewed.get(key)
        if (
            last_reviewed is not None
            and now - last_reviewed < self.review_cooldown_seconds
        ):
            return False
        self.last_reviewed[key] = now
        return True

    def recommend(self, order, quote, position_quantity=None):
        order_context = {
            key: order.get(key)
            for key in (
                "id",
                "class",
                "symbol",
                "option_symbol",
                "side",
                "type",
                "status",
                "quantity",
                "exec_quantity",
                "price",
                "limit_price",
                "duration",
            )
        }
        context = {
            "order": order_context,
            "quote": {"bid": quote.get("bid"), "ask": quote.get("ask")},
            "position_quantity": position_quantity,
        }
        response = self.session.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model,
                "temperature": 0,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You supervise an existing sandbox limit order that "
                            "is already at the current quote and remains unfilled. "
                            "Choose only hold, cancel, or replace. Never recommend "
                            "creating a separate order. For replace, provide a "
                            "positive integer quantity and a positive limit_price. "
                            "For sell or sell_to_close orders, choose hold or "
                            "replace; do not choose cancel without replacement. "
                            "Return exactly one JSON object with action, quantity, "
                            "limit_price, and a concise reason. Use null quantity "
                            "and limit_price unless action is replace."
                        ),
                    },
                    {
                        "role": "user",
                        "content": json.dumps(context, separators=(",", ":")),
                    },
                ],
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        try:
            content = payload["choices"][0]["message"]["content"]
            decision = json.loads(content)
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise RuntimeError("AI supervisor returned an invalid decision payload") from exc
        if not isinstance(decision, dict):
            raise RuntimeError("AI supervisor decision must be a JSON object")

        action = decision.get("action")
        if action not in {"hold", "cancel", "replace"}:
            raise RuntimeError("AI supervisor returned an unsupported action")
        reason = decision.get("reason", "")
        if not isinstance(reason, str):
            raise RuntimeError("AI supervisor reason must be text")
        result = {"action": action, "reason": reason[:300]}
        if action == "replace":
            quantity = decision.get("quantity")
            price = decision.get("limit_price")
            if (
                isinstance(quantity, bool)
                or not isinstance(quantity, int)
                or quantity <= 0
            ):
                raise RuntimeError("AI replacement quantity must be a positive integer")
            if (
                isinstance(price, bool)
                or not isinstance(price, (int, float))
                or not math.isfinite(price)
                or price <= 0
            ):
                raise RuntimeError("AI replacement price must be positive and finite")
            result.update({"quantity": quantity, "limit_price": float(price)})
        return result

    def summarize_daily_report(self, metrics):
        response = self.session.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model,
                "temperature": 0,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "Write a concise 2-4 sentence commentary for a daily "
                            "paper-trading report. Do not recalculate, alter, or "
                            "invent metrics. Distinguish realized P&L from open "
                            "position estimates and explicitly mention incomplete "
                            "data. Do not recommend trades."
                        ),
                    },
                    {
                        "role": "user",
                        "content": json.dumps(metrics, separators=(",", ":")),
                    },
                ],
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("AI summary response was malformed") from exc
        if not isinstance(content, str):
            raise RuntimeError("AI summary must be text")
        return content.strip()[:2000]
