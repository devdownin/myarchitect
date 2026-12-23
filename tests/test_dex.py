"""Dossier d'exploitation : rien d'inventé, une note qui ne se gagne pas avec du texte générique, un secret qui arrête tout."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import re
from typing import Any

from docx import Document
import pytest
import yaml

from myarchitec.cli import main
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.dex import generate_dex
from myarchitec.dex.facts import mutable_image
from myarchitec.dex.inputs import DEX_FILENAME, parse_dex_input, template
from myarchitec.dex.quality import applicable, level_of
from myarchitec.dex.priorities import defer
from myarchitec.dex.standard import ALERTS, CRITERIA, INCIDENTS, MISSING, PROCEDURES, RACI_DEFAULT, RACI_ROLES

TODAY = date(2026, 12, 23)
MANIFEST = """apiVersion: apps/v1
kind: Deployment
metadata: {name: shop, namespace: shop-prod}
spec:
  replicas: 2
  strategy: {type: RollingUpdate}
  template:
    spec:
      terminationGracePeriodSeconds: 45
      containers:
        - name: shop
          image: registry.acme.fr/shop:1.4.2
          ports: [{containerPort: 8080}]
          readinessProbe: {httpGet: {path: /actuator/health/readiness, port: 8080}, periodSeconds: 10}
          env:
            - {name: DB_PASSWORD, valueFrom: {secretKeyRef: {name: shop-db, key: password}}}
