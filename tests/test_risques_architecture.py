"""Risques d'architecture lus dans l'ensemble du dépôt, registre unique entre l'audit, le DAT et la synthèse."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from myarchitec.common.governance import compute_cat_verdict, is_unconfirmed_hint, partial_text
from myarchitec.common.labels import compliance_label
from myarchitec.common.models import AuditResults, HumanReview
from myarchitec.dat.generator import generate_dat
from myarchitec.repo_mcp.architecture_risks import architecture_signals
from myarchitec.repo_mcp.db_access import is_sample_path
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.dossier_front import top_risks

POM = """<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>shop</artifactId><version>1</version>
<dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>"""
CONTROLLER = """package com.acme;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/orders")
public class OrderController {
  @GetMapping
  public String all() { return ""; }
  %s
  @PostMapping
  public String create(@RequestBody String body) { %s return body; }
}
"""
JAVA = "src/main/java/com/acme/"
GATEWAY = """spring:
  cloud:
    gateway:
      default-filters:
        - name: Retry
          args:
            retries: 1
            methods: %s
      routes:
        - id: orders
          uri: lb://orders
"""


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _java(extra: dict[str, str] | None = None, annotation: str = "", body: str = "") -> dict[str, str]:
    return {"pom.xml": POM, JAVA + "OrderController.java": CONTROLLER % (annotation, body), **(extra or {})}


def _rules(root: Path) -> dict[str, dict]:
    return {s["rule_id"]: s for s in architecture_signals(root)}


def test_une_ecriture_sans_controle_est_signalee_avec_sa_ligne(tmp_path: Path) -> None:
    found = _rules(_write(tmp_path, _java()))
    assert list(found) == ["ARCH-001"]
    assert [m["line"] for m in found["ARCH-001"]["matches"]] == [9] and "POST /orders" in found["ARCH-001"]["observation"]


@pytest.mark.parametrize("files", [
    _java(annotation='@PreAuthorize("hasRole(\'ADMIN\')")'),
    _java(body='if (SecurityContextHolder.getContext().getAuthentication() == null) throw new RuntimeException();'),
    _java({JAVA + "Security.java": "class Security { SecurityFilterChain chain(HttpSecurity http) { return http.build(); } }"}),
    _java({JAVA + "KeyFilter.java": "public class KeyFilter extends OncePerRequestFilter { }"}),
], ids=["annotation", "corps", "filtre Spring", "filtre maison"])
def test_un_controle_possible_fait_taire_la_regle(tmp_path: Path, files: dict[str, str]) -> None:
    assert "ARCH-001" not in _rules(_write(tmp_path, files))


def test_la_documentation_qui_dit_sans_authentification_est_la_premiere_preuve(tmp_path: Path) -> None:
    root = _write(tmp_path, _java({"SECURITY.md": "# Security\n\nThe server ships with no authentication.\n"}))
    found = _rules(root)
    assert "ARCH-001" not in found and found["ARCH-002"]["matches"][0] == {"path": "SECURITY.md", "line": 3}


@pytest.mark.parametrize(("methods", "told"), [("POST", True), ("GET, PUT, POST", True), ("GET", False)])
def test_une_passerelle_qui_rejoue_les_ecritures(tmp_path: Path, methods: str, told: bool) -> None:
    assert ("ARCH-003" in _rules(_write(tmp_path, {"src/main/resources/application.yml": GATEWAY % methods}))) is told


@pytest.mark.parametrize(("code", "told"), [
    ("http.AddStandardResilienceHandler();", True), ("// http.AddStandardResilienceHandler();", False),
    ("http.AddStandardResilienceHandler(o => o.Retry.DisableForUnsafeHttpMethods());", False)])
def test_un_client_dotnet_qui_rejoue_les_ecritures(tmp_path: Path, code: str, told: bool) -> None:
    assert ("ARCH-004" in _rules(_write(tmp_path, {"src/Defaults/Extensions.cs": f"class X {{ void A() {{\n {code}\n }} }}"}))) is told


def test_une_base_partagee_et_une_migration_au_demarrage(tmp_path: Path) -> None:
    web = '<Project Sdk="Microsoft.NET.Sdk.Web"><PropertyGroup><TargetFramework>net10.0</TargetFramework></PropertyGroup></Project>'
    host = web.replace("Microsoft.NET.Sdk.Web", "Aspire.AppHost.Sdk/13.0.0").replace("</Project>", (
        '<ItemGroup><ProjectReference Include="../Orders.API/Orders.API.csproj" /><ProjectReference Include="../Worker/Worker.csproj" /></ItemGroup></Project>'))
    root = _write(tmp_path, {
        "Shop.slnx": '<Solution><Project Path="src/AppHost/AppHost.csproj" /><Project Path="src/Orders.API/Orders.API.csproj" /><Project Path="src/Worker/Worker.csproj" /></Solution>',
        "src/AppHost/AppHost.csproj": host, "src/Orders.API/Orders.API.csproj": web, "src/Worker/Worker.csproj": web,
        "src/AppHost/Program.cs": 'var builder = DistributedApplication.CreateBuilder(args);\nvar db = builder.AddPostgres("pg").AddDatabase("ordersdb");\n'
                                  'builder.AddProject<Projects.Orders_API>("orders").WithReference(db);\nbuilder.AddProject<Projects.Worker>("worker").WithReference(db);\n',
        "src/Orders.API/Program.cs": "var app = builder.Build();\napp.Services.GetRequiredService<Ctx>().Database.Migrate();\n",
        "src/Worker/Program.cs": "var app = builder.Build();\nif (app.Environment.IsDevelopment())\n{\n    ctx.Database.Migrate();\n}\n"})
    found = _rules(root)
    assert "ordersdb" in found["ARCH-005"]["observation"] and "Worker" in found["ARCH-005"]["observation"]
    assert found["ARCH-006"]["matches"] == [{"path": "src/Orders.API/Program.cs", "line": 2}]


@pytest.fixture(scope="module")
def audited(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = tmp_path_factory.mktemp("shop")
    _write(root, _java({"README.md": "Run with `password=Zk81mQpt77`\n", "charts/shop/ci/values.yaml": 'mysql:\n  password: "Zk81mQpt77"\n'}))
    out = tmp_path_factory.mktemp("out")
    bootstrap_audit_workspace(root, out, render_png=False, profiles="auto")
    return root, out


def test_un_secret_d_exemple_reste_signale_sans_etre_eleve(audited: tuple[Path, Path]) -> None:
    audit = json.loads((audited[1] / "audit-results.json").read_text(encoding="utf-8"))
    secret = next(f for f in audit["findings"] if "SEC-001" in f["acceptance_criteria"])
    assert secret["severity"] == "medium"
    assert is_sample_path("charts/shop/ci/values.yaml") and is_sample_path(".env.example")
    assert not any(map(is_sample_path, ("ci/deploy.yml", ".github/workflows/deploy.yml", "src/appsettings.json", "charts/shop/values.yaml")))


def test_un_risque_n_est_pas_plus_grave_que_ses_constats(audited: tuple[Path, Path]) -> None:
    audit = json.loads((audited[1] / "audit-results.json").read_text(encoding="utf-8"))
    rank = ["low", "medium", "high", "critical"].index
    severity = {f["finding_id"]: f["severity"] for f in audit["findings"]}
    assert audit["risks"]
    for r in audit["risks"]:
        assert rank(r["level"]) <= max(rank(severity[i]) for i in r["related_findings"]), r["risk_id"]


def test_le_dat_et_la_synthese_reprennent_le_registre_de_l_audit(audited: tuple[Path, Path], tmp_path: Path) -> None:
    root, out = audited
    audit = json.loads((out / "audit-results.json").read_text(encoding="utf-8"))
    generate_dat(root, tmp_path / "dat", formats=("md", "json"), audit_results_path=out / "audit-results.json")
    model = json.loads((tmp_path / "dat" / "dat-knowledge.json").read_text(encoding="utf-8"))
    assert [(r["risk_id"], r["criticality"]) for r in model["risks"]] == [(r["risk_id"], r["level"]) for r in audit["risks"]]
    assert not [d for d in model["divergences"] if d["category"] == "security_gap"]
    assert "| `R-INTRUSION` | Intrusion | élevée |" in (tmp_path / "dat" / "dat.md").read_text(encoding="utf-8")
    first = top_risks(audit, {}, {})[0][0]
    assert first["risk_id"] == "R-INTRUSION" and "OrderController.java:9" in first["evidence"]


def test_le_dat_seul_garde_le_risque_de_secret(audited: tuple[Path, Path], tmp_path: Path) -> None:
    generate_dat(audited[0], tmp_path / "dat", formats=("json",))
    risks = json.loads((tmp_path / "dat" / "dat-knowledge.json").read_text(encoding="utf-8"))["risks"]
    assert [(r["risk_id"], r["criticality"]) for r in risks] == [("R-SECRETS", "medium")]


def test_un_indice_non_confirme_n_est_pas_dit_partiellement_conforme(audited: tuple[Path, Path]) -> None:
    matrix = AuditResults.model_validate_json((audited[1] / "audit-results.json").read_text(encoding="utf-8")).compliance_matrix
    entry = next(e for e in matrix if e.req_id == "STD-020")
    assert entry.status == "partially_compliant" and is_unconfirmed_hint(entry) and compliance_label(entry) == "INDICE À VÉRIFIER"
    read = entry.model_copy(update={"human_review": HumanReview(status="validated", reviewer="Ana")})
    assert compliance_label(read) == "PARTIELLEMENT CONFORME"
    assert partial_text([entry, read]) == "1 avec un indice à vérifier, 1 partiellement conforme(s)"
    # Le libellé change, pas le verdict.
    assert compute_cat_verdict([entry]).verdict == compute_cat_verdict([read]).verdict
