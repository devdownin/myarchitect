"""Profil de l'application, note de conformité et non-conformités bloquantes.

Seul compte ce qui est propre à l'application : fait lu dans le dépôt ou donnée fournie par une personne. Les rappels
du standard, présents dans tous les dossiers, ne rapportent aucun point.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
import math
import re
from typing import Any, NamedTuple

from .facts import is_non_production, is_production, mutable_image
from .inputs import DexInput, ProcedureSheet
from .standard import (
    ALERTS,
    APPROVAL_DOMAINS,
    CRITERIA,
    HOSTING,
    INCIDENTS,
    LEVELS,
    PROCEDURES,
    REQUIRED_APPROVALS,
    REVIEW_DAYS,
    LANGUAGES,
    RUNTIMES,
)


class Check(NamedTuple):
    criterion: str
    label: str
    ok: bool


def _told_hosting(f: dict[str, Any]) -> list[str]:
    """La cible que l'AppHost Aspire déclare : connue, même si le standard n'a pas de rubrique pour elle."""
    host = f.get("app_host") or {}
    return list(dict.fromkeys(f"{h['target']} (`{host['path']}:{h['line']}`)" for h in host.get("hosting") or [] if not h.get("optional") and h["target"] != "Docker Compose"))


def build_profile(d: DexInput, f: dict[str, Any]) -> dict[str, Any]:
    """Pile et hébergement retenus : la déclaration d'abord, sinon la détection. L'inconnu reste inconnu."""
    p = d.profile
    runtimes = list(p.runtimes) if p.runtimes is not None else list(f["runtimes"])
    hosting = list(p.hosting) if p.hosting is not None else ["kubernetes"] if f["workloads"] or f.get("charts") else []
    detected_async = bool(f["brokers"] or f["topics"] or f["jobs"] or d.batches)
    asynchronous = p.async_flows if p.async_flows is not None else detected_async
    k8s = any(h.startswith("kubernetes") for h in hosting)
    linux, windows = "vm-linux" in hosting, "vm-windows" in hosting
    java, dotnet = "java" in runtimes, "dotnet" in runtimes
    sections = [
        {"number": 10, "title": "Exploitation Java sur Linux", "active": java and linux, "rule": "Java sur VM Linux"},
        {"number": 11, "title": "Exploitation .NET sur Linux", "active": dotnet and linux, "rule": ".NET sur VM Linux"},
        {"number": 12, "title": "Exploitation sur Windows Server", "active": windows, "rule": "VM Windows Server"},
        {"number": 13, "title": "Exploitation Kubernetes", "active": k8s, "rule": "Kubernetes on-premise ou cloud"},
        {"number": 17, "title": "Traitements batch et flux asynchrones", "active": asynchronous, "rule": "Kafka, MQ, batch ou ETL"},
    ]
    return {"runtimes": runtimes, "hosting": hosting, "async": asynchronous, "kubernetes": k8s, "cloud": "kubernetes-cloud" in hosting,
            "linux": linux, "windows": windows, "iis": bool(p.iis), "production": p.production, "sections": sections,
            "origin": {"runtimes": "déclaré" if p.runtimes is not None else "détecté", "hosting": "déclaré" if p.hosting is not None else "détecté",
                       "async": "déclaré" if p.async_flows is not None else "détecté"},
            "runtime_labels": [RUNTIMES[r] for r in runtimes] or list(f["other_languages"]), "hosting_labels": [HOSTING[h] for h in hosting] or _told_hosting(f)}


def _applies(condition: str, profile: dict[str, Any]) -> bool:
    return not condition or bool(profile[condition])


def applicable(profile: dict[str, Any], waived: Iterable[str] = ()) -> dict[str, list[str]]:
    """Procédures, alertes et scénarios exigibles pour ce profil, dérogations retirées."""
    out = set(waived)
    return {"procedures": [p.id for p in PROCEDURES if _applies(p.condition, profile) and p.id not in out],
            "alerts": [a.id for a in ALERTS if _applies(a.condition, profile) and a.id not in out],
            "incidents": [i.key for i in INCIDENTS if _applies(i.condition, profile) and i.key not in out]}


def _recent(day: date | None, today: date) -> bool:
    return day is not None and (today - day).days <= REVIEW_DAYS


def engines(f: dict[str, Any]) -> list[dict[str, Any]]:
    """Bases à exploiter : un moteur embarqué, d'ordinaire réservé aux tests, n'en est pas une."""
    return [x for x in f["datastores"] if not re.match(r"H2|HSQL|Derby|SQLite", x["name"], re.I)]


def persistent_data(d: DexInput, f: dict[str, Any]) -> bool:
    return bool(engines(f) or d.continuity.backups or any(w["role"] == "database" or any(v.startswith("PVC") for v in w["volumes"])
                                                       for w in f["workloads"]))


def components(d: DexInput, f: dict[str, Any]) -> list[dict[str, Any]]:
    """Composants applicatifs : charges déployées, à défaut modules de build, complétés par la déclaration."""
    rows: list[dict[str, Any]] = []
    for w in f["workloads"]:
        if w["role"] == "application":
            image = w["images"][0]
            rows.append({"name": w["name"], "type": w["kind"], "version": "sans version" if mutable_image(image) and ":" not in image.rsplit("/", 1)[-1] else image.rsplit("/", 1)[-1], "environment": w["environment"],
                         "hosting": "Kubernetes", "location": w["namespace"], "ports": w["ports"], "owner": None, "service": None,
                         "health": None, "runtime": None, "evidence": w["evidence"]})
    if not rows:
        rows = [{"name": m["name"], "type": m.get("type"), "version": m["version"], "environment": None, "hosting": None, "location": None, "ports": [],
                 "owner": None, "service": None, "health": None, "runtime": RUNTIMES.get(m["runtime"], LANGUAGES.get(m["runtime"], m["runtime"])), "evidence": m["evidence"]} for m in f["modules"]]
    for c in d.components:
        said = {k: v for k, v in c.model_dump(mode="json").items() if v not in (None, [])}
        same = [r for r in rows if r["name"].casefold() == c.name.casefold() and (not c.environment or r["environment"] in (None, c.environment))]
        for r in same:
            r.update({**said, "name": r["name"]})
        if not same:
            rows.append({**dict.fromkeys(("type", "version", "environment", "hosting", "location", "owner", "service", "health", "runtime",
                                          "evidence")), "ports": [], **said})
    return rows


def _checks(d: DexInput, f: dict[str, Any], profile: dict[str, Any], need: dict[str, list[str]], today: date) -> list[Check]:
    i, sheets = d.identity, {p.id: p for p in d.procedures}
    said = f["answers"]
    out: list[Check] = []

    def add(criterion: str, label: str, ok: Any) -> None:
        out.append(Check(criterion, label, bool(ok)))

    def ops(criterion: str, *ids: str) -> None:
        for x in ids:
            if x in need["procedures"]:
                add(criterion, f"{x} rédigée", x in sheets and not sheets[x].gaps)

    comps = components(d, f)
    add("architecture", "Finalité de l'application", i.description or said.get("application.objet"))
    add("architecture", "Identifiant CMDB", i.cmdb_id)
    add("architecture", "Criticité", i.criticality or said.get("application.criticite"))
    add("architecture", "Responsables applicatif et technique", i.application_owner and i.technical_owner)
    add("architecture", "Impact d'une indisponibilité", i.outage_impact)
    for level in ("N1", "N2", "N3"):
        add("architecture", f"Contact {level} avec équipe et canal",
            any(re.search(rf"\b{level}\b", c.role, re.I) and c.team and c.channel for c in d.contacts))
    add("architecture", "Dépendances et flux identifiés", d.flows or any(w["depends_on"] for w in f["workloads"]) or f["topics"])

    add("inventaire", "Composants recensés", comps)
    add("inventaire", "Responsable de chaque composant", comps and all(c["owner"] for c in comps))
    add("inventaire", "Version du runtime", any("$" not in str(v["version"]) and v["status"] != "commercial" for v in f["versions"]) or any(c.runtime for c in d.components))
    add("inventaire", "Mode d'hébergement connu", profile["hosting_labels"])
    prod = [e for e in d.environments if is_production(e.name, profile["production"])]
    add("inventaire", "Environnement de production décrit", any(e.version and e.hosting for e in prod))
    if profile["linux"] or profile["windows"]:
        add("inventaire", "Fiche VM", any(m.os and m.owner for m in d.machines))
    if profile["kubernetes"]:
        add("inventaire", "Fiche du cluster", any(c.version and c.owner for c in d.clusters))

    add("deploiement", "Artefacts identifiés", d.artifacts or f["workloads"] or any(m["version"] for m in f["modules"]))
    add("deploiement", "Chaîne de livraison", f["pipelines"] or any(a.pipeline for a in d.artifacts))
    add("deploiement", "Stratégie de déploiement", d.deployment.strategy or any(w["strategy"] for w in f["workloads"]))
    add("deploiement", "Critères et décideur du retour arrière", d.deployment.rollback_criteria and d.deployment.rollback_decider)
    ops("deploiement", "OPS-005", "OPS-006")
    ops("demarrage", "OPS-001", "OPS-002", "OPS-003")

    secret_names = {s.name for s in d.secrets if s.vault_ref}
    sensitive = [p["name"] for p in f["parameters"] if p["sensitive"]]
    add("configuration", "Paramètres recensés", f["parameters"] or d.parameters)
    if sensitive or d.secrets:
        add("configuration", "Référence de coffre pour chaque secret", set(sensitive) <= secret_names and all(s.vault_ref for s in d.secrets))
    add("configuration", "Certificats et échéances", "certificat" not in need["incidents"] or any(c.expires and c.owner for c in d.certificates))

    m = d.monitoring
    add("supervision", "Tableaux de bord", any(x.url for x in m.dashboards))
    add("supervision", "Emplacement, recherche et rétention des logs", m.logs.location and m.logs.search and m.logs.retention)
    add("supervision", "Contrôle de santé", any(not h.get("development_only") for h in f["health"]) or any(w["probes"] for w in f["workloads"]) or any(c.health for c in d.components))
    rules = {a.id: a for a in m.alerts}
    for x in need["alerts"]:
        a = rules.get(x)
        add("supervision", f"{x} : seuil, destinataire et procédure", a and (a.warning or a.critical) and a.recipient and a.procedure)
    ops("supervision", "OPS-004", "OPS-007")

    covered = {s.scenario for s in d.incidents if s.documented}
    for key in need["incidents"]:
        add("incidents", f"Fiche « {next(x.title for x in INCIDENTS if x.key == key)} »", key in covered)
    ops("incidents", "OPS-008", "OPS-009", "OPS-010", "OPS-011", "OPS-015", "OPS-016", "OPS-017")

    if persistent_data(d, f) or "OPS-013" in need["procedures"]:
        add("sauvegarde", "Politique de sauvegarde", any(b.frequency and b.retention and b.location for b in d.continuity.backups))
        add("sauvegarde", "Restauration réussie depuis moins d'un an", _restored(d, today))
    ops("sauvegarde", "OPS-013")

    add("securite", "Comptes techniques et droits", any(a.rights and a.owner for a in d.accounts))
    add("securite", "Aucun secret en clair dans les manifestes", not f["literal_secrets"])
    ops("securite", "OPS-012", "OPS-019")

    c = d.continuity
    for label, value in (("RTO", c.rto), ("RPO", c.rpo), ("MTPD", c.mtpd)):
        add("reprise", label, value)
    add("reprise", "Exercice de reprise depuis moins d'un an", any(t.kind == "pra" and t.result != "echec" and _recent(t.date, today) for t in c.tests))
    ops("reprise", "OPS-014", "OPS-018", "OPS-020")

    approved = {a.domain for a in d.document.approvals if a.status == "valide" and a.validator and a.date}
    for x in REQUIRED_APPROVALS:
        add("gouvernance", f"Validation {APPROVAL_DOMAINS[x].lower()}", x in approved)
    add("gouvernance", "Relecture depuis moins d'un an", _recent(d.document.reviewed_on, today))
    add("gouvernance", "RACI avec un seul A par activité", d.raci and all(r.accountable == 1 for r in d.raci))
    return out


def _restored(d: DexInput, today: date) -> bool:
    return any(t.kind == "restauration" and t.result == "reussi" and _recent(t.date, today) for t in d.continuity.tests)


def _issues(d: DexInput, f: dict[str, Any], profile: dict[str, Any], need: dict[str, list[str]], today: date) -> tuple[list[str], list[str]]:
    """Non-conformités bloquantes, puis réserves à lever sans bloquer."""
    blocking, reserves = [], []
    sheets: dict[str, ProcedureSheet] = {p.id: p for p in d.procedures}
    for p in PROCEDURES:
        if p.id not in need["procedures"]:
            continue
        sheet = sheets.get(p.id)
        if p.priority == "Critique" and (sheet is None or sheet.gaps):
            why = "absente" if sheet is None else f"incomplète ({', '.join(sheet.gaps)})"
            blocking.append(f"{p.id} « {p.title} » est {why}.")
        elif sheet is not None and not sheet.gaps and p.priority == "Critique" and not sheet.tested_on:
            reserves.append(f"{p.id} « {p.title} » n'a pas de date de test.")
    if "OPS-013" in need["procedures"] and persistent_data(d, f) and not _restored(d, today):
        blocking.append("Aucune restauration réussie depuis moins d'un an : la restauration n'est pas maîtrisée.")
    for s in f["literal_secrets"]:
        (reserves if s["compose"] else blocking).append(
            f"Secret écrit en clair dans `{s['evidence']}`" + (" (Docker Compose, poste de développement a priori)." if s["compose"] else "."))
    for w in f["workloads"]:
        bad = [i for i in w["images"] if mutable_image(i)]
        if bad and not is_non_production(w["environment"]):
            text = f"Image sans version fixe `{bad[0]}` (`{w['evidence']}`)"
            if is_production(w["environment"], profile["production"]):
                blocking.append(f"{text}, en production.")
            else:
                reserves.append(f"{text} ; environnement {w['environment'] or 'non précisé'}.")
    for a in d.artifacts:
        if (a.version or "").lower() == "latest":
            blocking.append(f"L'artefact `{a.name}` est déclaré en version `latest`.")
    for r in d.raci:
        if r.accountable != 1:
            reserves.append(f"RACI « {r.activity} » : {r.accountable} responsable final (A), il en faut exactement un.")
    if not profile["hosting"] and profile["hosting_labels"]:
        reserves.append(f"Hébergement lu : {', '.join(profile['hosting_labels'])}. Le standard n'a pas de rubrique d'exploitation pour cette plateforme (§10 à §13) : décrivez-y l'exploitation dans vos procédures.")
    elif not profile["hosting"]:
        reserves.append("Hébergement inconnu : aucune rubrique d'exploitation par plateforme (§10 à §13) n'a pu être retenue. Renseignez `profile.hosting`.")
    if not profile["runtimes"]:
        reserves.append("Aucun runtime Java ou .NET : le standard ne couvre pas cette pile, les rubriques propres au runtime manquent.")
    elif f["other_languages"] and any(x in f["other_languages"] for x in ("Python", "Go", "PHP", "Ruby", "Rust")):
        others = [x for x in f["other_languages"] if x not in ("JavaScript", "TypeScript")]
        reserves.append(f"Du code {', '.join(others)} est présent ; le standard ne décrit que Java et .NET.")
    for c in d.certificates:
        if c.expires and (c.expires - today).days < 30:
            reserves.append(f"Le certificat `{c.name}` " + ("est expiré" if c.expires < today else "expire") + f" le {c.expires.isoformat()}.")
    approved = {a.domain for a in d.document.approvals if a.status == "valide" and a.validator and a.date}
    if d.document.status == "valide" and (lacking := [APPROVAL_DOMAINS[x] for x in REQUIRED_APPROVALS if x not in approved]):
        reserves.append(f"Le document est déclaré validé sans l'accord signé de : {', '.join(lacking)}. Il est présenté « En revue ».")
    for w in d.not_applicable:
        reserves.append(f"`{w.id}` déclarée sans objet par {w.approved_by} le {w.date.isoformat()} : {w.reason}")
    return list(dict.fromkeys(blocking)), list(dict.fromkeys(reserves))


def level_of(score: float) -> str:
    return next(name for floor, name in LEVELS if score >= floor)


def assess(d: DexInput, f: dict[str, Any], profile: dict[str, Any], today: date) -> dict[str, Any]:
    """Note §22.1, verdict et liste de contrôle de mise en production."""
    need = applicable(profile, (w.id for w in d.not_applicable))
    checks = _checks(d, f, profile, need, today)
    blocking, reserves = _issues(d, f, profile, need, today)
    grid, total, weight = [], 0.0, 0
    for key, label, points in CRITERIA:
        mine = [c for c in checks if c.criterion == key]
        done = sum(c.ok for c in mine)
        earned = points * done / len(mine) if mine else 0.0
        if mine:
            total, weight = total + earned, weight + points
        grid.append({"key": key, "label": label, "weight": points, "done": done, "expected": len(mine), "points": round(earned, 1),
                     "missing": [c.label for c in mine if not c.ok]})
    score = 100 * total / weight if weight else 0.0
    level = level_of(score + 1e-9)
    approved = {a.domain for a in d.document.approvals if a.status == "valide" and a.validator and a.date}
    status = d.document.status
    if status == "valide" and not approved >= set(REQUIRED_APPROVALS):
        status = "en_revue"
    # Arrondi vers le bas : 79,96 ne doit pas s'afficher 80 à côté de « partiellement exploitable ».
    return {"score": math.floor(score * 10 + 1e-6) / 10, "level": level, "verdict": "Non conforme" if blocking else level, "status": status,
            "ready": not blocking and score + 1e-9 >= 80 and status == "valide", "blocking": blocking, "reserves": reserves, "grid": grid,
            "applicable": need}
