"""Contrat des skills `software-architecture-audit` et `software-specification-discovery`.

Vérifie que les SKILL.md restent cohérents avec le code réel : outils MCP enregistrés (et sur le bon
serveur), commandes et options CLI, verdicts et seuils de gouvernance, taille du référentiel,
sous-skills recommandés par `discover_topology`, et jeu d'évaluation du déclenchement.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
SRC = ROOT / "src" / "myarchitec"
AUDIT = SKILLS / "software-architecture-audit" / "SKILL.md"
SPEC = SKILLS / "software-specification-discovery" / "SKILL.md"
MASTER_SKILLS = [AUDIT, SPEC]
ALL_SKILLS = sorted(SKILLS.glob("*/SKILL.md"))

SERVERS = {
    "myarchitec-repo": SRC / "repo_mcp" / "server.py",
    "myarchitec-tools": SRC / "tools_mcp" / "server.py",
    "myarchitec-report": SRC / "report_mcp" / "server.py",
}
# Identifiants cités entre backticks qui ne sont pas des outils Argos Architect.
NON_MYARCHITEC_TOOLS = {
    # Sidecar Repowise (optionnel, lecture seule).
    "get_overview", "get_context", "get_symbol", "search_codebase", "get_execution_flows",
    "get_dependency_path", "get_dead_code", "get_health", "set_finding_status", "generate_refactoring_code",
    # Fonction Python de repli et champs de données.
    "validate_results", "read_only", "get_review_queue_tool",
}
TOOL_PREFIXES = (
    "analyze_", "apply_", "architecture_", "bootstrap_", "build_", "commit_", "compare_", "decide_", "dependency_",
    "discover_", "export_", "extract_", "find_", "generate_", "get_", "import_", "kafka_", "list_", "load_",
    "manage_", "propose_", "read_", "record_", "repository_", "review_", "run_", "scan_", "set_",
    "upsert_", "validate_",
)


def _tools_by_server() -> dict[str, set[str]]:
    return {s: set(re.findall(r'name="([a-z_]+)"', p.read_text(encoding="utf-8"))) for s, p in SERVERS.items()}


def _all_tools() -> set[str]:
    return set().union(*_tools_by_server().values())


def _frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert m, f"{path}: frontmatter YAML absent"
    return yaml.safe_load(m.group(1))


def _cli_surface() -> tuple[set[str], set[str]]:
    text = (SRC / "cli.py").read_text(encoding="utf-8")
    commands = set(re.findall(r'add_parser\(\s*"([a-z-]+)"', text))
    flags = set(re.findall(r'"(--[a-z][a-z-]*)"', text))
    return commands, flags


@pytest.mark.parametrize("path", ALL_SKILLS, ids=lambda p: p.parent.name)
def test_frontmatter_name_and_description(path: Path) -> None:
    fm = _frontmatter(path)
    assert fm["name"] == path.parent.name
    desc = fm["description"]
    assert 50 <= len(desc) <= 1024
    assert "<" not in desc and ">" not in desc


@pytest.mark.parametrize("path", MASTER_SKILLS, ids=lambda p: p.parent.name)
def test_master_descriptions_have_triggers_and_exclusions(path: Path) -> None:
    desc = _frontmatter(path)["description"]
    assert "À utiliser pour" in desc
    assert "Ne pas utiliser" in desc
    other = "software-specification-discovery" if path == AUDIT else "software-architecture-audit"
    assert other in desc, "chaque skill maître doit renvoyer vers l'autre pour éviter le recouvrement"


@pytest.mark.parametrize("path", ALL_SKILLS, ids=lambda p: p.parent.name)
def test_server_qualified_tools_exist_on_that_server(path: Path) -> None:
    by_server = _tools_by_server()
    text = path.read_text(encoding="utf-8")
    for server, tool in re.findall(r"(myarchitec-(?:repo|tools|report)):([a-z_]+)", text):
        assert tool in by_server[server], f"{path.parent.name}: {server}:{tool} n'existe pas sur ce serveur"


@pytest.mark.parametrize("path", ALL_SKILLS, ids=lambda p: p.parent.name)
def test_cited_tool_names_are_registered(path: Path) -> None:
    tools = _all_tools()
    cited = set(re.findall(r"`([a-z][a-z_]+)(?:\(|`)", path.read_text(encoding="utf-8")))
    tool_like = {c for c in cited if c.startswith(TOOL_PREFIXES)} - NON_MYARCHITEC_TOOLS
    unknown = sorted(c for c in tool_like if c not in tools)
    assert not unknown, f"{path.parent.name}: outils cités mais non enregistrés : {unknown}"


@pytest.mark.parametrize("path", MASTER_SKILLS, ids=lambda p: p.parent.name)
def test_cli_commands_and_flags_exist(path: Path) -> None:
    commands, flags = _cli_surface()
    text = path.read_text(encoding="utf-8")
    for cmd in re.findall(r"`myarchitec ([a-z-]+)", text):
        assert cmd in commands, f"commande CLI inconnue : myarchitec {cmd}"
    for line in re.findall(r"`myarchitec [^`]+`", text):
        for flag in re.findall(r"(--[a-z][a-z-]*)", line):
            assert flag in flags, f"option CLI inconnue : {flag} dans {line}"


def test_audit_skill_governance_matches_code() -> None:
    from myarchitec.common import governance

    text = AUDIT.read_text(encoding="utf-8")
    for label in (governance.CAT_GO, governance.CAT_GO_WITH_RESERVES, governance.CAT_UNDETERMINED, governance.CAT_NO_GO):
        assert f"`{label}`" in text, f"verdict CAT absent du skill : {label}"
    pct = int(round(governance.MIN_SIGNIFICANT_COVERAGE * 100))
    assert f"{pct} %" in text and "N/S" in text
    labels_src = (SRC / "common" / "labels.py").read_text(encoding="utf-8")
    assert "not_verifiable_rate > 0.25" in labels_src and "> 25 %" in text
    assert "weighted_requirements_v1.2" in labels_src and "weighted_requirements_v1.2" in text


def test_audit_skill_referential_counts_match_yaml() -> None:
    ref_dir = SKILLS / "software-architecture-audit" / "referentiels"
    ids: dict[str, set[str]] = {}
    for f in ref_dir.glob("*.yaml"):
        ids[f.stem] = set(re.findall(r"^\s*-?\s*id:\s*([A-Z]+-\d{3})", f.read_text(encoding="utf-8"), re.M))
    default = ids["core"] | ids["pack-enterprise-vap"]
    total = set().union(*ids.values())
    text = AUDIT.read_text(encoding="utf-8")
    assert f"{len(default)} exigences" in text
    assert f"{len(total)} exigences" in text
    packs = [k for k in ids if k.startswith("pack-") and k != "pack-enterprise-vap"]
    assert f"{len(packs)} packs" in text


def test_spec_subskills_match_topology_recommendations() -> None:
    topo = (SRC / "repo_mcp" / "topology.py").read_text(encoding="utf-8")
    recommended = set(re.findall(r'"(spec-[a-z-]+)"', topo))
    on_disk = {p.parent.name for p in SKILLS.glob("spec-*/SKILL.md")}
    listed = set(re.findall(r"skills/(spec-[a-z-]+)/SKILL\.md", SPEC.read_text(encoding="utf-8")))
    assert recommended <= on_disk, f"skills recommandés sans SKILL.md : {recommended - on_disk}"
    assert listed == on_disk


def test_spec_draft_markers_cover_generator_placeholders() -> None:
    """La règle BROUILLON/INSTRUIT du skill doit reconnaître tous les marqueurs du brouillon généré."""
    text = SPEC.read_text(encoding="utf-8").lower()
    generator = (SRC / "report_mcp" / "spec_bootstrap.py").read_text(encoding="utf-8").lower()
    used = set(re.findall(r"à (compléter|détailler|préciser|vérifier)", generator))
    assert used, "le générateur ne produit plus de marqueurs : revoir la règle §1bis"
    for word in used:
        assert f"« à {word} »" in text, f"marqueur « à {word} » absent de la règle BROUILLON du skill"


def test_kex_compact_skill_only_cites_registered_tools() -> None:
    from myarchitec.common.kex_integration import build_kex_compact_skill

    procedure = json.dumps(build_kex_compact_skill(), ensure_ascii=False)
    cited = set(re.findall(r"`([a-z][a-z_]+)(?:\(|`)", procedure))
    tool_like = {c for c in cited if c.startswith(TOOL_PREFIXES)}
    assert tool_like <= _all_tools(), tool_like - _all_tools()


def test_trigger_eval_set_is_balanced() -> None:
    data = json.loads((ROOT / "tests" / "fixtures" / "skill-evals" / "trigger-evals.json").read_text(encoding="utf-8"))
    cases = data["cases"]
    queries = [c["query"] for c in cases]
    assert len(queries) == len(set(queries))
    by_expected: dict[object, int] = {}
    for c in cases:
        by_expected[c["expected"]] = by_expected.get(c["expected"], 0) + 1
        assert c["expected"] in (None, "software-architecture-audit", "software-specification-discovery")
    assert by_expected.get("software-architecture-audit", 0) >= 6
    assert by_expected.get("software-specification-discovery", 0) >= 6
    assert by_expected.get(None, 0) >= 5


def test_spec_skill_completeness_status_matches_model() -> None:
    from typing import get_args

    from myarchitec.common.models import SpecTraceability

    field = SpecTraceability.model_fields["completeness_status"]
    values = set(get_args(field.annotation))
    assert values == {"draft", "instructed"}
    text = SPEC.read_text(encoding="utf-8")
    assert "`completeness_status`" in text and "`draft_markers`" in text
    assert '`completeness_status == "instructed"`' in text
