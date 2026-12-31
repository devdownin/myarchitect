"""Extracteur Architecture Knowledge Model (AKM), moteur de réconciliation et comparateur DAT."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any
import urllib.error

from myarchitec import __version__
from myarchitec.common.architecture_judgment import decided_adrs, introduced
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.french import count
from myarchitec.common.models import SourceKind
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import IsolatedWorkspace, infer_project_name, resolve_source
from myarchitec.repo_mcp.architecture_risks import declared_open as find_declared_open
from myarchitec.repo_mcp.catalog_info import IdentityResolver
from myarchitec.repo_mcp.conformity import delivery_proofs
from myarchitec.repo_mcp.context_signals import analyze_context_signals
from myarchitec.repo_mcp.data_model import extract_data_model
from myarchitec.repo_mcp.db_access import is_sample_path
from myarchitec.repo_mcp.dependencies import extract_dependency_graph
from myarchitec.repo_mcp.event_flows import short_event, surface_flows
from myarchitec.repo_mcp.heuristics import run_heuristics_scan
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.repo_mcp.kafka_flow import extract_kafka_flow, kafka_client_tables
from myarchitec.repo_mcp.nfr_candidates import propose_nfr_candidates
from myarchitec.repo_mcp.nfr_specs import extract_nfr_specs
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.support_table import build_support_table
from myarchitec.repo_mcp.topology import discover_project_topology

from .code_reading import (
    chapter_readings,
    contradictions,
    deployment_readings,
    proposed_adrs,
    reading_state,
    scenarios,
    strategy_facts,
    suggested_answers,
)
from .documented_c4 import documented_diagrams
from .models import (
    DAT_GENERATOR_NAME,
    DAT_TEMPLATE_VERSION,
    AdrEntry,
    ArchitectureKnowledgeModel,
    CompletenessAssessment,
    CompletenessStatus,
    ConfidenceLevel,
    DeploymentConnectorMetadata,
    DeploymentMapping,
    DeploymentSnapshot,
    DivergenceRecord,
    FactQualification,
    FlowScenario,
    GenerationMetadata,
    GeneratorMetadata,
    GitMetadata,
    GlossaryEntry,
    MappingStatus,
    Provenance,
    QualifiedFact,
    QualityDexItem,
    KafkaClientFinding,
    KafkaClientRow,
    KafkaClientsPosture,
    QualityDexPosture,
    RiskItemDat,
    RuntimeTopology,
    SecurityAxisItem,
    SecurityPosture,
    SourceSyncRecord,
    SupportedComponent,
)
from .open_questions import apply_answers, build_open_questions
from .octopus import (
    OctopusReadOnlyClient,
    load_deployment_mappings,
    load_deployment_snapshot,
    resolve_component_mapping,
)
from .runtime_topology import DEV_PLATFORMS, build_runtime_topology
from .system_graph import read_system, system_style


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_days_ago(raw_ts: str | None) -> int | None:
    if not raw_ts:
        return None
    try:
        dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - dt
        return max(0, delta.days)
    except ValueError:
        return None


def _git_metadata(root: Path, source_desc: dict[str, Any]) -> GitMetadata:
    kind = "git" if str(source_desc.get("kind", "")).startswith("git") else "directory"
    repo_url: str | None = None
    branch: str | None = source_desc.get("branch") or source_desc.get("ref")
    commit_sha: str | None = source_desc.get("commit")
    commit_date: str | None = None

    if kind == "git":
        def _git(*args: str) -> str | None:
            try:
                out = subprocess.check_output(
                    ["git", "-C", str(root), *args],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=5,
                ).strip()
                return out or None
            except (OSError, subprocess.SubprocessError):
                return None

        repo_url = _git("remote", "get-url", "origin") or str(source_desc.get("location") or "")
        if repo_url:
            # Masquer d'éventuelles credentials embarquées dans l'URL Git
            repo_url = re.sub(r"://[^/@]+@", "://***@", repo_url)
        branch = branch or _git("rev-parse", "--abbrev-ref", "HEAD")
        commit_sha = commit_sha or _git("rev-parse", "HEAD")
        commit_date = _git("show", "-s", "--format=%cI", "HEAD")
    else:
        repo_url = str(source_desc.get("location") or root.name)
        commit_sha = f"sha256:{source_desc['directory_sha256']}" if source_desc.get("directory_sha256") else None

    return GitMetadata(
        repository_url=repo_url,
        branch=branch,
        commit_sha=commit_sha,
        commit_date=commit_date,
        source_kind=kind,  # type: ignore[arg-type]
    )


def _extract_adr_decision_summary(text: str, rel: str) -> str:
    """Extrait le résumé de la décision depuis `## Décision` / `## Decision` ou le 1er paragraphe."""
    lines = text.splitlines()
    # 1. Chercher une section explicite Décision / Decision Outcome
    in_dec = False
    dec_buf: list[str] = []
    for ln in lines:
        s = ln.strip()
        if re.match(r"^#{2,3}\s+(?:d[ée]cision(?:\s+retenue)?|decision(?:\s+outcome)?)\b", s, re.IGNORECASE):
            in_dec = True
            continue
        if in_dec:
            if s.startswith("#"):
                break
            if s:
                dec_buf.append(s)
                if len(" ".join(dec_buf)) >= 180:
                    break
    if dec_buf:
        return redact_text(" ".join(dec_buf)[:240]).text

    # 2. Fallback : premier paragraphe substantiel hors frontmatter YAML et titres
    in_fm = False
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if idx == 0 and s == "---":
            in_fm = True
            continue
        if in_fm:
            if s == "---":
                in_fm = False
            continue
        if not s or s.startswith("#") or re.match(r"^(?:status|statut|date)\s*:", s, re.IGNORECASE):
            continue
        return redact_text(s[:240]).text

    return f"Décision documentée dans `{rel}`."


def _extract_adrs(root: Path) -> tuple[list[AdrEntry], list[AdrEntry]]:
    validated: list[AdrEntry] = []
    proposed: list[AdrEntry] = []
    candidates: list[Path] = []
    for folder in (root / "docs" / "adr", root / "docs" / "adrs", root / "adr"):
        if folder.is_dir():
            candidates.extend(sorted(folder.glob("*.md")))
    for doc_file in sorted((root / "docs").glob("decisions*.md")) if (root / "docs").is_dir() else []:
        candidates.append(doc_file)

    for idx, path in enumerate(candidates[:20], start=1):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        title = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.strip().startswith("#")), path.stem)
        rel = path.resolve().relative_to(root.resolve()).as_posix()
        is_proposed = bool(re.search(r"\b(?:proposed|draft|en\s+discussion|proposé)\b", text[:600], re.IGNORECASE))
        decision_summary = _extract_adr_decision_summary(text, rel)
        entry = AdrEntry(
            adr_id=f"ADR-{idx:03d}",
            title=redact_text(title).text,
            status="PROPOSED_TO_CONFIRM" if is_proposed else "VALIDATED",
            decision=decision_summary,
            qualification=FactQualification.INFERRED if is_proposed else FactQualification.DECLARED,
            source_ref=f"{rel}:1",
        )
        if is_proposed:
            proposed.append(entry)
        else:
            validated.append(entry)
    return validated, proposed


_AUTH_LIBRARY_RE = re.compile(r"(?i)oauth|oidc|openid|keycloak|jwt|jose\b|spring-security|starter-security|auth0|\bmsal|passport|Microsoft\.Identity|AspNetCore\.Authentication")


def _names(names: Sequence[str]) -> str:
    return ", ".join(f"`{n}`" for n in dict.fromkeys(names))


def _secret_risks(heuristics: dict[str, Any]) -> list[RiskItemDat]:
    """Le risque ``R-SECRETS`` d'un DAT produit sans audit ; avec un audit, ceux de l'audit le remplacent."""
    hits = next((h for h in heuristics.get("heuristics") or [] if h.get("rule_id") == "SEC-001"), None)
    if not hits or not hits.get("total_occurrences"):
        return []
    matches = sorted(hits.get("matches") or [], key=lambda m: is_sample_path(str(m.get("path"))))
    level: Any = "medium" if int(hits["total_occurrences"]) <= len(matches) and all(is_sample_path(str(m.get("path"))) for m in matches) else "high"
    return [RiskItemDat(
        risk_id="R-SECRETS", title="Secrets exposés", criticality=level, probability=level,
        impact=f"{count(int(hits['total_occurrences']), 'ligne ressemble', 'lignes ressemblent')} à un secret écrit dans le dépôt.",
        recommendation="Vérifier ces lignes ; retirer du code tout vrai secret et le changer.",
        evidence_refs=[f"{m.get('path')}:{m.get('line') or 1}" for m in matches[:5]], source="audit")]


def _build_security_posture(
    heuristics: dict[str, Any],
    context_sig: dict[str, Any],
    inventory: dict[str, Any],
    deployment: DeploymentSnapshot | None,
    security_boundaries: list[dict[str, Any]] | None = None,
    runtime: RuntimeTopology | None = None,
    declared_open: dict[str, str] | None = None,
    delivery: tuple[list[Any], list[Any]] = ([], []),
    token_links: Sequence[dict[str, Any]] = (),
) -> SecurityPosture:
    """``declared_open`` : la phrase de la documentation qui dit que l'application n'authentifie pas (``quote``, ``ref``)."""
    workloads = [w for w in runtime.workloads if w.platform not in DEV_PLATFORMS] if runtime else []
    accounts = sorted({w.service_account for w in workloads if w.service_account})
    with_secrets = [w for w in workloads if w.secrets]
    exposed = [e for e in runtime.exposures if e.external] if runtime else []
    # Un AppHost ouvre une ressource sans dire où TLS est terminé : il ne répond pas à la question.
    judged = [e for e in exposed if e.platform not in ("aspire", "aspire-local")]
    with_tls = [e for e in judged if e.tls]
    policies = runtime.network_policies if runtime else []
    hits = heuristics.get("heuristics", [])
    by_rule = {h.get("rule_id"): h for h in hits if isinstance(h, dict)}
    deps = inventory.get("dependencies", [])
    ecosystems = sorted({str(d["ecosystem"]) for d in deps if isinstance(d, dict) and d.get("ecosystem")})
    ctx_text = json.dumps(context_sig, ensure_ascii=False).lower()
    sec_bounds = security_boundaries or []
    sb_roles: list[str] = []
    sb_refs: list[str] = []
    for sb in sec_bounds:
        if not isinstance(sb, dict):
            continue
        det = sb.get("details") or {}
        for r in det.get("roles") or []:
            rs = str(r).strip()
            if rs and rs not in sb_roles:
                sb_roles.append(rs)
        if sb.get("path") and sb.get("start_line"):
            ref = f"{sb['path']}:{sb['start_line']}"
            if ref not in sb_refs:
                sb_refs.append(ref)

    guards = list(dict.fromkeys(
        str(rule) for sb in sec_bounds if isinstance(sb, dict) and (rule := (sb.get("details") or {}).get("rule"))
        and not re.search(r"anonymous|permitAll", str(rule), re.IGNORECASE)))
    # Seuls comptent les composants lus et leur emplacement : le mot « role », « jwt » ou « policy » écrit quelque part ne prouve rien.
    components = list(dict.fromkeys(str(sb["symbol"]) for sb in sec_bounds if isinstance(sb, dict) and sb.get("symbol")
                                    and sb.get("kind") in ("java_security_component", "dotnet_auth")))
    mechanisms = [m for m in (context_sig.get("cross_cutting") or {}).get("mechanisms") or [] if m.get("category") == "security"]
    sb_refs += [r for r in dict.fromkeys(f"{m['path']}:{m['line']}" for m in mechanisms) if r not in sb_refs]
    libraries = sorted({str(d["name"]) for d in deps if isinstance(d, dict) and d.get("name") and _AUTH_LIBRARY_RE.search(str(d["name"]))})
    has_auth = bool(sb_roles or guards or components or mechanisms)
    has_rbac = bool(sb_roles)
    if sb_roles:
        auth = f"Contrôle d'accès lu dans le code (rôles ou politiques : {', '.join(sb_roles[:6])}). Portée exacte à confirmer."
    elif guards:
        auth = f"Contrôle d'accès lu dans le code : {', '.join(f'`{g[:60]}`' for g in guards[:3])}. Portée exacte à confirmer."
    elif components or mechanisms:
        named = components or list(dict.fromkeys(str(m["mechanism"]) for m in mechanisms))
        auth = f"{'Composants' if len(named) > 1 else 'Composant'} de sécurité lu{'s' if len(named) > 1 else ''} dans le code : {', '.join(f'`{n}`' for n in named[:4])}. Les routes protégées sont à confirmer."
    elif declared_open:
        auth = ""
    elif libraries:
        auth = f"{'Bibliothèques' if len(libraries) > 1 else 'Bibliothèque'} de sécurité en dépendance ({', '.join(f'`{n}`' for n in libraries[:3])}), sans contrôle d'accès lu dans le code."
    else:
        auth = "Aucun mécanisme d'authentification lu dans le code ni dans les manifestes."
    stated = f"La documentation dit : « {declared_open['quote']} » ({declared_open['ref']})." if declared_open else ""
    open_refs = [declared_open["ref"]] if declared_open else []
    auth_known = FactQualification.INFERRED if has_auth else FactQualification.DECLARED if declared_open else FactQualification.UNKNOWN
    has_tls = any(k in ctx_text for k in ("tls", "https", "ssl", "ingress"))
    ci_cd_entries = inventory.get("ci_cd_files") or inventory.get("ci_cd") or []
    has_sbom = bool(delivery[0]) or any(
        "sbom" in str(p).lower() or "cyclonedx" in str(p).lower()
        for p in ci_cd_entries
    )
    sec_hits = int((by_rule.get("SEC-001") or {}).get("total_occurrences") or 0)
    sens_vars = [v for v in (deployment.variable_refs if deployment else []) if v.is_sensitive]

    def _axis(
        axis: str,
        summary: str,
        qual: FactQualification,
        conf: ConfidenceLevel,
        refs: list[str] | None = None,
        gaps: list[str] | None = None,
    ) -> SecurityAxisItem:
        return SecurityAxisItem(
            axis=axis,
            summary=summary,
            qualification=qual,
            confidence=conf,
            evidence_refs=refs or [],
            gaps=gaps or [],
        )

    axes = [
        _axis(
            "Authentification & autorisation",
            " ".join(x for x in (auth, stated) if x),
            auth_known,
            ConfidenceLevel.MEDIUM if has_auth or declared_open else ConfidenceLevel.NONE,
            refs=[*open_refs, *sb_refs][:5],
            gaps=["Nommer ce qui reste ouvert et ce qui le protège (réseau, passerelle)."] if declared_open
            else [] if has_auth else ["Documenter le protocole d'authentification (OIDC/OAuth2/SAML) et les scopes."],
        ),
        _axis(
            "Authentification interservices",
            f"{_names([str(x['source']) for x in token_links])} {'reçoivent' if len({x['source'] for x in token_links}) > 1 else 'reçoit'} l'adresse de "
            f"{_names([str(x['target']) for x in token_links])}, qui délivre les jetons. Les appels qui exigent un jeton sont à confirmer." if token_links
            else "Mode d'authentification interservices (mTLS, client credentials, API key) non prouvé par le code seul.",
            FactQualification.INFERRED if token_links else FactQualification.UNKNOWN,
            ConfidenceLevel.MEDIUM if token_links else ConfidenceLevel.NONE,
            refs=list(dict.fromkeys(f"{x['path']}:{x['line']}" for x in token_links))[:5],
            gaps=["Préciser le mécanisme d'authentification entre microservices et vers les systèmes externes."],
        ),
        _axis(
            "Identités techniques & comptes de service",
            f"Comptes de service Kubernetes déclarés : {', '.join(accounts[:6])}." if accounts
            else "Comptes de service (Kubernetes ServiceAccount, Managed Identity, IAM Role) non observés.",
            FactQualification.DECLARED if accounts else FactQualification.UNKNOWN,
            ConfidenceLevel.MEDIUM if accounts else ConfidenceLevel.NONE,
            refs=[w.evidence for w in workloads if w.service_account][:5],
            gaps=["Recenser les identités techniques et vérifier le principe de moindre privilège."],
        ),
        _axis(
            "Gestion, stockage & rotation des secrets",
            (
                f"{len(sens_vars)} variable(s) sensible(s) référencée(s) dans le fournisseur de déploiement "
                "(noms uniquement, valeurs filtrées)."
                if sens_vars
                else f"{len(with_secrets)} charge(s) lisent leurs secrets dans des objets Kubernetes ("
                f"{', '.join(sorted({s for w in with_secrets for s in w.secrets})[:6])}). Rotation non documentée."
                if with_secrets
                else "Gestion et politique de rotation des secrets non documentées."
            )
            + (f" ATTENTION : {count(sec_hits, 'ligne ressemble', 'lignes ressemblent')} à un secret écrit en dur (règle SEC-001)." if sec_hits else ""),
            # Un secret à vérifier est un risque de l'audit (R-SECRETS), pas une contradiction entre deux sources.
            FactQualification.DECLARED if sens_vars or with_secrets else FactQualification.INFERRED if sec_hits else FactQualification.UNKNOWN,
            ConfidenceLevel.HIGH if sens_vars or with_secrets else ConfidenceLevel.LOW if sec_hits else ConfidenceLevel.NONE,
            refs=([f"{e.get('path')}:{e.get('line') or 1}" for e in sorted((by_rule.get("SEC-001") or {}).get("matches") or [], key=lambda e: is_sample_path(str(e.get("path"))))]
                  + [w.evidence for w in with_secrets])[:5],
            gaps=(["Vérifier ces lignes ; retirer du code tout vrai secret et le changer."] if sec_hits else [])
            + ["Documenter le coffre de secrets (Vault/KeyVault/KMS) et la fréquence de rotation."],
        ),
        _axis(
            "Classification & sensibilité des données",
            "Classification des données (PII, RGPD, confidentiel) non déclarée dans le dépôt.",
            FactQualification.UNKNOWN,
            ConfidenceLevel.NONE,
            gaps=["Qualifier la sensibilité des données manipulées et les durées de rétention RGPD."],
        ),
        _axis(
            "Chiffrement au repos et en transit",
            f"TLS déclaré sur {len(with_tls)} exposition(s) externe(s) sur {len(judged)} ; chiffrement au repos non vérifiable ici." if judged
            else "Indices TLS/HTTPS détectés en transit ; chiffrement au repos non vérifiable par analyse statique." if has_tls
            else "Chiffrement en transit et au repos non prouvé.",
            FactQualification.DECLARED if judged else FactQualification.INFERRED if has_tls else FactQualification.UNKNOWN,
            ConfidenceLevel.MEDIUM if judged else ConfidenceLevel.LOW if has_tls else ConfidenceLevel.NONE,
            refs=[e.evidence for e in judged][:5],
            gaps=["Confirmer TLS 1.2+/1.3 sur tous les flux et le chiffrement au repos des stockages."],
        ),
        _axis(
            "Exposition réseau & segmentation",
            f"{'Exposé hors du cluster' if judged or not exposed else 'Ouvert par AppHost Aspire'} : {', '.join(f'{e.name} ({e.kind})' for e in exposed[:6]) or 'rien de déclaré'} ; "
            f"{len(policies)} NetworkPolicy déclarée(s)." if exposed or policies
            else "Exposition réseau et règles de filtrage non déclarées dans le dépôt.",
            FactQualification.DECLARED if exposed or policies else FactQualification.UNKNOWN,
            ConfidenceLevel.MEDIUM if exposed or policies else ConfidenceLevel.NONE,
            refs=[*(e.evidence for e in exposed), *policies][:5],
            gaps=["Documenter la zone réseau (DMZ/interne), les Ingress et les NetworkPolicies."],
        ),
        _axis(
            "RBAC & permissions",
            f"Contrôle d'accès par rôles ou politiques lu dans le code ({', '.join(sb_roles[:6])})." if sb_roles
            else "Aucun rôle ni politique d'accès lu dans le code.",
            FactQualification.INFERRED if has_rbac else FactQualification.UNKNOWN,
            ConfidenceLevel.MEDIUM if has_rbac else ConfidenceLevel.NONE,
            refs=sb_refs[:5] if has_rbac else [],
            gaps=["Formaliser la matrice rôles × permissions."],
        ),
        _axis(
            "Vulnérabilités & dépendances logicielles",
            f"{count(len(deps), 'dépendance inventoriée', 'dépendances inventoriées')}"
            + (f" ({', '.join(ecosystems)})" if ecosystems else "") + " ; les vulnérabilités connues demandent un scan (Trivy, OSV-Scanner).",
            FactQualification.DECLARED if deps else FactQualification.UNKNOWN,
            ConfidenceLevel.MEDIUM if deps else ConfidenceLevel.NONE,
            gaps=["Exécuter un scan CVE (Trivy / OSV-Scanner) sur chaque release."],
        ),
        _axis(
            "SBOM & chaîne d'approvisionnement",
            "La CI produit un SBOM" + (" et atteste ou signe ce qu'elle publie." if delivery[1] else ", sans signature lue.") if delivery[0]
            else "Référence SBOM détectée dans la CI/CD." if has_sbom else "Génération de SBOM (CycloneDX/SPDX) et signature d'artefacts non détectées.",
            FactQualification.DECLARED if has_sbom else FactQualification.UNKNOWN,
            ConfidenceLevel.MEDIUM if has_sbom else ConfidenceLevel.NONE,
            refs=[f"{s['path']}:{s['line']}" for s in [*delivery[0][:3], *delivery[1][:2]]],
            gaps=[] if has_sbom else ["Produire un SBOM (Syft/CycloneDX) et signer les images/artefacts."],
        ),
        _axis(
            "Journalisation & audit de sécurité",
            "Journalisation de sécurité (auth, accès sensibles, rétention SIEM) non prouvée par le code seul.",
            FactQualification.UNKNOWN,
            ConfidenceLevel.NONE,
            gaps=["Documenter les événements d'audit tracés et leur collecte SIEM."],
        ),
    ]
    return SecurityPosture(
        axes=axes,
        sensitive_variables_detected=len(sens_vars),
        secrets_redaction_verified=True,
    )


def _nfr_value(nfr: dict[str, Any]) -> str:
    """Seuil lisible : ``<= 200 ms``, que le seuil soit un nombre ou ``{comparator, value}``."""
    raw = nfr.get("threshold")
    comparator, value = (raw.get("comparator"), raw.get("value")) if isinstance(raw, dict) else (nfr.get("comparator"), raw)
    return " ".join(str(x) for x in (comparator, value, nfr.get("unit")) if x not in (None, ""))


def _kafka_clients(kafka: dict[str, Any], root_name: str = "", app_name: str = "") -> KafkaClientsPosture | None:
    """``root_name`` : dossier de l'instantané, que le graphe donne pour nom au service de la racine ; remplacé par ``app_name``."""
    tables = kafka_client_tables(kafka)
    if not tables:
        return None

    def label(service: str) -> str:
        return app_name if app_name and service == root_name else service

    return KafkaClientsPosture(
        summary=tables[0][1],
        clients=[KafkaClientRow(service=label(r[0]), client=r[1], written=r[2], defaults=r[3], evidence=r[4]) for r in tables[0][3]],
        findings=[KafkaClientFinding(severity=r[0], service=label(r[1]), client=r[2], observation=r[3], risk=r[4], recommendation=r[5])
                  for _, _, _, rows in tables[1:] for r in rows],
    )


