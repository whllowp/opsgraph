"""Alert brain: Laya decision model + optional LLM proposer.

Laya is the deterministic baseline. The LLM can enrich/confirm it, but is
validated against graph candidates and guardrails; it can never suppress a P1
root alert while graph evidence says the root probability is high.
"""

from __future__ import annotations

from typing import Any

from .cloud_decision import CloudDecisionModel
from .laya import LayaModel
from .llm import LLMBrain


def _candidates(groups: list[dict[str, Any]], analysis: dict[str, Any]) -> list[str]:
    names = [str(item.get("service")) for item in analysis.get("ranking") or []]
    for group in groups:
        if group.get("root_service"):
            names.append(str(group["root_service"]))
        for member in group.get("members") or []:
            if str(member.get("target_type")) == "svc.service":
                names.append(str(member.get("target")))
    seen = []
    for name in names:
        if name and name not in seen:
            seen.append(name)
    return seen


def apply_brain(
    groups: list[dict[str, Any]],
    analysis: dict[str, Any],
    llm: LLMBrain | None = None,
    laya: LayaModel | None = None,
    cloud: CloudDecisionModel | None = None,
) -> dict[str, Any]:
    model = laya or LayaModel()
    brain = llm or LLMBrain()
    cloud_model = cloud or CloudDecisionModel()
    candidates = _candidates(groups, analysis)
    for group in groups:
        base = model.decide(group)
        rca = group.get("rca") or {}
        graph_root = str(rca.get("root_cause") or "")
        graph_confidence = float(rca.get("confidence") or 0)
        decision = {
            "source": "laya",
            "action": base["action"],
            "root_cause": graph_root or str((group.get("root_service") or "")),
            "root_probability": base["root_probability"],
            "false_alarm_probability": base["false_alarm_probability"],
            "confidence": base["root_probability"],
            "reasons": base["reasons"],
            "expected_costs": base["expected_costs"],
            "guardrail": base["guardrail"],
            "llm": brain.status(),
            "cloud": cloud_model.status(),
            "laya": base,
        }
        proposal = brain.propose(group, candidates)
        if proposal.get("status") == "ok":
            safe = True
            guardrail = ""
            proposed_root = str(proposal.get("root_cause") or "")
            if graph_root and proposed_root != graph_root and graph_confidence >= 0.6:
                safe = False
                guardrail = "LLM root disagrees with high-confidence graph root"
            if proposal.get("action") == "suppress" and (
                str(group.get("severity")) == "P1" or base["root_probability"] >= 0.4
            ):
                safe = False
                guardrail = "LLM cannot suppress a high-probability P1 root"
            if safe:
                decision.update(
                    {
                        "source": "laya+llm",
                        "action": proposal["action"],
                        "root_cause": proposed_root or decision["root_cause"],
                        "false_alarm_probability": max(
                            base["false_alarm_probability"],
                            float(proposal.get("false_alarm_probability") or 0),
                        ),
                        "confidence": round(
                            (base["root_probability"] + float(proposal.get("confidence") or 0)) / 2,
                            4,
                        ),
                        "reasons": [*base["reasons"], proposal.get("reason", "")],
                        "llm": {
                            **proposal,
                            "guardrail": guardrail,
                        },
                    }
                )
            else:
                decision["llm"] = {**proposal, "status": "guardrailed", "guardrail": guardrail}
        else:
            decision["llm"] = proposal
        cloud_proposal = cloud_model.propose(group, candidates, base)
        if cloud_proposal.get("status") == "ok":
            safe = True
            guardrail = ""
            proposed_root = str(cloud_proposal.get("root_cause") or "")
            if graph_root and proposed_root and proposed_root != graph_root and graph_confidence >= 0.6:
                safe = False
                guardrail = "cloud root disagrees with high-confidence graph root"
            urgency = cloud_proposal.get("urgency")
            if cloud_proposal.get("action") == "suppress" and (
                str(group.get("severity")) == "P1"
                or base["root_probability"] >= 0.4
                or (urgency is not None and urgency >= 0.6)
            ):
                safe = False
                guardrail = "cloud cannot suppress a high-probability/urgent root"
            if (
                cloud_proposal.get("action") == "watch"
                and urgency is not None
                and urgency >= 0.8
                and base["root_probability"] >= 0.4
            ):
                safe = False
                guardrail = "cloud cannot watch an urgent high-probability root"
            if (
                cloud_proposal.get("action") == "page"
                and str(group.get("severity")) != "P1"
                and urgency is not None
                and urgency <= 0.25
                and base["root_probability"] < 0.4
            ):
                safe = False
                guardrail = "cloud cannot page a low-urgency non-P1 group"
            if safe:
                cloud_false = cloud_proposal.get("false_alarm_probability")
                root_confidence = cloud_proposal.get("root_confidence")
                confidence = (
                    round((base["root_probability"] + float(root_confidence)) / 2, 4)
                    if root_confidence is not None
                    else base["root_probability"]
                )
                decision.update(
                    {
                        "source": "laya+cloud",
                        "action": cloud_proposal["action"],
                        "root_cause": proposed_root or decision["root_cause"],
                        "false_alarm_probability": max(
                            base["false_alarm_probability"],
                            float(cloud_false) if cloud_false is not None else 0.0,
                        ),
                        "confidence": confidence,
                        "escalate_probability": cloud_proposal.get("escalate_probability"),
                        "severity_index": cloud_proposal.get("severity_index"),
                        "severity_label": cloud_proposal.get("severity_label"),
                        "urgency": cloud_proposal.get("urgency"),
                        "reasons": [*base["reasons"], cloud_proposal["reason"]],
                        "guardrail": "",
                        "cloud": {
                            **cloud_proposal,
                            "guardrail": guardrail,
                        },
                    }
                )
            else:
                decision["cloud"] = {
                    **cloud_proposal,
                    "status": "guardrailed",
                    "guardrail": guardrail,
                }
        else:
            decision["cloud"] = cloud_proposal
        group["decision"] = decision
    actions: dict[str, int] = {}
    for group in groups:
        action = str((group.get("decision") or {}).get("action") or "unknown")
        actions[action] = actions.get(action, 0) + 1
    return {
        "laya": {"model": "laya", "config": str(model.path)},
        "llm": brain.status(),
        "cloud": cloud_model.status(),
        "actions": actions,
        "groups": len(groups),
    }
