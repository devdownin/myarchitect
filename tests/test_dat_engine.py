"""Tests complets du moteur Argos Architect Auto-DAT Engine (Lots 1, 2 et 3)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess

import pytest
import yaml

from myarchitec.cli import main as cli_main
from myarchitec.common.errors import AuditError
from myarchitec.dat import (
    CompletenessStatus,
    FactQualification,
    MappingStatus,
    OctopusReadOnlyClient,
    TemplateRenderError,
    build_architecture_knowledge,
    build_c4_diagrams,
    build_deployment_snapshot_from_raw,
    compare_dat_snapshots,
    generate_dat,
    manage_mapping_record,
    reconcile_knowledge,
    regenerate_dat_from_snapshot,
    render_dat_template,
    validate_mermaid_diagram,
)
from myarchitec.report_mcp.server import create_server as create_report_server


def _init_sample_git_repo(tmp_path: Path, *, with_catalog: bool = True, with_nfr: bool = True) -> tuple[Path, str]:
    repo = tmp_path / "order-service"
    (repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (repo / "docs" / "adr").mkdir(parents=True)
    (repo / "pom.xml").write_text(
        "<project><artifactId>order-service</artifactId>"
        "<dependencies>"
        "<dependency><artifactId>spring-boot-starter-oauth2-resource-server</artifactId></dependency>"
        "<dependency><artifactId>postgresql</artifactId></dependency>"
        "<dependency><artifactId>spring-kafka</artifactId></dependency>"
        "</dependencies></project>\n",
        encoding="utf-8",
    )
    (repo / "src" / "main" / "java" / "com" / "acme" / "OrderController.java").write_text(
        "package com.acme;\npublic class OrderController {}\n",
        encoding="utf-8",
    )
    (repo / "docs" / "adr" / "001-use-postgres.md").write_text(
        "# Utiliser PostgreSQL comme base transactionnelle\nDécision validée en CAT.\n",
        encoding="utf-8",
    )
    (repo / "docs" / "adr" / "002-async-events.md").write_text(
        "# Proposition : bus Kafka asynchrone\nStatus: Proposed\n",
        encoding="utf-8",
    )
    if with_catalog:
        (repo / "catalog-info.yaml").write_text(
            "apiVersion: backstage.io/v1alpha1\n"
            "kind: Component\n"
            "metadata:\n"
            "  name: order-service\n"
            "spec:\n"
            "  system: commerce\n"
            "  owner: team-orders\n",
            encoding="utf-8",
        )
    if with_nfr:
        (repo / "argos-supervision.yaml").write_text(
            "nfrs:\n"
            "  - id: NFR-LAT-001\n"
            "    name: Latence P95 API commandes\n"
            "    type: application\n"
            "    scope: component\n"
            "    metric: http_server_requests_p95\n"
            "    aggregation: p95\n"
            "    comparator: lte\n"
            "    threshold: 250\n"
            "    unit: ms\n"
            "    criticality: high\n",
            encoding="utf-8",
        )

    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, stdin=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=repo, check=True, stdin=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=repo, check=True, stdin=subprocess.DEVNULL)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=repo, check=True, stdin=subprocess.DEVNULL)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, stdin=subprocess.DEVNULL)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True, stdin=subprocess.DEVNULL)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    return repo, sha


# ---------------------------------------------------------------------------
# Lot 1 — Fiabilisation (P0) : Template Handlebars, YAML typé, C4, Strict mode
# ---------------------------------------------------------------------------


def test_template_engine_grammar_empty_collections_errors_and_secrets() -> None:
    tpl = (
        "{{!-- commentaire ignore --}}"
        "Title={{title}}|"
        "{{#if enabled}}ON{{else}}OFF{{/if}}|"
        "{{#each items}}[{{@index}}:{{name}}/{{../owner}}]{{else}}EMPTY{{/each}}|"
        "{{#unless missing}}NO_MISSING{{/unless}}"
    )
    out = render_dat_template(
        tpl,
        {
            "title": "DAT",
            "enabled": True,
            "owner": "arch",
            "items": [{"name": "api"}, {"name": "worker"}],
            "missing": None,
        },
    )
    assert out == "Title=DAT|ON|[0:api/arch][1:worker/arch]|NO_MISSING"

    # Collection vide -> branche {{else}} et jamais "None"
    out_empty = render_dat_template(tpl, {"title": None, "enabled": False, "items": []})
    assert out_empty == "Title=|OFF|EMPTY|NO_MISSING"
    assert "None" not in out_empty

    # Syntaxe mixte #IF / #EACH rejetée
    with pytest.raises(TemplateRenderError):
        render_dat_template("#IF enabled\nOK\n#ENDIF", {"enabled": True})

    # Fermeture croisée rejetée
    with pytest.raises(TemplateRenderError):
        render_dat_template("{{#if a}}{{#each b}}{{/if}}{{/each}}", {"a": True, "b": [1]})

    # Bloc non fermé rejeté
    with pytest.raises(TemplateRenderError):
        render_dat_template("{{#if a}}unclosed", {"a": True})

    # Secret non masqué bloqué dans le rendu
    fake_ghp = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    with pytest.raises(TemplateRenderError):
        render_dat_template("token={{tok}}", {"tok": fake_ghp})


def test_c4_builder_rules_oidc_legend_unique_ids_and_validation() -> None:
    diagrams = build_c4_diagrams(
        component_id="order-service",
        component_name="Order Service",
        system_name="Commerce",
        identity_declared=True,
        containers=[
            {"name": "order-api", "technology": "Spring Boot", "status": "DECLARED"},
            {"name": "order-api", "technology": "Duplicate name test", "status": "INFERRED"},
        ],
        datastores=["PostgreSQL"],
        brokers=["Apache Kafka"],
        external_systems=[("Payment API", "HTTPS", "DECLARED")],
        has_oidc_or_ingress=True,
        modules_for_components=["api", "domain", "infra"],
    )
    by_level = {d.level: d for d in diagrams}
    assert set(by_level) == {"context", "container", "component"}

    # Règle OIDC/Ingress : acteurs métier marqués TO_CONFIRM, passerelle technique séparée
    ctx = by_level["context"]
    assert ctx.syntax_valid is True, ctx.syntax_errors
    assert "Acteurs métier (à confirmer)" in ctx.mermaid_code
    assert "Passerelle Ingress / IdP OIDC" in ctx.mermaid_code
    assert "sg_legend" in ctx.mermaid_code
    assert "-.->" in ctx.mermaid_code and "-->" in ctx.mermaid_code

    # Unicité IDs vérifiée même en cas de doublons de noms
    assert by_level["container"].syntax_valid is True
    assert by_level["component"].syntax_valid is True

    # C4 Component omis proprement si < 2 modules
    small = build_c4_diagrams(
        component_id="tiny",
        component_name="Tiny",
        system_name=None,
        identity_declared=False,
        containers=[],
        datastores=[],
        brokers=[],
        external_systems=[],
        has_oidc_or_ingress=False,
        modules_for_components=["single"],
    )
    comp_small = next(d for d in small if d.level == "component")
    assert comp_small.omitted_reason is not None and comp_small.mermaid_code == ""

    # Validateur détecte un diagramme cassé
    bad_errs = validate_mermaid_diagram("flowchart LR\n    subgraph sg1\n    a --> b")
    assert bad_errs


# ---------------------------------------------------------------------------
# Lot 2 — Enrichissement (P1) : Mapping validé, Octopus lecture seule, Sécurité, DEX
# ---------------------------------------------------------------------------


def test_deployment_mapping_workflow_and_octopus_snapshot_rules(tmp_path: Path) -> None:
    map_file = tmp_path / "mappings.yml"
    p_res = manage_mapping_record(
        mapping_file=map_file,
        action="propose",
        component_id="order-service",
        instance_url="https://octopus.corp.local",
        space_id="Spaces-1",
        project_id="Projects-42",
        actor="alice",
        notes="Proposition initiale",
    )
    assert p_res["mapping"]["status"] == MappingStatus.PROPOSED.value
    assert len(p_res["mapping"]["history"]) == 1

    v_res = manage_mapping_record(
        mapping_file=map_file,
        action="validate",
        component_id="order-service",
        project_id="Projects-42",
        actor="bob-architect",
        notes="Confirmé avec l'équipe Ops",
    )
    assert v_res["mapping"]["status"] == MappingStatus.VALIDATED.value
    assert v_res["mapping"]["validated_by"] == "bob-architect"
    assert len(v_res["mapping"]["history"]) == 2

    # Une release créée (2.0.0) sans déploiement succeeded ne devient JAMAIS version active ;
    # Un retour de 1.3.0 -> 1.2.0 est détecté comme rollback ; les valeurs sensibles ne sont jamais stockées.
    fake_secret = "SuperSecretDbPassword#999!"
    snap = build_deployment_snapshot_from_raw(
        {
            "provider": "octopus",
            "instance_url": "https://octopus.corp.local",
            "space_id": "Spaces-1",
            "project_id": "Projects-42",
            "synced_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "period_days": 30,
            "releases": [
                {"Id": "Releases-1", "Version": "1.2.0", "ChannelId": "Default", "CommitSha": "aaaa1111"},
                {"Id": "Releases-2", "Version": "1.3.0", "ChannelId": "Default", "CommitSha": "bbbb2222"},
                {"Id": "Releases-3", "Version": "2.0.0", "ChannelId": "Default", "CommitSha": "cccc3333"},
            ],
            "deployments": [
                {
                    "Id": "Dep-1",
                    "ReleaseId": "Releases-2",
                    "EnvironmentName": "Production",
                    "State": "Success",
                    "CompletedTime": "2026-12-01T10:00:00Z",
                },
                {
                    "Id": "Dep-2",
                    "ReleaseId": "Releases-1",
                    "EnvironmentName": "Production",
                    "State": "Success",
                    "CompletedTime": "2026-12-02T10:00:00Z",
                },
                {
                    "Id": "Dep-3",
                    "ReleaseId": "Releases-3",
                    "EnvironmentName": "Production",
                    "State": "Failed",
                    "CompletedTime": "2026-12-03T10:00:00Z",
                },
            ],
            "variables": [
                {"Name": "DB_PASSWORD", "Value": fake_secret, "IsSensitive": True, "Scope": {"Environment": ["Production"]}},
                {"Name": "LOG_LEVEL", "Value": "INFO", "IsSensitive": False},
            ],
        }
    )
    prod = next(e for e in snap.environments if e.environment == "Production")
    assert prod.active_version == "1.2.0"  # 2.0.0 failed -> ne devient pas active
    assert prod.last_attempt_state == "failed"
    assert prod.rollback_detected is True
    assert snap.success_metrics.total_deployments == 3
    assert snap.success_metrics.succeeded_deployments == 2
    assert snap.success_metrics.failed_deployments == 1
    assert snap.success_metrics.success_rate_pct == pytest.approx(66.7, abs=0.1)
    assert fake_secret not in json.dumps(snap.model_dump(mode="json"))
    assert any(v.name == "DB_PASSWORD" and v.is_sensitive for v in snap.variable_refs)


def test_octopus_read_only_client_uses_get_only(monkeypatch: pytest.MonkeyPatch) -> None:
    methods: list[str] = []

    class _FakeResp:
        def __init__(self, payload: object) -> None:
            self._data = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._data

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            pass

    def _fake_urlopen(req, timeout: int = 10):  # noqa: ANN001
        methods.append(req.get_method())
        url = req.full_url
        if url.endswith("/environments/all"):
            return _FakeResp([{"Id": "Env-1", "Name": "Staging"}])
        if "/releases" in url:
            return _FakeResp({"Items": [{"Id": "Rel-1", "Version": "1.0.0", "CommitSha": "deadbeef"}]})
        if "/deployments" in url:
            return _FakeResp(
                {"Items": [{"Id": "Dep-1", "ReleaseId": "Rel-1", "EnvironmentId": "Env-1", "State": "Success"}]}
            )
        if "/variables/" in url:
            return _FakeResp({"Variables": [{"Name": "API_TOKEN", "Value": "secret-val", "IsSensitive": True}]})
        return _FakeResp({"Id": "Projects-1", "VariableSetId": "VarSet-1"})

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    client = OctopusReadOnlyClient("https://octopus.example.local", "API-DUMMY-KEY")
    snap = client.fetch_project_snapshot(space_id="Spaces-1", project_id="Projects-1")
    assert methods and all(m == "GET" for m in methods)
    assert snap.environments[0].active_version == "1.0.0"
    assert "secret-val" not in json.dumps(snap.model_dump(mode="json"))


# ---------------------------------------------------------------------------
# Lot 3 — Intelligence documentaire, Réconciliation, Comparaison, CLI & MCP
# ---------------------------------------------------------------------------


def test_full_dat_generation_reconciliation_reproducibility_compare_cli_and_mcp(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, git_sha = _init_sample_git_repo(tmp_path)
    map_file = tmp_path / "mappings.yml"
    manage_mapping_record(
        mapping_file=map_file,
        action="propose",
        component_id="order-service",
        instance_url="https://octopus.corp.local",
        space_id="Spaces-1",
        project_id="Projects-42",
        actor="alice",
    )
    manage_mapping_record(
        mapping_file=map_file,
        action="validate",
        component_id="order-service",
        project_id="Projects-42",
        actor="bob",
    )

    # Snapshot 1 : commit différent de Git + sync ancienne (> 7j) -> CONFLICT + STALE -> NEEDS_REVIEW
    stale_ts = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat().replace("+00:00", "Z")
    snap1_path = tmp_path / "octopus-snap1.json"
    snap1_path.write_text(
        json.dumps(
            {
                "provider": "octopus",
                "instance_url": "https://octopus.corp.local",
                "space_id": "Spaces-1",
                "project_id": "Projects-42",
                "synced_at": stale_ts,
                "releases": [{"Id": "Rel-1", "Version": "1.0.0", "CommitSha": "00000000dead"}],
                "deployments": [
                    {
                        "Id": "Dep-1",
                        "ReleaseId": "Rel-1",
                        "EnvironmentName": "Production",
                        "State": "Success",
                        "CompletedTime": stale_ts,
                    }
                ],
                "variables": [{"Name": "JWT_SIGNING_SECRET", "Value": "never-stored-value", "IsSensitive": True}],
            }
        ),
        encoding="utf-8",
    )

    out1 = tmp_path / "dat-v1"
    res1 = generate_dat(
        source_path=repo,
        output_dir=out1,
        mapping_file=map_file,
        octopus_snapshot_path=snap1_path,
        stale_after_days=7,
    )
    md_text = Path(res1["generated_files"]["md"]).read_text(encoding="utf-8")
    html_text = Path(res1["generated_files"]["html"]).read_text(encoding="utf-8")
    json_path1 = Path(res1["generated_files"]["json"])

    # YAML frontmatter valide et typé
    fm = re.match(r"^---\r?\n(.*?)\r?\n---", md_text, re.DOTALL)
    assert fm is not None
    parsed_meta = yaml.safe_load(fm.group(1))["generation_metadata"]
    assert parsed_meta["deployment"]["enabled"] is True
    assert parsed_meta["deployment"]["mapping_status"] == "VALIDATED"
    assert parsed_meta["git"]["commit_sha"] == git_sha

    # Zéro placeholder résiduel (hors hexagones Mermaid `{{"..."}}`), zéro secret, 12 sections arc42 + Annexe A présentes, HTML offline
    assert not re.search(r'\{\{(?!\s*")', md_text)
    assert "never-stored-value" not in md_text
    assert "## 12. Glossaire" in md_text
    assert "## Annexe A — Qualité et traçabilité de la génération" in md_text
    assert "https://cdn" not in html_text and "<script src=" not in html_text
    for expected_dat_ui in (
        "<svg ",
        'id="datSidebar"',
        'id="datSearch"',
        'id="datQualFilters"',
        'id="btnDatDark"',
        "@media print",
    ):
        assert expected_dat_ui in html_text
    assert res1["completeness"]["status"] == CompletenessStatus.NEEDS_REVIEW.value

    # Reproductibilité exacte depuis dat-knowledge.json
    out_repro = tmp_path / "dat-repro"
    res_repro = regenerate_dat_from_snapshot(json_path1, out_repro)
    assert Path(res_repro["generated_files"]["md"]).read_text(encoding="utf-8") == md_text

    # Snapshot 2 : commit aligné avec Git + sync fraîche -> conflit Git/Octopus et STALE résolus
    fresh_ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    snap2_path = tmp_path / "octopus-snap2.json"
    snap2_path.write_text(
        json.dumps(
            {
                "provider": "octopus",
                "instance_url": "https://octopus.corp.local",
                "space_id": "Spaces-1",
                "project_id": "Projects-42",
                "synced_at": fresh_ts,
                "releases": [{"Id": "Rel-2", "Version": "1.1.0", "CommitSha": git_sha}],
                "deployments": [
                    {
                        "Id": "Dep-2",
                        "ReleaseId": "Rel-2",
                        "EnvironmentName": "Production",
                        "State": "Success",
                        "CompletedTime": fresh_ts,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    out2 = tmp_path / "dat-v2"
    res2 = generate_dat(
        source_path=repo,
        output_dir=out2,
        mapping_file=map_file,
        octopus_snapshot_path=snap2_path,
    )
    diff = compare_dat_snapshots(json_path1, res2["generated_files"]["json"])
    assert diff["identical_knowledge"] is False
    assert diff["deployment_version_changes"] == [
        {"environment": "Production", "baseline_version": "1.0.0", "current_version": "1.1.0"}
    ]
    assert len(diff["resolved_divergences"]) >= 2

    # Tolérance panne : Octopus injoignable ne bloque pas la génération (section partielle signalée)
    import urllib.error

    def _fail_urlopen(*args: object, **kwargs: object) -> object:
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr("urllib.request.urlopen", _fail_urlopen)
    out_offline = tmp_path / "dat-offline"
    res_off = generate_dat(
        source_path=repo,
        output_dir=out_offline,
        mapping_file=map_file,
        octopus_url="http://127.0.0.1:1",
        octopus_space="Spaces-1",
        octopus_project="Projects-42",
        octopus_api_key="dummy-key",
    )
    assert Path(res_off["generated_files"]["md"]).is_file()
    assert res_off["warnings"]

    # Mode strict : bloque un fait DECLARED sans preuve
    model = build_architecture_knowledge(repo)
    model.facts[0].qualification = FactQualification.DECLARED
    model.facts[0].provenance.evidence_refs = []
    with pytest.raises(AuditError):
        reconcile_knowledge(model, strict_mode=True)

    # CLI `myarchitec dat` (generate + compare + mapping)
    rc_gen = cli_main(["dat", "generate", str(repo), "--out", str(tmp_path / "cli-dat"), "--json"])
    assert rc_gen == 0
    cli_gen_out = json.loads(capsys.readouterr().out)
    assert Path(cli_gen_out["generated_files"]["md"]).is_file()

    rc_cmp = cli_main(
        ["dat", "compare", str(json_path1), str(res2["generated_files"]["json"]), "--out", str(tmp_path / "diff.md"), "--json"]
    )
    assert rc_cmp == 0
    assert (tmp_path / "diff.md").is_file()
    capsys.readouterr()

    rc_map = cli_main(["dat", "mapping", "list", "--file", str(map_file), "--json"])
    assert rc_map == 0
    assert json.loads(capsys.readouterr().out)["count"] == 1

    # Outils MCP `generate_dat`, `compare_dat`, `manage_dat_mapping`
    srv = create_report_server(allow_exec=False)
    mcp_res = asyncio.run(
        srv.call_tool("generate_dat", {"source_path": str(repo), "output_dir": str(tmp_path / "mcp-dat")})
    )
    mcp_payload = (
        mcp_res.structuredContent
        if getattr(mcp_res, "structuredContent", None)
        else json.loads(mcp_res.content[0].text)
    )
    assert Path(mcp_payload["generated_files"]["md"]).is_file()


def test_dat_template_keeps_repository_placeholders_and_blocks_malformed_tags(tmp_path: Path) -> None:
    from myarchitec.common.errors import ErrorCode
    from myarchitec.dat.template_engine import TemplateRenderError, render_dat_template
    from myarchitec.report_mcp.spec_docx_generator import generate_spec_docx

    # 1. Hexagone Mermaid {{"..."}} injecté via {{{mermaid}}} dans un bloc mermaid : doit passer sans faux positif
    tpl_ok = "# DAT {{name}}\n\n```mermaid\n{{{mermaid}}}\n```\n"
    rendered = render_dat_template(
        tpl_ok,
        {"name": "Conformite", "mermaid": 'flowchart LR\n  broker_kafka{{"Apache Kafka / Messaging [INFERRED]"}}'},
    )
    assert '{{"Apache Kafka / Messaging [INFERRED]"}}' in rendered

    # 2. Un placeholder lu dans un dépôt (Jinja, Ansible, Helm) est une donnée : gardé tel quel, jamais réinterprété
    data = {"broker": "{{ BROKER_ENDPOINT }}", "secret_name": "x", "sql": "#IF a\n{{ secret_name }}"}
    assert render_dat_template("{{broker}} {{{broker}}}\n{{sql}}", data) == (
        "{{ BROKER_ENDPOINT }} {{ BROKER_ENDPOINT }}\n#IF a\n{{ secret_name }}"
    )

    # Une balise mal formée du template lui-même reste bloquée, même dans une branche non rendue
    for bad in ("Intro {{nom", "Intro {{nom} fin", "{{#if absent}}{{nom{{/if}}"):
        with pytest.raises(TemplateRenderError):
            render_dat_template(bad, {"nom": "x"})

    # 3. ErrorCode.INVALID_INPUT existe et generate_spec_docx le lève proprement (pas AttributeError)
    assert ErrorCode.INVALID_INPUT.value == "INVALID_INPUT"
    with pytest.raises(AuditError) as exc_info:
        generate_spec_docx(tmp_path / "empty-specs")
    assert exc_info.value.code == ErrorCode.INVALID_INPUT


def test_dat_of_repository_with_deployment_placeholders(tmp_path: Path) -> None:
    from myarchitec.dat import generate_dat

    repo = tmp_path / "svc"
    (repo / "src/main/resources").mkdir(parents=True)
    (repo / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><groupId>x</groupId><artifactId>svc</artifactId><version>1</version>"
        "<dependencies><dependency><groupId>org.springframework.kafka</groupId><artifactId>spring-kafka</artifactId>"
        "</dependency></dependencies></project>",
        encoding="utf-8",
    )
    (repo / "src/main/resources/application.yml").write_text(
        'spring:\n  kafka:\n    bootstrap-servers: "{{ BROKER_ENDPOINT }}"\n    producer:\n      acks: "1"\n',
        encoding="utf-8",
    )
    files = generate_dat(source_path=str(repo), output_dir=tmp_path / "out")["generated_files"]
    text = Path(files["md"]).read_text(encoding="utf-8")
    assert "{{ BROKER_ENDPOINT }}" in text
    assert "une seule adresse" not in text
    assert {"md", "html", "docx", "json"} <= set(files)


def test_analyze_repository_quoting_secret_variables(tmp_path: Path) -> None:
    from myarchitec.cli import run_analyze

    repo = tmp_path / "svc"
    (repo / "docs/adr").mkdir(parents=True)
    (repo / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><groupId>x</groupId><artifactId>svc</artifactId><version>1</version></project>",
        encoding="utf-8",
    )
    (repo / "docs/adr/0001-secrets.md").write_text(
        '# 1. Secrets\n## Statut\nAccepté\n## Contexte\nOn écrit password: "${DB_PWD}".\n'
        '## Décision\nLire password="${DB_PWD}" au démarrage.\n',
        encoding="utf-8",
    )
    res = run_analyze(str(repo), output_dir=tmp_path / "out", profile="docs")
    page = Path(res["artifacts"]["dat_html"]).read_text(encoding="utf-8")
    assert "password=&quot;${DB_PWD}&quot;" in page or "password: &quot;${DB_PWD}&quot;" in page
