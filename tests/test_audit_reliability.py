"""Fiabilité de l'audit : mêmes constats quelle que soit la source, règles sans angle mort, revue prise en compte."""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
import subprocess

import pytest

from myarchitec.common.governance import CAT_UNDETERMINED, compute_cat_verdict
from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import AuditResults, Finding
from myarchitec.common.redaction import redact_text
from myarchitec.repo_mcp.ast_analyzer import analyze_code_ast
from myarchitec.repo_mcp.heuristics import is_audit_test_path, run_heuristics_scan
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.state import set_human_review_status
from myarchitec.report_mcp.validator import validate_results
from myarchitec.tools_mcp.static_analysis import _relativize


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=repo, check=True, capture_output=True)


def _hits(root: Path, rule: str) -> list[tuple[str, int]]:
    rows = run_heuristics_scan(root)["heuristics"]
    return [(m["path"], m["line"]) for h in rows if h["rule_id"] == rule for m in h["matches"]]


def _audit(repo: Path, out: Path, **kw) -> AuditResults:
    bootstrap_audit_workspace(repo, out, render_png=False, **kw)
    return AuditResults.model_validate(json.loads((out / "audit-results.json").read_text(encoding="utf-8")))


def _req(res: AuditResults, key: str):
    return next(e for e in res.compliance_matrix if e.req_id == key)


ACTUATOR = {"src/main/resources/application.properties": "management.endpoints.web.exposure.include=*\n", "Dockerfile": "FROM node:20\n"}


# --- Source ---------------------------------------------------------------------------------------------------


def test_auditing_a_ref_gives_the_same_findings_as_in_place(tmp_path: Path) -> None:
    repo = _write(tmp_path / "repo", ACTUATOR)
    _git(repo, "init", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "x")
    here, there = _audit(repo, tmp_path / "a"), _audit(repo, tmp_path / "b", ref="main")
    assert [f.title for f in here.findings]
    assert [(f.title, f.proofs) for f in there.findings] == [(f.title, f.proofs) for f in here.findings]
    assert [e.status for e in there.compliance_matrix] == [e.status for e in here.compliance_matrix]


def test_broken_symlinks_do_not_stop_the_audit(tmp_path: Path) -> None:
    repo = _write(tmp_path / "repo", ACTUATOR)
    (repo / "absent").symlink_to("nulle-part/fichier")
    (repo / "boucle").symlink_to("boucle")
    assert _audit(repo, tmp_path / "out").findings


def test_a_signal_without_readable_proof_is_reported(tmp_path: Path) -> None:
    from myarchitec.report_mcp.pre_evaluation import pre_evaluate

    matrix = _audit(_write(tmp_path / "vide", {"README.md": "x\n"}), tmp_path / "out").compliance_matrix
    heur = {"heuristics": [{"rule_id": "JAVA-006", "requirements": ["STD-024"], "total_occurrences": 1, "matches": [{"path": "absent.yml", "line": 3}]}]}
    lost: list[str] = []
    updated, findings, _ = pre_evaluate(matrix, source_root=tmp_path, heuristics=heur, ast_analysis={}, dep_graph={}, unproven=lost)
    entry = next(e for e in updated if e.req_id == "STD-024")
    assert not findings and lost == ["JAVA-006"]
    assert entry.status == "not_verifiable" and "JAVA-006" in entry.justification


def test_relative_tool_paths_keep_their_leading_dot(tmp_path: Path) -> None:
    assert _relativize("./.github/workflows/ci.yml", Path("/ailleurs")) == ".github/workflows/ci.yml"


# --- Règles ---------------------------------------------------------------------------------------------------


def test_actuator_is_read_in_a_yaml_tree(tmp_path: Path) -> None:
    web = 'management:\n  endpoints:\n    web:\n      exposure:\n        # tout\n        include: "*"\n'
    _write(tmp_path, {"application.yml": web, "jmx.yml": web.replace("web:", "jmx:"), "autre.yml": 'files:\n  include: "*"\n'})
    assert _hits(tmp_path, "JAVA-006") == [("application.yml", 6)]


def test_spring_security_flags_what_opens_everything(tmp_path: Path) -> None:
    _write(tmp_path, {"Sec.java": "\n".join([
        "class Sec {",
        '  a.requestMatchers("/health").permitAll()',
        "   .anyRequest()",
        "   .permitAll();",
        "  http.csrf(csrf -> csrf.disable());",
        "  http.csrf(AbstractHttpConfigurer::disable);",
        "  // http.csrf().disable();",
        "}"])})
    assert [n for _, n in _hits(tmp_path, "JAVA-007")] == [4, 5, 6]