def _build_quality_dex_posture(
    nfr_specs_res: dict[str, Any],
    nfr_cand_res: dict[str, Any],
    context_sig: dict[str, Any],
) -> QualityDexPosture:
    objectives: list[QualityDexItem] = []
    configs: list[QualityDexItem] = []
    observations: list[QualityDexItem] = []
    missing: list[str] = []

    for comp in nfr_specs_res.get("components", []):
        for nfr in comp.get("nfrs", []):
            if not isinstance(nfr, dict):
                continue
            objectives.append(
                QualityDexItem(
                    metric=str(nfr.get("name") or nfr.get("id") or "ENF"),
                    category="objective",
                    value=_nfr_value(nfr),
                    qualification=FactQualification.DECLARED,
                    evidence_refs=[str(nfr.get("source"))] if nfr.get("source") else [],
                    notes=f"Type : {nfr.get('type', 'application')} · Criticité : {nfr.get('criticality', 'medium')}",
                )
            )

    for cand in nfr_cand_res.get("candidates", [])[:15]:
        if not isinstance(cand, dict):
            continue
        configs.append(
            QualityDexItem(
                metric=f"`{cand['key']}`" if cand.get("key") else str(cand.get("name") or "Paramètre"),
                category="configuration",
                value=" ".join(str(x) for x in (cand.get("raw_value"), cand.get("unit")) if x not in (None, "")),
                qualification=FactQualification.INFERRED,
                evidence_refs=[str(cand.get("source"))] if cand.get("source") else [],
                notes="Seuil de configuration déclaré/inféré — ne constitue pas une preuve de SLA/disponibilité réelle.",
            )
        )

    ctx_text = json.dumps(context_sig, ensure_ascii=False).lower()
    tools = [label for key, label in (("actuator", "Spring Boot Actuator"), ("micrometer", "Micrometer"), ("prometheus", "Prometheus"),
                                      ("opentelemetry", "OpenTelemetry"), ("health", "contrôles de santé")) if key in ctx_text]
    if tools:
        configs.append(
            QualityDexItem(
                metric="Observabilité (métriques, contrôles de santé)",
                category="configuration",
                value=f"Cité dans le dépôt : {', '.join(tools)}",
                qualification=FactQualification.INFERRED,
                notes="Configuration détectée dans le code ; collecte effective à confirmer en exploitation.",
            )
        )

    obj_names = " ".join(o.metric.lower() for o in objectives)
    for required_topic in ("SLI/SLO & disponibilité", "RTO / RPO & reprise après sinistre", "Sauvegarde & restauration", "Runbooks & gestion d'incidents"):
        token = required_topic.split()[0].lower().split("/")[0]
        if token not in obj_names:
            missing.append(f"{required_topic} : non déclaré (UNKNOWN).")

    if not observations:
        observations.append(
            QualityDexItem(
                metric="Mesures d'exploitation (disponibilité, latence P95/P99, taux d'erreur)",
                category="observation",
                value="Aucune source APM / supervision temps réel raccordée lors de cette génération.",
                qualification=FactQualification.UNKNOWN,
            )
        )

    return QualityDexPosture(
        declared_objectives=objectives,
        declared_configurations=configs,
        observed_metrics=observations,
        missing_items=missing,
    )


