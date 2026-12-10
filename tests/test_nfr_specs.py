"""ENF déclarées dans argos-supervision.yaml, lues en spécifications typées (ARGOS A1.3)."""

from __future__ import annotations

from pathlib import Path

from myarchitec.repo_mcp.nfr_specs import extract_nfr_specs, read_declaration
from myarchitec.repo_mcp.server import IMPLEMENTED_TOOLS

CATALOG = (
    "apiVersion: backstage.io/v1alpha1\nkind: Component\nmetadata:\n  name: {name}\n"
    "spec:\n  type: service\n  owner: team\n  system: shop\n"
)
APP_CONFIG = (
    "<configuration><appSettings>\n"
    '  <add key="DelaiNormalMaxSeconds" value="2" />\n'
    '  <add key="ToleranceHorodatePassageMinutes" value="15" />\n'
    '  <add key="DureeDeRetentionEnHeurePhoto" value="72" />\n'
    "</appSettings></configuration>\n"
)
DECLARATION = """\
nfrs:
  - id: NFR-LATENCE
    type: application
    metric: latency
    unit: s
    aggregation: p95
    window: 5m
    threshold: {comparator: lte, value: 2}
    criticality: high
    data_source: prometheus
    config_key: DelaiNormalMaxSeconds
  - id: NFR-TOLERANCE
    type: business
    metric: time_skew
    unit: min
    aggregation: max
    window: 1h
    threshold: {comparator: lte, value: 10}
    criticality: medium
    config_key: ToleranceHorodatePassageMinutes
  - id: NFR-CASSEE
    type: application
    metric: latency
    unit: s
    aggregation: p95
    window: cinq minutes
    threshold: {comparator: lte, value: 2}
    criticality: high
"""


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _repo(root: Path, declaration: str | None = DECLARATION) -> Path:
    _write(root, "Passages.csproj", "<Project Sdk=\"Microsoft.NET.Sdk\"></Project>\n")
    _write(root, "App.config", APP_CONFIG)
    _write(root, "catalog-info.yaml", CATALOG.format(name="passages"))
    if declaration is not None:
        _write(root, "argos-supervision.yaml", declaration)
    return root


def test_chaque_enf_declaree_est_typee_et_cite_sa_source(tmp_path: Path) -> None:
    result = extract_nfr_specs(_repo(tmp_path / "passages"))

    [component] = [c for c in result["components"] if c["status"] == "declared"]
    assert component["identity"]["component_id"] == "passages"
    nfrs = {n["id"]: n for n in component["nfrs"]}
    assert set(nfrs) == {"NFR-LATENCE", "NFR-TOLERANCE"}
    assert nfrs["NFR-LATENCE"]["source"] == "argos-supervision.yaml:2"
    assert nfrs["NFR-LATENCE"]["threshold"] == {"comparator": "lte", "value": 2}


def test_une_enf_sans_source_de_mesure_est_marquee(tmp_path: Path) -> None:
    result = extract_nfr_specs(_repo(tmp_path / "passages"))

    [component] = [c for c in result["components"] if c["status"] == "declared"]
    nfrs = {n["id"]: n for n in component["nfrs"]}
    assert nfrs["NFR-LATENCE"]["measurement"] == "SUPERVISED"
    assert nfrs["NFR-TOLERANCE"]["measurement"] == "NON_SUPERVISED"
    assert component["non_supervised"] == ["NFR-TOLERANCE"]
    assert result["non_supervised_count"] == 1


def test_une_entree_invalide_est_rendue_avec_ses_erreurs_jamais_corrigee(tmp_path: Path) -> None:
    result = extract_nfr_specs(_repo(tmp_path / "passages"))

    [component] = [c for c in result["components"] if c["status"] == "declared"]
    [invalid] = component["invalid"]
    assert invalid["id"] == "NFR-CASSEE"
    assert invalid["source"] == "argos-supervision.yaml:21"
    assert any(e.startswith("window") for e in invalid["errors"])


def test_le_seuil_declare_est_confronte_a_la_configuration(tmp_path: Path) -> None:
    result = extract_nfr_specs(_repo(tmp_path / "passages"))

    [component] = [c for c in result["components"] if c["status"] == "declared"]
    checks = {c["id"]: c for c in component["config_checks"]}
    assert checks["NFR-LATENCE"]["status"] == "agrees"
    # 10 déclaré, 15 dans le dépôt : signalé, pas tranché.
    assert checks["NFR-TOLERANCE"]["status"] == "disagrees"
    assert checks["NFR-TOLERANCE"]["in_repo"] == 15
    assert checks["NFR-TOLERANCE"]["config_source"] == "App.config:3"
    # La rétention n'est reprise par aucune ENF : elle reste une candidate à traiter.
    [left] = component["uncovered_candidates"]
    assert result["candidates"][left]["key"] == "DureeDeRetentionEnHeurePhoto"


def test_sans_declaration_aucune_candidate_n_est_promue(tmp_path: Path) -> None:
    result = extract_nfr_specs(_repo(tmp_path / "passages", declaration=None))

    assert result["nfr_count"] == 0
    [component] = result["components"]
    assert component["status"] == "candidates_only"
    assert len(component["uncovered_candidates"]) == 3


def test_declaration_illisible_ou_de_mauvaise_forme(tmp_path: Path) -> None:
    _write(tmp_path, "argos-supervision.yaml", "nfrs: {id: x}\n")
    assert read_declaration(tmp_path / "argos-supervision.yaml", tmp_path)["errors"]
    _write(tmp_path, "argos-supervision.yaml", "nfrs: [\n")
    assert read_declaration(tmp_path / "argos-supervision.yaml", tmp_path)["errors"][0].startswith("illisible")


def test_monorepo_une_declaration_par_composant(tmp_path: Path) -> None:
    for name in ("orders", "billing"):
        _repo(tmp_path / "domains" / name / "api")
        _write(tmp_path / "domains" / name / "api", "catalog-info.yaml", CATALOG.format(name=f"{name}-api"))

    result = extract_nfr_specs(tmp_path)

    declared = {c["path"]: c for c in result["components"] if c["status"] == "declared"}
    assert set(declared) == {"domains/orders/api", "domains/billing/api"}
    assert declared["domains/billing/api"]["identity"]["component_id"] == "billing-api"
    assert declared["domains/billing/api"]["nfrs"][0]["source"] == "domains/billing/api/argos-supervision.yaml:2"


def test_outil_mcp_declare() -> None:
    assert "extract_nfr_specs" in IMPLEMENTED_TOOLS
