"""La validation des spécifications contrôle le contenu, pas seulement la forme (audit du 2026-12-15)."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace
from myarchitec.report_mcp.spec_charts import parse_markdown_tables
from myarchitec.report_mcp.spec_checks import CODE_REF_RE, collect_items, unchecked_references
from myarchitec.report_mcp.spec_renderer import validate_and_render_spec_bundle

CODE = "`src/Orders.cs:1-2`"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "orders"
    (root / "src").mkdir(parents=True)
    (root / "src" / "Orders.cs").write_text("class Orders {\n  const int Max = 50;\n}\n", encoding="utf-8")
    (root / "README.md").write_text("# Orders\n", encoding="utf-8")
    return root


def _spec() -> dict:
    return {
        "project_name": "Orders",
        "functional_domains": [
            {"id": "FEAT-001", "domain": "Commandes", "name": "Créer", "summary": "Crée", "evidence": CODE}
        ],
        "use_cases": [
            {"id": "UC-001", "title": "Créer", "info_level": "fact", "evidence": [CODE]},
            {"id": "UC-002", "title": "Annuler", "info_level": "deduction", "evidence": [CODE]},
        ],
        "business_rules": [
            {"id": "RG-001", "rule": "50 articles au plus", "values": "50", "info_level": "fact", "evidence": CODE}
        ],
    }


def _validate(tmp_path: Path, repo: Path, spec: dict) -> dict:
    return validate_and_render_spec_bundle(tmp_path / "out", source_path=repo, spec_data=spec, generate_docx=False)


def _messages(res: dict) -> str:
    return " ".join(e["message"] for e in res["errors"])


def test_un_document_prouve_est_valide(tmp_path: Path, repo: Path) -> None:
    res = _validate(tmp_path, repo, _spec())
    assert res["valid"] is True, res["errors"]
    assert res["stats"]["uc_count"] == 2


def test_un_document_vide_n_est_ni_valide_ni_rempli_de_lignes_fictives(tmp_path: Path, repo: Path) -> None:
    res = _validate(tmp_path, repo, {"project_name": "Vide"})
    assert res["valid"] is False
    assert (res["stats"]["feat_count"], res["stats"]["uc_count"], res["stats"]["rg_count"]) == (0, 0, 0)
    assert res["stats"]["citations_total"] == 0
    assert "FEAT-*" in _messages(res) and "UC-*" in _messages(res)
    assert any("RG-*" in w for w in res["warnings"])


def test_preuve_absente_identifiant_double_et_niveau_inconnu(tmp_path: Path, repo: Path) -> None:
    spec = _spec()
    spec["use_cases"][0]["evidence"] = []
    spec["business_rules"][0]["evidence"] = "-"
    res = _validate(tmp_path, repo, spec)
    assert {e["context"]["item"] for e in res["errors"]} == {"UC-001", "RG-001"}

    spec = _spec()
    spec["use_cases"][1]["id"] = "UC-001"
    assert "'UC-001' défini 2 fois" in _messages(_validate(tmp_path, repo, spec))

    spec = _spec()
    spec["business_rules"][0]["info_level"] = "certain"
    assert "Niveau d'information inconnu 'certain'" in _messages(_validate(tmp_path, repo, spec))


def test_un_fait_prouve_par_le_seul_readme_est_refuse(tmp_path: Path, repo: Path) -> None:
    spec = _spec()
    spec["business_rules"][0] |= {"rule": "Le client paie 12 % de TVA", "evidence": "`README.md:1`"}
    assert "seulement par de la documentation" in _messages(_validate(tmp_path, repo, spec))
    spec["business_rules"][0]["info_level"] = "hypothesis"
    assert _validate(tmp_path, repo, spec)["valid"] is True


@pytest.mark.parametrize("ref", ["`absent/App.config:12`", "`Mon Appli/Foo.cs:12`", "`Péage/Vue.cshtml:1`"])
def test_une_preuve_inexistante_est_vue_quels_que_soient_le_type_et_les_espaces(
    tmp_path: Path, repo: Path, ref: str
) -> None:
    spec = _spec()
    spec["use_cases"][0]["evidence"] = [CODE, ref]
    res = _validate(tmp_path, repo, spec)
    assert res["valid"] is False
    assert "introuvable" in _messages(res)


def test_une_adresse_n_est_pas_une_citation_et_un_type_inconnu_est_signale(tmp_path: Path, repo: Path) -> None:
    for text in ("`localhost:8080`", "`kafka.exemple.fr:9092`", "`http://hote/a.json:80`", "`cp-kafka:7`"):
        assert not CODE_REF_RE.search(text), text
        assert not unchecked_references(text), text
    spec = copy.deepcopy(_spec())
    spec["purpose"] = "Voir `src/schema.xyz:3`."
    res = _validate(tmp_path, repo, spec)
    assert any("src/schema.xyz:3" in w for w in res["warnings"])


def test_une_barre_ou_un_saut_de_ligne_ne_decale_pas_les_colonnes(tmp_path: Path, repo: Path) -> None:
    spec = _spec()
    spec["business_rules"][0]["rule"] = "A | B\nou C"
    res = _validate(tmp_path, repo, spec)
    assert res["valid"] is True, res["errors"]
    text = (tmp_path / "out" / "02-functional-specifications.md").read_text(encoding="utf-8")
    row = next(r for t in parse_markdown_tables(text) for r in t["rows"] if r[0] == "RG-001")
    assert row[1] == "A | B ou C" and row[4] == CODE


def test_une_mention_n_est_pas_une_definition() -> None:
    items = collect_items(
        f"## 1. Domaines\n| ID | Nom | Preuves |\n|---|---|---|\n| `FEAT-001` | A | {CODE} |\n\n"
        f"## 3. Cas d'usage\n### UC-001 — Créer\n- **Fonctionnalité liée** : `FEAT-001` · **Niveau** : `fact`\n"
        f"- **Flux** :\n  1. Étape {CODE}\n\n## 5. Hypothèses\n- Revoir UC-007.\n"
    )
    assert set(items) == {"FEAT-001", "UC-001"}
    assert items["UC-001"].level == "fact" and items["UC-001"].citations == ["src/Orders.cs"]


def test_depots_ranges_par_domaine_preuves_retrouvees(tmp_path: Path) -> None:
    """`Domaine A/équipe/orders` est cité `orders/…` : la vérification doit suivre la même règle."""
    parent = tmp_path / "gitlab"
    for rel, ctrl in (("Domaine A/lapi/orders", "Orders"), ("Domaine B/billing", "Billing")):
        root = parent / rel
        root.mkdir(parents=True)
        (root / f"{ctrl}.csproj").write_text('<Project Sdk="Microsoft.NET.Sdk.Web" />\n', encoding="utf-8")
        (root / f"{ctrl}Controller.cs").write_text(
            f'[Route("{ctrl.lower()}")]\npublic class {ctrl}Controller {{\n'
            "  [HttpGet]\n  public string Get() { return \"\"; }\n}\n",
            encoding="utf-8",
        )
    res = bootstrap_spec_workspace(parent, tmp_path / "specs", render_initial_docs=True)
    assert res["topology"] == "multi_microservices"
    rendered = res["rendered"]
    assert rendered["valid"] is True, rendered["errors"]
    assert rendered["stats"]["citations_verified"] == rendered["stats"]["citations_total"] > 0
