"""Pré-évaluation déterministe de la matrice de conformité à partir des sorties de découverte.

Objectif : que `bootstrap_audit` / `myarchitec pre-audit` produisent une base exploitable
(constats candidats et statuts provisoires) au lieu d'une matrice 100 % « non vérifiable ».

Principes :
- chaque constat candidat porte des preuves `fichier:ligne` **vérifiées** sur la source ;
- tout ce qui est produit ici est marqué `origin="deterministic"`, reste `human_review=pending`
  et a une confiance plafonnée (`low` pour un indice regex, `medium` pour un fait structurel) ;
- seules les exigences encore `not_verifiable` sont modifiées ;
- la simple présence d'une technique (client HTTP, traitement planifié…) donne une observation à vérifier : elle ne
  change ni le statut de l'exigence, ni le score, ni le verdict ;
- une exigence n'est « conforme » que si tous ses critères sont prouvés dans la source (`repo_mcp/conformity.py`) et si aucun
  indice ne la contredit ; sinon elle reste non vérifiable, avec ce qui est prouvé et ce qui manque ;
- un indice dont la preuve n'a pas pu être vérifiée n'est jamais écarté en silence (`unproven`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from myarchitec.common.dockerfiles import is_dockerfile
from myarchitec.common.errors import AuditError
from myarchitec.common.models import (
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    Finding,
    FindingProof,
    FindingStatus,
    HumanReviewStatus,
    Priority,
    Severity,
)
from myarchitec.common.redaction import HIDDEN_VALUE, hide_secret, redact_text

from myarchitec.repo_mcp.db_access import is_sample_path, is_test_path
from myarchitec.repo_mcp.heuristics import LEAD_RULES

from .contract_findings import contract_signals
from .eol_findings import eol_signals, std034_status, unfixed_versions
from .evidence import verify_source_slice
from .kafka_findings import kafka_flow_signals
from .remediation_guide import GENERIC_FIX, GENERIC_IMPACT, acceptance, guide_for, recommendation

MAX_PROOFS_PER_FINDING = 3

# Indices structurels (faible risque de faux positif) : confiance `medium`.
# Les autres indices (regex, AST) restent en confiance `low`.
STRUCTURAL_RULES = {"JAVA-006", "SC-H02", "K8S-001", "CONTAINER-002", "SEC-001"}

_SEVERITY_PRIORITY = {
    Severity.CRITICAL: Priority.P0,
    Severity.HIGH: Priority.P1,
    Severity.MEDIUM: Priority.P2,
    Severity.LOW: Priority.P3,
    Severity.INFO: Priority.P3,
}

_SEVERITY_ORDER = [Severity.INFO, Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL]


def _cap_severity(sev: Severity, cap: Severity) -> Severity:
    return sev if _SEVERITY_ORDER.index(sev) <= _SEVERITY_ORDER.index(cap) else cap


_FROM = "from "  # instruction d'un Dockerfile : en début de ligne, pas dans un commentaire


def _locate_line(source_root: Path, rel_path: str, needles: Sequence[str] = ()) -> int | None:
    """Localise la 1re ligne (1-indexée) du premier marqueur trouvé, ou 1 si le fichier est non vide."""
    target = source_root / rel_path
    if not target.is_file():
        return None
    try:
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if not lines:
        return None
    low_needles = [n.lower() for n in needles if n]
    for needle in low_needles:
        for idx, line in enumerate(lines, start=1):
            low = line.strip().lower()
            if low.startswith(needle) if needle == _FROM else needle in low:
                return idx
    return 1


def _hidden_proof(source_root: Path, path: str, line: int, excerpt: str) -> FindingProof | None:
    for candidate in (hide_secret(excerpt) if HIDDEN_VALUE not in excerpt else excerpt, HIDDEN_VALUE):
        try:
            verify_source_slice(source_root, path, line, line, candidate)
        except AuditError:
            continue
        return FindingProof(path=path, start_line=line, end_line=line, excerpt=candidate[-240:])
    return None


def _verified_proofs(
    source_root: Path | None,
    matches: Iterable[dict[str, Any]],
    aside: Callable[[str], bool] | None = None,
) -> list[FindingProof]:
    """``aside`` : preuves à montrer après les autres, la documentation et les tests par défaut."""
    aside = aside or _is_secondary
    proofs: list[FindingProof] = []
    if source_root is None:
        return proofs
    for match in sorted(matches, key=lambda m: aside(str(m.get("path") or ""))):
        path = match.get("path")
        if not path:
            continue
        start = match.get("line") or match.get("start_line")
        if not start:
            needles = [str(match.get(k) or "") for k in ("anchor", "pkg_name", "cve_id", "rule_id") if match.get(k)]
            if pkg := str(match.get("pkg_name") or ""):
                # `package-lock.json`, puis `pom.xml` : `vite` ne doit pas mener à `@vitejs/plugin-react`.
                needles = [f'"node_modules/{pkg}"', f"<artifactId>{pkg.rsplit(':', 1)[-1]}</artifactId>", *needles]
            start = _locate_line(source_root, str(path), needles)
        if not start:
            continue
        end = match.get("end_line") or start
        if match.get("secret"):
            # Jamais la ligne réelle : le scanner reconnaît des secrets que `redact_text` ne masque pas.
            hidden = _hidden_proof(source_root, str(path), int(start), str(match.get("excerpt") or ""))
            if hidden:
                proofs.append(hidden)
            if len(proofs) >= MAX_PROOFS_PER_FINDING:
                break
            continue
        raw_excerpt = str(match.get("excerpt") or "").strip()
        excerpt = redact_text(raw_excerpt).text.strip() if raw_excerpt else ""
        if not excerpt:
            try:
                real = (source_root / str(path)).read_text(encoding="utf-8", errors="replace").splitlines()
                raw_line = real[int(start) - 1].strip() if 0 < int(start) <= len(real) else ""
                excerpt = redact_text(raw_line).text.strip()
            except OSError:
                excerpt = ""
        if not excerpt:
            continue
        try:
            verify_source_slice(
                source_root=source_root,
                rel_path=str(path),
                start_line=int(start),
                end_line=int(end),
                excerpt=excerpt,
            )
        except AuditError:
            # Extrait synthétique (ex. « Aucune directive USER détectée ») : repli sur la ligne réelle masquée.
            try:
                real = (source_root / str(path)).read_text(encoding="utf-8", errors="replace").splitlines()
                raw_line = real[int(start) - 1].strip() if 0 < int(start) <= len(real) else ""
                line_txt = redact_text(raw_line).text.strip()
            except OSError:
                line_txt = ""
            if not line_txt:
                continue
            try:
                verify_source_slice(source_root, str(path), int(start), int(start), line_txt)
            except AuditError:
                continue
            excerpt, end = line_txt, start
        proofs.append(
            FindingProof(path=str(path), start_line=int(start), end_line=int(end), excerpt=excerpt[:240])
        )
        if len(proofs) >= MAX_PROOFS_PER_FINDING:
            break
    return proofs


_AST_TITLES = {
    "AST-LONG-METHOD": "Méthodes trop longues",
    "AST-COMPLEXITY": "Méthodes trop complexes",
    "AST-GOD-CLASS": "Classes trop volumineuses",
    "AST-EMPTY-CATCH": "Exceptions capturées puis ignorées",
    "AST-ASYNC-ANTIPATTERN": "Usages risqués de l'asynchronisme (async void, attente bloquante)",
    "AST-ENTITY-EXPOSED": "Entités de persistance exposées par l'API",
    "AST-TRANSACTIONAL-INVALID": "Annotations @Transactional sans effet",
}


# Python et TypeScript numérotent les mêmes écarts que Java et C# : un seul constat, un seul guide.
_AST_ALIASES = {
    "AST-PY-001": "AST-COMPLEXITY", "AST-TS-001": "AST-COMPLEXITY",
    "AST-PY-002": "AST-LONG-METHOD", "AST-TS-002": "AST-LONG-METHOD",
    "AST-PY-003": "AST-GOD-CLASS",
    "AST-PY-004": "AST-EMPTY-CATCH", "AST-PY-005": "AST-EMPTY-CATCH", "AST-TS-004": "AST-EMPTY-CATCH",
}


def _is_secondary(path: str) -> bool:
    """Documentation, test ou exemple : une preuve valable, mais pas la première à montrer."""
    low = path.lower()
    return low.endswith((".md", ".adoc", ".rst", ".txt", ".gotmpl")) or is_test_path(path) or any(
        part in ("docs", "doc", "samples", "examples", "integration-test") for part in low.split("/")[:-1])


# Un secret se montre d'abord là où l'application le lit ; la phrase de SECURITY.md passe avant les routes qu'elle concerne.
_PROOF_ORDER: dict[str, Callable[[str], bool]] = {
    **dict.fromkeys(("SEC-001", "SEC-002"), lambda path: is_sample_path(path) or path.startswith(".")), "ARCH-002": lambda path: False}


def _samples_only(sig: dict[str, Any]) -> bool:
    """Toutes les occurrences sont connues, et aucune ne sert à l'application livrée."""
    return bool(sig["matches"]) and sig["occurrences"] <= len(sig["matches"]) and all(is_sample_path(str(m.get("path") or "")) for m in sig["matches"])


