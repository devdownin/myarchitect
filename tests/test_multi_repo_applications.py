"""Tests de bout en bout pour les applications multi-dépôts (1 DAA, 1 DAT et 1 DEX par application)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess

import pytest

from myarchitec.application_docs import (
    generate_application_daa,
    generate_application_dat,
    generate_application_dex,
    generate_application_suite,
)
from myarchitec.cli import main as cli_main
from myarchitec.common.application_scope import (
    ApplicationSpec,
    ApplicationWorkspace,
    ServiceSource,
    parse_applications_manifest,
    resolve_applications,
)
from myarchitec.common.errors import AuditError
from myarchitec.common.evidence_links import CompositeEvidenceLinker, EvidenceLinker
from myarchitec.common.workspace import (
    _git_http_auth_args,
    _read_git_token,
    _scrub_token,
    split_source_ref,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path, *, remote_url: str | None = None, tag: str | None = None) -> str:
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@argos.local")
    _git(repo, "config", "user.name", "Argos Test")
    if remote_url:
        _git(repo, "remote", "add", "origin", remote_url)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    if tag:
        _git(repo, "tag", tag)
    return _git(repo, "rev-parse", "HEAD")


def _write_spring_service(root: Path, *, name: str = "orders-api", kafka_topic: str | None = None,
                          catalog_system: str | None = None, myarchitec_app: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pom.xml").write_text(
        f"<project><modelVersion>4.0.0</modelVersion><groupId>com.acme</groupId>"
        f"<artifactId>{name}</artifactId><version>1.0.0</version></project>\n",
        encoding="utf-8",
    )
    java_dir = root / "src" / "main" / "java" / "com" / "acme" / "orders"
    java_dir.mkdir(parents=True, exist_ok=True)
    kafka_import = "import org.springframework.kafka.core.KafkaTemplate;\n" if kafka_topic else ""
    kafka_field = "    private KafkaTemplate<String, String> kafkaTemplate;\n" if kafka_topic else ""
    kafka_line = f'kafkaTemplate.send("{kafka_topic}", id);' if kafka_topic else ""
    (java_dir / "OrderController.java").write_text(
        "package com.acme.orders;\n"
        f"{kafka_import}"
        "import org.springframework.web.bind.annotation.*;\n"
        "@RestController\n"
        '@RequestMapping("/api/orders")\n'
        "public class OrderController {\n"
        f"{kafka_field}"
        '    @PostMapping("/{id}")\n'
        "    public String create(@PathVariable String id) {\n"
        f"        {kafka_line}\n"
        "        return id;\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    if catalog_system:
        (root / "catalog-info.yaml").write_text(
            f"apiVersion: backstage.io/v1alpha1\nkind: Component\nmetadata:\n  name: {name}\n"
            f"spec:\n  type: service\n  owner: team-orders\n  system: {catalog_system}\n",
            encoding="utf-8",
        )
    if myarchitec_app:
        (root / "myarchitec.yml").write_text(f"application: {myarchitec_app}\n", encoding="utf-8")
    return root


def _write_python_worker(root: Path, *, name: str = "orders-worker", kafka_topic: str | None = None,
                         catalog_system: str | None = None, myarchitec_app: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    pkg = root / "worker"
    pkg.mkdir(parents=True, exist_ok=True)
    topic_code = f'consumer = KafkaConsumer("{kafka_topic}", group_id="{name}-cg")\n' if kafka_topic else ""
    (pkg / "main.py").write_text(
        "from kafka import KafkaConsumer\n"
        f"{topic_code}"
        "def handle(event):\n"
        "    return {'processed': True}\n",
        encoding="utf-8",
    )
    if catalog_system:
        (root / "catalog-info.yaml").write_text(
            f"apiVersion: backstage.io/v1alpha1\nkind: Component\nmetadata:\n  name: {name}\n"
            f"spec:\n  type: service\n  owner: team-orders\n  system: {catalog_system}\n",
            encoding="utf-8",
        )
    if myarchitec_app:
        (root / "myarchitec.yml").write_text(f"application: {myarchitec_app}\n", encoding="utf-8")
    return root


def test_split_source_ref_handles_local_https_and_ssh() -> None:
    assert split_source_ref("/tmp/repo") == ("/tmp/repo", None)
    assert split_source_ref("/tmp/repo@v1.2.3") == ("/tmp/repo", "v1.2.3")
    assert split_source_ref("https://github.com/org/repo.git") == ("https://github.com/org/repo.git", None)
    assert split_source_ref("https://github.com/org/repo.git@main") == ("https://github.com/org/repo.git", "main")
    assert split_source_ref("git@github.com:org/repo.git") == ("git@github.com:org/repo.git", None)
    assert split_source_ref("git@github.com:org/repo.git@release/2.0") == ("git@github.com:org/repo.git", "release/2.0")
    assert split_source_ref("ssh://git@gitlab.local/org/repo.git@v2") == ("ssh://git@gitlab.local/org/repo.git", "v2")


def test_token_env_security_and_scrubbing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    url = "https://github.com/org/private.git"
    # Une valeur littérale / invalide est refusée dans le manifeste et dans _read_git_token.
    with pytest.raises(AuditError, match="variable d'environnement"):
        _read_git_token("ghp_1234567890=secret", url)

    monkeypatch.delenv("MY_MISSING_GIT_TOKEN", raising=False)
    with pytest.raises(AuditError, match="absente ou vide"):
        _read_git_token("MY_MISSING_GIT_TOKEN", url)

    monkeypatch.setenv("ARGOS_TEST_TOKEN", "s3cr3t-pat-value")
    token = _read_git_token("ARGOS_TEST_TOKEN", url)
    assert token == "s3cr3t-pat-value"
    http_args = _git_http_auth_args(token, url)
    assert len(http_args) == 2 and http_args[0] == "-c"
    assert http_args[1].startswith("http.extraHeader=Authorization: Basic ")
    assert "s3cr3t-pat-value" not in http_args[1]

    # Pas d'en-tête HTTP pour SSH ou file://
    assert _git_http_auth_args(token, "git@github.com:org/private.git") == []
    assert _git_http_auth_args(token, "file:///tmp/repo") == []

    # Masquage intégral du jeton brut et de sa forme base64
    b64_part = http_args[1].split("Basic ", 1)[1]
    scrubbed = _scrub_token(f"fatal: error using s3cr3t-pat-value and {b64_part}", token)
    assert "s3cr3t-pat-value" not in scrubbed
    assert b64_part not in scrubbed

    bad_manifest = tmp_path / "myarchitec.applications.yml"
    bad_manifest.write_text(
        "version: 2\napplications:\n  demo:\n    token_env: ghp_literal_secret_not_an_env\n    services:\n      - name: a\n        source: ./a\n",
        encoding="utf-8",
    )
    with pytest.raises(AuditError, match="variable d'environnement"):
        parse_applications_manifest(bad_manifest)


def test_manifest_v1_and_v2_parsing_and_path_traversal_guard(tmp_path: Path) -> None:
    v1 = tmp_path / "apps-v1.yml"
    v1.write_text(
        "applications:\n  facturation:\n    - billing-api\n    - billing-worker\n",
        encoding="utf-8",
    )
    specs_v1 = parse_applications_manifest(v1)
    assert len(specs_v1) == 1
    assert specs_v1[0].name == "facturation"
    assert [s.name for s in specs_v1[0].services] == ["billing-api", "billing-worker"]

    v2 = tmp_path / "apps-v2.yml"
    v2.write_text(
        "version: 2\n"
        "applications:\n"
        "  facturation:\n"
        "    display_name: Facturation Clients\n"
        "    owner: squad-billing\n"
        "    system: finance\n"
        "    token_env: GITHUB_TOKEN\n"
        "    deployment_repo:\n"
        "      source: ./billing-helm\n"
        "      ref: main\n"
        "    services:\n"
        "      - name: api\n"
        "        source: ./billing-api\n"
        "        ref: v1.0\n"
        "        path: services/api\n"
        "        role: api\n"
        "      - name: worker\n"
        "        source: https://github.com/org/billing-worker.git@main\n"
        "        role: worker\n",
        encoding="utf-8",
    )
    specs_v2 = parse_applications_manifest(v2)
    assert len(specs_v2) == 1
    app = specs_v2[0]
    assert app.title == "Facturation Clients"
    assert app.owner == "squad-billing"
    assert app.system == "finance"
    assert app.services[0].token_env == "GITHUB_TOKEN"
    assert app.services[1].token_env == "GITHUB_TOKEN"
    assert app.deployment_repo is not None and app.deployment_repo.is_deployment is True
    assert app.deployment_repo.token_env == "GITHUB_TOKEN"
    assert app.services[0].path == "services/api"
    assert app.services[1].ref == "main"
    assert app.services[1].source == "https://github.com/org/billing-worker.git"

    traversal = tmp_path / "bad-path.yml"
    traversal.write_text(
        "version: 2\napplications:\n  demo:\n    services:\n      - name: api\n        source: ./a\n        path: ../escape\n",
        encoding="utf-8",
    )
    with pytest.raises(AuditError, match="`path` invalide"):
        parse_applications_manifest(traversal)


def test_resolution_cascade_manifest_metadata_and_inferred(tmp_path: Path) -> None:
    portfolio = tmp_path / "portfolio"
    r_api = _write_spring_service(portfolio / "orders-api", kafka_topic="orders.created", catalog_system="backstage-orders")
    r_wrk = _write_python_worker(portfolio / "orders-worker", kafka_topic="orders.created", catalog_system="backstage-orders")
    _init_git_repo(r_api)
    _init_git_repo(r_wrk)

    # Niveau 3a : Backstage catalog-info.yaml (spec.system)
    specs_meta = resolve_applications(portfolio)
    assert len(specs_meta) == 1
    assert specs_meta[0].name == "backstage-orders"
    assert specs_meta[0].origin == "CATALOG"
    assert {s.name for s in specs_meta[0].services} == {"orders-api", "orders-worker"}

    # Niveau 3b : myarchitec.yml#application prioritaire sur catalog-info.yaml
    (r_api / "myarchitec.yml").write_text("application: commandes-v2\n", encoding="utf-8")
    (r_wrk / "myarchitec.yml").write_text("application: commandes-v2\n", encoding="utf-8")
    specs_cfg = resolve_applications(portfolio)
    assert len(specs_cfg) == 1
    assert specs_cfg[0].name == "commandes-v2"

    # Niveau 1 : myarchitec.applications.yml prioritaire sur toutes les métadonnées
    manifest = portfolio / "myarchitec.applications.yml"
    manifest.write_text("applications:\n  manifest-app:\n    - orders-api\n    - orders-worker\n", encoding="utf-8")
    specs_manifest = resolve_applications(portfolio)
    assert len(specs_manifest) == 1
    assert specs_manifest[0].name == "manifest-app"
    assert specs_manifest[0].origin == "DECLARED"

    # Niveau 2 : --source explicite
    specs_cli = resolve_applications(sources=[str(r_api), str(r_wrk)], app_name="adhoc-app")
    assert len(specs_cli) == 1
    assert specs_cli[0].name == "adhoc-app"
    assert specs_cli[0].origin == "DECLARED"

    # Niveau 4 : fallback heuristique (INFERRED) sans manifeste ni métadonnées (échange Kafka producteur -> consommateur)
    p_inf = tmp_path / "inferred-portfolio"
    i_api = _write_spring_service(p_inf / "pay-api", name="pay-api", kafka_topic="payments.settled")
    i_wrk = _write_spring_service(p_inf / "pay-worker", name="pay-worker")
    listener_file = i_wrk / "src" / "main" / "java" / "com" / "acme" / "orders" / "PaymentListener.java"
    listener_file.write_text(
        "package com.acme.orders;\n"
        "import org.springframework.kafka.annotation.KafkaListener;\n"
        "public class PaymentListener {\n"
        '    @KafkaListener(topics = "payments.settled", groupId = "pay-worker-cg")\n'
        "    public void onPayment(String payload) {}\n"
        "}\n",
        encoding="utf-8",
    )
    _init_git_repo(i_api)
    _init_git_repo(i_wrk)
    specs_inf = resolve_applications(p_inf)
    assert len(specs_inf) == 1
    assert specs_inf[0].origin == "INFERRED"
    assert {s.name for s in specs_inf[0].services} == {"pay-api", "pay-worker"}


def test_composite_evidence_linker_routes_each_service_to_own_repo() -> None:
    l_api = EvidenceLinker("https://github.com/acme/orders-api", "github", "aaaaaaaaaaaa", frozenset({"src/OrderController.java"}))
    l_wrk = EvidenceLinker("https://gitlab.com/acme/orders-worker", "gitlab", "bbbbbbbbbbbb", frozenset({"worker/main.py"}))
    composite = CompositeEvidenceLinker({"orders-api": l_api, "orders-worker": l_wrk})

    url_api = composite.url("orders-api/src/OrderController.java:12")
    url_wrk = composite.url("orders-worker/worker/main.py:4")
    assert url_api == "https://github.com/acme/orders-api/blob/aaaaaaaaaaaa/src/OrderController.java#L12"
    assert url_wrk == "https://gitlab.com/acme/orders-worker/-/blob/bbbbbbbbbbbb/worker/main.py#L4"
    assert composite.url("unknown-service/file.py:1") is None


def test_generate_application_suite_with_file_remote_ref_and_subdir(tmp_path: Path) -> None:
    # Dépôt 1 : monorepo servi via URL Git file:// + tag v1.0 + sous-dossier services/api
    remote_repo = tmp_path / "remote-api-repo"
    _write_spring_service(remote_repo / "services" / "api", name="orders-api", kafka_topic="orders.created")
    sha_v1 = _init_git_repo(remote_repo, remote_url="https://github.com/acme/orders-api.git", tag="v1.0")

    # Dépôt 2 : dépôt local worker avec commit publié sur origin/main
    local_worker = _write_python_worker(tmp_path / "orders-worker", name="orders-worker", kafka_topic="orders.created")
    sha_worker = _init_git_repo(local_worker, remote_url="https://github.com/acme/orders-worker.git")
    _git(local_worker, "update-ref", "refs/remotes/origin/main", sha_worker)

    spec = ApplicationSpec(
        name="commandes",
        display_name="Gestion des Commandes",
        owner="team-orders",
        system="ecommerce",
        origin="DECLARED",
        services=(
            ServiceSource(
                name="orders-api",
                source=remote_repo.resolve().as_uri(),
                ref="v1.0",
                path="services/api",
                role="api",
            ),
            ServiceSource(
                name="orders-worker",
                source=str(local_worker),
                role="worker",
            ),
        ),
    )

    # Vérifier le nettoyage de l'espace temporaire après __exit__
    with ApplicationWorkspace(spec) as (ws_root, resolved, linker):
        assert (ws_root / "orders-api" / "pom.xml").is_file()
        assert (ws_root / "orders-worker" / "pyproject.toml").is_file()
        assert len(resolved) == 2
        assert linker is not None
        assert linker.url("orders-worker/worker/main.py:1") == (
            f"https://github.com/acme/orders-worker/blob/{sha_worker}/worker/main.py#L1"
        )
        saved_ws = ws_root
    assert not saved_ws.exists()

    out = tmp_path / "out-commandes"
    suite = generate_application_suite(
        spec,
        out,
        daa_formats=("md", "json", "html"),
        dat_formats=("md", "json", "html"),
        dex_formats=("md", "json", "html"),
    )

    assert len(suite["application"]["services"]) == 2
    for doc_key, json_name, md_name in (
        ("daa", "daa-knowledge.json", "daa.md"),
        ("dat", "dat-knowledge.json", "dat.md"),
        ("dex", "dex-knowledge.json", "dex.md"),
    ):
        json_file = Path(suite[doc_key]["json"])
        md_file = Path(suite[doc_key]["md"])
        assert json_file.name == json_name and json_file.is_file()
        assert md_file.name == md_name and md_file.is_file()
        payload = json.loads(json_file.read_text(encoding="utf-8"))
        assert payload["application_scope"]["name"] == "commandes"
        assert {s["name"] for s in payload["application_scope"]["services"]} == {"orders-api", "orders-worker"}
        commits = {s["name"]: s["commit"] for s in payload["application_scope"]["services"]}
        assert commits["orders-api"] == sha_v1
        assert commits["orders-worker"] == sha_worker
        md_text = md_file.read_text(encoding="utf-8")
        assert "## Périmètre applicatif (dépôts analysés)" in md_text
        assert "`orders-api`" in md_text and "`orders-worker`" in md_text


def test_portfolio_generates_one_daa_dat_dex_per_multi_repo_app_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    portfolio = tmp_path / "si"
    r_api = _write_spring_service(portfolio / "orders-api", name="orders-api", kafka_topic="orders.created", catalog_system="commandes")
    r_wrk = _write_python_worker(portfolio / "orders-worker", name="orders-worker", kafka_topic="orders.created", catalog_system="commandes")
    r_solo = _write_python_worker(portfolio / "outil-autonome", name="outil-autonome")
    _init_git_repo(r_api)
    _init_git_repo(r_wrk)
    _init_git_repo(r_solo)

    out = tmp_path / "out-si"
    code = cli_main(["analyze", str(portfolio), "--out", str(out), "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["profile"] == "portfolio"

    # 1 seul DAA, 1 seul DAT et 1 seul DEX pour l'application multi-dépôts `commandes`
    app_dir = out / "applications" / "commandes"
    assert (app_dir / "daa" / "daa.md").is_file()
    assert (app_dir / "dat" / "dat.md").is_file()
    assert (app_dir / "dex" / "dex.md").is_file()

    # Aucun DAA/DAT/DEX dupliqué dans les sous-dossiers des dépôts membres
    for member in ("orders-api", "orders-worker"):
        member_dir = out / "projets" / member
        assert member_dir.is_dir()
        assert not (member_dir / "daa").exists(), f"DAA ne doit pas être dupliqué pour le dépôt membre {member}"
        assert not (member_dir / "dat").exists(), f"DAT ne doit pas être dupliqué pour le dépôt membre {member}"
        assert not (member_dir / "dex").exists(), f"DEX ne doit pas être dupliqué pour le dépôt membre {member}"
        assert (member_dir / "audit-dashboard.html").is_file()

    # Le dépôt autonome (application à 1 seul dépôt) conserve ses propres DAA, DAT et DEX
    solo_dir = out / "projets" / "outil-autonome"
    assert (solo_dir / "daa" / "daa.md").is_file()
    assert (solo_dir / "dat" / "dat.md").is_file()
    assert (solo_dir / "dex" / "dex.md").is_file()

    # La page d'accueil du portefeuille liste la section Applications (DAA · DAT · DEX)
    index_html = (out / "index.html").read_text(encoding="utf-8")
    assert "Documents par application (DAA · DAT · DEX)" in index_html
    assert "applications/commandes/daa/daa.html" in index_html
    assert "applications/commandes/dat/dat.html" in index_html
    assert "applications/commandes/dex/dex.html" in index_html


def test_cli_apps_and_individual_multi_repo_doc_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    r_a = _write_spring_service(tmp_path / "svc-a", name="svc-a")
    r_b = _write_python_worker(tmp_path / "svc-b", name="svc-b")
    _init_git_repo(r_a)
    _init_git_repo(r_b)

    manifest = tmp_path / "myarchitec.applications.yml"
    manifest.write_text(
        f"version: 2\napplications:\n  alpha:\n    display_name: Projet Alpha\n"
        f"    services:\n      - name: svc-a\n        source: {r_a}\n      - name: svc-b\n        source: {r_b}\n",
        encoding="utf-8",
    )

    assert cli_main(["apps", str(manifest), "--json"]) == 0
    apps_out = json.loads(capsys.readouterr().out)
    assert apps_out["count"] == 1
    assert apps_out["applications"][0]["name"] == "alpha"

    out_daa = tmp_path / "cli-daa"
    assert cli_main(["daa", "--source", str(r_a), "--source", str(r_b), "--app", "alpha", "--out", str(out_daa), "--formats", "md,json", "--json"]) == 0
    daa_out = json.loads(capsys.readouterr().out)
    assert daa_out["application"]["name"] == "alpha"
    assert (out_daa / "daa.md").is_file()

    out_dat = tmp_path / "cli-dat"
    assert cli_main(["dat", "generate", "--applications", str(manifest), "--app", "alpha", "--out", str(out_dat), "--formats", "md,json", "--json"]) == 0
    dat_out = json.loads(capsys.readouterr().out)
    assert dat_out["application"]["name"] == "alpha"
    assert (out_dat / "dat.md").is_file()

    out_dex = tmp_path / "cli-dex"
    assert cli_main(["dex", str(manifest), "--app", "alpha", "--out", str(out_dex), "--formats", "md,json", "--json"]) == 0
    dex_out = json.loads(capsys.readouterr().out)
    assert dex_out["application"]["name"] == "alpha"
    assert (out_dex / "dex.md").is_file()


def test_mcp_tools_list_and_generate_multi_repo(tmp_path: Path) -> None:
    from myarchitec.repo_mcp.server import create_server as create_repo_server
    from myarchitec.report_mcp.server import create_server as create_report_server

    r_a = _write_spring_service(tmp_path / "svc-a", name="svc-a", catalog_system="omega")
    r_b = _write_python_worker(tmp_path / "svc-b", name="svc-b", catalog_system="omega")
    _init_git_repo(r_a)
    _init_git_repo(r_b)

    repo_srv = create_repo_server()
    report_srv = create_report_server()

    async def _run() -> tuple[dict, dict, dict, dict]:
        r_list = await repo_srv.call_tool("list_application_repositories", {"source_path": str(tmp_path)})
        r_daa = await report_srv.call_tool(
            "generate_daa",
            {"sources": [str(r_a), str(r_b)], "application_name": "omega", "output_dir": str(tmp_path / "mcp-daa"), "formats": ["md", "json"]},
        )
        r_dat = await report_srv.call_tool(
            "generate_dat",
            {"sources": [str(r_a), str(r_b)], "application_name": "omega", "output_dir": str(tmp_path / "mcp-dat"), "formats": ["md", "json"]},
        )
        r_dex = await report_srv.call_tool(
            "generate_dex",
            {"sources": [str(r_a), str(r_b)], "application_name": "omega", "output_dir": str(tmp_path / "mcp-dex"), "formats": ["md", "json"]},
        )
        for res in (r_list, r_daa, r_dat, r_dex):
            assert res.is_error is False
        return (
            r_list.structured_content,
            r_daa.structured_content,
            r_dat.structured_content,
            r_dex.structured_content,
        )

    listed, daa, dat, dex = asyncio.run(_run())
    assert listed["applications_count"] == 1
    assert listed["applications"][0]["name"] == "omega"
    assert daa["application"]["name"] == "omega"
    assert dat["application"]["name"] == "omega"
    assert dex["application"]["name"] == "omega"
