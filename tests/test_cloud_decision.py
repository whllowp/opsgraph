import json
import os
import unittest
from unittest import mock

from opsgraph.brain import apply_brain
from opsgraph.cloud_decision import CloudDecisionModel
from opsgraph.llm import LLMBrain


def service_group() -> dict:
    return {
        "severity": "P1",
        "root_service": "checkout-service",
        "member_count": 10,
        "inhibited_count": 6,
        "members": [
            {"target": "checkout-service", "target_type": "svc.service", "severity": "P1"},
            {"target": "payment-gateway", "target_type": "svc.service", "severity": "P2"},
        ],
        "rca": {
            "root_cause": "checkout-service",
            "confidence": 0.8,
            "code_fixes": 10,
        },
    }


def node_group() -> dict:
    return {
        "severity": "P3",
        "root_service": "",
        "member_count": 5,
        "inhibited_count": 0,
        "members": [{"target": "node-3", "target_type": "infra.node", "severity": "P3"}],
        "rca": {"root_cause": "", "confidence": 0.0, "code_fixes": 0},
    }


def analysis() -> dict:
    return {
        "ranking": [
            {"service": "checkout-service", "confidence": 0.8},
            {"service": "payment-gateway", "confidence": 0.4},
        ]
    }


def answer(
    action: str,
    confidence: float,
    root: str = "checkout-service",
    escalate: float | None = None,
    severity: float | None = None,
) -> dict:
    answers = {
        "action": {
            "type": "choice",
            "choice": action,
            "confidence": confidence,
            "probabilities": {action: confidence},
        },
        "root": {
            "type": "choice",
            "choice": root,
            "confidence": confidence,
            "probabilities": {root: confidence},
        },
    }
    if escalate is not None:
        answers["escalate"] = {"type": "noul", "noul": escalate}
    if severity is not None:
        answers["severity"] = {
            "type": "score",
            "score": severity,
            "confidence": 0.8,
            "legend": {
                "0": "no user impact / informational",
                "1": "minor degradation with a workaround",
                "2": "major degradation or core function partially unavailable",
                "3": "critical business, safety, or security impact",
            },
            "probabilities": {"0": 0.05, "1": 0.15, "2": 0.6, "3": 0.2},
        }
    return {"answers": answers}


