"""Optional cloud decision model for alert triage.

The cloud model is the Qianwen Token Plan ``decision-model-preview`` endpoint.
Unlike a chat model, it returns structured ``choice`` / ``probabilities`` /
``confidence`` answers and never generates free-form text. Laya stays the local
baseline; :mod:`opsgraph.brain` applies the same graph/guardrail checks to the
cloud answer and falls back to Laya when the cloud model is disabled or fails.

Environment:

* ``OPSGRAPH_DECISION_URL``
  default ``https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1/systemone``
* ``OPSGRAPH_DECISION_API_KEY`` Token Plan key (``sk-sp-...``)
* ``OPSGRAPH_DECISION_MODEL`` default ``decision-model-preview``
* ``OPSGRAPH_DECISION_TIMEOUT`` seconds, default 8
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable

DEFAULT_URL = (
    "https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1/systemone"
)
DEFAULT_MODEL = "decision-model-preview"
VALID_ACTIONS = {"page", "investigate", "watch", "suppress"}
ACTION_CRITERIA = {
    "page": "page a human now: a service root is likely and the impact is high",
    "investigate": "assign the group to active investigation; evidence is mixed",
    "watch": "observe and correlate; evidence is weak or node-only",
    "suppress": "suppress as duplicate or noise only when no service root is plausible",
}


def _number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _confidence(value: Any) -> float | None:
    """Return a finite 0..1 confidence, or None when the field is missing/invalid."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not 0 <= number <= 1:
        return None
    return round(number, 4)


class CloudDecisionModel:
    def __init__(
        self,
        url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: int | None = None,
        transport: Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.url = url if url is not None else os.environ.get("OPSGRAPH_DECISION_URL", DEFAULT_URL)
        self.api_key = (
            api_key
            if api_key is not None
            else os.environ.get("OPSGRAPH_DECISION_API_KEY", "")
        )
        self.model = model or os.environ.get("OPSGRAPH_DECISION_MODEL", DEFAULT_MODEL)
        self.timeout = timeout or int(os.environ.get("OPSGRAPH_DECISION_TIMEOUT", "8"))
        self.transport = transport or self._http
        self.last_error = ""

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.api_key)

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "provider": "qianwen-token-plan",
            "model": self.model if self.enabled else "",
            "endpoint": self.url if self.enabled else "",
            "reason": "" if self.enabled else "OPSGRAPH_DECISION_API_KEY not configured",
            "last_error": self.last_error,
        }

    def _http(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:240]
            raise RuntimeError(f"cloud decision HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"cloud decision request failed: {exc}") from exc

    def _questions(self, candidates: list[str]) -> dict[str, Any]:
        questions: dict[str, Any] = {
            "action": {
                "type": "choice",
                "instructions": (
                    "Choose the safest triage action for this alert group. "
                    "Use the graph evidence and Laya baseline; do not invent facts."
                ),
                "criteria": ACTION_CRITERIA,
            }
        }
        names = [str(item) for item in candidates if str(item)][:6]
        if names:
            questions["root"] = {
                "type": "choice",
                "instructions": (
                    "Which candidate service is the service root cause? "
                    "Choose only from the supplied candidates."
                ),
                "criteria": {
                    name: f"graph candidate service (rank {index + 1})"
                    for index, name in enumerate(names)
                },
            }
        return questions

    def propose(
        self,
        group: dict[str, Any],
        candidates: list[str],
        laya: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"status": "disabled", "reason": self.status()["reason"]}
        base = laya or {}
        state = {
            "group": {
                "title": group.get("title"),
                "severity": group.get("severity"),
                "member_count": group.get("member_count"),
                "inhibited_count": group.get("inhibited_count"),
                "root_service": group.get("root_service") or "",
                "members": [
                    {
                        "target": item.get("target"),
                        "target_type": item.get("target_type"),
                        "severity": item.get("severity"),
                    }
                    for item in (group.get("members") or [])[:12]
                ],
                "rca": group.get("rca") or {},
            },
            "candidate_services": [str(item) for item in candidates if str(item)][:6],
            "laya_baseline": {
                "root_probability": base.get("root_probability"),
                "action": base.get("action"),
                "reasons": base.get("reasons") or [],
            },
        }
        payload = {
            "state": state,
            "model": self.model,
            "questions": self._questions(candidates),
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        try:
            response = self.transport(self.url, headers, payload)
        except Exception as exc:
            self.last_error = str(exc)
            return {"status": "error", "reason": str(exc)}
        answers = response.get("answers") if isinstance(response, dict) else None
        if not isinstance(answers, dict):
            return {"status": "rejected", "reason": "cloud response has no answers object"}
        action_answer = answers.get("action")
        if not isinstance(action_answer, dict):
            return {"status": "rejected", "reason": "cloud response has no action answer"}
        action = str(action_answer.get("choice") or "")
        if action not in VALID_ACTIONS:
            return {
                "status": "rejected",
                "reason": f"invalid cloud action {action!r}",
                "raw": action_answer,
            }
        confidence = _confidence(action_answer.get("confidence"))
        if confidence is None:
            return {"status": "rejected", "reason": "cloud action confidence missing or out of range"}
        raw_probabilities = action_answer.get("probabilities", {})
        if raw_probabilities is None:
            raw_probabilities = {}
        if not isinstance(raw_probabilities, dict):
            return {"status": "rejected", "reason": "cloud action probabilities is not an object"}
        probabilities = {
            str(key): round(_number(value), 4)
            for key, value in raw_probabilities.items()
        }
        names = [str(item) for item in candidates if str(item)][:6]
        root = ""
        root_confidence: float | None = None
        false_alarm: float | None = None
        root_answer = answers.get("root")
        if names and isinstance(root_answer, dict):
            root = str(root_answer.get("choice") or "")
            if root not in names:
                return {
                    "status": "rejected",
                    "reason": f"cloud root {root!r} not in graph candidates",
                    "raw": root_answer,
                }
            root_confidence = _confidence(root_answer.get("confidence"))
            if root_confidence is None:
                return {"status": "rejected", "reason": "cloud root confidence missing or out of range"}
            false_alarm = round(1 - root_confidence, 4)
        return {
            "status": "ok",
            "provider": "qianwen-token-plan",
            "model": self.model,
            "action": action,
            "confidence": round(confidence, 4),
            "probabilities": probabilities,
            "root_cause": root,
            "root_confidence": None if root_confidence is None else round(root_confidence, 4),
            "false_alarm_probability": false_alarm,
            "reason": f"{self.model} chose {action} at {confidence:.2f} confidence",
        }
