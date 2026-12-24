"""Figures d'audit : le titre dit le résultat, Word et le tableau de bord disent la même chose."""

from __future__ import annotations

import json
from pathlib import Path
import re

from PIL import Image
import pytest

from myarchitec.common.models import AuditResults, ComplianceStatus
from myarchitec.report_mcp.audit_cards import compliance_card, hotspots_card, risk_card, roadmap_card
from myarchitec.report_mcp.audit_figures import compliance_view, days, findings_view, hotspot_view, risk_view, roadmap_view
from myarchitec.report_mcp.charts import SMALL, WIDTH, generate_all_charts, render_debt_hotspots_chart
from myarchitec.report_mcp.remediation_guide import RISK_NAMES, RISKS
from test_visual_reporting import _build_rich_repo_and_results


@pytest.fixture
def data(tmp_path: Path) -> dict:
    return json.loads(_build_rich_repo_and_results(tmp_path)[2].read_text(encoding="utf-8"))


def _load(data: dict) -> AuditResults:
    return AuditResults.model_validate(data)


def _hot(path: str, score: float, touches: int = 1) -> dict:
    return {"path": path, "lines": 207, "git_touches": touches, "max_complexity": 9, "total_alerts": 3, "package_coupling": 1, "debt_risk_score": score}


def test_conformite_une_case_par_exigence(data: dict) -> None:
    view = compliance_view(_load(data))
    assert view.title == "4 exigences évaluées sur 5, dont 2 conformes"
    assert [(g, [r.domain for r in rows]) for g, rows in view.groups] == [
        ("À compléter", ["Modularité & couplage", "Données & transactions"]),  # le moins bon d'abord
        ("Conformes sur ce qui est évalué", ["Conception & SOLID", "Sécurité & secrets"]),
    ]
    assert [r.domain for _g, rows in view.waiting for r in rows] == ["Tests & qualité"]
    card = compliance_card(_load(data))
    assert len(re.findall(r'class="box box-\w" title=', card)) == 4  # le domaine sans évaluation est cité, pas dessiné
    assert "Tests &amp; qualité (1)" in card


def test_ecart_avec_l_audit_de_reference(data: dict) -> None:
    now = _load(data)
    data["compliance_matrix"][2]["status"] = "compliant"
    view = compliance_view(now, _load(data))
    assert [r.change_text for _g, rows in view.groups for r in rows if r.change_text] == ["−50 pts"]
    assert "écart avec l'audit du 06/12/2026" in view.subtitle
    assert "écart" not in compliance_view(now, now).subtitle


def test_rien_d_evalue_ne_donne_pas_de_score(data: dict) -> None:
    for entry in data["compliance_matrix"]:
        entry.update(status=ComplianceStatus.NOT_VERIFIABLE.value, finding_ids=[])
    data["summary"].update(not_verifiable_rate=1.0)
    data["summary"]["compliance_stats"].update(compliant=0, partially_compliant=0, non_compliant=0, not_verifiable=5, evaluable=0)
    view = compliance_view(_load(data))
    assert view.title == "Aucune exigence évaluée sur 5" and not view.groups and "score" not in view.subtitle


def test_feuille_de_route_annonce_l_effort_prioritaire(data: dict) -> None:
    action = data["remediation_plan"][0]
    more = {**action, "action_id": "ACT-002", "is_quick_win": False, "effort_estimate": {"min_days": 0.5, "max_days": 6, "is_estimate": True}}
    data["remediation_plan"] = [more, action, {**more, "action_id": "ACT-003", "priority": "P2"}]
    view = roadmap_view(_load(data))
    assert view is not None and view.title == "Deux actions P1, de 1,5 à 8 jours en tout"
    assert [(g, [a.action_id for a in rows]) for g, rows in view.groups] == [("P1, à traiter d'abord", ["ACT-001", "ACT-002"]), ("P2", ["ACT-003"])]
    assert days(0.5, 1) == "0,5 à 1 j" and days(2, 2) == "2 j"
    data["remediation_plan"] = [{**more, "action_id": f"ACT-{i:03d}"} for i in range(1, 18)]
    card = roadmap_card(_load(data))
    assert card.count("<details>") == 15 and "2 autres dans le tableau du plan" in card


def test_risques_nommes_et_code_explique(data: dict) -> None:
    assert RISK_NAMES.keys() == RISKS.keys()
    data["risks"].append({**data["risks"][0], "risk_id": "R-SECRETS", "level": "low", "impact": "low"})
    view = risk_view(_load(data))
    assert view is not None and view.title == "1 risque élevé ou critique sur 2"
    assert [r.risk_id for r in view.unnamed] == ["R-001"]  # sans nom court : la figure donne sa description
    card = risk_card(_load(data))
    assert "Secrets exposés" in card
    assert sorted(re.findall(r'aria-controls="(\w+)"', card)) == sorted(re.findall(r'<p id="(\w+)" hidden>', card))


def test_constats_titre_accorde(data: dict) -> None:
    by = data["summary"]["findings_by_severity"]
    for critical, high, expected in ((0, 1, "dont 1 élevé"), (2, 1, "dont 3 critiques ou élevés"), (2, 0, "dont 2 critiques"), (0, 0, "aucun critique ni élevé")):
        by.update(critical=critical, high=high, medium=4, low=0, info=0)
        assert findings_view(_load(data))[0].endswith(expected)


def test_points_chauds_classes_et_noms_distincts() -> None:
    view = hotspot_view([_hot("a/web/Pet.java", 20), _hot("a/model/Pet.java", 51.3)])
    assert view is not None and [r.name for r in view.rows] == ["model/Pet", "web/Pet"]
    assert view.rows[0].detail == "3 alertes, complexité 9, 207 lignes" and "sans historique Git" in view.subtitle
    seen = hotspot_view([_hot("A.java", 20, 1), _hot("B.java", 30, 12)])
    assert seen is not None and "12 modifications" in seen.rows[0].detail and "sans historique" not in seen.subtitle
    assert hotspots_card([]) == "" and "<script" not in hotspots_card([_hot("a/<script>.js", 5)])


def test_images_word_a_taille_reelle(data: dict, tmp_path: Path) -> None:
    charts_dir = tmp_path / "out" / "evidence" / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)
    (charts_dir / "domain-maturity-radar.png").write_bytes(b"ancienne figure")
    made = generate_all_charts(_load(data), tmp_path / "out")
    made["debt"] = render_debt_hotspots_chart([_hot("A.java", 20)], charts_dir / "debt-hotspots.png")
    assert not (charts_dir / "domain-maturity-radar.png").exists()
    assert SMALL >= 8
    for path in made.values():
        with Image.open(path) as img:
            assert img.width / img.info["dpi"][0] * 72 == pytest.approx(WIDTH + 6, abs=1)  # posée sans réduction
