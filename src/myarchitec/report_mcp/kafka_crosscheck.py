"""Importe le croisement « code × cluster » d'Argos Supervisor (``kafka_topology_crosscheck``) en constats candidats.

Le croisement compare les flux Kafka du code, lus par ``kafka_flow_graph``, avec ce qu'Argos Explorer observe dans un cluster réel. Ses écarts deviennent des constats ``origin="tool"``,
``human_review=pending`` — des propositions, jamais des verdicts. Ce que l'import s'interdit :

- conclure d'un relevé partiel — un verdict « non retrouvé dans un relevé partiel », un groupe que le
  code ne nomme pas ou des groupes non relevés ne donnent aucun constat : ils sont comptés dans
  ``skipped`` avec leur raison ;
- citer une preuve qu'il n'a pas relue — chaque preuve est la ligne du site du code, lue dans la source ;
  sans ligne lisible, pas de constat ;
- qualifier un groupe d'« orphelin » quand le code a des identifiants de groupe illisibles.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.models import EvidenceType
from myarchitec.common.redaction import redact_structure
from myarchitec.common.workspace import prepare_output_dir

from .evidence import record_evidence
from .review import export_human_review_sheet
from .state import upsert_finding_entry

EVIDENCE_ID = "EV-KAFKA-CROSSCHECK"
ARTIFACT = Path("evidence") / "tools" / "kafka-topology-crosscheck.json"
# Le premier présent dans la matrice : un audit sans pack messaging n'a pas STD-013.
REQUIREMENTS = ("STD-013", "STD-014", "STD-002")
CONSUMER_ROLES = ("consommateur", "écouteur")
PRODUCER_ROLES = ("producteur",)
PARTIAL_VERDICTS = {
    "GROUP_NOT_FOUND_PARTIAL": "groupe non retrouvé dans un relevé partiel",
    "TOPIC_NOT_FOUND_PARTIAL": "topic non retrouvé dans un relevé partiel",
    "GROUP_UNKNOWN": "groupe non lu dans le code : comparaison impossible",
    "GROUPS_NOT_READ": "groupes du topic non relevés",
    "CLUSTER_NOT_READ": "cluster non lu",
    "SIZE_UNMEASURED": "taille non mesurée",
}


def _load(crosscheck: str | Path | dict[str, Any]) -> dict[str, Any]:
    if isinstance(crosscheck, dict):
        data: Any = crosscheck
    else:
        path = Path(crosscheck)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AuditError(ErrorCode.INVALID_INPUT, f"Croisement illisible '{crosscheck}': {exc}") from exc
    # Un croisement échoué arrive avec « error » et rien d'autre : l'importer archiverait une preuve vide.
    if isinstance(data, dict) and "error" in data and "declared" not in data:
        raise AuditError(ErrorCode.INVALID_INPUT,
                         f"Le croisement n'a pas abouti, rien à importer : {data['error']}")
    if not isinstance(data, dict) or "declared" not in data:
        raise AuditError(ErrorCode.INVALID_INPUT,
                         "Ce n'est pas un résultat de kafka_topology_crosscheck (pas de « declared »).")
    return data


def _proofs(sites: list[dict[str, Any]], roles: tuple[str, ...], source_root: Path | None) -> list[dict[str, Any]]:
    """Les lignes du code qui fondent le constat, relues dans la source ; aucune sans source lisible."""
    proofs: list[dict[str, Any]] = []
    if source_root is None:
        return proofs
    for site in sites:
        if site.get("role") not in roles:
            continue
        try:
            lines = (source_root / site["path"]).read_text(encoding="utf-8", errors="replace").splitlines()
        except (OSError, KeyError):
            continue
        line = int(site.get("line") or 0)
        if 0 < line <= len(lines) and lines[line - 1].strip():
            proofs.append({"path": site["path"], "start_line": line, "end_line": line,
                           "excerpt": lines[line - 1].strip()[:240], "evidence_id": EVIDENCE_ID})
        if len(proofs) >= 3:
            break
    return proofs


def kafka_crosscheck_findings(
    crosscheck: dict[str, Any], source_root: Path | None, requirement: str | None
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Les constats candidats et ce qui n'en donne pas, sans écrire."""
    sites = {d["topic"]: d.get("sites", []) for d in crosscheck.get("declared", [])}
    flows = crosscheck.get("flows") or {}
    findings: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    base = {
        "domain": "Messaging",
        "status": "observation",
        "origin": "tool",
        "related_requirements": [requirement] if requirement else [],
        "human_review": {"status": "pending"},
    }

    def add(title: str, severity: str, priority: str, confidence: str, info_level: str, observation: str,
            proofs: list[dict[str, Any]], components: list[str], impact: str, recommendation: str,
            acceptance: str) -> None:
        if not proofs:
            skipped.append({"title": title, "reason": "aucune ligne du code lisible pour en faire la preuve"})
            return
        findings.append({**base, "title": f"[Croisement cluster] {title}", "severity": severity,
                         "priority": priority, "confidence": confidence, "info_level": info_level,
                         "observation": observation, "proofs": proofs, "affected_components": components,
                         "impact": impact, "recommendation": recommendation, "acceptance_criteria": acceptance})

    if not flows.get("read"):
        skipped.append({"title": "flux par service", "reason": flows.get("reason") or "croisement par service absent"})
    for row in flows.get("rows", []):
        verdict, service, topic = row.get("verdict"), row.get("service", ""), row.get("topic", "")
        if verdict in PARTIAL_VERDICTS:
            skipped.append({"title": f"{service} / {topic}", "reason": PARTIAL_VERDICTS[verdict]})
        elif verdict == "GROUP_NOT_SEEN":
            groups = ", ".join(row.get("groups", []))
            add(f"Consommateur du code sans groupe actif : {service} sur {topic}", "medium", "P2", "medium", "fact",
                f"Le code de {service} lit {topic} sous le groupe {groups} ; tous les groupes du topic ont été "
                "examinés dans le cluster et aucun n'est celui-là. Le service ne tourne pas, ou lit sous un autre "
                "groupe que celui que le code déclare.",
                _proofs(sites.get(topic, []), CONSUMER_ROLES, source_root), [service],
                "Les messages de ce topic ne sont pas consommés par ce service dans l'environnement observé.",
                "Vérifier le déploiement du service et l'identifiant de groupe effectif (variables d'environnement).",
                f"Le groupe {groups} apparaît sur {topic} dans le cluster, ou l'écart est justifié.")
        elif verdict == "EMPTY":
            add(f"Topic produit dans le code, vide dans le cluster : {topic}", "low", "P3", "medium", "fact",
                f"{service} envoie vers {topic}, et le cluster n'y compte aucun enregistrement (rétention "
                "comprise) : l'envoi n'a pas eu lieu dans l'environnement observé, ou la rétention l'a effacé.",
                _proofs(sites.get(topic, []), PRODUCER_ROLES, source_root), [service],
                "Un flux décrit par le code n'est pas exercé dans l'environnement observé.",
                "Confirmer que le chemin d'envoi est actif, ou retirer le code mort.",
                f"{topic} reçoit des messages dans l'environnement observé, ou l'écart est justifié.")
        elif verdict == "TOPIC_NOT_SEEN":
            add(f"Topic du code absent du cluster : {topic}", "medium", "P2", "medium", "fact",
                f"{service} {row.get('role', 'utilise')} {topic}, absent d'une liste du cluster dite complète.",
                _proofs(sites.get(topic, []), CONSUMER_ROLES + PRODUCER_ROLES, source_root), [service],
                "Le flux échoue ou crée le topic à la volée selon la configuration du broker.",
                "Créer le topic explicitement (partitions, rétention) ou corriger son nom dans le code.",
                f"{topic} existe dans le cluster, ou l'écart est justifié.")

    conclusive = (flows.get("conclusive") or {}).get("undeclared", False)
    for group in flows.get("undeclaredGroups", []):
        topic, gid = group.get("topic", ""), group.get("group", "")
        add(f"Groupe du cluster que le code ne déclare pas : {gid} sur {topic}", "low", "P3",
            "medium" if conclusive else "low", "fact" if conclusive else "deduction",
            f"Le groupe {gid} ({group.get('state', 'état non rendu')}) lit {topic}, nommé dans ce code, et aucun "
            "service du dépôt ne le déclare."
            + ("" if conclusive else " Le relevé du code est partiel : ce groupe peut être l'un de ses "
               "identifiants illisibles."),
            _proofs(sites.get(topic, []), CONSUMER_ROLES + PRODUCER_ROLES + ("configuration",), source_root), [topic],
            "Un consommateur hors du dépôt dépend de ce topic : changer son format le casserait sans que ce code le sache.",
            "Identifier le propriétaire du groupe et documenter la dépendance (contrat d'événement).",
            f"Le consommateur {gid} est documenté, ou le groupe est supprimé s'il est abandonné.")
    return findings, skipped


