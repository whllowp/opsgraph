# AGENTS.md

OpsGraph is a Python reference implementation of eBPF-observed operational graph engineering on top of UModel.

## Project In One Minute

- `opsgraph/ontology.py` — the graph contract (22 EntitySets, 29 Links, incl. AI + code domains).
- `opsgraph/agentsight.py` — AgentSight snapshot/SQLite adapter.
- `opsgraph/agent_graph.py` — agent session/tool/effect graph + delegation tree + AI graph operators.
- `opsgraph/policy.py` — pre-execution allow/require_approval/deny gate.
- `opsgraph/history.py` — historical baseline + claim accuracy.
- `opsgraph/code_rca.py` — eBPF code-stack RCA + REA loop; `opsgraph/code_cases.py` — 10 fintech incidents.
- `opsgraph/patch_engine.py` — candidate patch safety, test rejection, rollback.
- `opsgraph/brief.py` — operator decision brief: root cause -> action/owner/verification/provenance.
- `opsgraph/alerting.py` — alert policy evaluation, dedupe/group/inhibit, auto RCA.
- `opsgraph/laya.py` — explainable alert decision model (probability + expected loss).
- `opsgraph/cloud_decision.py` — optional Aliyun Model Studio decision-model client (choice/noul/score + workspace endpoint).
- `opsgraph/llm.py` — optional LLM proposer, strict JSON, disabled without credentials.
- `opsgraph/brain.py` — Laya + cloud decision model + LLM combination and guardrails.
- `opsgraph/partial.py` — 60%-coverage Bayesian RCA + 10-step recovery; fixture in `partial_cases.py`.
- `dsh-plugin/` — local DSH observability client (`shell.overlay` pet) + cloud summary bridge.
- `data/knowledge/failure_signatures.json` — versioned failure knowledge.
- `config/alert_policies.json` — alert policy-as-code.
- `opsgraph/verification.py` — executable SLO/approval/regression checks.
- `opsgraph/brief_history.py` — action state machine + append-only audit ledger.
- `opsgraph/approvals.py` — require_approval -> durable approval ticket.
- `opsgraph/codeowners.py` — CODEOWNERS -> code action owner.
- `demo/fintech/` — intentionally buggy financial code + 10 regression tests.
- `demo/fintech_c/` + `opsgraph/real_perf.py` — Linux-only real perf capture -> C code RCA -> 10-case REA.
- `opsgraph/scenario.py` — deterministic DeepFlow-shaped replay with a retry-storm incident.
- `opsgraph/materialize.py` — observations + declared topology -> UModel entities/relations with evidence.
- `opsgraph/analysis.py` — explainable RCA, blast radius, drift, SPOF, timeline.
- `opsgraph/console_server.py` + `console/` — zero-dependency SVG graph console.
- `model/` — generated UModel model pack; `data/replay/` — generated replay; `artifacts/` — generated output.

## Commands

```bash
python -m opsgraph demo --addr http://127.0.0.1:18080
python -m opsgraph gate --session sre-claude-01 --tool kubectl_apply --target "kubectl apply -f checkout-retry-policy.yaml -n shop"
python -m opsgraph baseline
python -m opsgraph code-demo
python -m opsgraph brief
python -m opsgraph alerts
python -m opsgraph partial-demo
python -m opsgraph alert-policy --list
python -m opsgraph approvals
python -m opsgraph code-ingest --input perf-stacks.txt --case case-01
python -m opsgraph real-perf-rea
python -m opsgraph analyze --source umodel
python -m opsgraph serve --port 18088
python -m unittest discover -s tests -v
python -m ruff check opsgraph tests
node --check console/app.js
```

## Invariants