def _signals(heuristics: dict[str, Any], ast_analysis: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalise les indices heuristiques et AST en une liste homogène regroupée par règle."""
    signals: list[dict[str, Any]] = []
    for h in heuristics.get("heuristics") or []:
        if int(h.get("total_occurrences") or 0) <= 0:
            continue
        signals.append(
            {
                "rule_id": h["rule_id"],
                "title": h.get("title") or h["rule_id"],
                "requirements": list(h.get("requirements") or []),
                "occurrences": int(h["total_occurrences"]),
                "matches": list(h.get("matches") or []),
                "domain_hint": h.get("stack"),
            }
        )
    by_rule: dict[str, dict[str, Any]] = {}
    for issue in ast_analysis.get("issues") or []:
        rid = _AST_ALIASES.get(str(issue.get("rule_id")), issue.get("rule_id"))
        req = issue.get("req_id")
        if not rid or not req:
            continue
        bucket = by_rule.setdefault(
            rid,
            {
                "rule_id": rid,
                "title": issue.get("message") or rid,
                "requirements": [req],
                "occurrences": 0,
                "matches": [],
                "domain_hint": "ast",
            },
        )
        bucket["occurrences"] += 1
        if req not in bucket["requirements"]:
            bucket["requirements"].append(req)
        bucket["matches"].append(issue)
    for bucket in by_rule.values():
        if bucket["occurrences"] > 1:
            # Sans le nombre : le titre identifie le constat d'une analyse à l'autre, ``occurrences`` porte le compte.
            bucket["title"] = _AST_TITLES.get(bucket["rule_id"], bucket["title"])
        signals.append(bucket)
    return signals


# Contrôle Trivy -> règle de l'outil qui dit la même chose du même fichier.
_TRIVY_TWINS = {"DS-1": "CONTAINER-001", "DS-2": "CONTAINER-002", "DS-31": "CONTAINER-003", "KSV-12": "K8S-001"}


def _already_reported(raw_findings: list[Any], heuristics: dict[str, Any] | None) -> Callable[[dict[str, Any]], bool]:
    """Vrai pour un résultat Trivy qu'une règle de l'outil ou un autre scanner de secrets donne déjà au même endroit."""
    files: set[tuple[str, str]] = set()
    lines: set[tuple[str, int]] = set()
    for h in (heuristics or {}).get("heuristics") or []:
        for m in h.get("matches") or []:
            files.add((str(h.get("rule_id")), str(m.get("path"))))
            if h.get("rule_id") in ("SEC-001", "SEC-002"):
                lines.add((str(m.get("path")), int(m.get("line") or 0)))
    for f in raw_findings:
        if isinstance(f, dict) and f.get("tool") in ("gitleaks", "trufflehog", "python-secrets-fallback"):
            lines.add((str(f.get("path")), int(f.get("start_line") or 0)))

    def check(item: dict[str, Any]) -> bool:
        if item.get("tool") != "trivy":
            return False
        path = str(item.get("path"))
        if item.get("kind") == "misconfiguration":
            return (_TRIVY_TWINS.get(str(item.get("rule_id"))), path) in files
        if item.get("kind") in ("secret", "default_secret"):
            line = int(item.get("start_line") or 0)
            # Trivy situe une clé privée à la ligne qui suit son en-tête.
            return (path, line) in lines or item.get("rule_id") == "private-key" and (path, line - 1) in lines
        return False

    return check


def _static_analysis_signals(static_analysis: dict[str, Any] | None, heuristics: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Regroupe `static_analysis.normalized_findings` (gitleaks, trufflehog, semgrep, trivy, osv-scanner, hadolint)."""
    if not static_analysis:
        return []
    raw_findings = static_analysis.get("normalized_findings") or []
    if not raw_findings:
        return []

    buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    sev_by_name = {s.value: s for s in Severity}
    already_reported = _already_reported(raw_findings, heuristics)

    for item in raw_findings:
        if not isinstance(item, dict) or already_reported(item):
            continue
        tool = str(item.get("tool") or "").strip()
        req_id = str(item.get("req_id") or "").strip()
        if not tool or not req_id:
            continue
        raw_sev = str(item.get("severity") or "medium").lower()
        sev = sev_by_name.get(raw_sev, Severity.MEDIUM)
        kind = str(item.get("kind") or "")
        rule_id = str(item.get("rule_id") or item.get("cve_id") or tool)
        lead = False

        if tool in ("trivy", "osv-scanner") and (kind == "vulnerability" or item.get("cve_id")):
            group_key = f"vuln:{sev.value}"
            title = f"Vulnérabilités de dépendances ({sev.value}) détectées par {tool}"
            structural = True
        elif tool in ("gitleaks", "trufflehog"):
            group_key = rule_id
            title = f"Secret potentiel détecté par {tool} ({rule_id})"
            structural = True
        elif tool == "trivy" and kind in ("secret", "default_secret"):
            # Pas `secret:…` : le masquage prendrait le nom de la règle pour une valeur.
            group_key = f"{'repli' if kind == 'default_secret' else 'fuite'}:{rule_id}"
            title = (f"Valeur de développement écrite dans la configuration ({rule_id}, trivy)" if kind == "default_secret"
                     else f"Secret potentiel détecté par {tool} ({rule_id})")
            structural = True
        elif tool == "trivy" and kind == "misconfiguration":
            # Une recommandation mineure (HEALTHCHECK, description manquante…) ne change pas le statut de l'exigence.
            lead = sev in (Severity.LOW, Severity.INFO)
            group_key = f"config:{req_id}:{'mineur' if lead else rule_id}"
            title = "Points de configuration mineurs relevés par trivy" if lead else (
                f"Configuration : {redact_text(str(item.get('message') or rule_id)).text.rstrip('.')} ({rule_id}, trivy)")
            structural = True
        elif tool == "hadolint":
            group_key = rule_id
            title = f"Non-conformité Dockerfile ({rule_id}) détectée par hadolint"
            structural = True
        else:
            group_key = rule_id
            short_rule = rule_id.rsplit(".", 1)[-1]
            title = f"Alerte SAST {tool} ({short_rule})"
            structural = sev in (Severity.CRITICAL, Severity.HIGH)

        key = (tool, req_id, group_key)
        bucket = buckets.setdefault(
            key,
            {
                "rule_id": f"{tool.upper()}:{group_key}",
                "title": title,
                "requirements": [req_id],
                "occurrences": 0,
                "matches": [],
                "structural": structural,
                "lead": lead,
                "severity_cap": sev,
                "tool": tool,
                "samples": [],
                "spots": set(),
            },
        )
        bucket["occurrences"] += 1
        if _SEVERITY_ORDER.index(sev) > _SEVERITY_ORDER.index(bucket["severity_cap"]):
            bucket["severity_cap"] = sev
        msg = redact_text(str(item.get("message") or "")).text.strip()
        if msg and msg not in bucket["samples"] and len(bucket["samples"]) < 5:
            bucket["samples"].append(msg)
        spot = (item.get("path"), item.get("start_line"), item.get("pkg_name"))
        if tool == "trivy" and spot in bucket["spots"]:
            continue  # plusieurs règles sur la même ligne : une seule preuve, ``occurrences`` porte le compte
        bucket["spots"].add(spot)
        bucket["matches"].append(
            {
                "path": item.get("path"),
                "start_line": item.get("start_line") or item.get("line"),
                "end_line": item.get("end_line") or item.get("start_line") or item.get("line"),
                "excerpt": redact_text(str(item.get("excerpt") or "")).text,
                # Un contrôle de Dockerfile sans ligne porte sur l'image entière : son `FROM`, pas l'en-tête de licence.
                "anchor": _FROM if kind == "misconfiguration" and is_dockerfile(str(item.get("path") or "").rsplit("/", 1)[-1]) else None,
                "secret": tool in ("gitleaks", "trufflehog") or kind in ("secret", "default_secret"),
                "pkg_name": item.get("pkg_name"),
                "cve_id": item.get("cve_id"),
                "rule_id": item.get("rule_id"),
            }
        )

    signals: list[dict[str, Any]] = []
    for bucket in buckets.values():
        tool = bucket["tool"]
        samples_txt = f" Exemples : {'; '.join(bucket['samples'][:4])}." if bucket["samples"] else ""
        bucket["observation"] = (
            f"Scanner `{tool}` ({bucket['rule_id']}) : {bucket['occurrences']} occurrence(s) détectée(s) "
            f"(artefact `evidence/tools/{tool}.json`).{samples_txt} "
            "À confirmer par revue de contexte (faux positifs possibles)."
        )
        signals.append(bucket)
    return signals


def pre_evaluate(
    matrix: list[ComplianceEntry],
    *,
    source_root: Path | None,
    heuristics: dict[str, Any],
    ast_analysis: dict[str, Any],
    dep_graph: dict[str, Any],
    kafka_flow: dict[str, Any] | None = None,
    eol_assessment: dict[str, Any] | None = None,
    static_analysis: dict[str, Any] | None = None,
    conformity: dict[str, Any] | None = None,
    unproven: list[str] | None = None,
    contracts: Sequence[dict[str, Any]] = (),
    architecture: Sequence[dict[str, Any]] = (),
) -> tuple[list[ComplianceEntry], list[Finding], list[str]]:
    """Retourne (matrice mise à jour, constats candidats, points forts détectés).

    ``contracts`` : écarts avec les dépôts voisins, lus par le dossier d'application (``application_dossier.write_places``).
    ``architecture`` : risques lus dans l'ensemble du dépôt (``architecture_risks.architecture_signals``).
    ``unproven`` reçoit les règles déclenchées dont aucune preuve n'a pu être relue dans la source.
    """
    by_req = {e.req_id: e for e in matrix}
    findings: list[Finding] = []
    strengths: list[str] = []
    linked: dict[str, list[str]] = {}
    rules_for_req: dict[str, list[str]] = {}
    confidence_for_req: dict[str, Confidence] = {}
    leads: dict[str, list[tuple[str, str]]] = {}
    lost: dict[str, list[str]] = {}

    for sig in (
        _signals(heuristics, ast_analysis)
        + [{**s, "flow": True} for s in kafka_flow_signals(kafka_flow)]
        + eol_signals(eol_assessment, source_root)
        + _cycle_signals(dep_graph)
        + _static_analysis_signals(static_analysis, heuristics)
        + contract_signals(contracts)
        + list(architecture)
    ):
        reqs = [r for r in sig["requirements"] if r in by_req]
        if not reqs:
            continue
        proofs = _verified_proofs(source_root, sig["matches"], _PROOF_ORDER.get(sig["rule_id"]))
        if not proofs:
            for req in reqs:
                lost.setdefault(req, []).append(sig["rule_id"])
            if unproven is not None:
                unproven.append(sig["rule_id"])
            continue
        structural = sig.get("structural", sig["rule_id"] in STRUCTURAL_RULES)
        confidence = Confidence.MEDIUM if structural else Confidence.LOW
        primary = by_req[reqs[0]]
        cap = sig.get("severity_cap") or (Severity.HIGH if structural else Severity.MEDIUM)
        if sig["rule_id"] in ("SEC-001", "SEC-002") and _samples_only(sig):
            cap = _cap_severity(cap, Severity.MEDIUM)
        severity = _cap_severity(primary.severity, cap)
        if severity == Severity.CRITICAL and confidence == Confidence.LOW:
            confidence = Confidence.MEDIUM
        flow = bool(sig.get("flow"))
        # Les règles du graphe Kafka reprennent des numéros des heuristiques : seules ces dernières sont concernées.
        lead = not flow and (sig["rule_id"] in LEAD_RULES or bool(sig.get("lead")))
        if lead:
            severity = Severity.LOW
        guide = guide_for(sig["rule_id"], flow=flow)
        fid = f"F-AUTO-{len(findings) + 1:03d}"
        findings.append(
            Finding(
                finding_id=fid,
                title=f"[Indice automatique] {sig['title']}",
                domain=primary.domain,
                severity=severity,
                confidence=confidence,
                status="observation" if lead else "partially_compliant",
                related_requirements=reqs,
                info_level="fact" if structural else "deduction",
                observation=sig.get("observation") or (
                    f"Règle {sig['rule_id']} : {sig['occurrences']} emplacement(s) à vérifier. "
                    "Cette présence ne dit pas si l'exigence est respectée ; elle ne change pas son statut."
                    if lead else
                    f"Règle {sig['rule_id']} déclenchée {sig['occurrences']} fois. "
                    "Indice déterministe à confirmer par lecture du contexte (faux positifs possibles)."
                ),
                proofs=proofs,
                occurrences=sig["occurrences"],
                affected_components=sorted({p.path for p in proofs}),
                impact=guide.impact if guide else GENERIC_IMPACT,
                recommendation=recommendation(guide) if guide else GENERIC_FIX,
                priority=_SEVERITY_PRIORITY[severity],
                acceptance_criteria=acceptance(sig["rule_id"], flow=flow),
                origin="deterministic",
            )
        )
        for req in reqs:
            if lead:
                leads.setdefault(req, []).append((sig["rule_id"], fid))
                continue
            linked.setdefault(req, []).append(fid)
            rules_for_req.setdefault(req, []).append(sig["rule_id"])
            prev = confidence_for_req.get(req, Confidence.MEDIUM)
            confidence_for_req[req] = Confidence.LOW if Confidence.LOW in (prev, confidence) else Confidence.MEDIUM

    updated: list[ComplianceEntry] = []
    for entry in matrix:
        if entry.status != ComplianceStatus.NOT_VERIFIABLE:
            updated.append(entry)
            continue
        data = entry.model_dump(mode="json")
        if entry.req_id in linked:
            data.update(
                status=ComplianceStatus.PARTIALLY_COMPLIANT.value,
                confidence=confidence_for_req[entry.req_id].value,
                finding_ids=linked[entry.req_id] + [fid for _, fid in leads.get(entry.req_id, [])],
                justification=(
                    "Pré-évaluation déterministe : indices "
                    f"{', '.join(sorted(set(rules_for_req[entry.req_id])))} à confirmer par l'auditeur."
                ),
                origin="deterministic",
            )
        elif entry.req_id in lost:
            data.update(justification=(
                f"Pré-évaluation déterministe : indice(s) {', '.join(sorted(set(lost[entry.req_id])))} relevé(s), "
                "mais aucune preuve n'a pu être relue dans la source ; à instruire."), origin="deterministic")
        elif entry.req_id == "STD-001" and _no_cycles(dep_graph):
            data.update(
                status=ComplianceStatus.COMPLIANT.value,
                confidence=Confidence.MEDIUM.value,
                justification=(
                    "Pré-évaluation déterministe : aucun cycle détecté (Tarjan) entre modules "
                    "ni entre packages/namespaces."
                ),
                origin="deterministic",
            )
            strengths.append("Aucune dépendance circulaire entre modules ni entre packages (algorithme de Tarjan).")
        elif entry.req_id == "STD-034" and (eol_status := std034_status(eol_assessment, unfixed_versions(source_root))):
            status, justification = eol_status
            data.update(
                status=status,
                confidence=Confidence.MEDIUM.value if status == "compliant" else Confidence.LOW.value,
                justification=justification,
                origin="deterministic",
            )
            if status == "compliant":
                strengths.append("Runtimes et frameworks détectés sur des versions supportées (catalogue EOL).")
        elif found := _conformity_status(entry, (conformity or {}).get(entry.req_id), source_root, leads.get(entry.req_id, [])):
            data.update(found, origin="deterministic")
            if found["status"] == ComplianceStatus.COMPLIANT.value:
                strengths.append(_strength(entry))
        elif entry.req_id in leads:
            data.update(
                finding_ids=[fid for _, fid in leads[entry.req_id]],
                justification=(
                    f"Pré-évaluation déterministe : point(s) à vérifier {', '.join(sorted({r for r, _ in leads[entry.req_id]}))}. "
                    "Leur présence ne suffit pas à dire si l'exigence est respectée."
                ),
                origin="deterministic",
            )
        updated.append(ComplianceEntry.model_validate(data))
    return updated, findings, strengths


def _conformity_status(entry: ComplianceEntry, found: dict[str, Any] | None, source_root: Path | None,
                       leads: Sequence[tuple[str, str]]) -> dict[str, Any] | None:
    """Statut tiré des critères lus : conforme si tous sont prouvés et relus dans la source, sinon non vérifiable et documenté."""
    if not found:
        return None
    proved: list[str] = []
    refs: list[str] = []
    unread = 0
    for check in found["proved"]:
        proofs = _verified_proofs(source_root, check["sites"])
        if not proofs:
            unread += 1
            continue
        spots = [f"{p.path}:{p.start_line}" for p in proofs]
        more = len({(s["path"], s["line"]) for s in check["sites"]}) - len(spots)
        proved.append(f"{check['text']} ({', '.join(spots)}{f' et {more} autre(s)' if more > 0 else ''})")
        refs += spots
    if found["compliant"] and not unread and not leads:
        return {"status": ComplianceStatus.COMPLIANT.value, "confidence": Confidence.MEDIUM.value, "evidence_refs": list(dict.fromkeys(refs)),
                "justification": f"Pré-évaluation déterministe : {' ; '.join(proved)}. À confirmer en revue."}
    parts = []
    if proved:
        parts.append(f"{'Prouvé' if found['decidable'] else 'Éléments favorables, qui ne suffisent pas à conclure'} : {' ; '.join(proved)}.")
    if found["missing"]:
        whys: dict[str, list[str]] = {}
        for check in found["missing"]:
            whys.setdefault(check["why"], []).append(check["text"])
        parts.append("Non établi : " + " ; ".join(f"{', '.join(texts)} ({why})" for why, texts in whys.items()) + ".")
    if unread:
        parts.append(f"{unread} critère(s) dont la preuve n'a pas pu être relue.")
    if leads:
        parts.append(f"Point(s) à vérifier : {', '.join(sorted({r for r, _ in leads}))}.")
    if not parts:
        return None
    return {"status": ComplianceStatus.NOT_VERIFIABLE.value, "evidence_refs": list(dict.fromkeys(refs)), "finding_ids": [fid for _, fid in leads],
            "justification": f"Pré-évaluation déterministe : {' '.join(parts)}"}


def _strength(entry: ComplianceEntry) -> str:
    return f"{entry.requirement.rstrip('.')} ({entry.req_id})."


def strengths_after_review(strengths: Sequence[str], matrix: Sequence[ComplianceEntry]) -> list[str]:
    """Un point fort tiré d'une conformité automatique disparaît quand une personne la conteste, et revient avec elle."""
    contested = {_strength(e) for e in matrix if e.justification.startswith(CONFORMITY_OUT)}
    back = [_strength(e) for e in matrix if e.origin == "deterministic" and e.status == ComplianceStatus.COMPLIANT and e.evidence_refs]
    return list(dict.fromkeys([*(s for s in strengths if s not in contested), *back]))


CONFORMITY_OUT = "Conformité automatique contestée en revue. Motif initial : "
REVIEWED_OUT = "Constat(s) automatique(s) contesté(s) en revue"


def apply_review_effects(matrix: list[ComplianceEntry], findings: Sequence[Finding]) -> list[ComplianceEntry]:
    """Une exigence posée par l'outil ne reste pas en écart quand une personne a contesté tous les constats qui la motivaient.

    Elle redevient non vérifiable, pas conforme : le faux positif est levé, l'exigence reste à instruire. Revenir sur la
    contestation rétablit l'écart. De même, une conformité posée par l'outil et contestée ne compte plus. Un statut posé par un auditeur ou une personne n'est jamais touché.
    """
    by_id = {f.finding_id: f for f in findings}
    out: list[ComplianceEntry] = []
    for entry in matrix:
        gaps = [f for i in entry.finding_ids if (f := by_id.get(i)) and f.status != FindingStatus.OBSERVATION]
        if entry.origin == "deterministic" and not gaps:
            contested = entry.human_review.status == HumanReviewStatus.CONTESTED
            if contested and entry.status == ComplianceStatus.COMPLIANT:
                entry = entry.model_copy(update={"status": ComplianceStatus.NOT_VERIFIABLE, "confidence": Confidence.LOW,
                                                 "justification": CONFORMITY_OUT + entry.justification})
            elif not contested and entry.justification.startswith(CONFORMITY_OUT):
                entry = entry.model_copy(update={"status": ComplianceStatus.COMPLIANT, "confidence": Confidence.MEDIUM,
                                                 "justification": entry.justification.removeprefix(CONFORMITY_OUT)})
        reviewed_out = entry.justification.startswith(REVIEWED_OUT)
        partial = entry.status == ComplianceStatus.PARTIALLY_COMPLIANT
        if entry.origin == "deterministic" and gaps and (partial or reviewed_out):
            contested = all(f.human_review.status == HumanReviewStatus.CONTESTED for f in gaps)
            if contested and partial:
                entry = entry.model_copy(update={
                    "status": ComplianceStatus.NOT_VERIFIABLE, "confidence": Confidence.LOW,
                    "justification": f"{REVIEWED_OUT} : {', '.join(f.finding_id for f in gaps)}. L'exigence reste à instruire."})
            elif not contested and reviewed_out:
                entry = entry.model_copy(update={
                    "status": ComplianceStatus.PARTIALLY_COMPLIANT,
                    "justification": "Pré-évaluation déterministe : indices à confirmer par l'auditeur."})
        out.append(entry)
    return out


def _cycle_signals(dep_graph: dict[str, Any]) -> list[dict[str, Any]]:
    """Un cycle lu dans le graphe est un constat : le dessiner en rouge et laisser STD-001 « non vérifiable » se contredit."""
    out = []
    for key, what, cap in (("module_graph", "modules", Severity.HIGH), ("package_graph", "paquets", Severity.MEDIUM)):
        graph = dep_graph.get(key) or {}
        cycles = graph.get("cycles") or []
        if not cycles:
            continue
        shown = " ; ".join(" ↔ ".join(c) for c in cycles[:5]) + (" ; …" if len(cycles) > 5 else "")
        out.append({
            "rule_id": f"DEP-CYCLE-{'MODULE' if key == 'module_graph' else 'PACKAGE'}", "title": f"Dépendances circulaires entre {what}",
            "requirements": ["STD-001"], "occurrences": len(cycles), "structural": True, "severity_cap": cap,
            "matches": list(graph.get("cycle_evidence") or []),
            "observation": f"{len(cycles)} cycle(s) entre {what}, lus dans le graphe des dépendances : {shown}.",
        })
    return out


def _no_cycles(dep_graph: dict[str, Any]) -> bool:
    mod = dep_graph.get("module_graph") or {}
    pkg = dep_graph.get("package_graph") or {}
    has_graph = len(pkg.get("nodes") or []) > 1 or len(mod.get("nodes") or []) > 1
    return has_graph and not (mod.get("cycles") or []) and not (pkg.get("cycles") or [])