def import_kafka_crosscheck(
    crosscheck: str | Path | dict[str, Any],
    output_dir: str | Path,
    source_path: str | Path | None = None,
    audit_id: str | None = None,
    export_sheet: bool = False,
) -> dict[str, Any]:
    """Archive le croisement comme preuve d'outil et ajoute ses écarts en constats candidats.

    ``export_sheet`` enchaîne la fiche de revue humaine : le croisement n'a de suite qu'une fois relu,
    et l'appelant qui l'importe d'un trait (Argos Supervisor) n'a pas à refaire un tour pour la demander.
    """
    data = _load(crosscheck)
    out = prepare_output_dir(Path(output_dir))
    results_path = out / "audit-results.json"
    if not results_path.is_file():
        raise AuditError(ErrorCode.REPO_INACCESSIBLE,
                         f"Aucun audit-results.json dans '{output_dir}' : lancer bootstrap_audit d'abord.")
    results = json.loads(results_path.read_text(encoding="utf-8"))
    matrix = {c["req_id"] for c in results.get("compliance_matrix", [])}
    requirement = next((r for r in REQUIREMENTS if r in matrix), None)

    root = Path(source_path or data.get("source", {}).get("location") or "").expanduser()
    source_root = root.resolve() if str(root) and root.is_dir() else None

    safe, _, _ = redact_structure(data)
    (out / ARTIFACT).parent.mkdir(parents=True, exist_ok=True)
    (out / ARTIFACT).write_text(json.dumps(safe, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    record_evidence(
        output_dir=out,
        verify_source=False,
        evidence={
            "evidence_id": EVIDENCE_ID,
            "audit_id": audit_id or results.get("audit_id")
            or f"AUD-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}",
            "type": EvidenceType.TOOL_RESULT.value,
            "tool_name": "kafka_topology_crosscheck",
            "artifact_path": ARTIFACT.as_posix(),
            "excerpt": "Croisement des flux Kafka du code avec le cluster observé (Argos Supervisor, Argos Explorer).",
        },
    )

    findings, skipped = kafka_crosscheck_findings(safe, source_root, requirement)
    existing = {f["title"]: f["finding_id"] for f in results.get("findings", [])}
    written: list[str] = []
    written_ids: list[str] = []
    for finding in findings:
        # Réimporter le même croisement met à jour ses constats au lieu de les doubler.
        if finding["title"] in existing:
            finding["finding_id"] = existing[finding["title"]]
        saved = upsert_finding_entry(results_path, finding, source_path=source_root, verify_proofs=source_root is not None)
        written.append(finding["title"])
        written_ids.append(saved["finding"]["finding_id"])
    report: dict[str, Any] = {
        "evidence_id": EVIDENCE_ID,
        "artifact_path": str(out / ARTIFACT),
        "findings": written,
        "skipped": skipped,
        "requirement": requirement,
        "source_verified": source_root is not None,
        "note": "Constats candidats (origin=tool, human_review=pending) : à confirmer par un humain. "
                "Un relevé partiel ne prouve pas une absence : ses verdicts sont dans « skipped ».",
    }
    if export_sheet:
        report["review_sheet"] = export_human_review_sheet(audit_results_path=results_path, finding_ids=written_ids)
    return report
