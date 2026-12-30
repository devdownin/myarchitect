"""Impact et correction propres à chaque règle ; risques et plan proposés à l'auditeur."""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.common.models import AuditResults, HumanReview
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.remediation_guide import EXAMPLE, GENERIC_IMPACT, GUIDES, RISKS, acceptance, guide_for, propose_risks_and_plan
from myarchitec.report_mcp.state import set_human_review_status, upsert_remediation_entry
from myarchitec.repo_mcp import heuristics


def _repo(root: Path) -> Path:
    root.mkdir()
    (root / "Dockerfile").write_text("FROM eclipse-temurin:latest\nCOPY a.jar /a.jar\n", encoding="utf-8")
    (root / "A.java").write_text(
        "package a;\nclass A {\n  void f() {\n    System.out.println(\"x\");\n    java.net.http.HttpClient c = HttpClient.newHttpClient();\n  }\n}\n", encoding="utf-8")
    return root


def _audit(tmp_path: Path) -> tuple[Path, Path]:
    repo, out = _repo(tmp_path / "repo"), tmp_path / "out"
    bootstrap_audit_workspace(source_path=repo, output_dir=out)
    return repo, out


def _load(out: Path) -> AuditResults:
    return AuditResults.model_validate(json.loads((out / "audit-results.json").read_text(encoding="utf-8")))


def test_every_heuristic_has_its_own_guide() -> None:
    rules = [r.rule_id for v in vars(heuristics).values() if isinstance(v, (list, tuple)) for r in v if isinstance(r, heuristics.HeuristicRule)]
    computed = ["CONTAINER-002", "K8S-001", "SEC-001", "SC-H02", "ECO-H01", "EOL-001", "EOL-002", "DEP-CYCLE-MODULE", "DEP-CYCLE-PACKAGE",
                "CONTRACT-HTTP", "CONTRACT-MESSAGE"]
    assert rules and [r for r in [*rules, *computed] if guide_for(r) is None] == []
    assert [i for i in range(1, 13) if guide_for(f"KAFKA-{i:03d}", flow=True) is None] == []
    assert guide_for("KAFKA-001") is not guide_for("KAFKA-001", flow=True)  # auto-commit ; base partagée
    assert {g.risk for g in GUIDES.values()} == set(RISKS)


def test_findings_carry_a_specific_impact_and_fix(tmp_path: Path) -> None:
    _, out = _audit(tmp_path)
    findings = _load(out).findings
    assert findings and all(f.impact != GENERIC_IMPACT for f in findings)
    root = next(f for f in findings if f.acceptance_criteria == acceptance("CONTAINER-002"))
    assert "root" in root.impact and f"{EXAMPLE}`USER 10001`" in root.recommendation


def test_risks_and_plan_are_proposed_and_follow_the_review(tmp_path: Path) -> None:
    repo, out = _audit(tmp_path)
    res = _load(out)
    assert res.risks and res.remediation_plan
    assert {i.origin for i in (*res.risks, *res.remediation_plan)} == {"deterministic"}
    assert {i for a in res.remediation_plan for i in a.related_findings} == {
        f.finding_id for f in res.findings if f.status != "observation"}  # une présence à vérifier n'appelle pas d'action

    fid = next(f.finding_id for f in res.findings if f.acceptance_criteria == acceptance("CONTAINER-002"))
    set_human_review_status(out / "audit-results.json", "finding", fid, "contested", reviewer="A", comment="image de test")
    after = _load(out)
    assert all(fid not in i.related_findings for i in (*after.risks, *after.remediation_plan))

    # Une action de l'auditeur remplace la proposition, et survit à une nouvelle analyse.
    act = after.remediation_plan[0].model_dump(mode="json")
    upsert_remediation_entry(out / "audit-results.json", {**act, "title": "Mon action"})
    bootstrap_audit_workspace(source_path=repo, output_dir=out)
    again = _load(out)
    mine = [a for a in again.remediation_plan if a.action_id == act["action_id"]]
    assert [(a.title, a.origin) for a in mine] == [("Mon action", "auditor")]
    ids = [a.action_id for a in again.remediation_plan]
    assert len(ids) == len(set(ids))


def test_auditor_risk_is_not_doubled(tmp_path: Path) -> None:
    _, out = _audit(tmp_path)
    res = _load(out)
    own = res.risks[0].model_copy(update={"risk_id": "R-001", "origin": "auditor"})
    risks, _ = propose_risks_and_plan(res.findings, [own, *res.risks[1:]], [])
    assert risks[0] == own and res.risks[0].risk_id not in {r.risk_id for r in risks}
    waived = [f.model_copy(update={"human_review": HumanReview(status="contested", reviewer="A", comment="non")}) for f in res.findings]
    assert propose_risks_and_plan(waived, [], []) == ([], [])