@pytest.mark.parametrize(("dockerfile", "untagged", "root"), [
    ("FROM node AS build\nFROM build\nUSER 1000\n", [1], []),
    ("FROM node:20 AS build\nFROM scratch\nUSER 1000\n", [], []),
    ("FROM --platform=linux/amd64 registry:5000/app\nUSER app\n", [1], []),
    ("FROM node:20\nUSER node\nUSER root\n", [], [3]),
    ("FROM node:20 AS base\nUSER node\nFROM base\nCMD x\n", [], []),
    ("FROM node:20 AS build\nUSER node\nFROM nginx:1.27\n", [], [3]),
    ("FROM grafana/grafana:11.4.0\n", [], []),
])
def test_dockerfile_stages(tmp_path: Path, dockerfile: str, untagged: list[int], root: list[int]) -> None:
    _write(tmp_path, {"Dockerfile": dockerfile})
    assert [n for _, n in _hits(tmp_path, "CONTAINER-001")] == untagged
    assert [n for _, n in _hits(tmp_path, "CONTAINER-002")] == root


def test_kubernetes_workloads_are_judged_one_by_one(tmp_path: Path) -> None:
    good = ("apiVersion: apps/v1\nkind: Deployment\nspec:\n  securityContext: {runAsNonRoot: true}\n  resources: {requests: {cpu: 1}, limits: {cpu: 1}}\n"
            "  readinessProbe: {}\n  livenessProbe: {}\n")
    helm = good.replace("{runAsNonRoot: true}", "{{- toYaml .Values.sec | nindent 4 }}").replace("{requests: {cpu: 1}, limits: {cpu: 1}}", "{{ toYaml .Values.res }}")
    _write(tmp_path, {"a.yaml": good + "---\n" + "apiVersion: apps/v1\nkind: Deployment\n", "b.yaml": good.replace("true", "false"), "c.yaml": helm})
    assert _hits(tmp_path, "K8S-001") == [("a.yaml", 10), ("b.yaml", 2)]


def test_blocking_result_is_told_from_a_property(tmp_path: Path) -> None:
    _write(tmp_path, {"A.cs": "\n".join([
        "class A {", "  void F(Task<string> job) {", "    var a = context.Result;", "    var b = job.Result;",
        "    var c = client.GetAsync(url).Result;", "    var d = (await client.GetAsync(url)).Result;", "  }", "}"])})
    assert [n for _, n in _hits(tmp_path, "DOTNET-002")] == [4, 5]
    found = [i["start_line"] for i in analyze_code_ast(tmp_path)["issues"] if i["rule_id"] == "AST-ASYNC-ANTIPATTERN"]
    assert found == [4, 5]


def test_personal_data_must_be_logged_not_named(tmp_path: Path) -> None:
    _write(tmp_path, {"A.java": "\n".join([
        'log.info("Envoi email désactivé");', 'log.info("email={}", x);', 'log.info("client " + user.getEmail());', 'log.info("ok", id);'])})
    assert [n for _, n in _hits(tmp_path, "RGPD-001")] == [2, 3]


def test_comments_and_test_projects_are_not_the_application(tmp_path: Path) -> None:
    _write(tmp_path, {
        "src/A.java": 'class A {\n  // System.out.println(1)\n  /*\n   System.out.println(2)\n  */\n  m("/**"); System.out.println(3);\n  System.out.println(4);\n}\n',
        "Orders.UnitTests/T.cs": "class T { HttpClient c = new HttpClient(); }\n"})
    assert _hits(tmp_path, "JAVA-009") == [("src/A.java", 6), ("src/A.java", 7)]
    assert _hits(tmp_path, "DOTNET-001") == []
    assert all(is_audit_test_path(p) for p in ("web/a.spec.ts", "pkg/x_test.go", "app/test_x.py", "Shop.FunctionalTests/A.cs", "e2e/login.js"))
    assert not any(is_audit_test_path(p) for p in ("src/latest/A.java", "src/Contests/A.cs", "app/attest.py"))


def test_generated_code_and_accessors_do_not_make_a_large_class(tmp_path: Path) -> None:
    accessors = "".join(f"  public int getF{i}() {{ return f{i}; }}\n" for i in range(20))
    long_body = "".join(f"    b.Add({i});\n" for i in range(120))
    _write(tmp_path, {"Owner.java": f"class Owner {{\n{accessors}}}\n",
                      "Infra/Migrations/20240101000000_Init.cs": f"class Init {{\n  void Up() {{\n{long_body}  }}\n}}\n",
                      "Big.cs": f"class Big {{\n  void Up() {{\n{long_body}  }}\n}}\n"})
    assert {(i["path"], i["rule_id"]) for i in analyze_code_ast(tmp_path)["issues"]} == {("Big.cs", "AST-LONG-METHOD")}


# --- Secrets --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("line", [
    "POSTGRES_PASSWORD: petclinic", "DB_PASSWORD=S3cr3tValue!", "dbPassword: Azerty123", 'jwtSecret = "abcd1234efgh"', '"Password": "Azerty123"',
    "<password>azerty123</password>", "docker run -e MYSQL_ROOT_PASSWORD=petclinic -p 1:1", 'key = "' + "sk_live_" + 'a1b2c3d4e5f6g7h8i9"',
])
def test_prefixed_secrets_are_masked(line: str) -> None:
    res = redact_text(line)
    assert res.redaction_count == 1 and redact_text(res.text).redaction_count == 0


