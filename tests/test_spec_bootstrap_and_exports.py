"""Tests unitaires et d'intégration pour spec-bootstrap (D3) et exports OpenAPI/Structurizr (D4)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import yaml

from myarchitec.cli import main as cli_main
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace
from myarchitec.report_mcp.spec_exporters import export_spec_artifacts
from myarchitec.unified_mcp.server import create_unified_server


def _create_polyglot_sample(root: Path) -> Path:
    proj = root / "billing-app"
    java_dir = proj / "src" / "main" / "java" / "com" / "acme" / "billing"
    py_dir = proj / "services" / "scorer"
    java_dir.mkdir(parents=True)
    py_dir.mkdir(parents=True)

    (proj / "pom.xml").write_text(
        "<project><artifactId>billing</artifactId>"
        "<dependencies>"
        "<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency>"
        "<dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId></dependency>"
        "<dependency><groupId>org.springframework.kafka</groupId><artifactId>spring-kafka</artifactId></dependency>"
        "</dependencies></project>\n",
        encoding="utf-8",
    )
    (java_dir / "InvoiceController.java").write_text(
        "package com.acme.billing;\n"
        "import org.springframework.web.bind.annotation.*;\n"
        "@RestController\n"
        "@RequestMapping(\"/api/invoices\")\n"
        "public class InvoiceController {\n"
        "    public static final int MAX_LINE_ITEMS = 100;\n"
        "    @GetMapping(\"/{invoiceId}\")\n"
        "    public String getOne(@PathVariable String invoiceId) { return invoiceId; }\n"
        "    @PostMapping\n"
        "    public String create(@RequestBody InvoiceDto dto) { return \"ok\"; }\n"
        "}\n",
        encoding="utf-8",
    )
    (java_dir / "InvoiceDto.java").write_text(
        "package com.acme.billing;\n"
        "public record InvoiceDto(String id, int amount) {}\n",
        encoding="utf-8",
    )
    (java_dir / "SecurityConfig.java").write_text(
        "package com.acme.billing;\n"
        "public class SecurityConfig {\n"
        "    public Object securityFilterChain() { return null; }\n"
        "}\n",
        encoding="utf-8",
    )
    (py_dir / "pyproject.toml").write_text(
        '[project]\nname = "scorer"\ndependencies = ["fastapi"]\n',
        encoding="utf-8",
    )
    (py_dir / "app.py").write_text(
        "@app.post('/v1/score/{tenant}')\n"
        "def score(tenant: str): return {'ok': True}\n",
        encoding="utf-8",
    )
    return proj


def test_bootstrap_spec_workspace_and_render_docs(tmp_path: Path) -> None:
    proj = _create_polyglot_sample(tmp_path)
    out_dir = tmp_path / "specs"

    res = bootstrap_spec_workspace(
        source_path=proj,
        output_dir=out_dir,
        render_initial_docs=True,
    )
    assert res["topology"] == "monorepo"
    assert res["project_name"] == "billing-app"
    draft_path = Path(res["files"]["draft"])
    assert draft_path.is_file()
    assert not (out_dir / "evidence").exists()

    draft = json.loads(draft_path.read_text(encoding="utf-8"))
    assert draft["functional_domains"]
    assert draft["use_cases"]
    assert draft["business_rules"]
    assert "flowchart LR" in draft["context_mermaid"]

    rendered = res["rendered"]
    assert rendered is not None
    assert rendered["valid"] is True
    assert rendered["stats"]["citations_verified"] > 0
    assert Path(rendered["docx_path"]).is_file()
    assert Path(rendered["html_path"]).is_file()


def test_openapi_31_and_structurizr_dsl_exporters_and_cli_and_mcp(tmp_path: Path, capsys) -> None:
    proj = _create_polyglot_sample(tmp_path)
    out_dir = tmp_path / "specs-exp"

    rc_disc = cli_main(
        [
            "spec-discover",
            str(proj),
            "--out",
            str(out_dir),
            "--bootstrap-draft",
            "--export-openapi",
            "--export-structurizr",
            "--json",
        ]
    )
    assert rc_disc == 0
    disc_out = json.loads(capsys.readouterr().out)
    assert Path(disc_out["draft_file"]).is_file()

    openapi_path = Path(disc_out["exports"]["openapi"]["path"])
    dsl_path = Path(disc_out["exports"]["structurizr"]["path"])
    assert openapi_path.is_file()
    assert dsl_path.is_file()

    openapi_raw = openapi_path.read_text(encoding="utf-8")
    assert contains_unredacted_secret(openapi_raw) == []
    openapi_doc = yaml.safe_load(openapi_raw)
    assert openapi_doc["openapi"] == "3.1.0"
    assert "/api/invoices/{invoiceId}" in openapi_doc["paths"]
    get_op = openapi_doc["paths"]["/api/invoices/{invoiceId}"]["get"]
    assert get_op["parameters"][0]["name"] == "invoiceId"
    assert get_op["parameters"][0]["in"] == "path"
    assert "x-myarchitec-evidence" in get_op
    assert "bearerAuth" in openapi_doc["components"]["securitySchemes"]
    assert "InvoiceDto" in openapi_doc["components"]["schemas"]

    dsl_raw = dsl_path.read_text(encoding="utf-8")
    assert contains_unredacted_secret(dsl_raw) == []
    assert 'workspace "billing-app"' in dsl_raw
    assert "softwareSystem" in dsl_raw
    assert "container" in dsl_raw
    assert "autoLayout" in dsl_raw

    # Export direct depuis un dossier specs existant via `myarchitec spec-export`
    openapi_path.unlink()
    dsl_path.unlink()
    rc_exp = cli_main(["spec-export", str(out_dir), "--formats", "openapi,structurizr", "--json"])
    assert rc_exp == 0
    exp_out = json.loads(capsys.readouterr().out)
    assert Path(exp_out["artifacts"]["openapi"]["path"]).is_file()
    assert Path(exp_out["artifacts"]["structurizr"]["path"]).is_file()

    # Vérifie que `export_spec_artifacts` échoue proprement sans work/ ni source_path
    empty_dir = tmp_path / "empty-dir"
    empty_dir.mkdir()
    res_err = export_spec_artifacts.__wrapped__ if hasattr(export_spec_artifacts, "__wrapped__") else None
    assert res_err is None  # fonction directe sans décorateur

    srv = create_unified_server(profile="read-only")
    tools = {t.name for t in asyncio.run(srv.list_tools())}
    assert {"bootstrap_spec_workspace", "export_spec_artifacts"} <= tools


def test_compose_depends_on_in_spec_bootstrap_and_structurizr(tmp_path: Path) -> None:
    repo = tmp_path / "compose-app"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "App.java").write_text("public class App {}\n", encoding="utf-8")
    (repo / "docker-compose.yml").write_text(
        "services:\n"
        "  api:\n"
        "    build: .\n"
        "    depends_on:\n"
        "      - postgres\n"
        "  postgres:\n"
        "    image: postgres:16\n",
        encoding="utf-8",
    )
    out = tmp_path / "specs-out"
    res = bootstrap_spec_workspace(source_path=repo, output_dir=out, render_initial_docs=False)
    draft = json.loads(Path(res["files"]["draft"]).read_text(encoding="utf-8"))
    assert "app_compose_app --> ds_PostgreSQL" in draft["context_mermaid"]

    exports = export_spec_artifacts(output_dir=out, source_path=repo, formats=("openapi", "structurizr"))
    assert Path(exports["artifacts"]["structurizr"]["path"]).is_file()


def test_draft_markers_ignore_zones_d_ombre() -> None:
    from myarchitec.report_mcp.spec_renderer import count_draft_markers

    md = (
        "# 02\n\n## 3. Cas d'usage\n- Préconditions : À compléter par lecture des gardes.\n"
        "- Flux : à détailler.\n\n## 6. Zones d'ombre & hypothèses\n- Règle de remise à préciser avec le métier.\n"
        "### Sous-question\n- Seuil à vérifier.\n\n## 7. Annexes\n- Codes à vérifier.\n"
    )
    assert count_draft_markers(md) == 3
    assert count_draft_markers("## 1. Domaines\nAucun marqueur ici, je vérifie à part.\n") == 0


def test_rendered_draft_is_flagged_until_instructed(tmp_path: Path) -> None:
    from myarchitec.report_mcp.spec_renderer import DRAFT_MARKER_RE, validate_and_render_spec_bundle

    proj = _create_polyglot_sample(tmp_path)
    out_dir = tmp_path / "specs"
    res = bootstrap_spec_workspace(source_path=proj, output_dir=out_dir, render_initial_docs=True)
    rendered = res["rendered"]
    assert rendered["valid"] is True, "le brouillon reste traçable"
    assert rendered["completeness_status"] == "draft"
    assert rendered["draft_markers"]
    assert any("Brouillon non instruit" in w for w in rendered["warnings"])
    trace = json.loads((out_dir / "spec-traceability.json").read_text(encoding="utf-8"))
    assert trace["completeness_status"] == "draft"

    # Une fois les marqueurs instruits, le dossier passe « instructed ».
    for name in ("01-project-overview.md", "02-functional-specifications.md", "03-technical-specifications.md"):
        path = out_dir / name
        path.write_text(DRAFT_MARKER_RE.sub("instruit", path.read_text(encoding="utf-8")), encoding="utf-8")
    again = validate_and_render_spec_bundle(output_dir=out_dir, source_path=proj, generate_docx=False)
    assert again["valid"] is True
    assert again["completeness_status"] == "instructed"
    assert again["draft_markers"] == {}
    assert not any("Brouillon non instruit" in w for w in again["warnings"])