"""
LISTENER = """package com.acme;
import org.springframework.kafka.annotation.KafkaListener;
public class OrderListener { @KafkaListener(topics = "orders", groupId = "shop") public void on(String m) { } }
"""


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / "src/main/resources").mkdir(parents=True)
    (root / "deploy/prod").mkdir(parents=True)
    (root / "pom.xml").write_text(
        "<project><artifactId>shop</artifactId><version>1.4.2</version><properties><java.version>21</java.version></properties>"
        "<dependencies><dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId></dependency></dependencies></project>", encoding="utf-8")
    (root / "src/main/resources/application.yml").write_text(
        "spring:\n  datasource:\n    url: ${DB_URL:jdbc:postgresql://db/shop}\n    password: ${DB_PASSWORD:azerty-prod-42}\n", encoding="utf-8")
    (root / "deploy/prod/shop.yaml").write_text(MANIFEST, encoding="utf-8")
    return root


def _complete() -> dict[str, Any]:
    day = "2026-11-15"
    return {
        "version": 1,
        "document": {"version": "1.0", "status": "valide", "reviewed_on": day, "approvals": [
            {"domain": d, "validator": f"Équipe {d}", "status": "valide", "date": day} for d in ("applicatif", "exploitation", "infrastructure", "securite")]},
        "identity": {"cmdb_id": "APP-42", "description": "Vente en ligne", "criticality": "Haute", "application_owner": "Équipe Commerce",
                     "technical_owner": "Équipe Shop", "outage_impact": "Aucune vente"},
        "profile": {"hosting": ["kubernetes-onprem"]},
        "contacts": [{"role": f"Support {n}", "team": f"Équipe {n}", "channel": "Outil d'astreinte"} for n in ("N1", "N2", "N3")],
        "components": [{"name": "shop", "owner": "Équipe Shop"}],
        "environments": [{"name": "prod", "hosting": "Kubernetes", "version": "1.4.2", "url": "https://shop.acme.fr"}],
        "clusters": [{"name": "k8s-prod", "version": "1.34", "namespace": "shop-prod", "owner": "Plateforme"}],
        "accounts": [{"name": "shop-sa", "rights": "lecture des secrets du namespace", "owner": "Plateforme"}],
        "flows": [{"source": "shop", "destination": "PostgreSQL", "protocol": "JDBC", "port": "5432"}],
        "artifacts": [{"name": "shop", "version": "1.4.2", "pipeline": "https://ci.acme.fr/shop"}],
        "deployment": {"rollback_criteria": "5xx > 2 % pendant 5 min", "rollback_decider": "Responsable d'astreinte"},
        "secrets": [{"name": "DB_PASSWORD", "vault_ref": "vault:shop/db"}],
        "certificates": [{"name": "shop.acme.fr", "expires": "2027-09-01", "owner": "PKI"}],
        "monitoring": {"dashboards": [{"name": "Shop", "url": "https://grafana.acme.fr/d/shop"}],
                       "logs": {"location": "Loki", "search": "https://grafana.acme.fr/explore", "retention": "30 jours"},
                       "alerts": [{"id": a.id, "critical": "voir SLO", "recipient": "N1", "procedure": "OPS-004"} for a in ALERTS]},
        "continuity": {"rto": "4 h", "rpo": "15 min", "mtpd": "24 h",
                       "backups": [{"element": "PostgreSQL", "frequency": "15 min", "retention": "30 jours", "location": "Site B"}],
                       "tests": [{"kind": k, "date": day, "result": "reussi", "duration": "2 h"} for k in ("restauration", "pra")]},
        "incidents": [{"id": f"INC-{n:03d}", "scenario": i.key, "diagnosis": ["Lire les logs"], "remediation": ["Corriger"], "escalation": "N2"}
                      for n, i in enumerate(INCIDENTS, 1)],
        "raci": [{"activity": a, "roles": {r: x for r, x in zip(RACI_ROLES, letters, strict=True) if x}} for a, letters in RACI_DEFAULT],
        "procedures": [{"id": p.id, "role": "Exploitant", "steps": [{"action": "Agir", "command": "kubectl get pods -n shop-prod", "expected": "Running"}],
                        "success": "Pods prêts", "on_failure": "Escalader au N2", "tested_on": day} for p in PROCEDURES],
    }


def _save(repo: Path, data: dict[str, Any]) -> None:
    (repo / DEX_FILENAME).write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _run(repo: Path, out: Path, **kw: Any) -> tuple[dict[str, Any], str]:
    res = generate_dex(repo, out, formats=kw.pop("formats", ["md", "json"]), today=TODAY, **kw)
    return res, Path(res["generated_files"]["md"]).read_text(encoding="utf-8")


def test_catalogues_du_standard() -> None:
    assert sum(points for _k, _l, points in CRITERIA) == 100
    assert {p.id for p in PROCEDURES if p.priority == "Critique"} == {f"OPS-{n:03d}" for n in (1, 2, 3, 4, 5, 6, 10, 13, 14, 20)}
    assert len(INCIDENTS) == 13 and len(ALERTS) == 7 and len(PROCEDURES) == 20
    for activity, letters in RACI_DEFAULT:
        assert sum("A" in x.split("/") for x in letters) == 1, activity


def test_sans_donnees_le_dossier_signale_et_n_invente_pas(repo: Path, tmp_path: Path) -> None:
    res, md = _run(repo, tmp_path / "out")
    s = res["summary"]
    assert s["verdict"] == "Non conforme" and s["score"] < 30 and not s["ready"]
    assert any("OPS-006" in b for b in s["blocking"]) and any("restauration" in b for b in s["blocking"])
    assert "registry.acme.fr/shop" in md and "`deploy/prod/shop.yaml:1`" in md
    assert "HTTP /actuator/health/readiness sur 8080" in md and "45 s" in md and "deployment/shop -n shop-prod" in md
    body, annex = md.split("## Annexe D. Autres champs à renseigner")
    assert s["missing_fields"] - s["deferred_fields"] == body[:body.index("## Annexe A.")].count(MISSING) - 1 < 40 < s["deferred_fields"]
    assert MISSING not in annex and "Seuil critique" in annex
    # La valeur par défaut d'un paramètre sensible n'est écrite nulle part.
    assert "azerty" not in md + Path(res["generated_files"]["json"]).read_text(encoding="utf-8")


def test_les_points_a_traiter_passent_devant(repo: Path, tmp_path: Path) -> None:
    res, md = _run(repo, tmp_path / "out")
    q = json.loads(Path(res["generated_files"]["json"]).read_text(encoding="utf-8"))["quality"]
    items = q["priorities"]
    assert 5 <= len(items) <= 12 and [x["blocking"] for x in items] == sorted((x["blocking"] for x in items), reverse=True)
    # Chaque non-conformité bloquante est couverte par la liste.
    said = " ".join(f"{x['what']} {x['detail']}" for x in items)
    assert all(m in said for b in q["blocking"] for m in re.findall(r"^OPS-\d{3}", b))
    assert md.index("## À compléter avant la production") < md.index("## 1. Objet")
    assert f"| Identifiant CMDB | {MISSING} |" in md and "| Domaine métier |" not in md


def test_report_des_champs_vides() -> None:
    body = ["### 4.4 Flux", "", "| Source | Port | Usage |", "|---|---|---|", f"| a | {MISSING} | x \\| y |", f"| b | {MISSING} | {MISSING} |", "",
            "### 8.3 Certificats", "", f"Échéances : {MISSING}", "", "### 3.4 Validation", "", f"Validateur : {MISSING}", "",
            "```bash", f"echo {MISSING}", "```"]
    text, found = defer("4. Architecture", body)
    assert "| Source | Usage |" in text and "| a | x \\| y |" in text and "| b | – |" in text
    assert found == [("4.4 Flux", ["Port (2 lignes)", "b : Usage"], 3), ("8.3 Certificats", ["Échéances"], 1)]
    assert "_À renseigner : voir l'annexe D._" in text
    assert f"Validateur : {MISSING}" in text and f"echo {MISSING}" in text


def test_modele_a_completer_ne_rapporte_rien(repo: Path, tmp_path: Path) -> None:
    first, _ = _run(repo, tmp_path / "out")
    path = Path(first["generated_files"]["template"])
    before = path.read_text(encoding="utf-8")
    data, notes = parse_dex_input(before)
    assert not notes and not (data.procedures or data.incidents or data.contacts or data.environments or data.monitoring.alerts)
    second, _ = _run(repo, tmp_path / "out")
    assert second["summary"] == first["summary"] and "template" not in second["generated_files"]
    assert path.read_text(encoding="utf-8") == before


def test_dossier_complet_est_pret(repo: Path, tmp_path: Path) -> None:
    _save(repo, _complete())
    res, md = _run(repo, tmp_path / "out")
    s = res["summary"]
    grid = json.loads(Path(res["generated_files"]["json"]).read_text(encoding="utf-8"))["quality"]["grid"]
    assert s["score"] == 100, [g for g in grid if g["missing"]]
    assert s["blocking"] == [] and s["verdict"] == "Industrialisé" and s["status"] == "valide" and s["ready"]
    assert s["priorities"] == [] and "Aucun point en attente" in md
    assert "### OPS-006 : Retour arrière" in md and "kubectl get pods -n shop-prod" in md


@pytest.mark.parametrize(("change", "expected"), [
    (lambda d: d["procedures"].pop(5), "OPS-006 « Retour arrière » est absente."),
    (lambda d: d["procedures"][5].pop("on_failure"), "OPS-006 « Retour arrière » est incomplète (conduite en cas d'échec)."),
    (lambda d: d["continuity"]["tests"][0].update(date="2025-01-10"), "Aucune restauration réussie depuis moins d'un an"),
    (lambda d: d["continuity"]["tests"][0].update(result="echec"), "Aucune restauration réussie depuis moins d'un an"),
    (lambda d: d.update(artifacts=[{"name": "shop", "version": "latest"}]), "L'artefact `shop` est déclaré en version `latest`."),
])
def test_un_point_bloquant_l_emporte_sur_la_note(repo: Path, tmp_path: Path, change: Any, expected: str) -> None:
    data = _complete()
    change(data)
    _save(repo, data)
    s = _run(repo, tmp_path / "out")[0]["summary"]
    assert s["score"] > 90 and s["verdict"] == "Non conforme" and not s["ready"]
    assert any(b.startswith(expected) for b in s["blocking"])


def test_image_latest_bloque_en_production_seulement(repo: Path, tmp_path: Path) -> None:
    _save(repo, _complete())
    manifest = repo / "deploy/prod/shop.yaml"
    manifest.write_text(MANIFEST.replace("shop:1.4.2", "shop:latest"), encoding="utf-8")
    assert any("en production" in b for b in _run(repo, tmp_path / "a")[0]["summary"]["blocking"])
    (repo / "deploy/dev").mkdir()
    manifest.rename(repo / "deploy/dev/shop.yaml")
    assert _run(repo, tmp_path / "b")[0]["summary"]["blocking"] == []
    assert mutable_image("registry:5000/shop") and not mutable_image("shop@sha256:abc") and not mutable_image("registry:5000/shop:1.0")


def test_secret_dans_un_manifeste_bloque_sans_etre_recopie(repo: Path, tmp_path: Path) -> None:
    _save(repo, _complete())
    (repo / "deploy/prod/secret.yaml").write_text("apiVersion: v1\nkind: Secret\nmetadata: {name: s}\nstringData: {password: Tr0ub4dor-prod}\n", encoding="utf-8")
    res, md = _run(repo, tmp_path / "out", formats=["md", "json", "html", "docx"])
    assert any("deploy/prod/secret.yaml" in b for b in res["summary"]["blocking"])
    assert all(b"Tr0ub4dor" not in Path(p).read_bytes() for p in res["generated_files"].values())


def test_validation_sans_signature_reste_en_revue(repo: Path, tmp_path: Path) -> None:
    data = _complete()
    data["document"]["approvals"].pop()
    _save(repo, data)
    res, md = _run(repo, tmp_path / "out")
    assert res["summary"]["status"] == "en_revue" and not res["summary"]["ready"]
    assert "sans l'accord signé de : Sécurité" in md


def test_rubriques_conditionnelles_gardent_leur_numero(repo: Path, tmp_path: Path) -> None:
    _res, md = _run(repo, tmp_path / "a")
    assert "## 13. Exploitation Kubernetes" in md and "## 14. Supervision" in md
    assert not any(f"\n## {n}." in md for n in (10, 11, 12, 17))
    _save(repo, {"profile": {"runtimes": ["java", "dotnet"], "hosting": ["vm-linux", "vm-windows"], "iis": True}})
    java = repo / "src/main/java/com/acme/OrderListener.java"
    java.parent.mkdir(parents=True)
    java.write_text(LISTENER, encoding="utf-8")
    res, md = _run(repo, tmp_path / "b")
    assert res["summary"]["sections"] == [10, 11, 12, 17] and "## 13." not in md
    assert "Restart-WebAppPool" in md and "| `orders` | hors dépôt |" in md and any("OPS-011" in line and "À rédiger" in line for line in md.splitlines())


def test_hebergement_inconnu_n_est_pas_devine(repo: Path, tmp_path: Path) -> None:
    (repo / "deploy/prod/shop.yaml").unlink()
    res, md = _run(repo, tmp_path / "out")
    assert res["summary"]["sections"] == [] and "Hébergement inconnu, à préciser" in md and "Renseignez `profile.hosting`" in md


@pytest.mark.parametrize(("text", "message", "code"), [
    ("identity: {nom: x}", "clé inconnue", ErrorCode.INVALID_INPUT),
    ("version: 1\ncomplianceScore: 95", "clé inconnue", ErrorCode.INVALID_INPUT),
    ("parameters:\n  - {name: A, value: 'password=Tr0ub4dor-prod'}", "ligne 2", ErrorCode.SECRET_EXPOSURE_BLOCKED),
    ("clusters:\n  - name: a\n    client-key-data: LS0t", "kubeconfig", ErrorCode.SECRET_EXPOSURE_BLOCKED),
    ("not_applicable: [{id: OPS-006, reason: x, approved_by: y, date: 2026-01-01}]", "ne peut pas être déclarée sans objet", ErrorCode.INVALID_INPUT),
    ("not_applicable: [{id: OPS-010, reason: x}]", "not_applicable.0.approved_by", ErrorCode.INVALID_INPUT),
    ("procedures: [{id: OPS-001, role: a}, {id: OPS-001, role: b}]", "deux fois", ErrorCode.INVALID_INPUT),
    ("document: {reviewed_on: 2030-01-01}", "futur", ErrorCode.INVALID_INPUT),
    ("a: [", "YAML invalide", ErrorCode.INVALID_INPUT),
])
def test_fichier_refuse_avec_un_message_precis(text: str, message: str, code: ErrorCode) -> None:
    with pytest.raises(AuditError) as err:
        parse_dex_input(text, today=TODAY)
    assert message in err.value.message and err.value.code == code and "Tr0ub4dor" not in err.value.message


def test_numero_mobile_retire_et_phrase_sur_un_secret_acceptee() -> None:
    data, notes = parse_dex_input("contacts: [{role: Support N1, team: 'Équipe A', channel: '06 12 34 56 78'}]\n"
                                  "deployment: {impact: 'Renouveler le secret : voir le coffre'}", today=TODAY)
    assert "12 34" not in str(data) and notes and "coffre" in str(data.deployment.impact)


def test_derogation_justifiee(repo: Path, tmp_path: Path) -> None:
    data = _complete()
    data["procedures"] = [p for p in data["procedures"] if p["id"] != "OPS-020"]
    data["not_applicable"] = [{"id": "OPS-020", "reason": "Un seul site", "approved_by": "RSSI", "date": "2026-10-01"}]
    _save(repo, data)
    res, md = _run(repo, tmp_path / "out")
    assert res["summary"]["ready"] and "Sans objet : Un seul site" in md and "par RSSI le 2026-10-01" in md


def test_seuils_sans_trou_ni_arrondi_flatteur() -> None:
    assert [level_of(x) for x in (59.99, 60, 79.6, 80, 89.99, 90)] == [
        "Insuffisant", "Partiellement exploitable", "Partiellement exploitable", "Conforme", "Conforme", "Industrialisé"]


def test_word_et_html(repo: Path, tmp_path: Path) -> None:
    data = _complete()
    data["identity"]["domain"] = "<script>alert(1)</script> | Vente"
    data["identity"].pop("cmdb_id")
    _save(repo, data)
    res, _ = _run(repo, tmp_path / "dex", formats=["md", "docx", "html"])
    page = Path(res["generated_files"]["html"]).read_text(encoding="utf-8")
    assert "<script>alert(1)" not in page and "&lt;script&gt;" in page
    assert page.index('id="annexe-a"') < page.index('id="s1"') and '<h3 id="ops-006">' in page and '<a href="#ops-006">OPS-006</a>' in page
    assert "btn-copy" in page and "@media print" in page and 'src="http' not in page
    doc = Document(res["generated_files"]["docx"])
    cells = [r for t in doc.tables for c in t._cells for p in c.paragraphs for r in p.runs if r.text == MISSING]
    assert cells and all(r.font.highlight_color is not None for r in cells)
    texts = [p.text for p in doc.paragraphs]
    assert "Annexe A. Fiche d'astreinte" in texts and "kubectl get pods -n shop-prod" in texts


def test_cli(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["dex", str(repo), "--out", str(tmp_path / "o"), "--formats", "md,json"]
    assert main(args) == 0 and "Non conforme" in capsys.readouterr().out
    assert main([*args, "--fail-on-blocking"]) == 2
    assert main([*args, "--data", str(tmp_path / "absent.yml")]) == 1
    assert main(["dex", str(repo), "--out", str(tmp_path / "p"), "--formats", "pdf"]) == 1


def test_modele_limite_au_profil() -> None:
    need = applicable({"async": False, "kubernetes": False})
    text = template(need["procedures"], need["alerts"], need["incidents"])
    assert "OPS-011" not in text and "MON-007" not in text and "oomkilled" not in text and "OPS-010" in text


def test_analyze_produit_le_dex(repo: Path, tmp_path: Path) -> None:
    assert main(["analyze", str(repo), "--out", str(tmp_path / "all"), "--profile", "full"]) == 0
    assert (tmp_path / "all/dex/dex.html").is_file() and "dex/dex.docx" in (tmp_path / "all/dossier-index.md").read_text(encoding="utf-8")
    assert "dex/dex.html" in (tmp_path / "all/dat/dat.html").read_text(encoding="utf-8")
    assert not any(f.name == DEX_FILENAME for f in iter_audit_files(repo))
