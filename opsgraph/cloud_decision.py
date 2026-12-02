"""Optional Aliyun Model Studio decision model for alert triage.

The Model Studio decision model (System One) is a typed forward pass, not a chat
model: one request carries ``state`` plus ``choice`` / ``noul`` / ``score``
questions and returns probabilities, confidences, and score legends without
generating text. Laya stays the local baseline; :mod:`opsgraph.brain` applies
graph/guardrail checks to the cloud answer and falls back to Laya when the cloud
model is disabled or fails.

Environment:

* ``DASHSCOPE_API_KEY`` (or ``OPSGRAPH_DECISION_API_KEY``)
* ``DASHSCOPE_WORKSPACE_ID`` (or ``OPSGRAPH_DECISION_WORKSPACE`` / ``WORKSPACE_ID``)
* ``DASHSCOPE_REGION`` (or ``OPSGRAPH_DECISION_REGION``), default ``cn-beijing``
* ``OPSGRAPH_DECISION_URL`` explicit endpoint override
* ``OPSGRAPH_DECISION_MODEL`` default ``decision-model``
* ``OPSGRAPH_DECISION_TIMEOUT`` seconds, default 8

The endpoint is built from the workspace and region, for example::

    https://{workspace}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/systemone
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Callable

DEFAULT_MODEL = "decision-model"
DEFAULT_REGION = "cn-beijing"
DEFAULT_TIMEOUT = 8
ENDPOINT_TEMPLATE = (
    "https://{workspace}.{region}.maas.aliyuncs.com/compatible-mode/v1/systemone"
)
VALID_ACTIONS = {"page", "investigate", "watch", "suppress"}
ACTION_CRITERIA = {
    "page": "page a human now: a service root is likely and the impact is high",
    "investigate": "assign the group to active investigation; evidence is mixed",
    "watch": "observe and correlate; evidence is weak or node-only",
    "suppress": "suppress as duplicate or noise only when no service root is plausible",
}
SEVERITY_LEVELS = [
    "no user impact / informational",
    "minor degradation with a workaround",
    "major degradation or core function partially unavailable",
    "critical business, safety, or security impact",
]
_WORKSPACE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*$")
_REGION = re.compile(r"^[a-z]{2}-[a-z0-9-]+$")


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


def _endpoint(workspace: str, region: str) -> str:
    if not workspace or not region:
        return ""
    if not _WORKSPACE.fullmatch(workspace) or not _REGION.fullmatch(region):
        return ""
    return ENDPOINT_TEMPLATE.format(workspace=workspace, region=region)


def _probabilities(answer: dict[str, Any]) -> dict[str, float]:
    raw = answer.get("probabilities", {})
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("probabilities is not an object")
    result: dict[str, float] = {}
    for key, value in raw.items():
        number = _confidence(value)
        if number is None:
            raise ValueError(f"probability for {key!r} is out of range")
        result[str(key)] = number
    return result


def _answer_type(answer: dict[str, Any], expected: str) -> bool:
    kind = answer.get("type")
    return kind is None or str(kind).lower() == expected


class CloudDecisionModel:
    def __init__(
        self,
        url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: int | None = None,
        workspace: str | None = None,
        region: str | None = None,
        transport: Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        env = os.environ
        self.workspace = (
            workspace
            if workspace is not None
            else env.get(
                "OPSGRAPH_DECISION_WORKSPACE",
                env.get("DASHSCOPE_WORKSPACE_ID", env.get("WORKSPACE_ID", "")),
            )
        )
        self.region = (
            region
            if region is not None
            else env.get("OPSGRAPH_DECISION_REGION", env.get("DASHSCOPE_REGION", DEFAULT_REGION))
        )
        explicit_url = url if url is not None else env.get("OPSGRAPH_DECISION_URL", "")
        self.url = explicit_url or _endpoint(self.workspace, self.region)
        self._invalid_endpoint = bool((self.workspace or self.region) and not self.url)
        self.api_key = (
            api_key
            if api_key is not None
            else env.get("OPSGRAPH_DECISION_API_KEY", env.get("DASHSCOPE_API_KEY", ""))
        )
        self.model = model or env.get("OPSGRAPH_DECISION_MODEL", DEFAULT_MODEL)
        timeout_value = timeout or env.get("OPSGRAPH_DECISION_TIMEOUT", str(DEFAULT_TIMEOUT))
        try:
            self.timeout = int(timeout_value)
        except (TypeError, ValueError):
            self.timeout = DEFAULT_TIMEOUT
        self.transport = transport or self._http
        self.last_error = ""

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.api_key)

    def status(self) -> dict[str, Any]:
        if not self.api_key:
            reason = "DASHSCOPE_API_KEY or OPSGRAPH_DECISION_API_KEY not configured"
        elif not self.url:
            reason = (
                "invalid workspace/region"
                if self._invalid_endpoint
                else "DASHSCOPE_WORKSPACE_ID or OPSGRAPH_DECISION_URL not configured"
            )
        else:
            reason = ""
        return {
            "enabled": self.enabled,
            "provider": "aliyun-model-studio",
            "model": self.model if self.enabled else "",
            "endpoint": self.url if self.enabled else "",
            "workspace": self.workspace if self.enabled else "",
            "region": self.region if self.enabled else "",
            "reason": reason,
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
            },
            "escalate": {
                "type": "noul",
                "instructions": "Should a human be paged immediately for this alert group?",
            },
            "severity": {
                "type": "score",
                "instructions": "How severe is the user/business impact of this alert group?",
                "criteria": list(SEVERITY_LEVELS),
            },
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

    def _state(
        self,
        group: dict[str, Any],
        candidates: list[str],
        laya: dict[str, Any],
    ) -> dict[str, Any]:
        return {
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
                "root_probability": laya.get("root_probability"),
                "false_alarm_probability": laya.get("false_alarm_probability"),
                "action": laya.get("action"),
                "guardrail": laya.get("guardrail"),
                "reasons": laya.get("reasons") or [],
            },
        }

    def _parse_noul(self, answer: Any) -> float:
        if not isinstance(answer, dict):
            raise ValueError("escalate answer is not an object")
        if not _answer_type(answer, "noul"):
            raise ValueError("escalate answer is not type noul")
        value = _confidence(answer.get("noul"))
        if value is None:
            raise ValueError("escalate.noul missing or out of range")
        return value

    def _parse_score(self, answer: Any) -> dict[str, Any]:
        if not isinstance(answer, dict):
            raise ValueError("severity answer is not an object")
        if not _answer_type(answer, "score"):
            raise ValueError("severity answer is not type score")
        raw_score = answer.get("score")
        if isinstance(raw_score, bool) or raw_score is None:
            raise ValueError("severity.score missing")
        try:
            score = float(raw_score)
        except (TypeError, ValueError) as exc:
            raise ValueError("severity.score is not numeric") from exc
        top = len(SEVERITY_LEVELS) - 1
        if not 0 <= score <= top:
            raise ValueError(f"severity.score {score} outside 0..{top}")
        index = min(top, max(0, int(score + 0.5)))
        legend = answer.get("legend") or {}
        if not isinstance(legend, dict):
            raise ValueError("severity.legend is not an object")
        label = str(legend.get(str(index)) or SEVERITY_LEVELS[index])
        confidence = None
        if answer.get("confidence") is not None:
            confidence = _confidence(answer.get("confidence"))
            if confidence is None:
                raise ValueError("severity.confidence out of range")
        return {
            "score": round(score, 4),
            "index": index,
            "label": label,
            "confidence": confidence,
            "probabilities": _probabilities(answer),
        }

    def propose(
        self,
        group: dict[str, Any],
        candidates: list[str],
        laya: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"status": "disabled", "reason": self.status()["reason"]}
        payload = {
            "state": self._state(group, candidates, laya or {}),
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
        if not _answer_type(action_answer, "choice"):
            return {"status": "rejected", "reason": "cloud action answer is not type choice"}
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
        try:
            probabilities = _probabilities(action_answer)
        except ValueError as exc:
            return {"status": "rejected", "reason": f"cloud action probabilities invalid: {exc}"}
        names = [str(item) for item in candidates if str(item)][:6]
        root = ""
        root_confidence: float | None = None
        root_probabilities: dict[str, float] = {}
        false_alarm: float | None = None
        root_answer = answers.get("root")
        if names and root_answer is not None:
            if not isinstance(root_answer, dict):
                return {"status": "rejected", "reason": "cloud root answer is not an object"}
            if not _answer_type(root_answer, "choice"):
                return {"status": "rejected", "reason": "cloud root answer is not type choice"}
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
            try:
                root_probabilities = _probabilities(root_answer)
            except ValueError as exc:
                return {"status": "rejected", "reason": f"cloud root probabilities invalid: {exc}"}
            false_alarm = round(1 - root_confidence, 4)
        escalate: float | None = None
        severity: dict[str, Any] | None = None
        try:
            if answers.get("escalate") is not None:
                escalate = self._parse_noul(answers["escalate"])
            if answers.get("severity") is not None:
                severity = self._parse_score(answers["severity"])
        except ValueError as exc:
            return {"status": "rejected", "reason": f"cloud urgency answer invalid: {exc}"}
        urgency: float | None = None
        if escalate is not None or severity is not None:
            urgency = round(
                max(
                    escalate if escalate is not None else 0.0,
                    severity["index"] / (len(SEVERITY_LEVELS) - 1) if severity else 0.0,
                ),
                4,
            )
        reason = f"{self.model} chose {action} at {confidence:.2f} confidence"
        if severity:
            reason += f"; severity={severity['score']:.2f} ({severity['label']})"
        if urgency is not None:
            reason += f"; urgency={urgency:.2f}"
        return {
            "status": "ok",
            "provider": "aliyun-model-studio",
            "model": self.model,
            "action": action,
            "confidence": confidence,
            "probabilities": probabilities,
            "root_cause": root,
            "root_confidence": root_confidence,
            "root_probabilities": root_probabilities,
            "false_alarm_probability": false_alarm,
            "escalate_probability": escalate,
            "severity": severity,
            "severity_index": severity["index"] if severity else None,
            "severity_label": severity["label"] if severity else None,
            "urgency": urgency,
            "reason": reason,
        }
