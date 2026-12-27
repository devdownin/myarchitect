"""Contrôle de l'usage du LLM : budget de lecture, suivi par document, plafonds des piles Docker."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re

import pytest
import yaml

from myarchitec.cli import main
from myarchitec.common.errors import AuditError
from myarchitec.common.kex_integration import KEX_DECISION_TOOLS, build_kex_skills_catalog, probe_kex_integration
from myarchitec.common.llm_usage import DEPTH_LINES, load_usage, record_usage, usage_report
from myarchitec.repo_mcp.reading_plan import _by_file, _read_once, _spans, _within, build_reading_plan, record_source_notes
from myarchitec.unified_mcp.server import TOOLSET_GROUPS, _slim, create_unified_server

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = """package shop;

@RestController
public class C{i} {{
    @PostMapping("/things{i}")
    public String create(String body) {{
{body}
        return body;
    }}
}}
"""


@pytest.fixture
def big(tmp_path: Path) -> Path:
    """Vingt routes d'écriture de 80 lignes : le budget rapide ne peut pas tout prendre."""
    src = tmp_path / "repo" / "src/main/java/shop"
    src.mkdir(parents=True)
    for i in range(20):
        body = "\n".join(f"        step{i}_{n}(body);" for n in range(80))
        (src / f"C{i}.java").write_text(CONTROLLER.format(i=i, body=body), encoding="utf-8")
    return tmp_path / "repo"


def _note(i: int, quote: str = "") -> dict[str, object]:
    return {"kind": "flow", "subject": f"POST /things{i}", "statement": "Enregistre une chose puis rend le texte reçu.",
            "evidence": [f"src/main/java/shop/C{i}.java:5-20"], "quote": quote or "public String create(String body)"}


def test_le_budget_borne_les_lignes_et_dit_ce_qui_reste(big: Path, tmp_path: Path) -> None:
    quick, full = (build_reading_plan(big, limit=40, depth=d) for d in ("quick", "full"))
    assert quick["budget"]["left_to_read"]["lines"] <= DEPTH_LINES["quick"] < full["budget"]["left_to_read"]["lines"]
    assert quick["budget"]["left_out"] == full["coverage"]["total"] - quick["coverage"]["total"] > 0
    assert "laissé(s) de côté" in quick["next_step"] and full["budget"]["left_out"] == 0
    assert quick["budget"]["left_to_read"]["estimated_tokens"] > 0


def test_un_passage_partage_ne_compte_qu_une_fois() -> None:
    targets = [{"kind": "flow", "read": ["a.java:1-100"]}, {"kind": "usecase", "read": ["a.java:1-100"]}, {"kind": "rule", "read": ["b.java:1-100"]}]
    assert len(_within(targets, 300)) == 3 and len(_spans(targets[0])) == 100
    assert [t["kind"] for t in _within([*targets, {"kind": "flow", "read": ["c.java:1-150"]}], 300)] == ["flow", "usecase", "rule"]


