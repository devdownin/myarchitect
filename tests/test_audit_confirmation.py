"""Un GO demande une personne : conformités automatiques confirmées, dérogations datées."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from myarchitec.common.errors import AuditError
from myarchitec.common.governance import CAT_GO, CAT_GO_WITH_RESERVES, CAT_NO_GO, CAT_UNDETERMINED, cat_counts_text, compute_cat_verdict
from myarchitec.common.models import HumanReview
from myarchitec.common.redaction import redact_text
from myarchitec.repo_mcp.ast_analyzer import analyze_code_ast
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.html_dashboard import _waiver_date_input
from myarchitec.report_mcp.state import set_human_review_status


def _entry(compliance: str, origin: str = "auditor", **review: Any) -> dict[str, Any]:
    return {"req_id": "STD-034", "gate": "blocking_cat", "status": compliance, "origin": origin, "human_review": {"status": "pending", **review}}


def test_automatic_compliance_needs_a_person() -> None:
    cat = compute_cat_verdict([_entry("compliant", "deterministic")])
    assert cat.verdict == CAT_GO_WITH_RESERVES and len(cat.unconfirmed) == 1
    assert "à confirmer" in cat_counts_text(cat)
    assert compute_cat_verdict([_entry("compliant", "deterministic", status="validated")]).verdict == CAT_GO
    assert compute_cat_verdict([_entry("compliant")]).verdict == CAT_GO
    assert compute_cat_verdict([_entry("compliant", "deterministic"), _entry("not_verifiable")]).verdict == CAT_UNDETERMINED


@pytest.mark.parametrize(("end", "verdict"), [(None, CAT_GO_WITH_RESERVES), (1, CAT_GO), (-1, CAT_NO_GO)])
def test_waiver_end_date_decides(end: int | None, verdict: str) -> None:
    until = (date.today() + timedelta(days=end)).isoformat() if end else None
    cat = compute_cat_verdict([_entry("non_compliant", status="waived", waiver_reason="migration", waiver_expires_at=until)])
    assert cat.verdict == verdict
    assert (len(cat.undated), len(cat.expired)) == (int(end is None), int(end == -1))


def test_dashboard_keeps_the_end_date() -> None:
    """L'export de la fiche de revue vidait la date des dérogations existantes."""
    review = HumanReview(status="waived", waiver_reason="x", waiver_expires_at=date(2027, 3, 31))
    html = _waiver_date_input("requirement", "STD-034", review)
    assert 'value="2027-03-31"' in html and " hidden" not in html
    assert " hidden" in _waiver_date_input("requirement", "STD-034", HumanReview())


def _bootstrap(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    src = tmp_path / "app"
    for name, text in files.items():
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(text, encoding="utf-8")
    return bootstrap_audit_workspace(source_path=src, output_dir=tmp_path / "out", project_name="app")


def test_wrong_waiver_date_is_a_clear_error(tmp_path: Path) -> None:
    boot = _bootstrap(tmp_path, {"a.py": "x = 1\n"})
    with pytest.raises(AuditError, match="Revue humaine invalide"):
        set_human_review_status(boot["files"]["audit_results"], "requirement", "STD-034", "waived", waiver_reason="x", waiver_expires_at="31/03/2027")


def test_python_and_typescript_issues_become_findings(tmp_path: Path) -> None:
    """Les écarts lus en Python et TypeScript n'arrivaient jamais dans la matrice."""
    import json

    boot = _bootstrap(tmp_path, {
        "app/a.py": "def f():\n    try:\n        run()\n    except Exception:\n        pass\n",
        "web/b.ts": "export function g() {\n  try { run(); } catch (e) {}\n}\n"})
    data = json.loads(Path(boot["files"]["audit_results"]).read_text(encoding="utf-8"))
    paths = {p["path"] for f in data["findings"] if "STD-006" in f["related_requirements"] for p in f["proofs"]}
    assert {"app/a.py", "web/b.ts"} <= paths
    assert next(e for e in data["compliance_matrix"] if e["req_id"] == "STD-006")["status"] == "partially_compliant"
    assert all("req_id" in i for i in analyze_code_ast(tmp_path / "app")["issues"])


def test_default_password_is_masked_and_not_an_exposed_secret(tmp_path: Path) -> None:
    masked = redact_text("password: ${DB_PASSWORD:petclinic}")
    assert "petclinic" not in masked.text and masked.secret_types == ["default_password"]
    assert redact_text(masked.text).redaction_count == 0
    assert redact_text("password: ${DB_PASSWORD:-123456}").redaction_count == 1
    boot = _bootstrap(tmp_path, {"src/main/resources/application.yml": "spring:\n  datasource:\n    password: ${DB_PASSWORD:petclinic}\n"})
    text = Path(boot["files"]["audit_results"]).read_text(encoding="utf-8")
    assert "Mot de passe par défaut" in text and "petclinic" not in text