class CloudDecisionTests(unittest.TestCase):
    def client(self, payload: dict, captured: list | None = None) -> CloudDecisionModel:
        def transport(url, headers, body):
            if captured is not None:
                captured.append((url, headers, body))
            return payload

        return CloudDecisionModel(
            url="http://fake/decision",
            api_key="test-key",
            transport=transport,
        )

    def test_cloud_decision_is_used_and_keeps_graph_guardrails(self):
        group = service_group()
        decision = self.client(answer("investigate", 0.91, "checkout-service"))
        result = apply_brain(
            [group],
            analysis(),
            llm=LLMBrain(url="", api_key=""),
            cloud=decision,
        )
        self.assertEqual(result["cloud"]["enabled"], True)
        self.assertEqual(group["decision"]["source"], "laya+cloud")
        self.assertEqual(group["decision"]["action"], "investigate")
        self.assertEqual(group["decision"]["root_cause"], "checkout-service")
        self.assertEqual(group["decision"]["cloud"]["status"], "ok")
        self.assertGreater(group["decision"]["confidence"], 0.8)

    def test_cloud_cannot_suppress_p1_root(self):
        group = service_group()
        decision = self.client(answer("suppress", 0.99))
        apply_brain([group], analysis(), llm=LLMBrain(url="", api_key=""), cloud=decision)
        self.assertEqual(group["decision"]["source"], "laya")
        self.assertEqual(group["decision"]["cloud"]["status"], "guardrailed")
        self.assertIn("suppress", group["decision"]["cloud"]["guardrail"])

    def test_cloud_root_mismatch_with_graph_is_guardrailed(self):
        group = service_group()
        decision = self.client(answer("page", 0.99, "payment-gateway"))
        apply_brain([group], analysis(), llm=LLMBrain(url="", api_key=""), cloud=decision)
        self.assertEqual(group["decision"]["source"], "laya")
        self.assertEqual(group["decision"]["cloud"]["status"], "guardrailed")
        self.assertIn("root", group["decision"]["cloud"]["guardrail"])

    def test_cloud_disabled_falls_back_to_laya(self):
        group = node_group()
        decision = CloudDecisionModel(url="", api_key="")
        result = apply_brain(
            [group],
            analysis(),
            llm=LLMBrain(url="", api_key=""),
            cloud=decision,
        )
        self.assertEqual(result["cloud"]["enabled"], False)
        self.assertEqual(group["decision"]["source"], "laya")

    def test_payload_matches_decision_model_contract(self):
        captured = []
        group = service_group()
        decision = self.client(answer("page", 0.95), captured)
        apply_brain([group], analysis(), llm=LLMBrain(url="", api_key=""), cloud=decision)
        url, headers, body = captured[0]
        self.assertEqual(url, "http://fake/decision")
        self.assertEqual(headers["Authorization"], "Bearer test-key")
        self.assertEqual(body["model"], "decision-model")
        self.assertEqual(body["questions"]["action"]["type"], "choice")
        self.assertIn("page", body["questions"]["action"]["criteria"])
        self.assertIn("checkout-service", body["questions"]["root"]["criteria"])
        self.assertEqual(body["questions"]["escalate"]["type"], "noul")
        self.assertEqual(body["questions"]["severity"]["type"], "score")
        self.assertEqual(len(body["questions"]["severity"]["criteria"]), 4)
        self.assertEqual(body["state"]["laya_baseline"]["action"], "page")
        self.assertIn("candidate_services", body["state"])
        json.dumps(body)  # the request body must be JSON-serializable

    def test_noul_and_score_signals_are_parsed_and_exposed(self):
        group = service_group()
        decision = self.client(answer("investigate", 0.91, escalate=0.82, severity=2.25))
        apply_brain([group], analysis(), llm=LLMBrain(url="", api_key=""), cloud=decision)
        result = group["decision"]
        self.assertEqual(result["source"], "laya+cloud")
        self.assertEqual(result["cloud"]["escalate_probability"], 0.82)
        self.assertEqual(result["cloud"]["severity_index"], 2)
        self.assertEqual(result["cloud"]["severity_label"], "major degradation or core function partially unavailable")
        self.assertAlmostEqual(result["cloud"]["urgency"], 0.82)

    def test_high_urgency_cannot_watch(self):
        group = service_group()
        decision = self.client(answer("watch", 0.9, escalate=0.95, severity=2.2))
        apply_brain([group], analysis(), llm=LLMBrain(url="", api_key=""), cloud=decision)
        self.assertEqual(group["decision"]["source"], "laya")
        self.assertEqual(group["decision"]["cloud"]["status"], "guardrailed")
        self.assertIn("watch", group["decision"]["cloud"]["guardrail"])

    def test_low_urgency_cannot_page_non_p1(self):
        group = node_group()
        decision = self.client(answer("page", 0.9, escalate=0.1, severity=0.2))
        apply_brain([group], analysis(), llm=LLMBrain(url="", api_key=""), cloud=decision)
        self.assertEqual(group["decision"]["source"], "laya")
        self.assertEqual(group["decision"]["cloud"]["status"], "guardrailed")
        self.assertIn("page", group["decision"]["cloud"]["guardrail"])

    def test_out_of_range_severity_is_rejected(self):
        group = service_group()
        decision = self.client(answer("investigate", 0.9, escalate=0.5, severity=9.0))
        apply_brain([group], analysis(), llm=LLMBrain(url="", api_key=""), cloud=decision)
        self.assertEqual(group["decision"]["source"], "laya")
        self.assertEqual(group["decision"]["cloud"]["status"], "rejected")
        self.assertIn("severity", group["decision"]["cloud"]["reason"])

    def test_endpoint_is_built_from_workspace_and_region(self):
        decision = CloudDecisionModel(
            workspace="ws-123",
            region="cn-beijing",
            api_key="test-key",
        )
        self.assertTrue(decision.enabled)
        self.assertEqual(
            decision.url,
            "https://ws-123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/systemone",
        )
        self.assertEqual(decision.status()["provider"], "aliyun-model-studio")

    def test_dashscope_environment_is_supported(self):
        with mock.patch.dict(
            os.environ,
            {
                "DASHSCOPE_API_KEY": "test-key",
                "DASHSCOPE_WORKSPACE_ID": "ws-env",
                "DASHSCOPE_REGION": "ap-southeast-1",
            },
            clear=True,
        ):
            decision = CloudDecisionModel()
        self.assertTrue(decision.enabled)
        self.assertEqual(decision.model, "decision-model")
        self.assertIn("ws-env.ap-southeast-1.maas.aliyuncs.com", decision.url)

    def test_invalid_workspace_is_disabled(self):
        decision = CloudDecisionModel(workspace="../bad", api_key="test-key")
        self.assertFalse(decision.enabled)
        self.assertEqual(decision.status()["enabled"], False)
        self.assertIn("invalid workspace", decision.status()["reason"])

    def test_malformed_response_is_rejected(self):
        group = service_group()
        decision = self.client({"answers": {}})
        apply_brain([group], analysis(), llm=LLMBrain(url="", api_key=""), cloud=decision)
        self.assertEqual(group["decision"]["source"], "laya")
        self.assertEqual(group["decision"]["cloud"]["status"], "rejected")

    def test_missing_confidence_is_rejected(self):
        group = service_group()
        payload = answer("page", 0.95)
        del payload["answers"]["action"]["confidence"]
        decision = self.client(payload)
        apply_brain([group], analysis(), llm=LLMBrain(url="", api_key=""), cloud=decision)
        self.assertEqual(group["decision"]["source"], "laya")
        self.assertEqual(group["decision"]["cloud"]["status"], "rejected")
        self.assertIn("confidence", group["decision"]["cloud"]["reason"])

    def test_non_object_probabilities_is_rejected(self):
        group = service_group()
        payload = answer("page", 0.95)
        payload["answers"]["action"]["probabilities"] = []
        decision = self.client(payload)
        apply_brain([group], analysis(), llm=LLMBrain(url="", api_key=""), cloud=decision)
        self.assertEqual(group["decision"]["source"], "laya")
        self.assertEqual(group["decision"]["cloud"]["status"], "rejected")
        self.assertIn("probabilities", group["decision"]["cloud"]["reason"])

    def test_http_failure_is_reported_and_does_not_block(self):
        group = service_group()

        def transport(url, headers, body):
            raise RuntimeError("timeout")

        decision = CloudDecisionModel(url="http://fake", api_key="test", transport=transport)
        apply_brain([group], analysis(), llm=LLMBrain(url="", api_key=""), cloud=decision)
        self.assertEqual(group["decision"]["source"], "laya")
        self.assertEqual(group["decision"]["cloud"]["status"], "error")
        self.assertIn("timeout", group["decision"]["cloud"]["reason"])


if __name__ == "__main__":
    unittest.main()
