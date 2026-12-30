"""Réponses humaines, réglages du projet, saisies conservées, synthèse et preuves cliquables."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import subprocess

from docx import Document
import pytest

from myarchitec.cli import main, run_analyze
from myarchitec.common.answers import ANSWERS_FILENAME, TOPICS, merge_books, parse_answers, write_answers_template
from myarchitec.common.errors import AuditError
from myarchitec.common.evidence_links import EvidenceLinker, detect_forge, normalize_remote
from myarchitec.common.project import CONFIG_TEMPLATE, ProjectConfig, load_project, parse_config
from myarchitec.daa import generate_daa
from myarchitec.dat import generate_dat
from myarchitec.repo_mcp.purpose import readme_purpose
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.dossier_front import build_synthesis, render_synthesis, top_risks

TODAY = date.today().isoformat()


def _answer(key: str, answer: str = "Oui.", **extra: str) -> str:
    fields = {"answer": f'"{answer}"', "author": "Ana", "date": TODAY, **extra}
    return f"  - id: {key}\n" + "".join(f"    {k}: {v}\n" for k, v in fields.items())


def _file(*entries: str) -> str:
    return "version: 1\nanswers:\n" + "".join(entries)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    java = root / "src" / "main" / "java" / "com" / "acme"
    java.mkdir(parents=True)
    (java / "OrderController.java").write_text(
        "package com.acme;\nimport org.springframework.beans.factory.annotation.Autowired;\n"
        "import org.springframework.web.bind.annotation.*;\n@RestController @RequestMapping(\"/orders\")\npublic class OrderController {\n"
        "  @Autowired private OrderService service;\n  @GetMapping public String list() { return service.list(); }\n}\n", encoding="utf-8")
    (java / "OrderService.java").write_text("package com.acme;\npublic class OrderService { public String list() { return \"\"; } }\n", encoding="utf-8")
    (java / "Order.java").write_text("package com.acme;\nimport jakarta.persistence.*;\n@Entity public class Order { @Id Long id; }\n", encoding="utf-8")
    (root / "README.md").write_text("# Shop\n\nShop gère les commandes des clients professionnels.\n", encoding="utf-8")
    (root / "pom.xml").write_text("<project><parent><artifactId>spring-boot-starter-parent</artifactId></parent><artifactId>shop</artifactId></project>",
                                  encoding="utf-8")
    return root


# --- Lecture des réponses ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("entry", "expected"), [
    ("  - id: donnees.sensibles\n    answer: Aucune\n    date: 2026-01-02\n", "`author`"),
    ("  - id: donnees.sensibles\n    answer: Aucune\n    author: Ana\n", "`date`"),
    (_answer("donnees.sensible"), "ne correspond à aucune question"),
    (_answer("donnees.sensibles", date="2999-01-01"), "futur"),
    (_answer("donnees.sensibles", status="compliant"), "n'a pas de `status`"),
    (_answer("OPS-003", status="ok"), "inconnu"),
    (_answer("OPS-003", answer="", status="compliant"), "qui le justifie"),
    (_answer("securite.secrets", answer="password = Sup3rS3cret!Value42"), "secret"),
])
def test_reponse_incomplete_ecartee_avec_sa_ligne(entry: str, expected: str) -> None:
    book = parse_answers(_file(entry))
    assert not book.answers
    (problem,) = book.problems
    assert expected in problem and f"{ANSWERS_FILENAME}:3" in problem
    assert "Sup3r" not in problem


def test_questions_en_attente_silencieuses_et_yaml_casse_signale() -> None:
    assert parse_answers(_file("  - id: donnees.sensibles\n    answer: ''\n    author: ''\n")).problems == []
    assert parse_answers("answers:\n").problems == [] and parse_answers("").problems == []
    assert "ligne 2" in parse_answers("answers:\n  - id: [}\n").problems[0]
    assert parse_answers("- a\n").problems


def test_reponse_ancienne_et_conflit_entre_fichiers() -> None:
    old = parse_answers(_file(_answer("donnees.sensibles", date="2020-01-01")))
    assert old.answers["donnees.sensibles"].stale
    book = merge_books([parse_answers(_file(_answer("donnees.sensibles", answer="A")), "un.yml"),
                        parse_answers(_file(_answer("donnees.sensibles", answer="B")), "deux.yml")])
    assert book.answers["donnees.sensibles"].answer == "A" and "`deux.yml:3` est ignorée" in book.problems[0]


def test_modele_complete_sans_toucher_a_l_existant(tmp_path: Path) -> None:
    path = tmp_path / ANSWERS_FILENAME
    q = [{"topic": "donnees.sensibles", "question": 'Le "RGPD" : lequel ?', "recipient": "DPO"}]
    assert write_answers_template(path, q) == 1
    kept = path.read_text(encoding="utf-8").replace('answer: ""', 'answer: "Oui"  # vu avec Léa')
    path.write_text(kept, encoding="utf-8")
    assert write_answers_template(path, [*q, {"topic": "OPS-003", "question": "PRA", "recipient": "Exploitation"}]) == 1
    text = path.read_text(encoding="utf-8")
    assert text.startswith(kept) and "id: OPS-003" in text
    assert write_answers_template(path, q) == 0
    # Une liste qui n'est pas en fin de fichier ne peut pas être complétée sans risque : rien n'est écrit.
    path.write_text("answers:\n  - id: donnees.sensibles\nautre: 1\n", encoding="utf-8")
    assert write_answers_template(path, [{"topic": "OPS-003", "question": "PRA", "recipient": "x"}]) == 0


# --- DAA et DAT ---------------------------------------------------------------------------------------------


def test_reponse_reprise_dans_le_daa_et_le_dat(repo: Path, tmp_path: Path) -> None:
    (repo / ANSWERS_FILENAME).write_text(_file(
        _answer("donnees.sensibles", answer="Nom et adresse | 3 ans"), _answer("exploitation.reprise", answer="RTO 4 h, RPO 15 min"),
        _answer("donnees.chiffrement", answer="TLS 1.3", date="2020-01-01")), encoding="utf-8")
    daa = json.loads(Path(generate_daa(repo, tmp_path / "o" / "daa", formats=["json", "md"])["generated_files"]["json"]).read_text(encoding="utf-8"))
    md = (tmp_path / "o" / "daa" / "daa.md").read_text(encoding="utf-8")
    assert [a["topic"] for a in daa["answers"]] == ["donnees.sensibles"]
    assert "donnees.sensibles" not in {q["topic"] for q in daa["questions"]}
    assert r"Nom et adresse \| 3 ans | Ana" in md and "Réponses apportées" in md
    dat = generate_dat(repo, tmp_path / "o" / "dat")
    k = json.loads(Path(dat["generated_files"]["json"]).read_text(encoding="utf-8"))
    assert {a["topic"] for a in k["answered_questions"]} == {"donnees.sensibles", "exploitation.reprise", "donnees.chiffrement"}
    axes = {a["axis"]: a for a in k["security"]["axes"]}
    assert axes["Classification & sensibilité des données"]["qualification"] == "DECLARED"
    assert axes["Chiffrement au repos et en transit"]["qualification"] == "STALE"
    assert "RTO 4 h, RPO 15 min" in {o["value"] for o in k["quality_dex"]["declared_objectives"]}
    assert not any(m.startswith("RTO") for m in k["quality_dex"]["missing_items"])
    text = Path(dat["generated_files"]["md"]).read_text(encoding="utf-8")
    assert "11.4 Réponses apportées" in text and "2020-01-01 (à reconfirmer)" in text


def test_objet_declare_prime_sur_le_readme(repo: Path, tmp_path: Path) -> None:
    (repo / ANSWERS_FILENAME).write_text(_file(_answer("application.objet", answer="Vend des pièces détachées.")), encoding="utf-8")
    md = Path(generate_daa(repo, tmp_path / "daa", formats=["md"])["generated_files"]["md"]).read_text(encoding="utf-8")
    assert f"- **Objet :** Vend des pièces détachées. (Ana, {TODAY})" in md and "professionnels" not in md


def test_analyze_du_dossier_courant_et_d_une_url(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (repo / ANSWERS_FILENAME).write_text(_file(_answer("application.objet", answer="Vend des pièces."), _answer("acces.roles")), encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "a")
    monkeypatch.chdir(repo)
    assert main(["analyze", "--profile", "docs"]) == 0
    assert "Vend des pièces." in (repo / "audit-output" / "shop" / "synthese.md").read_text(encoding="utf-8")
    assert main(["analyze", repo.as_uri(), "--profile", "docs", "--out", str(tmp_path / "url")]) == 0
    assert "Vend des pièces." in (tmp_path / "url" / "synthese.md").read_text(encoding="utf-8")


def test_sujets_poses_tous_connus() -> None:
    import re

    import myarchitec.daa.generator as daa
    import myarchitec.dat.open_questions as dat

    for module in (daa, dat):
        asked = re.findall(r'"([a-z]+\.[a-z-]+)", f?"[A-ZÀ-Ü]', Path(str(module.__file__)).read_text(encoding="utf-8"))
        assert len(asked) > 8 and set(asked) <= set(TOPICS)


def test_fichiers_de_myarchitec_ne_sont_pas_des_preuves(repo: Path, tmp_path: Path) -> None:
    before = bootstrap_audit_workspace(repo, tmp_path / "a", render_png=False)
    (repo / "myarchitec.yml").write_text("project_name: shop\n", encoding="utf-8")
    (repo / ANSWERS_FILENAME).write_text(_file(_answer("exploitation.reprise", answer="Circuit breaker, idempotence, Prometheus, TODO")), encoding="utf-8")
    after = bootstrap_audit_workspace(repo, tmp_path / "b", render_png=False)
    assert before["overview"]["heuristics_by_requirement"] == after["overview"]["heuristics_by_requirement"]


# --- Audit ----------------------------------------------------------------------------------------------------


def _audit(out: Path) -> dict:
    return json.loads((out / "audit-results.json").read_text(encoding="utf-8"))


def _req(data: dict, key: str) -> dict:
    return next(e for e in data["compliance_matrix"] if e["req_id"] == key)


def test_reponses_d_audit(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    book = [_answer("STD-010", answer="Flyway en CI", status="compliant", evidence="https://wiki/flyway"),
            _answer("STD-011", answer="Appels distants dans une transaction", status="non_compliant"),
            _answer("STD-013", answer="Pas de messagerie", status="waived", expires="2999-01-01"),
            _answer("STD-005", answer="Tout est injecté par constructeur", status="compliant"),
            _answer("JAVA-001", answer="Contrôleur historique", status="contested")]
    (repo / ANSWERS_FILENAME).write_text(_file(*book), encoding="utf-8")
    notes = bootstrap_audit_workspace(repo, out, render_png=False)["overview"]["human_notes"]
    data = _audit(out)
    ok = _req(data, "STD-010")
    assert (ok["status"], ok["origin"], ok["confidence"]) == ("compliant", "human", "medium")
    assert ok["justification"].startswith(f"Déclaré par Ana le {TODAY} : Flyway en CI") and "https://wiki/flyway" in ok["justification"]
    bad = _req(data, "STD-011")
    assert bad["status"] == "non_compliant" and bad["finding_ids"] == ["F-DECL-STD-011"]
    assert _req(data, "STD-013")["human_review"]["status"] == "waived"
    # Le seul constat est contesté : plus d'écart, mais la déclaration ne vaut pas conformité ; la contradiction est dite.
    assert _req(data, "STD-005")["status"] == "not_verifiable"
    assert any("STD-005" in n and "override" in n for n in notes)
    rule = next(f for f in data["findings"] if "JAVA-001" in f["acceptance_criteria"])
    assert rule["human_review"]["status"] == "contested"

    # ``override`` assume la contradiction, et la justification garde ce que l'outil avait vu.
    book[3] = _answer("STD-005", answer="Exception validée", status="compliant", override="true")
    (repo / ANSWERS_FILENAME).write_text(_file(*book), encoding="utf-8")
    bootstrap_audit_workspace(repo, out, render_png=False)
    forced = _req(_audit(out), "STD-005")
    assert forced["status"] == "compliant" and "JAVA-001" in forced["justification"]

    # Une réponse retirée du fichier ne revient pas par l'audit précédent.
    (repo / ANSWERS_FILENAME).unlink()
    bootstrap_audit_workspace(repo, out, render_png=False)
    data = _audit(out)
    assert _req(data, "STD-010")["status"] == "not_verifiable" and _req(data, "STD-013")["human_review"]["status"] == "pending"
    assert not any(f["finding_id"].startswith("F-DECL") for f in data["findings"])
    assert all(f["human_review"]["status"] == "pending" for f in data["findings"])


def test_saisies_conservees_d_une_analyse_a_l_autre(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    bootstrap_audit_workspace(repo, out, render_png=False)
    data = _audit(out)
    _req(data, "STD-010")["justification"] = "Vu avec Léa."  # modification directe, sans changer l'origine
    data["findings"][0]["human_review"].update(status="validated", reviewer="Ana", comment="Vrai problème")
    title = data["findings"][0]["title"]
    data["findings"].append({**data["findings"][0], "finding_id": "F-900", "title": "Vu à la main", "origin": "auditor", "related_requirements": []})
    data["risks"].append({"risk_id": "R-1", "description": "Panne", "likelihood": "low", "impact": "high", "level": "medium",
                          "related_findings": [data["findings"][0]["finding_id"]]})
    (out / "audit-results.json").write_text(json.dumps(data), encoding="utf-8")
    # Un nouveau constat décale les numéros : la revue doit suivre le constat, pas son numéro.
    (repo / "src" / "main" / "java" / "com" / "acme" / "Aaa.java").write_text(
        "package com.acme;\npublic class Aaa { void f() { try { g(); } catch (Exception e) { } Thread.sleep(5); } }\n", encoding="utf-8")
    for _ in range(2):  # la reprise tient aussi à la troisième analyse
        notes = bootstrap_audit_workspace(repo, out, render_png=False)["overview"]["human_notes"]
        data = _audit(out)
        assert _req(data, "STD-010")["justification"] == "Vu avec Léa."
        by_title = {f["title"]: f for f in data["findings"]}
        assert by_title[title]["human_review"]["reviewer"] == "Ana" and by_title["Vu à la main"]["origin"] == "auditor"
        assert sum(f["title"] == "Vu à la main" for f in data["findings"]) == 1
        assert data["risks"][0]["related_findings"] == [by_title[title]["finding_id"]]
        assert notes[0].startswith("Saisies reprises de l'audit AUD-") and notes[0] in data["metadata"]["limitations"]
    bootstrap_audit_workspace(repo, out, render_png=False, keep_previous=False)
    assert all(r["origin"] == "deterministic" for r in _audit(out)["risks"])


def test_saisie_non_reprise_quand_son_constat_disparait(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    bootstrap_audit_workspace(repo, out, render_png=False)
    data = _audit(out)
    entry = _req(data, "STD-005")
    assert entry["status"] == "partially_compliant"
    entry.update(status="non_compliant", origin="auditor", justification="Trop d'injections par champ")
    (out / "audit-results.json").write_text(json.dumps(data), encoding="utf-8")
    java = repo / "src" / "main" / "java" / "com" / "acme" / "OrderController.java"
    java.write_text(java.read_text(encoding="utf-8").replace("@Autowired private", "private final"), encoding="utf-8")
    notes = bootstrap_audit_workspace(repo, out, render_png=False)["overview"]["human_notes"]
    assert _req(_audit(out), "STD-005")["status"] != "non_compliant" and any("STD-005" in n and "réévaluer" in n for n in notes)


# --- Réglages -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("text", "expected"), [
    ("packz: [core]", "clé inconnue `packz`"), ("profile: complet", "attendu : auto, full"), ("with_specs: oui", "true` ou `false"),
    ("logo: ../../secret.png", "relatif au dépôt"), ("logo: /etc/x.png", "relatif au dépôt"), ("daa_formats: [pdf]", "pdf"),
    ("exclude: 3", "liste de textes"), ("a: [", "YAML invalide ligne"), ("allow_exec: true", "clé inconnue"), ("version: 2", "version: 1"),
])
def test_reglage_faux_refuse_avec_un_message_precis(text: str, expected: str) -> None:
    with pytest.raises(AuditError) as err:
        parse_config(text)
    assert expected in err.value.message


def test_modele_de_reglages_valide_et_equivalent_a_vide() -> None:
    assert parse_config(CONFIG_TEMPLATE) == parse_config("") == ProjectConfig()
    import re

    active = re.sub(r"^# (?=[a-z_]+:|  - )", "", CONFIG_TEMPLATE, flags=re.M)
    assert parse_config(active).logo == "docs/logo.png"


def test_analyze_applique_les_reglages(repo: Path, tmp_path: Path) -> None:
    from PIL import Image

    (repo / "legacy").mkdir()
    (repo / "legacy" / "Old.java").write_text("package old;\nimport jakarta.persistence.*;\n@Entity public class Old { @Id Long id; }", encoding="utf-8")
    Image.new("RGB", (40, 20), "navy").save(repo / "logo.png")
    (repo / "myarchitec.yml").write_text("project_name: Boutique\nprofile: docs\nexclude: [legacy/]\nlogo: logo.png\ndaa_formats: [json, docx]\n",
                                         encoding="utf-8")
    out = tmp_path / "out"
    res = run_analyze(str(repo), output_dir=out)
    assert res["profile"] == "docs" and not (out / "audit-results.json").exists()
    assert not (out / "daa" / "daa.html").exists() and res["artifacts"]["daa_html"] is None
    k = json.loads((out / "daa" / "daa-knowledge.json").read_text(encoding="utf-8"))
    assert k["project_name"] == "Boutique" and [e["name"] for e in k["data_model"]["entities"]] == ["Order"]
    assert any("Logo du projet" in s._inline.docPr.get("descr", "") for s in Document(str(out / "daa" / "daa.docx")).inline_shapes)
    # La ligne de commande l'emporte.
    assert run_analyze(str(repo), output_dir=tmp_path / "x", profile="full")["profile"] == "full"
    assert "legacy/Old" not in (tmp_path / "x" / "audit-results.json").read_text(encoding="utf-8")


def test_init_ne_remplace_jamais(tmp_path: Path) -> None:
    assert main(["init", str(tmp_path)]) == 0
    path = tmp_path / "myarchitec.yml"
    path.write_text("project_name: A\n", encoding="utf-8")
    assert main(["init", str(tmp_path)]) == 0 and path.read_text(encoding="utf-8") == "project_name: A\n"


# --- Preuves cliquables ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(("remote", "web", "forge"), [
    ("https://user:ghp_token@github.com/acme/shop.git", "https://github.com/acme/shop", "github"),
    ("git@gitlab.com:groupe/sous/shop.git", "https://gitlab.com/groupe/sous/shop", "gitlab"),
    ("ssh://git@gitlab.acme.fr:2222/g/shop.git", "https://gitlab.acme.fr/g/shop", "gitlab"),
    ("git@ssh.dev.azure.com:v3/org/proj/shop", "https://dev.azure.com/org/proj/_git/shop", "azure"),
    ("https://git.acme.fr/shop", "https://git.acme.fr/shop", None),
])
def test_adresse_de_forge_sans_identifiant(remote: str, web: str, forge: str | None) -> None:
    assert normalize_remote(remote) == web and detect_forge(web) == forge


def test_adresse_locale_sans_lien() -> None:
    assert normalize_remote("/srv/git/shop.git") is None and normalize_remote("file:///srv/x") is None


def test_liens_seulement_vers_un_fichier_du_commit() -> None:
    linker = EvidenceLinker("https://github.com/a/b", "github", "c" * 40, frozenset({"src/A b.java", "src/A.java", "README.md"}))
    base = f"https://github.com/a/b/blob/{'c' * 40}/"
    assert linker.url("src/A.java:3-9") == base + "src/A.java#L3-L9" and linker.url("README.md:2") == base + "README.md?plain=1#L2"
    assert linker.url("src/B.java:3") is None and linker.url("GET /src/A.java") is None
    page = linker.html('<p><code>src/<wbr>A.java:3</code> <code>&lt;b&gt;</code></p><pre><code>src/A.java</code></pre>'
                       '<a href="#x"><code>src/A.java</code></a><script>"<code>src/A.java</code>"</script>')
    assert page.count('class="evidence"') == 1 and "src/<wbr>A.java:3</code></a>" in page
    gitlab = EvidenceLinker("https://gitlab.com/a/b", "gitlab", "c", frozenset({"x.cs"}))
    assert gitlab.url("x.cs:1-2") == "https://gitlab.com/a/b/-/blob/c/x.cs#L1-2"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True, capture_output=True)


def test_pas_de_lien_vers_un_commit_non_publie_ni_un_fichier_modifie(repo: Path, tmp_path: Path) -> None:
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "a")
    _git(repo, "remote", "add", "origin", "https://github.com/acme/shop.git")
    assert load_project(repo).linker is None
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / "README.md").write_text("# Shop\n\nAutre texte, avec une ligne en moins.\n", encoding="utf-8")
    linker = load_project(repo).linker
    assert linker is not None and linker.url("pom.xml:1") and linker.url("README.md:3") is None
    out = tmp_path / "daa"
    generate_daa(repo, out)
    assert "https://github.com/acme/shop/blob/" in (out / "daa.html").read_text(encoding="utf-8")
    rels = Document(str(out / "daa.docx")).part.rels.values()
    assert any(r.is_external and r.target_ref.startswith("https://github.com/acme/shop/blob/") for r in rels)


# --- Synthèse et questions ------------------------------------------------------------------------------------


@pytest.mark.parametrize(("text", "expected"), [
    ("# X\n[![Build](a)](b)\n\nX gère les **commandes** des [clients](u) pro. Suite.\n", ("X gère les commandes des clients pro. Suite.", 4)),
    ("# X\n\n## Install\n\nCette partie explique comment installer le produit.\n", None),
    ("# X\n\nThis project was bootstrapped with Create React App. Enjoy it.\n", None),
    ("# X\n\n```\nDu code qui ressemble à une phrase complète ici.\n```\n", None),
    ("# X\n\n## About\n\nX is a payment processor for small shops.\n", ("X is a payment processor for small shops.", 5)),
])
def test_objet_lu_dans_le_readme(text: str, expected: tuple[str, int] | None) -> None:
    assert readme_purpose(text) == expected


def test_analyze_ecrit_synthese_questions_et_modele(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    res = run_analyze(str(repo), output_dir=out, profile="full")
    synthesis = (out / "synthese.md").read_text(encoding="utf-8")
    assert "« Shop gère les commandes des clients professionnels. » (`README.md:3`)" in synthesis
    assert "## Décisions attendues" in synthesis and "Sans elle, le CAT ne peut pas statuer" in synthesis
    questions = (out / "questions.md").read_text(encoding="utf-8")
    ids = [ln.split("`")[1] for ln in questions.splitlines() if ln.startswith("| `")]
    assert len(ids) == len(set(ids)) and {"donnees.sensibles", "architecture.decisions", "STD-010"} <= set(ids)
    assert Path(res["artifacts"]["synthesis_docx"]).is_file() and Path(res["artifacts"]["questions_docx"]).is_file()
    index = (out / "dossier-index.md").read_text(encoding="utf-8")
    assert index.index("synthese.docx") < index.index("daa/daa.md")

    # Compléter le modèle du dossier de sortie suffit : la réponse est reprise et la question disparaît.
    path = out / ANSWERS_FILENAME
    text = path.read_text(encoding="utf-8")
    at = text.index("id: donnees.sensibles")
    block = text[at:].split("  - id:")[1 if text[at:].startswith("  - id:") else 0]
    filled = block.replace('answer: ""', 'answer: "Aucune"').replace('author: ""', 'author: "Ana"').replace('date: ""', f"date: {TODAY}")
    path.write_text(text.replace(block, filled), encoding="utf-8")
    run_analyze(str(repo), output_dir=out, profile="full")
    assert "`donnees.sensibles`" not in (out / "questions.md").read_text(encoding="utf-8")
    assert 'answer: "Aucune"' in path.read_text(encoding="utf-8")


def test_risques_graves_varies_sans_ceux_qui_sont_ecartes() -> None:
    def finding(n: int, domain: str, severity: str, **review: str) -> dict:
        return {"title": f"R{n}", "domain": domain, "severity": severity, "confidence": "medium", "occurrences": 1, "origin": "auditor",
                "finding_id": f"F-{n}", "proofs": [{"path": "a.java", "start_line": n}], "recommendation": "Corriger.", "human_review": {"status": "pending", **review}}

    audit = {"findings": [finding(1, "A", "high"), finding(2, "A", "high"), finding(3, "B", "medium"), finding(4, "C", "critical", status="contested"),
                          finding(5, "C", "critical", status="waived", waiver_expires_at="2000-01-01"), finding(6, "D", "low")]}
    risks, total = top_risks(audit, {}, {})
    assert [r["title"] for r in risks] == ["R5", "R1", "R2", "R3"] and total == 3
    # La cause d'un NO-GO passe en tête, quelle que soit sa gravité.
    audit["compliance_matrix"] = [{"req_id": "SC-001", "gate": "blocking_cat", "status": "non_compliant", "finding_ids": ["F-6"]}]
    assert top_risks(audit, {}, {})[0][0]["title"] == "R6"
    text = render_synthesis(build_synthesis("X", {}, {}, {}, {"questions": [], "stale": [], "requirements": []}))
    assert "Le reste n'a pas été audité" in text and "L'application" not in text
