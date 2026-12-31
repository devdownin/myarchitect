"""Validation QA des spécifications : ce que l'audit du 15 déc. 2026 a fait passer à tort.

Six documents volontairement faussés étaient tous déclarés valides. Chaque cas ci-dessous en est un.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace
from myarchitec.report_mcp.spec_renderer import (
    DRAFT_BANNER_PREFIX,
    apply_draft_banner,
    iter_spec_elements,
    validate_and_render_spec_bundle,
)

CTRL = "src/main/java/com/demo/orders/OrderController.java"
POLICY = "src/main/java/com/demo/orders/OrderPolicy.java"


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    pkg = repo / "src/main/java/com/demo/orders"
    pkg.mkdir(parents=True)
    (repo / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><groupId>d</groupId><artifactId>orders</artifactId>"
        "<version>1</version></project>\n",
        encoding="utf-8",
    )
    (repo / "README.md").write_text("# Orders\n\nService de commandes.\n", encoding="utf-8")
    (pkg / "OrderController.java").write_text(
        "package com.demo.orders;\n"
        "@RestController\n"
        "@RequestMapping(\"/api/orders\")\n"
        "public class OrderController {\n"
        "    @PostMapping\n"
        "    public String create(@Valid @RequestBody OrderDto dto) { return \"ok\"; }\n"
        "}\n",
        encoding="utf-8",
    )
    (pkg / "OrderPolicy.java").write_text(
        "package com.demo.orders;\npublic class OrderPolicy {\n    public static final int MAX_ITEMS = 50;\n}\n",
        encoding="utf-8",
    )
    return repo


def _uc(uc_id: str = "UC-001", evidence: list[str] | None = None) -> dict:
    return {
        "id": uc_id,
        "title": "Créer une commande",
        "info_level": "fact",
        "evidence": [f"`{CTRL}:5-6`"] if evidence is None else evidence,
        "actor": "Client",
        "trigger": "POST /api/orders",
        "preconditions": "Corps valide.",
        "main_flow": "Validation puis enregistrement.",
        "error_flows": "400 si invalide.",
        "postconditions": "Commande créée.",
    }


def _spec() -> dict:
    return {
        "project_name": "Orders",
        "functional_domains": [
            {"id": "FEAT-001", "domain": "Commandes", "name": "Création", "summary": "Créer", "evidence": f"`{CTRL}:5-6`"}
        ],
        "use_cases": [_uc()],
        "business_rules": [
            {"id": "RG-001", "rule": "Plafond d'articles", "values": "MAX_ITEMS = 50", "info_level": "fact",
             "evidence": f"`{POLICY}:3`"}
        ],
    }


def _render(tmp_path: Path, repo: Path, spec: dict, name: str = "out", **kw) -> dict:
    return validate_and_render_spec_bundle(
        output_dir=tmp_path / name, source_path=repo, spec_data=spec, generate_docx=False, **kw
    )


def _messages(res: dict) -> str:
    return "\n".join(e["message"] for e in res["errors"])


def test_le_document_de_reference_reste_valide(tmp_path: Path) -> None:
    res = _render(tmp_path, _repo(tmp_path), _spec())
    assert res["errors"] == []
    assert res["valid"] is True
    assert res["stats"] == {**res["stats"], "feat_count": 1, "uc_count": 1, "rg_count": 1}


def test_un_document_vide_est_refuse_et_ne_parait_pas_rempli(tmp_path: Path) -> None:
    res = _render(tmp_path, _repo(tmp_path), {"project_name": "Vide"})
    assert res["valid"] is False
    assert "Spécification fonctionnelle vide" in _messages(res)
    # Plus de ligne fictive : les compteurs disent zéro, et aucun acteur n'est prouvé par README.md:1.
    assert (res["stats"]["feat_count"], res["stats"]["uc_count"], res["stats"]["rg_count"]) == (0, 0, 0)
    text = "".join((tmp_path / "out" / f).read_text(encoding="utf-8") for f in (
        "01-project-overview.md", "02-functional-specifications.md", "03-technical-specifications.md"))
    assert "README.md:1" not in text
    assert "FEAT-001" not in text and "UC-001" not in text and "RG-001" not in text
    assert "*Aucune fonctionnalité extraite.*" in text


def test_cas_d_usage_et_regle_sans_preuve_sont_refuses(tmp_path: Path) -> None:
    spec = _spec()
    spec["use_cases"] = [_uc(evidence=[])]
    spec["business_rules"][0]["evidence"] = "-"
    res = _render(tmp_path, _repo(tmp_path), spec)
    assert res["valid"] is False
    assert "UC-001 sans preuve" in _messages(res)
    assert "RG-001 sans preuve" in _messages(res)


def test_regle_inventee_citant_le_readme_est_refusee(tmp_path: Path) -> None:
    spec = _spec()
    spec["business_rules"].append(
        {"id": "RG-002", "rule": "Remise de 30 % au-delà de 10 articles", "values": "30 %", "info_level": "fact",
         "evidence": "`README.md:1`"}
    )
    res = _render(tmp_path, _repo(tmp_path), spec)
    assert res["valid"] is False
    assert "RG-002 n'est prouvé que par de la documentation" in _messages(res)


def test_identifiants_en_double_sont_refuses(tmp_path: Path) -> None:
    spec = _spec()
    spec["use_cases"] = [_uc() for _ in range(12)]
    res = _render(tmp_path, _repo(tmp_path), spec)
    assert res["valid"] is False
    assert _messages(res).count("Identifiant en double : UC-001") == 11
    assert res["stats"]["uc_count"] == 1


def test_preuve_vers_un_fichier_config_inexistant_est_verifiee(tmp_path: Path) -> None:
    spec = _spec()
    spec["functional_domains"][0]["evidence"] = "`Web.config:12`"
    res = _render(tmp_path, _repo(tmp_path), spec)
    assert res["valid"] is False
    assert "fichier introuvable 'Web.config'" in _messages(res)


def test_preuve_vers_un_chemin_avec_espace_est_verifiee(tmp_path: Path) -> None:
    spec = _spec()
    spec["functional_domains"][0]["evidence"] = "`Mon Projet/Services/Commande.cs:4`"
    res = _render(tmp_path, _repo(tmp_path), spec)
    assert res["valid"] is False
    assert "fichier introuvable 'Mon Projet/Services/Commande.cs'" in _messages(res)


def test_un_hote_n_est_pas_pris_pour_un_fichier(tmp_path: Path) -> None:
    spec = _spec()
    spec["interfaces"] = [{"kind": "Kafka", "name": "orders", "contract": "`kafka.svc:9092`", "auth": "-",
                           "evidence": f"`{CTRL}:5`"}]
    res = _render(tmp_path, _repo(tmp_path), spec)
    assert res["errors"] == []


def test_niveau_et_confiance_ne_sont_pas_presumes(tmp_path: Path) -> None:
    spec = _spec()
    del spec["use_cases"][0]["info_level"]
    del spec["business_rules"][0]["info_level"]
    _render(tmp_path, _repo(tmp_path), spec)
    doc01 = (tmp_path / "out" / "01-project-overview.md").read_text(encoding="utf-8")
    doc02 = (tmp_path / "out" / "02-functional-specifications.md").read_text(encoding="utf-8")
    assert "**Confiance globale** : `non évaluée`" in doc01
    assert "`fact`" not in doc02
    assert "**Niveau d'information** : Hypothèse" in doc02 and "| Hypothèse |" in doc02


def test_le_brouillon_est_marque_dans_le_document_puis_retire(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    spec = _spec()
    spec["use_cases"][0]["preconditions"] = "À compléter par lecture des gardes."
    res = _render(tmp_path, repo, spec)
    assert res["valid"] is True and res["completeness_status"] == "draft"
    doc02 = tmp_path / "out" / "02-functional-specifications.md"
    assert DRAFT_BANNER_PREFIX in doc02.read_text(encoding="utf-8")
    assert DRAFT_BANNER_PREFIX not in (tmp_path / "out" / "01-project-overview.md").read_text(encoding="utf-8")

    # Exiger un document instruit transforme l'avertissement en erreur.
    strict = _render(tmp_path, repo, spec, name="strict", require_instructed=True)
    assert strict["valid"] is False
    assert "Brouillon non instruit" in _messages(strict)

    # Instruit, le bandeau disparaît sans laisser de trace.
    doc02.write_text(doc02.read_text(encoding="utf-8").replace("À compléter par lecture des gardes.", "Corps valide."),
                     encoding="utf-8")
    again = validate_and_render_spec_bundle(output_dir=tmp_path / "out", source_path=repo, generate_docx=False)
    assert again["completeness_status"] == "instructed"
    assert DRAFT_BANNER_PREFIX not in doc02.read_text(encoding="utf-8")


def test_bandeau_idempotent() -> None:
    md = "# Titre\n\n## 1. Section\n- texte\n"
    once = apply_draft_banner(md, 2)
    assert apply_draft_banner(once, 2) == once
    assert apply_draft_banner(once, 0) == md


def test_une_mention_n_est_pas_une_definition() -> None:
    md = (
        "## 3. Cas d'usage\n\n### UC-001 — Créer\n- **Fonctionnalité liée** : `FEAT-001`\n\n"
        "| ID | x |\n|---|---|\n| `RG-004` | règle |\n\n```\n| UC-009 | dans un bloc de code |\n```\n"
    )
    assert [e["id"] for e in iter_spec_elements(md)] == ["UC-001", "RG-004"]


def test_dossier_de_depots_ranges_par_domaine_passe_la_validation(tmp_path: Path) -> None:
    """L'extraction cite `<dépôt>/fichier` ; la validation doit retrouver le dépôt sous son domaine."""
    gitlab = tmp_path / "gitlab"
    for rel in ("ventes/commandes", "lapi/tapass", "archive/tapass"):
        target = gitlab / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        repo = _repo(tmp_path / "src" / rel.replace("/", "_"))
        repo.rename(target)
    res = bootstrap_spec_workspace(source_path=gitlab, output_dir=tmp_path / "specs", render_initial_docs=True)
    rendered = res["rendered"]
    refs = [e for e in rendered["errors"] if "Référence source" in e["message"]]
    assert refs == []
    assert rendered["stats"]["citations_verified"] == rendered["stats"]["citations_total"] > 0
    trace = json.loads((tmp_path / "specs" / "spec-traceability.json").read_text(encoding="utf-8"))
    cited = {c["path"].split("/src/", 1)[0] for c in trace["citations"]}
    assert {"commandes", "lapi/tapass", "archive/tapass"} <= cited


def test_spec_data_n_est_pas_modifie(tmp_path: Path) -> None:
    spec = _spec()
    before = copy.deepcopy(spec)
    _render(tmp_path, _repo(tmp_path), spec)
    assert spec == before