EXCHANGES = "Échanges asynchrones"  # dit seulement qu'un courtier existe
_LEGEND_TERMS = frozenset({"DAT", "AKM", "DECLARED", "OBSERVED", "INFERRED", "CONFLICT", "STALE"})


def uncovered_chapters(model: ArchitectureKnowledgeModel) -> list[str]:
    """Chapitres sans contenu propre : rien, ou seulement ce que le gabarit ou un autre chapitre écrit déjà.

    Une lecture par LLM ne couvre pas un chapitre : il faut un fait du dépôt ou une réponse de l'équipe.
    """
    def stated(rows: Sequence[Any]) -> list[Any]:
        return [x for x in rows if x.qualification != FactQualification.UNKNOWN]

    own = {
        "1. Introduction et objectifs": bool(model.system or model.owner or stated([model.business_criticality] if model.business_criticality else [])),
        "2. Contraintes": bool(model.support or [c for c in stated(model.constraints) if c.fact_id != "CONST-TECH"]),
        "3. Contexte": any(d.level == "context" and d.relations for d in model.c4_diagrams),
        "4. Stratégie de solution": any(s.fact_id != "STRAT-STYLE" and s.provenance.source_type != "ai" for s in stated(model.architecture_strategy)),
        "5. Blocs": bool(stated(model.containers)),
        "6. Vue dynamique": any(d.name != EXCHANGES for d in stated(model.dynamics) if not d.trust),
        "7. Déploiement": model.deployment is not None or model.runtime is not None,
        "8. Concepts transverses": bool(stated(model.security.axes) or model.kafka_clients),
        "9. Décisions": bool(model.adrs_validated or [a for a in model.adrs_proposed if not a.trust]),
        "10. Exigences de qualité": bool(model.quality_dex.declared_objectives or [m for m in model.quality_dex.observed_metrics if m.qualification == FactQualification.OBSERVED]),
        "11. Risques": bool(model.risks or model.divergences),
        "12. Glossaire": any(g.term not in _LEGEND_TERMS for g in model.glossary),
    }
    return [title for title, filled in own.items() if not filled]