def test_le_plan_ne_change_pas_quand_la_lecture_avance(big: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    before = build_reading_plan(big, out, limit=40, depth="quick")
    first = next(t["subject"] for t in before["next"] if t["kind"] == "flow")
    done = record_source_notes(big, out, [_note(int(first.rpartition("things")[2]))], reader="m", depth="quick")
    after = build_reading_plan(big, out, limit=40)  # le choix est gardé sans le répéter
    assert after["budget"]["depth"] == done["budget"]["depth"] == "quick"
    assert after["coverage"]["total"] == before["coverage"]["total"] and after["coverage"]["explained"] == 1


def test_ordre_des_reglages(big: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert build_reading_plan(big)["budget"]["depth"] == "standard"
    monkeypatch.setenv("MYARCHITEC_READING_DEPTH", "full")
    assert build_reading_plan(big)["budget"]["depth"] == "full"
    (big / "myarchitec.yml").write_text("version: 1\nreading_depth: quick\n", encoding="utf-8")
    assert build_reading_plan(big)["budget"]["depth"] == "quick"
    assert build_reading_plan(big, depth="standard")["budget"]["depth"] == "standard"
    with pytest.raises(AuditError, match="Profondeur"):
        build_reading_plan(big, depth="rapide")


def test_suivi_par_document_et_par_modele(big: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out"
    record_source_notes(big, out, [_note(1), _note(2, "texte absent du code")], reader="modele-a")
    record_source_notes(big, out, [_note(3)], reader="modele-a")
    [event] = load_usage(out)["events"]
    assert (event["accepted"], event["refused"], event["lines"], event["model"]) == (2, 1, 32, "modele-a")
    docs = {d["document"]: d for d in usage_report(out)["documents"]}
    assert docs["DAA"]["notes"] == 2 and docs["DAT"]["notes"] == 0  # un flux n'entre pas dans le DAT
    assert docs["DAA"]["stale"] is None, "sans la source, une lecture périmée est inconnue, pas absente"
    changed = big / "src/main/java/shop/C1.java"
    changed.write_text(changed.read_text(encoding="utf-8").replace("step1_0", "autre"), encoding="utf-8")
    assert main(["code-notes", str(out), "--source", str(big), "--usage", "--json"]) == 0
    assert {d["document"]: d["stale"] for d in json.loads(capsys.readouterr().out)["documents"]}["DAA"] == 1
    text = (out / "usage-llm.md").read_text(encoding="utf-8")
    assert "modele-a" in text and "Il ne voit ni ses jetons" in text


def test_un_audit_range_a_cote_partage_le_suivi(tmp_path: Path) -> None:
    record_usage(tmp_path, "reading", model="m", accepted=1)
    (tmp_path / "audit").mkdir()
    record_usage(tmp_path / "audit", "examination", model="m", accepted=2)
    assert [e["activity"] for e in load_usage(tmp_path)["events"]] == ["reading", "examination"]


def test_les_piles_docker_plafonnent_les_jetons() -> None:
    env = yaml.safe_load((ROOT / "docker-compose.kex-anharness.yml").read_text(encoding="utf-8"))["services"]["kex-anharness"]["environment"]
    for name in ("DAILYLIMIT", "TENANTDAILYLIMIT", "TASKLIMIT"):
        assert int(env[f"KEX_AGENT_TOKENBUDGET_{name}"].rpartition(":-")[2].rstrip("}")) > 0
    example = (ROOT / ".env.kex-anharness.example").read_text(encoding="utf-8")
    assert "KEX_DAILY_TOKEN_LIMIT=3000000" in example and "MYARCHITEC_READING_DEPTH=standard" in example


@pytest.mark.parametrize(("limit", "warned"), [(0, True), (3_000_000, False)])
def test_la_sonde_montre_les_jetons_et_signale_l_absence_de_plafond(limit: int, warned: bool) -> None:
    def fetch(url: str, _h: dict[str, str], _t: int) -> tuple[int, str]:
        if url.endswith("/servers"):
            return 200, json.dumps([{"connection": "myarchitec", "initialized": True, "tools": [{"name": "x"}]}])
        if url.endswith("/budgets"):
            return 200, json.dumps({"tenantToday": {"tokens": 1200, "costMicros": 0}, "task": None, "limits": {"tenantDailyTokens": limit, "taskTokens": 5}})
        return 404, "{}"

    res = probe_kex_integration("http://kex:8081", "cle", fetch_fn=fetch)
    assert res["token_budget"] == {"used_today": 1200, "daily_limit": limit, "exchange_limit": 5}
    assert any("Aucun plafond" in w for w in res["warnings"]) is warned


def test_les_passages_voisins_se_lisent_une_fois() -> None:
    plan = [{"subject": "A", "read": ["x.java:1-40"]}, {"subject": "B", "read": ["y.java:5-9"]}, {"subject": "C", "read": ["x.java:30-60"]}, {"subject": "D", "read": ["x.java:300-320"]}]
    assert [t["subject"] for t in _by_file(plan)] == ["A", "C", "D", "B"]
    assert _read_once(plan) == [{"read": "x.java:1-60", "for": ["A", "C"]}, {"read": "x.java:300-320", "for": ["D"]}, {"read": "y.java:5-9", "for": ["B"]}]


def test_un_gros_fichier_ne_repousse_pas_les_autres() -> None:
    plan = [*({"subject": f"x{i}", "read": [f"x.java:{i}"]} for i in range(1, 9)), {"subject": "autre", "read": ["y.java:1"]}]
    assert [t["subject"] for t in _by_file([plan[0], plan[8], *plan[1:8]])].index("autre") == 5


def test_mise_a_jour_ne_rend_que_les_lectures_perimees(big: Path, tmp_path: Path) -> None:
    out, src = tmp_path / "out", big / "src/main/java/shop"
    record_source_notes(big, out, [_note(1), _note(2), _note(3)], reader="m")
    assert build_reading_plan(big, out, changed_only=True)["next"] == []
    changed = src / "C1.java"
    changed.write_text("// entête\n" * 30 + changed.read_text(encoding="utf-8").replace("step1_0(", "autre("), encoding="utf-8")
    (src / "C3.java").unlink()
    plan = build_reading_plan(big, out, changed_only=True)
    [again] = plan["next"]
    assert again["subject"] == "POST /things1" and again["previous"].startswith("Enregistre une chose") and plan["remaining"] == 1
    start, end = map(int, again["read"][0].rpartition(":")[2].split("-"))
    assert start <= 36 <= end, "le passage déplacé est retrouvé par l'extrait cité"
    assert [g["subject"] for g in plan["gone"]] == ["POST /things3"]
    record_source_notes(big, out, [{**_note(1), "evidence": ["src/main/java/shop/C1.java:35-50"]}], reader="m")
    assert build_reading_plan(big, out, changed_only=True)["remaining"] == 0
    with pytest.raises(AuditError, match="output_dir"):
        build_reading_plan(big, changed_only=True)


def test_le_toolset_essentiel_couvre_les_competences() -> None:
    names = {t.name for t in asyncio.run(create_unified_server().list_tools())}
    cited = {n for n in names if any(re.search(rf"\b{n}\b", md) for md in build_kex_skills_catalog()[1].values())}
    essential = TOOLSET_GROUPS["essential"]
    assert essential <= names and cited | set(KEX_DECISION_TOOLS) <= essential
    compose = (ROOT / "docker-compose.kex-anharness.yml").read_text(encoding="utf-8")
    assert "${MYARCHITEC_TOOLSETS:-essential,argos,kafka}" in compose


def test_contrats_alleges_et_null_toujours_accepte(big: Path) -> None:
    server = create_unified_server(toolsets="essential")
    tool = next(t for t in asyncio.run(server.list_tools()) if t.name == "get_reading_plan")
    schema = tool.model_dump(mode="json", by_alias=True)["inputSchema"]
    assert "title" not in schema and _slim({"properties": {"title": {"title": "Title", "type": "string"}}}) == {"properties": {"title": {"type": "string"}}}
    assert schema["properties"]["ref"] == {"type": "string"} and schema["properties"]["limit"]["default"] == 10
    result = asyncio.run(server.call_tool("get_reading_plan", {"source_path": str(big), "ref": None, "depth": None}))
    assert "next_step" in str(result)