@pytest.mark.parametrize("line", [
    "POSTGRES_PASSWORD=${POSTGRES_PASSWORD:?Variable not set}", 'docker run -v "$PWD":/apps img', "existingSecret: my-openai", '"confirmPassword": "Confirmer"',
    "max_token: 4096", "#  DOCKERHUB_TOKEN : Docker Hub access token", "const password = input.password?.trim();", "OPENROUTER_API_KEY=sk-or-v1-...",
    "Token = table.Column<string>(type: 1)", "const generateToken = (id: number): string =>",
])
def test_names_labels_and_code_are_not_secrets(line: str) -> None:
    assert redact_text(line, code_context=line.startswith(("const", "Token"))).redaction_count == 0


@pytest.mark.parametrize(
    ("line", "alerts"),
    [
        ('-e APP_AUTH_TOKEN="votre-jeton-secret"', 0),
        ('$env:APP_AUTH_TOKEN = "remplacer-par-jeton-aleatoire"', 0),
        ('headers={"PRIVATE-TOKEN": os.environ["CI_COMMENT_TOKEN"]},', 0),
        ('APP_AUTH_TOKEN="votre-jeton-2024"', 1),
        ("DB_PASSWORD=Votre2024!", 1),
        ("DB_PASSWORD=yourmajesty", 1),
    ],
)
def test_documentation_instructions_are_not_secrets(line: str, alerts: int) -> None:
    assert redact_text(line).redaction_count == alerts


# --- Statuts, score, verdict ----------------------------------------------------------------------------------


def test_presence_is_a_lead_not_a_gap(tmp_path: Path) -> None:
    repo = _write(tmp_path / "repo", {"src/Job.java": "class Job {\n  @Scheduled(cron = \"0 0 * * *\")\n  void run() {}\n}\n",
                                      "src/Http.java": "class Http { Object c = WebClient.builder().build(); }\n",
                                      "src/Ok.java": "class Ok { Object c = WebClient.builder().responseTimeout(d).build(); }\n"})
    res = _audit(repo, tmp_path / "out")
    leads = [f for f in res.findings if f.status == "observation"]
    assert {f.title.split("] ")[1].split(" (")[0] for f in leads} == {"Client HTTP sortant sans délai lu dans le fichier", "Traitement asynchrone/planifié"}
    assert all(f.occurrences == 1 for f in leads)
    for key in ("STD-016", "STD-018"):
        entry = _req(res, key)
        assert entry.status == "not_verifiable" and entry.finding_ids and "à vérifier" in entry.justification
    assert not res.risks and not res.remediation_plan
    assert validate_results(tmp_path / "out" / "audit-results.json", source_path=repo, rewrite_summary=False)["valid"]


def test_contested_findings_release_the_requirement_and_can_come_back(tmp_path: Path) -> None:
    repo, out = _write(tmp_path / "repo", ACTUATOR), tmp_path / "out"
    fid = _req(_audit(repo, out), "STD-024").finding_ids[0]
    path = out / "audit-results.json"

    def review(status: str) -> str:
        set_human_review_status(path, "finding", fid, status, reviewer="A", comment="vu")
        return _req(AuditResults.model_validate(json.loads(path.read_text(encoding="utf-8"))), "STD-024").status

    assert review("contested") == "not_verifiable"  # jamais conforme : le faux positif est levé, l'exigence reste à instruire
    assert _req(_audit(repo, out), "STD-024").status == "not_verifiable"
    # Un nouvel écart sur la même exigence n'est pas caché par l'ancienne contestation.
    _write(repo, {"k8s.yaml": "apiVersion: apps/v1\nkind: Deployment\n"})
    assert _req(_audit(repo, out), "STD-024").status == "partially_compliant"
    (repo / "k8s.yaml").unlink()
    assert _req(_audit(repo, out), "STD-024").status == "not_verifiable"
    assert review("validated") == "partially_compliant"


@pytest.mark.parametrize(("review", "capped"), [
    ({"status": "pending"}, True),
    ({"status": "contested"}, False),
    ({"status": "waived", "waiver_reason": "r", "waiver_expires_at": str(date.today() + timedelta(days=1))}, False),
    ({"status": "waived", "waiver_reason": "r", "waiver_expires_at": str(date.today() - timedelta(days=1))}, True),
])
def test_only_open_critical_findings_cap_the_level(tmp_path: Path, review: dict, capped: bool) -> None:
    base = _audit(_write(tmp_path / "repo", ACTUATOR), tmp_path / "out")
    critical = Finding.model_validate({**base.findings[0].model_dump(mode="json"), "severity": "critical", "confidence": "high", "human_review": review})
    matrix = [e.model_copy(update={"status": "compliant"}) for e in base.compliance_matrix]
    assert compute_maturity(matrix, [critical]).overall_maturity.capped_by_critical_finding is capped


def test_no_blocking_requirement_means_no_go() -> None:
    assert compute_cat_verdict([]).verdict == CAT_UNDETERMINED