def _event_scenarios(root: Path, surfaces: dict[str, Any], applications: Sequence[dict[str, Any]]) -> list[FlowScenario]:
    """Les suites d'événements qui traversent plusieurs services, une ligne chacune ; le schéma est dans le DAA."""
    out = []
    for f in surface_flows(root, surfaces, applications)["flows"]:
        chain = list(dict.fromkeys(short_event(s["event"]) for s in f["steps"]))
        out.append(FlowScenario(name=f["title"], kind="async", participants=f["services"], qualification=FactQualification.INFERRED, evidence_refs=[f["evidence"]],
                                description=f"{count(len(chain), 'événement')} : {', '.join(chain[:8])}{'…' if len(chain) > 8 else '.'} Départ : `{f['evidence']}`."))
    return out


def reconcile_knowledge(
    model: ArchitectureKnowledgeModel,
    *,
    stale_after_days: int = 7,
    strict_mode: bool = False,
) -> ArchitectureKnowledgeModel:
    """Détecte divergences (CONFLICT/STALE/mappings/lacunes), calcule la complétude et applique le mode strict."""
    divergences: list[DivergenceRecord] = []
    human_validations: list[str] = []
    missing_items: list[str] = []
    div_seq = 0

    def _add_div(
        severity: str,
        category: str,
        title: str,
        description: str,
        recommendation: str,
        *,
        declared_value: str | None = None,
        observed_value: str | None = None,
        evidence_refs: list[str] | None = None,
        requires_human_validation: bool = False,
    ) -> None:
        nonlocal div_seq
        div_seq += 1
        divergences.append(
            DivergenceRecord(
                divergence_id=f"DIV-{div_seq:03d}",
                severity=severity,  # type: ignore[arg-type]
                category=category,  # type: ignore[arg-type]
                title=title,
                description=description,
                declared_value=declared_value,
                observed_value=observed_value,
                evidence_refs=evidence_refs or [],
                recommendation=recommendation,
                requires_human_validation=requires_human_validation,
            )
        )
        if requires_human_validation:
            human_validations.append(title)

    # 1. Identité déclarée vs inférée
    if model.identity_qualification != FactQualification.DECLARED:
        missing_items.append("Identité composant non déclarée dans `catalog-info.yaml` (identifiant inféré).")
        human_validations.append(f"Confirmer l'identifiant composant `{model.component_id}` dans `catalog-info.yaml`.")

    # 2. Fraîcheur des sources
    stale_sources = 0
    for src in model.sources:
        if src.provider == "git" and src.available:
            # Le dépôt vient d'être lu : un commit ancien dit l'âge du code, pas une lecture périmée.
            src.freshness_status = FactQualification.DECLARED
        elif src.queried and src.available and src.last_sync_at:
            days = _parse_iso_days_ago(src.last_sync_at)
            src.freshness_days = days
            if days is not None and days > stale_after_days:
                src.freshness_status = FactQualification.STALE
                stale_sources += 1
                _add_div(
                    "medium",
                    "stale_source",
                    f"Source périmée : {src.source_name}",
                    f"Dernière synchronisation il y a {days} jour(s) (> seuil {stale_after_days}j).",
                    f"Resynchroniser la source `{src.source_name}` avant diffusion officielle du DAT.",
                    requires_human_validation=True,
                )
            else:
                src.freshness_status = FactQualification.OBSERVED
        elif src.configured and not src.available:
            src.freshness_status = FactQualification.UNKNOWN
            missing_items.append(f"Source configurée mais indisponible : {src.source_name} ({src.error or 'erreur inconnue'}).")

    # 3. Mapping Git ↔ Déploiement
    for issue in model.mapping_issues:
        cat = "ambiguous_mapping" if "ambigu" in issue.lower() else "unvalidated_mapping"
        _add_div(
            "high",
            cat,
            "Mapping Git / Déploiement à résoudre",
            issue,
            "Valider explicitement le mapping via `myarchitec dat mapping validate`.",
            requires_human_validation=True,
        )

    # 4. Conflit Git vs Déploiement observé (uniquement si mapping VALIDATED et déploiement présent)
    git_sha = model.generation_metadata.git.commit_sha
    if (
        model.deployment is not None
        and model.mapping is not None
        and model.mapping.status == MappingStatus.VALIDATED
    ):
        for env in model.deployment.environments:
            if env.active_commit_sha and git_sha and not git_sha.startswith("sha256:"):
                if not (git_sha.startswith(env.active_commit_sha) or env.active_commit_sha.startswith(git_sha)):
                    _add_div(
                        "high",
                        "git_vs_deployment",
                        f"Divergence Git vs version déployée ({env.environment})",
                        f"Le commit Git analysé diffère du commit actif observé sur l'environnement `{env.environment}`.",
                        "Vérifier si une release est en attente de déploiement ou si un rollback a eu lieu.",
                        declared_value=git_sha[:12],
                        observed_value=f"{env.active_version or '?'} ({env.active_commit_sha[:12]})",
                        requires_human_validation=True,
                    )
            if env.rollback_detected:
                _add_div(
                    "high",
                    "git_vs_deployment",
                    f"Rollback détecté sur {env.environment}",
                    f"Un retour à une version antérieure ({env.active_version}) a été observé sur `{env.environment}`.",
                    "Documenter la cause racine du rollback et mettre à jour la section Risques.",
                    observed_value=env.active_version,
                    requires_human_validation=True,
                )

    # 5. Lacunes Sécurité & DEX
    for ax in model.security.axes:
        if ax.qualification == FactQualification.CONFLICT:
            _add_div(
                "critical",
                "security_gap",
                f"Conflit sécurité : {ax.axis}",
                ax.summary,
                " ".join(ax.gaps) or "Corriger l'anomalie de sécurité.",
                evidence_refs=ax.evidence_refs,
                requires_human_validation=True,
            )
        elif ax.qualification == FactQualification.UNKNOWN:
            missing_items.append(f"Sécurité — {ax.axis} non renseigné.")

    missing_items.extend(model.quality_dex.missing_items)

    # 6. Propositions ADR & diagrammes C4
    if model.adrs_proposed:
        human_validations.append(f"{len(model.adrs_proposed)} proposition(s) d'ADR à valider ou rejeter.")
    for diag in model.c4_diagrams:
        if not diag.syntax_valid:
            _add_div(
                "critical",
                "inferred_unconfirmed",
                f"Diagramme C4 invalide : {diag.title}",
                "; ".join(diag.syntax_errors),
                "Corriger la syntaxe Mermaid avant publication.",
                requires_human_validation=True,
            )

    model.divergences = divergences

    # Un seul registre : les risques de l'audit, sous leur identifiant, puis les divergences critiques ou élevées.
    risks: list[RiskItemDat] = [r for r in model.risks if r.source == "audit"]
    for idx, div in enumerate(divergences, start=1):
        if div.severity in ("critical", "high"):
            risks.append(
                RiskItemDat(
                    risk_id=f"RISK-{idx:03d}",
                    title=div.title.removeprefix("Conflit sécurité : "),
                    criticality=div.severity,
                    impact=div.description,
                    probability="high" if div.severity == "critical" else "medium",
                    recommendation=div.recommendation,
                    qualification=FactQualification.CONFLICT if div.category == "git_vs_deployment" else FactQualification.INFERRED,
                    evidence_refs=div.evidence_refs,
                )
            )
    model.risks = risks

    # Comptage transparent des qualifications sur l'ensemble des sections
    qual_counts: Counter[str] = Counter()
    for item in [
        *model.facts,
        *model.constraints,
        *model.containers,
        *model.dynamics,
        *model.security.axes,
        *model.adrs_validated,
        *model.adrs_proposed,
        *model.quality_dex.declared_objectives,
        *model.quality_dex.declared_configurations,
        *model.quality_dex.observed_metrics,
    ]:
        qual_counts[item.qualification.value] += 1

    conflicts_count = sum(1 for d in divergences if d.category in ("git_vs_deployment", "security_gap") or d.severity == "critical")
    has_mapping_problem = bool(model.mapping_issues)
    uncovered = uncovered_chapters(model)
    covered_sections = 12 - len(uncovered)

    if conflicts_count > 0 or stale_sources > 0 or has_mapping_problem:
        status = CompletenessStatus.NEEDS_REVIEW
    elif len(missing_items) <= 2 and covered_sections >= 10:
        status = CompletenessStatus.COMPLETE
    else:
        status = CompletenessStatus.PARTIAL

    model.completeness = CompletenessAssessment(
        status=status,
        covered_sections=covered_sections,
        total_sections=12,
        uncovered_sections=uncovered,
        qualified_facts_by_status=dict(sorted(qual_counts.items())),
        missing_items=missing_items[:25],
        conflicts_count=conflicts_count,
        stale_sources_count=stale_sources,
        human_validations_required=sorted(set(human_validations)),
        static_and_ai_limits=[
            "L'analyse statique ne prouve pas l'état runtime réel (disponibilité effective, règles pare-feu, trafic actif).",
            "Une dépendance détectée dans le code ou un manifeste n'est pas nécessairement active en production.",
            "Toute déduction algorithmique ou IA est marquée `INFERRED` et ne constitue jamais un fait établi sans validation humaine.",
        ],
    )

    model.open_questions = build_open_questions(model)

    # Mode strict : interdit toute affirmation DECLARED/OBSERVED sans preuve et tout diagramme invalide
    if strict_mode:
        violations: list[str] = []
        for f in model.facts:
            if f.qualification in (FactQualification.DECLARED, FactQualification.OBSERVED) and not f.provenance.evidence_refs:
                violations.append(f"Fait '{f.fact_id}' ({f.qualification.value}) sans référence de preuve.")
        for diag in model.c4_diagrams:
            if not diag.syntax_valid:
                violations.append(f"Diagramme '{diag.title}' invalide : {diag.syntax_errors}")
        if violations:
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Mode strict DAT violé ({len(violations)} anomalie(s)) : " + "; ".join(violations[:5]),
                {"violations": violations},
            )

    # Empreinte déterministe (exclut generated_at pour reproductibilité sur le même instantané de faits)
    hash_payload = model.model_dump(
        mode="json",
        exclude={"snapshot_hash": True, "generation_metadata": {"generated_at"}},
    )
    model.snapshot_hash = "sha256:" + hashlib.sha256(
        json.dumps(hash_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return model


def build_architecture_knowledge(
    source_path: str | Path,
    *,
    ref: str | None = None,
    component_id: str | None = None,
    mapping_file: str | Path | None = None,
    octopus_url: str | None = None,
    octopus_space: str | None = None,
    octopus_project: str | None = None,
    octopus_api_key: str | None = None,
    octopus_api_key_env: str = "OCTOPUS_API_KEY",
    octopus_snapshot_path: str | Path | None = None,
    stale_after_days: int = 7,
    strict_mode: bool = False,
) -> ArchitectureKnowledgeModel:
    """Extrait, normalise et réconcilie le modèle de connaissance centralisé (AKM)."""
    now = _now_iso()
    source_desc = resolve_source(source_path, ref=ref)
    warnings: list[str] = []

    with IsolatedWorkspace(source_desc) as root:
        git_meta = _git_metadata(root, source_desc.model_dump(mode="json"))

        inv = collect_repository_inventory(source_path=root)
        topo = discover_project_topology(source_path=root)
        deps_graph = extract_dependency_graph(source_path=root)
        kafka = extract_kafka_flow(source_path=root, write_if_empty=False)
        heur = run_heuristics_scan(source_path=root, stack="auto")
        ctx_sig = analyze_context_signals(source_path=root)
        nfr_specs_res = extract_nfr_specs(source_path=root)
        nfr_cand_res = propose_nfr_candidates(source_path=root)
        adrs_val, adrs_prop = _extract_adrs(root)
        _surf_all: dict[str, Any] = {}
        entities = extract_data_model(root)["entities"]
        declared_open = find_declared_open(root)
        home = source_desc.git_root or source_desc.resolved_root
        delivery = delivery_proofs(root, Path(home) if home else None)
        try:
            _surf_all = extract_specification_surfaces(
                source_path=root,
                max_items_per_category=5000,
            ).get("surfaces", {})
            sec_surfaces = list(_surf_all.get("security_boundaries", []) or [])
            for ep in _surf_all.get("endpoints", []) or []:
                acc = (ep.get("details") or {}).get("access") if isinstance(ep, dict) else None
                if isinstance(acc, dict) and (acc.get("roles") or acc.get("rule")):
                    sec_surfaces.append(
                        {
                            "path": ep.get("path"),
                            "start_line": ep.get("start_line"),
                            "details": {"roles": acc.get("roles") or [], "rule": acc.get("rule")},
                        }
                    )
        except Exception:  # noqa: BLE001
            sec_surfaces = []

        runtime, runtime_diagrams = build_runtime_topology(root)
        documented, documented_limits = documented_diagrams(root)
        warnings += documented_limits
        support = [SupportedComponent(**row) for row in build_support_table(root)]

        # Identité déclarée (catalog-info.yaml) vs inférée
        resolver = IdentityResolver(root)
        cat_info = resolver.identity_of(root)
        identity_declared = bool(cat_info and cat_info.get("status") == "declared" and cat_info.get("component_id"))
        if identity_declared:
            resolved_cid = component_id or str(cat_info["component_id"])
            system_name = cat_info.get("system")
            owner = cat_info.get("owner")
            id_qual = FactQualification.DECLARED
            id_refs = [f"{cat_info.get('source_file', 'catalog-info.yaml')}:1"]
        else:
            resolved_cid = component_id or infer_project_name(source_desc, fallback=root.name)
            system_name = None
            owner = None
            id_qual = FactQualification.INFERRED
            id_refs = []

        # Sources suivies
        sources: list[SourceSyncRecord] = [
            SourceSyncRecord(
                source_name="Git / Code & IaC",
                provider="git",
                configured=True,
                available=True,
                queried=True,
                last_sync_at=git_meta.commit_date or now,
                freshness_status=FactQualification.DECLARED,
            ),
            SourceSyncRecord(
                source_name="Supervision / APM",
                provider="supervision",
                configured=False,
                available=False,
                queried=False,
                freshness_status=FactQualification.UNKNOWN,
            ),
        ]

        # Mapping & Connecteur déploiement (Octopus Deploy lecture seule ou snapshot offline)
        mappings = load_deployment_mappings(mapping_file) if mapping_file else []
        deployment_configured = bool(octopus_snapshot_path or octopus_url or mapping_file)
        resolved_mapping: DeploymentMapping | None = None
        mapping_issues: list[str] = []

        if mapping_file:
            resolved_mapping, mapping_issues = resolve_component_mapping(resolved_cid, mappings, provider="octopus")
        elif octopus_snapshot_path or octopus_url:
            mapping_issues.append(
                f"Source déploiement fournie sans registre de mapping validé pour '{resolved_cid}' : "
                "créez et validez un mapping explicite avant d'utiliser ces données comme preuves."
            )

        deployment_snap: DeploymentSnapshot | None = None
        octo_available = False
        octo_error: str | None = None
        octo_sync_at: str | None = None
        effective_url = octopus_url or (resolved_mapping.instance_url if resolved_mapping else None)
        effective_space = octopus_space or (resolved_mapping.space_id if resolved_mapping else None)
        effective_project = octopus_project or (resolved_mapping.project_id if resolved_mapping else None)

        if deployment_configured:
            try:
                if octopus_snapshot_path:
                    deployment_snap = load_deployment_snapshot(octopus_snapshot_path)
                    octo_available = True
                    octo_sync_at = deployment_snap.synced_at
                    effective_url = effective_url or deployment_snap.instance_url
                    effective_space = effective_space or deployment_snap.space_id
                    effective_project = effective_project or deployment_snap.project_id
                elif effective_url and effective_space and effective_project:
                    api_key = octopus_api_key or os.environ.get(octopus_api_key_env, "")
                    if not api_key:
                        octo_error = f"Variable d'environnement `{octopus_api_key_env}` absente : connecteur Octopus non interrogé."
                    else:
                        client = OctopusReadOnlyClient(effective_url, api_key)
                        deployment_snap = client.fetch_project_snapshot(
                            space_id=effective_space,
                            project_id=effective_project,
                        )
                        octo_available = True
                        octo_sync_at = deployment_snap.synced_at
                else:
                    octo_error = "Paramètres Octopus incomplets (instance_url, space_id, project_id requis)."
            except (urllib.error.URLError, OSError, ValueError, AuditError) as exc:
                octo_error = redact_text(f"Connecteur Octopus indisponible : {exc}").text
                warnings.append(octo_error)

        sources.append(
            SourceSyncRecord(
                source_name="Octopus Deploy (lecture seule)",
                provider="octopus",
                configured=deployment_configured,
                available=octo_available,
                queried=deployment_configured and octo_error is None,
                last_sync_at=octo_sync_at,
                freshness_status=FactQualification.OBSERVED if octo_available else FactQualification.UNKNOWN,
                error=octo_error,
            )
        )

        # Blocs, bases, messageries, voisins et liens : le graphe dont tous les documents tirent leurs schémas
        view = read_system(root, name=resolved_cid, project_name=infer_project_name(source_desc, fallback=root.name), inv=inv, topo=topo, surfaces=_surf_all, deps_graph=deps_graph, kafka=kafka, entities=entities,
                           runtime=runtime, declared_identity=identity_declared, identity_refs=id_refs, system_name=system_name, deployment_snap=deployment_snap)
        brokers = view.brokers
        mods_list = view.mods_list
        notes = view.notes
        project = view.project
        raw_containers = view.raw_containers
        read_externals = view.read_externals
        selected_comps = view.selected_comps
        service_links = view.service_links
        stacks = view.stacks
        topics = view.topics
        topo_apps = view.topo_apps
        c4_diagrams, block_names = view.c4_diagrams + runtime_diagrams, [c.name for c in raw_containers]

        # Scénarios dynamiques
        # Aucun scénario type : les flux lus dans le code sont dans le DAA.
        dynamics: list[FlowScenario] = [
            FlowScenario(name=f"Traitement planifié {w.name}", kind="async", description=f"CronJob `{w.schedule}`.",
                         participants=[w.name], qualification=FactQualification.DECLARED, evidence_refs=[w.evidence])
            for w in (runtime.workloads if runtime else []) if w.schedule
        ]
        dynamics += (between := _event_scenarios(root, _surf_all, topo_apps))
        if brokers and not between:
            dynamics.append(
                FlowScenario(
                    name=EXCHANGES,
                    kind="async",
                    description=f"Échanges via {', '.join(brokers)}" + (f" ({count(len(topics), 'topic Kafka lu', 'topics Kafka lus')})." if topics else "."),
                    participants=[*([c.name for c, used in zip(raw_containers, selected_comps[:14], strict=False) if used.get("brokers")]
                                    or [raw_containers[0].name]), *brokers],
                    qualification=FactQualification.INFERRED,
                )
            )
        dynamics += scenarios(notes)
        if project:
            adrs_val += [AdrEntry(**a) for a in decided_adrs(project.judgment)]
        # L'historique reste dans le dépôt d'origine : la copie analysée n'en a pas.
        past = Path(source_desc.resolved_root) if source_desc.kind == SourceKind.GIT_LOCAL and source_desc.resolved_root else None
        adrs_prop += proposed_adrs(notes, [*adrs_val, *adrs_prop], (lambda refs: introduced(past, refs, source_desc.commit)) if past else lambda _refs: "")

        # Faits qualifiés transverses
        facts: list[QualifiedFact] = [
            QualifiedFact(
                fact_id="FACT-IDENTITY",
                domain="introduction",
                label="Identité du composant",
                value=resolved_cid,
                qualification=id_qual,
                confidence=ConfidenceLevel.HIGH if identity_declared else ConfidenceLevel.LOW,
                provenance=Provenance(
                    source="catalog-info.yaml" if identity_declared else "directory-name",
                    source_type="catalog" if identity_declared else "static_analysis",
                    observed_at=now,
                    evidence_refs=id_refs,
                ),
            ),
            QualifiedFact(
                fact_id="FACT-STACKS",
                domain="strategy",
                label="Technologies détectées",
                value=", ".join(stacks) if stacks else "Non identifiée",
                qualification=FactQualification.DECLARED if stacks else FactQualification.UNKNOWN,
                confidence=ConfidenceLevel.HIGH if stacks else ConfidenceLevel.NONE,
                provenance=Provenance(
                    source="manifestes-build",
                    source_type="git",
                    observed_at=now,
                    evidence_refs=[str(m.get("manifest") or m.get("path") or "repo") for m in mods_list[:5] if isinstance(m, dict)] or ["repository_inventory"],
                ),
            ),
            QualifiedFact(
                fact_id="FACT-CYCLES",
                domain="blocks",
                label="Cycles de dépendances",
                value=" ; ".join(f"{len(cycles)} cycle(s) entre {what}" + (f" ({', '.join(' ↔ '.join(c) for c in cycles[:3])}{'…' if len(cycles) > 3 else ''})" if cycles else "")
                                 for what, cycles in (("modules", (deps_graph.get("module_graph") or {}).get("cycles") or []),
                                                      ("paquets", (deps_graph.get("package_graph") or {}).get("cycles") or []))),
                qualification=FactQualification.INFERRED,
                confidence=ConfidenceLevel.HIGH,
                provenance=Provenance(
                    source="dependency_graph",
                    source_type="static_analysis",
                    observed_at=now,
                    evidence_refs=["dependency_graph"],
                ),
            ),
        ]

        constraints: list[QualifiedFact] = [
            QualifiedFact(
                fact_id="CONST-REG",
                domain="constraints",
                label="Contraintes réglementaires (RGPD, NIS2, DORA)",
                value="À confirmer par le RSSI / DPO",
                qualification=FactQualification.UNKNOWN,
                confidence=ConfidenceLevel.NONE,
                provenance=Provenance(source="non-documente", source_type="unknown", observed_at=now),
            ),
            QualifiedFact(
                fact_id="CONST-TECH",
                domain="constraints",
                label="Contraintes techniques détectées",
                value=", ".join(stacks) if stacks else "Aucune contrainte technique déclarée",
                qualification=FactQualification.DECLARED if stacks else FactQualification.UNKNOWN,
                confidence=ConfidenceLevel.MEDIUM if stacks else ConfidenceLevel.NONE,
                provenance=Provenance(
                    source="repository_inventory",
                    source_type="git",
                    observed_at=now,
                    evidence_refs=["repository_inventory"] if stacks else [],
                ),
            ),
        ]

        strategy: list[QualifiedFact] = [
            QualifiedFact(
                fact_id="STRAT-STYLE",
                domain="strategy",
                label="Style architectural",
                value=system_style(topo, raw_containers),
                qualification=FactQualification.INFERRED,
                confidence=ConfidenceLevel.MEDIUM,
                provenance=Provenance(
                    source="discover_project_topology",
                    source_type="static_analysis",
                    observed_at=now,
                    evidence_refs=["discover_project_topology"],
                ),
            ),
            *strategy_facts(notes, now),
        ]

        security = _build_security_posture(heur, ctx_sig, inv, deployment_snap, security_boundaries=sec_surfaces, runtime=runtime, declared_open=declared_open,
                                           delivery=delivery, token_links=[x for x in service_links if x.get("auth")])
        quality_dex = _build_quality_dex_posture(nfr_specs_res, nfr_cand_res, ctx_sig)

        mapping_status_label = resolved_mapping.status.value if resolved_mapping else "MISSING"
        gen_meta = GenerationMetadata(
            generator=GeneratorMetadata(name=DAT_GENERATOR_NAME, version=__version__),
            generated_at=now,
            template_version=DAT_TEMPLATE_VERSION,
            strict_mode=strict_mode,
            git=git_meta,
            deployment=DeploymentConnectorMetadata(
                provider="octopus",
                enabled=deployment_configured,
                available=octo_available,
                instance_url=effective_url,
                space_id=effective_space,
                project_id=effective_project,
                mapping_status=mapping_status_label,
                last_sync_at=octo_sync_at,
            ),
        )

        glossary = [
            GlossaryEntry(term="DAT", definition="Dossier d'Architecture Technique (structuré selon arc42)."),
            GlossaryEntry(term="AKM", definition="Architecture Knowledge Model — modèle normalisé de faits qualifiés et sourcés."),
            GlossaryEntry(term="DECLARED", definition="Information explicitement déclarée dans Git, IaC ou un fichier de catalogue."),
            GlossaryEntry(term="OBSERVED", definition="Fait constaté dans un environnement ou un outil de déploiement à une date donnée."),
            GlossaryEntry(term="INFERRED", definition="Déduction issue d'une analyse statique ou d'une IA, à confirmer humainement."),
            GlossaryEntry(term="CONFLICT", definition="Divergence détectée entre deux sources (ex. Git vs déploiement observé)."),
            GlossaryEntry(term="STALE", definition="Information connue mais dont la synchronisation dépasse le seuil de fraîcheur."),
        ]

        model = ArchitectureKnowledgeModel(
            generation_metadata=gen_meta,
            component_id=resolved_cid,
            component_name=resolved_cid,
            system=system_name,
            owner=owner,
            identity_qualification=id_qual,
            business_criticality=QualifiedFact(
                fact_id="FACT-CRIT",
                domain="introduction",
                label="Criticité applicative métier",
                value="Non documentée (à confirmer par le Product Owner / Architecte)",
                qualification=FactQualification.UNKNOWN,
                confidence=ConfidenceLevel.NONE,
                provenance=Provenance(source="non-documente", source_type="unknown", observed_at=now),
            ),
            sources=sources,
            mapping=resolved_mapping,
            mapping_issues=mapping_issues,
            deployment=deployment_snap,
            runtime=runtime,
            facts=facts,
            constraints=constraints,
            support=support,
            architecture_strategy=strategy,
            containers=raw_containers,
            dynamics=dynamics,
            external_systems=read_externals,
            deployment_readings=deployment_readings(notes),
            suggested_answers=suggested_answers(notes),
            contradictions=contradictions(notes),
            chapter_readings=chapter_readings(notes, block_names),
            reading=reading_state(notes, raw_containers),
            c4_diagrams=c4_diagrams,
            documented_diagrams=documented,
            security=security,
            kafka_clients=_kafka_clients(kafka, root.name, resolved_cid),
            quality_dex=quality_dex,
            adrs_validated=adrs_val,
            adrs_proposed=adrs_prop,
            glossary=glossary,
            risks=_secret_risks(heur),
            generation_warnings=warnings,
        )

    if project is not None:
        apply_answers(model, project.answers)
    return reconcile_knowledge(model, stale_after_days=stale_after_days, strict_mode=strict_mode)


def compare_dat_snapshots(
    baseline: ArchitectureKnowledgeModel | str | Path,
    current: ArchitectureKnowledgeModel | str | Path,
) -> dict[str, Any]:
    """Compare deux instantanés `dat-knowledge.json` dans le temps et produit un rapport d'écarts."""
    def _load(obj: ArchitectureKnowledgeModel | str | Path) -> ArchitectureKnowledgeModel:
        if isinstance(obj, ArchitectureKnowledgeModel):
            return obj
        p = Path(obj).expanduser().resolve()
        return ArchitectureKnowledgeModel.model_validate(json.loads(p.read_text(encoding="utf-8")))

    base = _load(baseline)
    curr = _load(current)

    base_cnt = {c.name for c in base.containers}
    curr_cnt = {c.name for c in curr.containers}

    base_envs = {e.environment: e.active_version for e in (base.deployment.environments if base.deployment else [])}
    curr_envs = {e.environment: e.active_version for e in (curr.deployment.environments if curr.deployment else [])}
    env_changes = [
        {"environment": env, "baseline_version": base_envs.get(env), "current_version": curr_envs.get(env)}
        for env in sorted(set(base_envs) | set(curr_envs))
        if base_envs.get(env) != curr_envs.get(env)
    ]

    base_divs = {d.title: d for d in base.divergences}
    curr_divs = {d.title: d for d in curr.divergences}

    diff = {
        "component_id": curr.component_id,
        "baseline_generated_at": base.generation_metadata.generated_at,
        "current_generated_at": curr.generation_metadata.generated_at,
        "baseline_snapshot_hash": base.snapshot_hash,
        "current_snapshot_hash": curr.snapshot_hash,
        "identical_knowledge": base.snapshot_hash == curr.snapshot_hash,
        "completeness_change": {
            "baseline": base.completeness.status.value if base.completeness else "UNKNOWN",
            "current": curr.completeness.status.value if curr.completeness else "UNKNOWN",
        },
        "containers_added": sorted(curr_cnt - base_cnt),
        "containers_removed": sorted(base_cnt - curr_cnt),
        "deployment_version_changes": env_changes,
        "new_divergences": [curr_divs[k].model_dump(mode="json") for k in sorted(set(curr_divs) - set(base_divs))],
        "resolved_divergences": [base_divs[k].model_dump(mode="json") for k in sorted(set(base_divs) - set(curr_divs))],
    }

    lines = [
        f"# Comparaison DAT — {curr.component_id}",
        "",
        f"- **Baseline :** `{base.generation_metadata.generated_at}` (`{diff['completeness_change']['baseline']}`)",
        f"- **Courant :** `{curr.generation_metadata.generated_at}` (`{diff['completeness_change']['current']}`)",
        f"- **Instantanés identiques :** `{'oui' if diff['identical_knowledge'] else 'non'}`",
        "",
        "## Évolution des conteneurs",
        f"- Ajoutés : {', '.join(diff['containers_added']) or 'aucun'}",
        f"- Retirés : {', '.join(diff['containers_removed']) or 'aucun'}",
        "",
        "## Versions déployées par environnement",
    ]
    if env_changes:
        for ch in env_changes:
            lines.append(f"- `{ch['environment']}` : `{ch['baseline_version'] or 'N/A'}` → `{ch['current_version'] or 'N/A'}`")
    else:
        lines.append("- Aucun changement de version observé.")

    lines.append("")
    lines.append(f"## Divergences nouvelles ({len(diff['new_divergences'])}) & résolues ({len(diff['resolved_divergences'])})")
    for d in diff["new_divergences"]:
        lines.append(f"- **[NOUVEAU / {d['severity']}]** {d['title']} — {d['description']}")
    for d in diff["resolved_divergences"]:
        lines.append(f"- **[RÉSOLU]** {d['title']}")

    diff["markdown"] = "\n".join(lines) + "\n"
    return diff
