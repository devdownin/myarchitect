"""Trivy dans l'audit : rien n'est perdu en silence, aucun secret n'est montré, chaque type de résultat a son exigence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from myarchitec.common.errors import AuditError
from myarchitec.common.redaction import HIDDEN_VALUE, contains_unredacted_secret, hide_secret
from myarchitec.report_mcp.evidence import verify_source_slice
from myarchitec.report_mcp.pre_evaluation import _static_analysis_signals, _verified_proofs
from myarchitec.report_mcp.remediation_guide import GUIDES, guide_for
from myarchitec.tools_mcp.runner import CommandExecution, redact_output
from myarchitec.tools_mcp.static_analysis import execute_static_analysis, parse_trivy_json, trivy_blind_spots, trivy_check_id

# Jeton que `redact_text` ne reconnaît pas : seul le scanner sait que c'en est un.
UNKNOWN_TOKEN = "npm_" + "a1B2c3D4e5F6" * 3


def _report(**blocks: list[dict]) -> str:
    return json.dumps({"Results": [b for group in blocks.values() for b in group]})


def _mis(check: str, severity: str, line: int | None = None, **extra: str) -> dict:
    return {"ID": check, "Severity": severity, "Status": "FAIL", "Title": f"title {check}", "CauseMetadata": {"StartLine": line} if line else {}, **extra}


def _run(repo: Path, out: Path, answers: list[tuple[int, str, str]]) -> tuple[dict, list[list[str]]]:
    calls: list[list[str]] = []

    def fake_exec(cmd: list[str], cwd: Path, timeout: int) -> CommandExecution:
        calls.append(cmd)
        code, stdout, stderr = answers[len(calls) - 1]
        return CommandExecution(command=" ".join(cmd), exit_code=code, stdout=stdout, stderr=stderr, duration_ms=1)

    res = execute_static_analysis(source_path=repo, output_dir=out, tools=("trivy",), allow_exec=True,
                                  which_fn=lambda n: "/usr/bin/trivy" if n == "trivy" else None, exec_fn=fake_exec)
    return res, calls


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "Dockerfile").write_text("FROM ubuntu:22.04\nRUN true\n", encoding="utf-8")
    return root


def test_json_output_stays_readable_once_masked() -> None:
    raw = json.dumps({"Content": 'args: ["--conf", "password=hunter22xyz"]', "password": "hunter22xyz", "n": 1})
    data = json.loads(redact_output(raw))
    assert "hunter22xyz" not in json.dumps(data) and data["n"] == 1


def test_jsonl_and_text_outputs_are_masked() -> None:
    line = json.dumps({"a": 'x "password=hunter22xyz"'})
    out = redact_output(f"{line}\n{line}\n")
    assert "hunter22xyz" not in out and [json.loads(ln) for ln in out.splitlines()]
    assert "hunter22xyz" not in redact_output("{pas du json\npassword=hunter22xyz")


def test_maven_refusal_falls_back_to_offline_scan(repo: Path, tmp_path: Path) -> None:
    ok = _report(a=[{"Target": "Dockerfile", "Type": "dockerfile", "Misconfigurations": [_mis("DS-0002", "HIGH")]}])
    res, calls = _run(repo, tmp_path / "out", [(1, "", "FATAL remote Maven repositories returned 429"), (0, ok, "")])
    assert "--offline-scan" not in calls[0] and calls[1][-2] == "--offline-scan"
    assert len(res["normalized_findings"]) == 1
    assert res["tool_executions"][0]["note"] and "error" not in res["tool_executions"][0]
    assert any("429" in lim and "Maven" in lim for lim in res["limitations"])


def test_unreadable_report_is_said(repo: Path, tmp_path: Path) -> None:
    res, calls = _run(repo, tmp_path / "out", [(0, "{cassé", "")])
    assert len(calls) == 1 and any("rapport lisible" in lim for lim in res["limitations"])


@pytest.mark.parametrize("raw", ["DS-0002", "DS002", "AVD-DS-0002"])
def test_check_ids_of_every_trivy_version(raw: str) -> None:
    assert trivy_check_id(raw) == "DS-2"


@pytest.mark.parametrize(("check", "block_type", "req"), [
    ("DS-0002", "dockerfile", "STD-021"), ("DS-0026", "dockerfile", "STD-024"), ("DS-0031", "dockerfile", "STD-019"),
    ("KSV-0018", "kubernetes", "STD-018"), ("KSV-0017", "helm", "STD-021"), ("AWS-0107", "terraform", "STD-020"),
])
def test_misconfiguration_goes_to_its_requirement(check: str, block_type: str, req: str) -> None:
    raw = _report(a=[{"Target": "f", "Type": block_type, "Misconfigurations": [_mis(check, "HIGH")]}])
    assert parse_trivy_json(raw, "d")[0]["req_id"] == req


def test_development_image_and_passed_checks_are_left_out() -> None:
    raw = _report(a=[{"Target": "Dockerfile.dev-backend", "Type": "dockerfile", "Misconfigurations": [_mis("DS-0002", "HIGH")]},
                     {"Target": "Dockerfile", "Type": "dockerfile", "Misconfigurations": [_mis("DS-0002", "HIGH", Status="PASS")]}])
    assert parse_trivy_json(raw, "d") == []


def test_secrets_are_reported_without_their_value(repo: Path) -> None:
    (repo / "ci.txt").write_text(f"registry {UNKNOWN_TOKEN}\nTOKEN=dev-only-mcp-token\n", encoding="utf-8")
    raw = _report(a=[{"Target": "ci.txt", "Class": "secret", "Secrets": [
        {"RuleID": "npm-access-token", "Severity": "CRITICAL", "Title": "npm", "StartLine": 1, "Match": "registry ****************"},
        {"RuleID": "generic", "Severity": "HIGH", "Title": "generic", "StartLine": 2, "Match": "TOKEN=******"}]}])
    real, default = parse_trivy_json(raw, "d", repo)
    assert (real["kind"], real["req_id"], real["severity"]) == ("secret", "STD-019", "critical")
    assert (default["kind"], default["severity"]) == ("default_secret", "medium")
    signals = _static_analysis_signals({"normalized_findings": [real, default]})
    assert [guide_for(s["rule_id"]) for s in signals] == [GUIDES["SEC-001"], GUIDES["SEC-002"]]
    assert "npm-access-token" in redact_output(signals[0]["observation"])
    proof = _verified_proofs(repo, signals[0]["matches"])[0]
    assert proof.excerpt == f"registry {HIDDEN_VALUE}"
    verify_source_slice(repo, proof.path, proof.start_line, proof.end_line, proof.excerpt)


@pytest.mark.parametrize("tool", ["gitleaks", "trufflehog", "trivy"])
def test_no_scanner_secret_reaches_a_proof(repo: Path, tool: str) -> None:
    (repo / "k").write_text(f"{UNKNOWN_TOKEN}\n", encoding="utf-8")
    item = {"tool": tool, "kind": "secret", "rule_id": "x", "req_id": "STD-019", "severity": "critical", "path": "k", "start_line": 1, "excerpt": "npm_****…"}
    proofs = _verified_proofs(repo, _static_analysis_signals({"normalized_findings": [item]})[0]["matches"])
    assert len(proofs) == 1 and UNKNOWN_TOKEN[4:12] not in proofs[0].excerpt and HIDDEN_VALUE in proofs[0].excerpt


def test_hidden_proof_still_checks_what_precedes_the_value(repo: Path) -> None:
    with pytest.raises(AuditError):
        verify_source_slice(repo, "Dockerfile", 1, 1, f"absent {HIDDEN_VALUE}")
    for shown in (f'TOKEN="{HIDDEN_VALUE}', f"password={HIDDEN_VALUE}", json.dumps({"password": HIDDEN_VALUE}, ensure_ascii=False)):
        assert not contains_unredacted_secret(shown)
    assert hide_secret('GH = "REDACTED" # suite') == f'GH = "{HIDDEN_VALUE}'


def test_result_already_given_elsewhere_is_not_repeated() -> None:
    def trivy(**kw: object) -> dict:
        return {"tool": "trivy", "req_id": "STD-019", "severity": "high", "path": "a", **kw}

    items = [trivy(kind="secret", rule_id="private-key", start_line=2), trivy(kind="secret", rule_id="aws", start_line=9),
             trivy(kind="misconfiguration", rule_id="DS-2", req_id="STD-021"),
             {"tool": "gitleaks", "rule_id": "aws", "req_id": "STD-019", "severity": "critical", "path": "a", "start_line": 9}]
    heuristics = {"heuristics": [{"rule_id": "SEC-001", "matches": [{"path": "a", "line": 1}]}, {"rule_id": "CONTAINER-002", "matches": [{"path": "a", "line": 1}]}]}
    assert [s["tool"] for s in _static_analysis_signals({"normalized_findings": items}, heuristics)] == ["gitleaks"]
    assert len(_static_analysis_signals({"normalized_findings": items[:1]})) == 1


def test_minor_configuration_points_are_one_observation() -> None:
    raw = _report(a=[{"Target": "d.yaml", "Type": "kubernetes", "Misconfigurations": [
        _mis("KSV-0020", "LOW", 1), _mis("KSV-0021", "LOW", 1), _mis("KSV-0017", "HIGH", 1)]}])
    minor, major = _static_analysis_signals({"normalized_findings": parse_trivy_json(raw, "d")})
    assert minor["lead"] and minor["occurrences"] == 2
    assert not major["lead"] and major["title"] == "Configuration : Conteneur privilégié (KSV-17, trivy)"
    assert guide_for(major["rule_id"]) is GUIDES["TOOL-CONFIG"]


def test_vulnerable_package_is_located_in_its_file(repo: Path) -> None:
    (repo / "package-lock.json").write_text('{\n"node_modules/@vitejs/x": {},\n"node_modules/vite": {}\n}\n', encoding="utf-8")
    (repo / "pom.xml").write_text("<project>\n<artifactId>a</artifactId>\n<artifactId>log4j-core</artifactId>\n</project>\n", encoding="utf-8")
    proofs = _verified_proofs(repo, [{"path": "package-lock.json", "pkg_name": "vite"}, {"path": "pom.xml", "pkg_name": "org.apache:log4j-core"}])
    assert [p.start_line for p in proofs] == [3, 3]


def test_what_trivy_did_not_read_is_said(repo: Path) -> None:
    for name, text in {"a/a.csproj": "<PackageReference/>", "b/b.csproj": "<PackageReference/>", "b/packages.lock.json": "{}",
                       "g/build.gradle": "dependencies {}", "n/package.json": '{"dependencies": {}}',
                       "w/package-lock.json": "{}", "w/sub/package.json": '{"dependencies": {}}', ".trivyignore": "CVE-1"}.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    raw = _report(a=[{"Target": "pom.xml", "Type": "pom", "Packages": [
        {"Name": "root", "Relationship": "root"}, {"Name": "g:a"}, {"Name": "g:b", "Version": "1"}]}])
    notes = " ".join(trivy_blind_spots(raw, repo))
    assert "1 dépendance(s) sur 2 de `pom.xml`" in notes
    for seen in ("a/a.csproj", "g/build.gradle", "n/package.json", ".trivyignore"):
        assert seen in notes
    for unseen in ("b/b.csproj", "w/sub"):
        assert unseen not in notes


def test_image_check_without_line_points_to_from_once(repo: Path) -> None:
    (repo / "Dockerfile").write_text("# built from the root\nFROM ubuntu:22.04\n", encoding="utf-8")
    raw = _report(a=[{"Target": "Dockerfile", "Type": "dockerfile", "Misconfigurations": [_mis("DS-0002", "HIGH"), _mis("DS-0002", "HIGH")]}])
    signal = _static_analysis_signals({"normalized_findings": parse_trivy_json(raw, "d")})[0]
    assert signal["occurrences"] == 2
    assert [p.start_line for p in _verified_proofs(repo, signal["matches"])] == [2]