- Do not read graph data from the console bypassing UModel; `/api/query` must go through Query Service.
- Keep `calls` relations evidence-carrying; never add an edge without `observed`/`declared`/`evidence`.
- Do not drop shadow or declared-unobserved edges; they are product features.
- Keep entity IDs derived from semantic natural keys via `opsgraph/ids.py`.
- Do not let `analysis.py` read `scenario.expected_root_cause`.
- AgentSight `claim` is not truth: keep `claim_status` derived from graph RCA and `remediation_status` derived from eBPF service status.
- Do not commit raw AgentSight snapshots; they contain prompts, paths, and commands. Commit only derived `artifacts/agents.json`.
- Gate decisions are advisory: do not claim the gate enforces syscalls unless a tool proxy/admission layer is actually wired.
- Baseline history is synthetic in the demo; never present it as production telemetry.
- Code-RCA 10-iteration demo uses replay data; `data/code_rca/perf-sample.txt` is a real perf calibration, and `real-perf-rea` is the Linux-only real C path. Do not claim live kernel capture on Windows.
- `real-perf-rea` must stay skipped on non-Linux; never fake perf samples.
- REA applies patches only in a temp worktree; never auto-commit or auto-deploy a generated fix.
- Rejected candidate patches must stay visible in `candidates`; do not silently discard failed attempts.
- The brief may recommend actions but must never claim to execute them; execution still goes through the policy gate and human approval.
- Every brief action needs an owner, a `because` tied to graph/agent/code evidence, and an observable `verify`.
- Only executable checks with a passed SLO may auto-close an action; approval passing is `unblocked`, never `closed`.
- Code action owners come from `CODEOWNERS`; fallback to service owner only when no rule matches.
- `brief_history.jsonl` is append-only; do not rewrite past transitions to hide a regression.
- `real-perf` is a hard CI gate; do not re-add `continue-on-error` to hide perf failures.
- Alert compression must never drop members silently: deduped/silenced/inhibited counts and `groups[].members` stay in `alerts.json`.
- Node-level alerts must not claim a service root cause when `auto_rca=false`.
- Alert policies are configuration, not code branches; update `config/alert_policies.json` and let the engine evaluate.
- Laya is the deterministic baseline; the cloud decision model and LLM may only propose. No key must mean the external model is disabled, never fabricated.
- Cloud decision output must be schema-validated (`choice` / `noul` / `score`, probabilities/confidence) and graph-candidate constrained; high urgency cannot be watched/suppressed and it cannot suppress a high-probability P1 root.
- Cloud decision failure/timeout falls back to Laya/LLM; it must never block the alert pipeline.
- LLM output must be schema-validated and graph-candidate constrained; it cannot suppress a high-probability P1 root.
- Node-only alerts must stay watch/suppress, never page a service root.
- NodeNotReady may become a node root only through pod->node->service correlation; service symptoms must be re-parented/inhibited, not paged separately.
- Alert storm mode (`alerts --node-failure`) is an explicit simulation and writes separate artifacts; never overwrite the normal `alerts.json`.
- In partial-observability mode, missing eBPF data is never evidence of health. A blind service must remain a candidate until another source (metrics/logs/config/knowledge/probe) excludes it.
- The 60% case's `root_hint` is test-only; the inference engine must not read it.
- Partial recovery must pass an SLO/verification step and propose coverage hardening, not just apply a rollback.
- The DSH client plugin must stay dependency-free and read OpsGraph over HTTP; never inject Host services from the browser half.
- End-cloud sync sends only the compact summary in `api/coordinate`; never logs, code, prompts, tokens, or DSH session content.
- CORS on the local console is for the local plugin only; do not expose port 18088 to an untrusted network.
- The desktop pet is a UI state indicator, not an alerting or approval authority.
- Update `docs/en`-style paired docs only if the project gains bilingual docs; currently Chinese README plus English code comments is intentional.
- Regenerate `model/` after changing `ontology.py` (`python -m opsgraph model`).

## Verification Before Final Response

```bash
python -m unittest discover -s tests -v
python -m ruff check opsgraph tests
python -m opsgraph demo --addr http://127.0.0.1:18080
python -m opsgraph code-demo
```

Report the root cause, confidence, entity/relation counts, and any skipped checks.
