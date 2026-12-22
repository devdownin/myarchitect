"""Tests Phase 5 : system_landscape multi-dépôts, AST/call_graph Python & TypeScript, Backstage TechDocs & packs sectoriels."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess

import yaml

from myarchitec.cli import main as cli_main
from myarchitec.common.kex_integration import KEX_SKILL_MAX_CHARS, _parse_flat_frontmatter
from myarchitec.repo_mcp.ast_analyzer import analyze_code_ast
from myarchitec.repo_mcp.commit_impact import analyze_commit_impact
from myarchitec.repo_mcp.server import create_server as create_repo_server
from myarchitec.repo_mcp.system_landscape import extract_system_landscape
from myarchitec.report_mcp.requirements import load_requirements_catalog
from myarchitec.report_mcp.spec_exporters import export_backstage_techdocs


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _payload(res: object) -> dict:
    sc = getattr(res, "structuredContent", None)
    if isinstance(sc, dict):
        return sc
    return json.loads(res.content[0].text)  # type: ignore[attr-defined]


def test_system_landscape_multi_repo_detects_http_kafka_shared_db_and_backstage(tmp_path: Path, capsys) -> None:
    ws = tmp_path / "workspace"
    svc_orders = ws / "orders-svc"
    svc_billing = ws / "billing-svc"
    svc_notif = ws / "notif-svc"
    for d in (svc_orders, svc_billing, svc_notif):
        d.mkdir(parents=True)

    # orders-svc : appelle billing-svc via Feign, publie sur Kafka, partage la BDD core_db
    (svc_orders / "pom.xml").write_text("<project><artifactId>orders-svc</artifactId></project>\n", encoding="utf-8")
    (svc_orders / "catalog-info.yaml").write_text(
        "apiVersion: backstage.io/v1alpha1\nkind: Component\nmetadata:\n  name: orders-svc\n"
        "spec:\n  system: commerce\n  owner: team-orders\n  dependsOn:\n    - component:default/notif-svc\n",
        encoding="utf-8",
    )
    (svc_orders / "OrderClient.java").write_text(
        '@FeignClient(name = "billing-svc")\npublic interface OrderClient {}\n'
        '// kafkaTemplate.send("orders.created", payload);\n',
        encoding="utf-8",
    )
    (svc_orders / "application.yml").write_text(
        "spring:\n  datasource:\n    url: jdbc:postgresql://db-host:5432/core_db\n",
        encoding="utf-8",
    )

    # billing-svc : partage la même BDD core_db
    (svc_billing / "pom.xml").write_text("<project><artifactId>billing-svc</artifactId></project>\n", encoding="utf-8")
    (svc_billing / "catalog-info.yaml").write_text(
        "apiVersion: backstage.io/v1alpha1\nkind: Component\nmetadata:\n  name: billing-svc\n"
        "spec:\n  system: commerce\n  owner: team-billing\n",
        encoding="utf-8",
    )
    (svc_billing / "application.yml").write_text(
        "spring:\n  datasource:\n    url: jdbc:postgresql://db-host:5432/core_db\n",
        encoding="utf-8",
    )

    # notif-svc
    (svc_notif / "pom.xml").write_text("<project><artifactId>notif-svc</artifactId></project>\n", encoding="utf-8")
    (svc_notif / "catalog-info.yaml").write_text(
        "apiVersion: backstage.io/v1alpha1\nkind: Component\nmetadata:\n  name: notif-svc\n"
        "spec:\n  system: commerce\n  owner: team-notif\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "landscape-out"
    res = extract_system_landscape([ws], output_dir=out_dir)
    assert res["summary"]["applications_count"] == 3
    assert res["summary"]["shared_datastores_count"] >= 1
    assert any(f["code"] == "SL-SHARED-DB" for f in res["findings"])
    assert any(f["code"] == "SL-UNDECLARED-DEP" for f in res["findings"])
    assert any(e["kind"] == "http" and e["source"] == "orders-svc" and e["target"] == "billing-svc" for e in res["edges"])
    assert any(e["kind"] == "backstage_depends_on" and e["target"] == "notif-svc" for e in res["edges"])
    assert (out_dir / "system-landscape.json").is_file()
    assert (out_dir / "system-landscape.md").is_file()
    assert (out_dir / "system-landscape.mmd").is_file()

    # CLI system-landscape
    rc = cli_main(["system-landscape", str(ws), "--json"])
    assert rc == 0
    cli_data = json.loads(capsys.readouterr().out)
    assert cli_data["summary"]["applications_count"] == 3

    # MCP repo_mcp system_landscape
    srv = create_repo_server()
    mcp_res = _payload(asyncio.run(srv.call_tool("system_landscape", {"sources": [str(ws)], "summary_only": True})))
    assert mcp_res["summary_only"] is True
    assert mcp_res["summary"]["applications_count"] == 3


def test_python_and_typescript_ast_and_commit_impact(tmp_path: Path) -> None:
    repo = tmp_path / "polyglot-app"
    repo.mkdir()
    (repo / "pricing.py").write_text(
        "def compute_total(qty: int, price: float) -> float:\n"
        "    try:\n"
        "        return qty * price\n"
        "    except:\n"
        "        pass\n"
        "    return 0.0\n",
        encoding="utf-8",
    )
    (repo / "api.py").write_text(
        "from pricing import compute_total\n"
        "def create_order(qty: int) -> float:\n"
        "    return compute_total(qty, 10.0)\n",
        encoding="utf-8",
    )
    (repo / "calc.ts").write_text(
        "export function calcTax(amount: number): number {\n"
        "  try {\n"
        "    return amount * 0.2;\n"
        "  } catch (e) {}\n"
        "  return 0;\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "checkout.ts").write_text(
        "import { calcTax } from './calc';\n"
        "export function checkout(total: number): number {\n"
        "  return total + calcTax(total);\n"
        "}\n",
        encoding="utf-8",
    )

    _git(repo, "init")
    _git(repo, "config", "user.email", "test@myarchitec.local")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v1")
    base_sha = _git(repo, "rev-parse", "HEAD")

    # 1. AST Python + TypeScript
    ast_res = analyze_code_ast(repo)
    assert ast_res["files_analyzed"] == 4
    rule_ids = {iss["rule_id"] for iss in ast_res["issues"]}
    assert "AST-PY-004" in rule_ids  # except: pass
    assert "AST-PY-005" in rule_ids  # bare except
    assert "AST-TS-004" in rule_ids  # empty catch {}

    # 2. Commit impact Python + TypeScript
    (repo / "pricing.py").write_text(
        "def compute_total(qty: int, price: float) -> float:\n"
        "    return qty * price * 1.1\n",
        encoding="utf-8",
    )
    (repo / "calc.ts").write_text(
        "export function calcTax(amount: number): number {\n"
        "  return amount * 0.21;\n"
        "}\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v2: update pricing and tax")

    imp = analyze_commit_impact(repo, base=base_sha)
    changed_syms = {s["symbol"] for s in imp["changed_symbols"]}
    assert "pricing#compute_total" in changed_syms
    assert "calc#calcTax" in changed_syms
    impacted_syms = {i["symbol"] for c in imp["components"] for i in c["impacted"]}
    assert "api#create_order" in impacted_syms
    assert "checkout#checkout" in impacted_syms


def test_backstage_techdocs_and_sectoral_packs_and_skill(tmp_path: Path) -> None:
    dossier = tmp_path / "dossier"
    (dossier / "specs").mkdir(parents=True)
    (dossier / "specs" / "01-project-overview.md").write_text("# 01 — Overview\nProjet démo.\n", encoding="utf-8")
    (dossier / "architecture-overview.md").write_text("# Audit\nSynthèse.\n", encoding="utf-8")

    td = export_backstage_techdocs(dossier, project_name="Orders")
    mkdocs = yaml.safe_load(Path(td["mkdocs_path"]).read_text(encoding="utf-8"))
    assert "techdocs-core" in mkdocs["plugins"]
    assert (Path(td["path"]) / "docs" / "index.md").is_file()
    assert "01-project-overview.md" in td["docs"]

    # Packs sectoriels banking-dora & healthcare-hds
    dora = load_requirements_catalog(profiles=["banking-dora"])
    assert dora["count"] == 4
    assert {r["id"] for r in dora["catalog"]["requirements"]} == {"DORA-001", "DORA-002", "DORA-003", "DORA-004"}

    hds = load_requirements_catalog(profiles=["healthcare-hds"])
    assert hds["count"] == 4
    assert {r["id"] for r in hds["catalog"]["requirements"]} == {"HDS-001", "HDS-002", "HDS-003", "HDS-004"}

    # Skill multi-repository-mapping
    skill_md = (Path(__file__).resolve().parents[1] / "skills" / "multi-repository-mapping" / "SKILL.md").read_text(encoding="utf-8")
    assert len(skill_md.strip()) <= KEX_SKILL_MAX_CHARS
    fm = _parse_flat_frontmatter(skill_md)
    assert fm["name"] == "multi-repository-mapping"


def test_cli_spec_export_calm_techdocs_and_project_name_inference(tmp_path: Path, capsys) -> None:
    import json
    import subprocess
    from myarchitec.cli import main as cli_main
    from myarchitec.common.workspace import infer_project_name, resolve_source
    from myarchitec.dat.knowledge_builder import build_architecture_knowledge

    # 1. Dépôt Git local nommé 'repo' avec remote origin SpectraLLM
    repo = tmp_path / "repo"
    (repo / "backend").mkdir(parents=True)
    (repo / "frontend").mkdir(parents=True)
    (repo / "backend" / "pom.xml").write_text("<project><artifactId>backend</artifactId></project>\n", encoding="utf-8")
    (repo / "frontend" / "package.json").write_text('{"name":"frontend"}\n', encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@test.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/devdownin/SpectraLLM.git"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    desc = resolve_source(repo)
    assert infer_project_name(desc) == "SpectraLLM"

    # 2. Auto-DAT ne retourne plus 'src' (nom interne IsolatedWorkspace)
    akm = build_architecture_knowledge(repo)
    assert akm.component_id == "SpectraLLM"

    # 3. CLI spec-export --formats calm,techdocs génère réellement calm.json et techdocs/mkdocs.yml
    specs_dir = tmp_path / "specs"
    rc_disc = cli_main(["spec-discover", str(repo), "--out", str(specs_dir)])
    assert rc_disc == 0
    _ = capsys.readouterr()

    rc_exp = cli_main(["spec-export", str(specs_dir), "--formats", "calm,techdocs", "--json"])
    assert rc_exp == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["project_name"] == "SpectraLLM"
    assert payload["formats"] == ["calm", "techdocs"]
    assert (specs_dir / "calm.json").is_file()
    assert (specs_dir / "techdocs" / "mkdocs.yml").is_file()
