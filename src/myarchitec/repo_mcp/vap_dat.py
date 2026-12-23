"""Analyseur de conformité croisée des dossiers d'architecture (VAP / DAT) avec le code source."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path
import re
from typing import Any

from docx import Document

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import Confidence, Severity, SourceKind
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .heuristics import run_heuristics_scan
from .inventory import collect_repository_inventory

ARCH_DOC_NAME_RE = re.compile(
    r"^(?:vap|dat|dal|dossier[-_ ]?arch|architecture[-_ ]?dossier).*\.(?:docx|md|markdown|txt)$",
    re.I,
)
SUPPORTED_ARCH_DOC_EXTS = frozenset({".docx", ".md", ".markdown", ".txt"})

PLACEHOLDER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("A compléter", re.compile(r"\b[àa]\s+compl[ée]ter\b", re.I)),
    ("Placeholder rédacteur (xx vv)", re.compile(r"\bxx\s+vv\b", re.I)),
    ("Placeholder gabarit ([P. NOM] / [JJ/MM/AAAA])", re.compile(r"\[(?:P\.\s*NOM|JJ/MM/AAA+|COMMENTAIRES?)\]")),
    ("Statut BROUILLON", re.compile(r"\bBROUILLON\b")),
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"

CHECKED_SYMBOLS = frozenset({"F0FE", "00FE", "F052", "F0FC", "2611", "2612", "2713", "2714"})
UNCHECKED_SYMBOLS = frozenset({"F0A8", "00A8", "F06F", "2610"})

BOOL_FLAG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("gitlab", re.compile(r"gestion de sources via gitlab", re.I)),
    ("qualimetry", re.compile(r"outils de qualim[ée]trie", re.I)),
    ("unit_tests", re.compile(r"tests unitaires", re.I)),
    ("auto_deploy", re.compile(r"d[ée]ploiement automatis[ée]", re.I)),
    ("structured_logs", re.compile(r"logs?\s+structur[ée]s?", re.I)),
    ("unstructured_logs", re.compile(r"logs?\s+non\s+structur[ée]s?", re.I)),
    ("long_retention", re.compile(r"conservation.*longue dur[ée]e", re.I)),
    ("regulatory_retention", re.compile(r"r[ée]tention.*r[èe]glement", re.I)),
    ("contractual_retention", re.compile(r"r[ée]tention.*contract", re.I)),
    ("apm", re.compile(r"\bAPM\b", re.I)),
    ("kpi", re.compile(r"produire des kpi", re.I)),
    ("service_supervision", re.compile(r"supervision\s+de(?:s|\s+ses)\s+services", re.I)),
    ("process_supervision", re.compile(r"supervision\s+de(?:s|\s+ses)\s+processus", re.I)),
    ("external_exposed", re.compile(r"solution expos[ée]e en externe", re.I)),
    ("high_availability", re.compile(r"solution en haute disponibilit[ée]", re.I)),
    ("very_high_availability", re.compile(r"tr[èe]s haute disponibilit[ée]", re.I)),
    ("pra", re.compile(r"mode normal\s*/\s*secours|plan de reprise|\bPRA\b", re.I)),
    ("rgpd_sensitive", re.compile(r"sensible\s+rgpd", re.I)),
    ("cloud_eligible", re.compile(r"[ée]ligible au cloud", re.I)),
    ("encryption", re.compile(r"chiffrement des donn[ée]es|chiffr[ée]e?s?", re.I)),
    ("multi_tenant", re.compile(r"solution est-elle multi[- ]?tenant", re.I)),
    ("va_tenants", re.compile(r"locataires\s+va\b", re.I)),
    ("external_tenants", re.compile(r"locataires\s+externes?", re.I)),
    ("tenant_extraction", re.compile(r"extraire les donn[ée]es d['’]un locataire", re.I)),
    ("reversibility", re.compile(r"r[ée]versibilit[ée]", re.I)),
    ("containerizable", re.compile(r"conteneurisable", re.I)),
    ("stateless", re.compile(r"services?\s+stateless", re.I)),
    ("flow_security", re.compile(r"s[ée]curise(?:-t-elle)?\s+ses\s+flux\s+d['’]entr[ée]e\s*/\s*sortie", re.I)),
    ("apim", re.compile(r"service d['’]?apim", re.I)),
)

TECH_MENTIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Java", re.compile(r"\bJava\b(?:\s*(?:SE|EE|JDK)?\s*(\d+(?:\.\d+)*))?", re.I)),
    ("Angular", re.compile(r"\bAngular\b(?:\s*(\d+(?:\.\d+)*))?", re.I)),
    ("Oracle Forms", re.compile(r"\bOracle\s+Forms\b(?:\s*(\d+(?:\.\d+)*|11g|12c))?", re.I)),
    ("IBM DataStage", re.compile(r"\bDatastage\b(?:\s*(\d+(?:\.\d+)*))?", re.I)),
    (".NET", re.compile(r"(?:\.NET|ASP\.NET)\b(?:\s*(?:Core)?\s*(\d+(?:\.\d+)*))?", re.I)),
    ("Spring Boot", re.compile(r"\bSpring\s*Boot\b(?:\s*(\d+(?:\.\d+)*))?", re.I)),
    ("Kafka", re.compile(r"\bKafka\b(?:\s*(\d+(?:\.\d+)*))?", re.I)),
)


def _extract_xml_text_with_checkboxes(elem: Any) -> str:
    """Extrait récursivement le texte OOXML en résolvant les cases à cocher Word en `[x]` / `[ ]`."""
    tokens: list[str] = []

    def _walk(node: Any) -> None:
        tag = node.tag
        if tag == f"{{{W_NS}}}sdt":
            sdt_pr = node.find(f"{{{W_NS}}}sdtPr")
            cb = sdt_pr.find(f"{{{W14_NS}}}checkbox") if sdt_pr is not None else None
            if cb is not None:
                checked_el = cb.find(f"{{{W14_NS}}}checked")
                val = checked_el.attrib.get(f"{{{W14_NS}}}val", "0") if checked_el is not None else "0"
                tokens.append(" [x] " if val in ("1", "true", "True") else " [ ] ")
                return
        elif tag == f"{{{W_NS}}}ffData":
            cb_legacy = node.find(f"{{{W_NS}}}checkBox")
            if cb_legacy is not None:
                checked_el = cb_legacy.find(f"{{{W_NS}}}checked")
                default_el = cb_legacy.find(f"{{{W_NS}}}default")
                target_el = checked_el if checked_el is not None else default_el
                val = target_el.attrib.get(f"{{{W_NS}}}val", "0") if target_el is not None else "0"
                tokens.append(" [x] " if val in ("1", "true", "True") else " [ ] ")
                return
        elif tag == f"{{{W_NS}}}sym":
            char_hex = (node.attrib.get(f"{{{W_NS}}}char") or "").upper()
            if char_hex in CHECKED_SYMBOLS:
                tokens.append(" [x] ")
                return
            if char_hex in UNCHECKED_SYMBOLS:
                tokens.append(" [ ] ")
                return
        elif tag == f"{{{W_NS}}}t":
            txt = node.text or ""
            txt = txt.replace("☑", " [x] ").replace("☒", " [x] ").replace("☐", " [ ] ")
            tokens.append(txt)
            return
        elif tag in (f"{{{W_NS}}}br", f"{{{W_NS}}}cr"):
            tokens.append("\n")
            return
        elif tag == f"{{{W_NS}}}tab":
            tokens.append(" ")
            return

        for child in node:
            _walk(child)
        if tag == f"{{{W_NS}}}p":
            tokens.append("\n")

    _walk(elem)
    raw = "".join(tokens)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _extract_docx_content(path: Path) -> tuple[str, list[list[str]]]:
    doc = Document(str(path))
    parts: list[str] = []
    for para in doc.paragraphs:
        txt = _extract_xml_text_with_checkboxes(para._p)
        if txt:
            parts.append(txt)

    table_rows: list[list[str]] = []
    for table in doc.tables:
        for row in table.rows:
            seen_tcs: set[int] = set()
            row_cells: list[str] = []
            for cell in row.cells:
                tc_id = id(cell._tc)
                if tc_id in seen_tcs:
                    continue
                seen_tcs.add(tc_id)
                cell_txt = _extract_xml_text_with_checkboxes(cell._tc)
                row_cells.append(cell_txt)
            if any(row_cells):
                table_rows.append(row_cells)
                parts.append(" | ".join(row_cells))

    return "\n".join(parts), table_rows


def _extract_text_content(path: Path) -> tuple[str, list[list[str]]]:
    if path.suffix.lower() == ".docx":
        return _extract_docx_content(path)

    text = path.read_text(encoding="utf-8", errors="replace")
    norm = text.replace("☑", "[x]").replace("☒", "[x]").replace("☐", "[ ]")
    table_rows: list[list[str]] = []
    for line in norm.splitlines():
        stripped = line.strip()
        if stripped.startswith("|") and "|" in stripped[1:] and not re.fullmatch(r"[\|\-:\s]+", stripped):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            table_rows.append(cells)
    return norm, table_rows


def _parse_yes_no_state(answer_text: str) -> bool | None:
    """Retourne True si Oui coché, False si Non coché, None si aucun ou ambigu."""
    low = answer_text.lower()
    if re.search(r"\[\s*[xX ]\s*\]\s*oui\b", low):
        has_yes = bool(re.search(r"\[\s*[xX]\s*\]\s*oui\b", low))
        has_no = bool(re.search(r"\[\s*[xX]\s*\]\s*non\b", low))
    else:
        has_yes = bool(re.search(r"\boui\b\s*\[\s*[xX]\s*\]", low))
        has_no = bool(re.search(r"\bnon\b\s*\[\s*[xX]\s*\]", low))
    if has_yes and not has_no:
        return True
    if has_no and not has_yes:
        return False
    return None


def _parse_vap_claims(text: str, table_rows: list[list[str]]) -> dict[str, Any]:
    placeholders: list[dict[str, Any]] = []
    for label, regex in PLACEHOLDER_PATTERNS:
        hits = regex.findall(text)
        if hits:
            placeholders.append({"label": label, "count": len(hits)})

    uncertainties: list[str] = []
    for row in table_rows:
        for cell in row:
            cleaned = cell.strip()
            if "?" in cleaned and not cleaned.endswith("?") and len(cleaned) <= 80:
                uncertainties.append(cleaned)
            elif re.search(r"\b(?:datastage|kafka|oracle|java|angular|flux)\s*\?", cleaned, re.I):
                uncertainties.append(cleaned)

    flags: dict[str, bool | None] = {}
    lines_for_flags: list[tuple[str, str]] = []
    for row in table_rows:
        if len(row) >= 2:
            lines_for_flags.append((row[0], " ".join(row[1:])))
        else:
            lines_for_flags.append((row[0], row[0]))
    for line in text.splitlines():
        if "|" not in line:
            lines_for_flags.append((line, line))

    for flag_name, label_re in BOOL_FLAG_PATTERNS:
        for question_txt, answer_txt in lines_for_flags:
            if label_re.search(question_txt):
                state = _parse_yes_no_state(answer_txt)
                if flag_name not in flags or state is not None:
                    flags[flag_name] = state

    frequencies_found: list[str] = []
    if re.search(r"\bmensuel(?:le)?s?\b", text, re.I):
        frequencies_found.append("mensuelle")
    if re.search(r"\bquinzaine\b", text, re.I):
        frequencies_found.append("quinzaine")
    if re.search(r"\bhebdomadaire\b", text, re.I):
        frequencies_found.append("hebdomadaire")
    if re.search(r"\b(?:1\s+fois\s+par\s+jour|quotidien(?:ne)?)\b", text, re.I):
        frequencies_found.append("quotidienne")

    technologies: list[dict[str, Any]] = []
    for tech_name, tech_re in TECH_MENTIONS:
        matches = list(tech_re.finditer(text))
        if not matches:
            continue
        versions = sorted({m.group(1) for m in matches if m.group(1)})
        technologies.append(
            {
                "name": tech_name,
                "declared_versions": versions,
                "has_version": bool(versions),
            }
        )

    contractual_risk = bool(
        re.search(
            r"risque\s+contractuel|responsabilit[ée]\s+contractuelle|engag[ée].*d[ée]lais|conseil\s+d[ée]partemental",
            text,
            re.I,
        )
    )
    is_draft = bool(re.search(r"\bBROUILLON\b|\bDRAFT\b", text, re.I))
    perf_section_present = bool(re.search(r"tests?\s+de\s+performance", text, re.I))
    perf_checked = bool(
        re.search(
            r"\[\s*[xX]\s*\]\s*tests?\s+de\s+(?:charge|rupture|endurance|stress)|"
            r"tests?\s+de\s+(?:charge|rupture|endurance|stress)\s*\[\s*[xX]\s*\]",
            text,
            re.I,
        )
    )

    return {
        "is_draft": is_draft,
        "contractual_risk": contractual_risk,
        "placeholders": placeholders,
        "uncertainties": sorted(set(uncertainties)),
        "flags": flags,
        "frequencies": frequencies_found,
        "technologies": technologies,
        "perf_section_present": perf_section_present,
        "perf_checked": perf_checked,
    }


def discover_arch_documents(
    root_path: Path,
    files: Sequence[Path],
    extra_doc_paths: Sequence[str | Path] = (),
) -> list[tuple[Path, str]]:
    """Découvre les dossiers VAP/DAT dans le dépôt et résout les chemins explicites fournis."""
    discovered: list[tuple[Path, str]] = []
    seen_resolved: set[Path] = set()

    for path in files:
        if path.suffix.lower() not in SUPPORTED_ARCH_DOC_EXTS:
            continue
        if ARCH_DOC_NAME_RE.match(path.name):
            resolved = path.resolve()
            if resolved not in seen_resolved:
                seen_resolved.add(resolved)
                discovered.append((path, path.relative_to(root_path).as_posix()))

    for raw in extra_doc_paths:
        cand = Path(raw).expanduser()
        if not cand.is_absolute():
            cand = root_path / cand
        if cand.is_file() and cand.suffix.lower() in SUPPORTED_ARCH_DOC_EXTS:
            resolved = cand.resolve()
            if resolved not in seen_resolved:
                seen_resolved.add(resolved)
                try:
                    label = resolved.relative_to(root_path.resolve()).as_posix()
                except ValueError:
                    label = cand.name
                discovered.append((resolved, label))

    return discovered


def _evaluate_document_findings(
    doc_label: str,
    claims: dict[str, Any],
    inventory: dict[str, Any] | None,
    heuristics: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    issues: list[dict[str, Any]] = []
    questions: list[str] = []
    flags: dict[str, bool | None] = claims["flags"]

    # VAP-001 : brouillon / placeholders / incertitudes
    if claims["is_draft"] or claims["placeholders"] or claims["uncertainties"]:
        details: list[str] = []
        if claims["is_draft"]:
            details.append("statut BROUILLON")
        if claims["placeholders"]:
            ph_txt = ", ".join(f"{p['label']} (×{p['count']})" for p in claims["placeholders"])
            details.append(f"placeholders: {ph_txt}")
        if claims["uncertainties"]:
            details.append(f"incertitudes: {', '.join(claims['uncertainties'])}")
        issues.append(
            {
                "rule_id": "VAP-001",
                "req_id": "STD-029",
                "severity": Severity.MEDIUM.value,
                "confidence": Confidence.HIGH.value,
                "path": doc_label,
                "message": f"Dossier d'architecture incomplet dans '{doc_label}' ({'; '.join(details)}).",
            }
        )
        questions.append(
            f"[{doc_label}] Compléter les champs en attente/incertains avant validation CAT ({'; '.join(details)})."
        )

    # VAP-002 : contradiction Multi-Tenant
    mt = flags.get("multi_tenant")
    ext_tenants = flags.get("external_tenants")
    ext_extract = flags.get("tenant_extraction")
    if mt is False and (ext_tenants is True or ext_extract is True):
        issues.append(
            {
                "rule_id": "VAP-002",
                "req_id": "STD-029",
                "severity": Severity.HIGH.value,
                "confidence": Confidence.HIGH.value,
                "path": doc_label,
                "message": (
                    f"Contradiction Multi-Tenant dans '{doc_label}' : `Multi Tenant = Non` "
                    "alors que `Locataires externes` ou `Extraction locataire` est coché `Oui`."
                ),
            }
        )
        questions.append(
            f"[{doc_label}] Clarifier l'architecture Multi-Tenant (Non déclaré vs locataires externes/extraction à Oui) "
            "et démontrer l'isolation logique des données en base et dans les flux."
        )

    # VAP-003 : contradiction de fréquence (mensuelle vs quinzaine)
    freqs = set(claims["frequencies"])
    if {"mensuelle", "quinzaine"} <= freqs:
        issues.append(
            {
                "rule_id": "VAP-003",
                "req_id": "STD-029",
                "severity": Severity.MEDIUM.value,
                "confidence": Confidence.HIGH.value,
                "path": doc_label,
                "message": (
                    f"Contradiction de fréquence dans '{doc_label}' : traitement décrit comme `mensuelle` "
                    "mais flux associé planifié à la `quinzaine`."
                ),
            }
        )
        questions.append(
            f"[{doc_label}] Arbitrer la cadence réelle (mensuelle vs par quinzaine) et vérifier "
            "l'absence de double facturation ou d'écart d'AR."
        )

    # VAP-004 : risque contractuel vs exigences critiques à Non
    if claims["contractual_risk"]:
        disabled_critical = [
            label
            for key, label in (
                ("pra", "PRA / Mode secours"),
                ("high_availability", "Haute Disponibilité"),
                ("process_supervision", "Supervision des processus"),
                ("service_supervision", "Supervision des services"),
                ("encryption", "Chiffrement des données"),
                ("reversibility", "Extraction pour réversibilité"),
                ("contractual_retention", "Rétention contractuelle"),
            )
            if flags.get(key) is False
        ]
        if disabled_critical:
            issues.append(
                {
                    "rule_id": "VAP-004",
                    "req_id": "STD-033",
                    "severity": Severity.HIGH.value,
                    "confidence": Confidence.HIGH.value,
                    "path": doc_label,
                    "message": (
                        f"Risque contractuel identifié dans '{doc_label}' mais garanties critiques cochées `Non` : "
                        f"{', '.join(disabled_critical)}."
                    ),
                }
            )
            questions.append(
                f"[{doc_label}] Justifier auprès de l'exploitation et du CAT comment l'engagement contractuel est tenu "
                f"avec `Non` sur : {', '.join(disabled_critical)}."
            )

    # VAP-005 : cases critiques laissées vides (non statuées)
    undecided: list[str] = []
    for key, label in (
        ("rgpd_sensitive", "Sensibilité RGPD"),
        ("flow_security", "Sécurisation des flux E/S"),
        ("apm", "Solution APM"),
        ("apim", "Service d'APIM"),
    ):
        if key in flags and flags[key] is None:
            undecided.append(label)
    if claims["perf_section_present"] and not claims["perf_checked"]:
        undecided.append("Tests de performance")
    if undecided:
        req_id = "STD-030" if "Sensibilité RGPD" in undecided else "STD-029"
        issues.append(
            {
                "rule_id": "VAP-005",
                "req_id": req_id,
                "severity": Severity.HIGH.value,
                "confidence": Confidence.HIGH.value,
                "path": doc_label,
                "message": (
                    f"Exigences critiques non statuées (cases vides) dans '{doc_label}' : {', '.join(undecided)}."
                ),
            }
        )
        questions.append(
            f"[{doc_label}] Trancher explicitement les cases restées vierges : {', '.join(undecided)}."
        )

    # VAP-007 : technologies sans version ou composants legacy déclarés
    unversioned_techs = [t["name"] for t in claims["technologies"] if not t["has_version"]]
    legacy_declared = [
        t["name"] for t in claims["technologies"] if t["name"] in ("Oracle Forms", "IBM DataStage")
    ]
    if unversioned_techs or legacy_declared:
        msg_parts: list[str] = []
        if unversioned_techs:
            msg_parts.append(f"technologies sans numéro de version ({', '.join(unversioned_techs)})")
        if legacy_declared:
            msg_parts.append(f"composants legacy à risque ({', '.join(legacy_declared)})")
        issues.append(
            {
                "rule_id": "VAP-007",
                "req_id": "STD-034",
                "severity": Severity.MEDIUM.value,
                "confidence": Confidence.HIGH.value,
                "path": doc_label,
                "message": f"Risque obsolescence dans '{doc_label}' : {'; '.join(msg_parts)}.",
            }
        )
        questions.append(
            f"[{doc_label}] Préciser les versions exactes en production ({', '.join(unversioned_techs or legacy_declared)}) "
            "et le plan de maintien/décommissionnement legacy."
        )

    # VAP-006 : confrontation déclaratif VAP/DAT ↔ Code & CI réels
    if inventory is not None:
        mismatches: list[str] = []
        declared_techs = {t["name"] for t in claims["technologies"]}
        detected_langs = {lang.get("name") for lang in inventory.get("languages", [])}
        detected_fws = {f.get("name") for f in inventory.get("frameworks", [])}
        detected_legacy = {c.get("technology") for c in inventory.get("legacy_components", [])}
        code_techs = detected_langs | detected_fws | detected_legacy

        if "Java" in declared_techs and "Java" not in code_techs:
            mismatches.append("`Java` déclaré dans le dossier mais absent du dépôt audité")
        if "Angular" in declared_techs and not ({"Angular", "AngularJS"} & code_techs):
            mismatches.append("`Angular` déclaré dans le dossier mais absent du dépôt audité")
        if ".NET" in declared_techs and not ({"C#", "ASP.NET Core"} & code_techs):
            mismatches.append("`.NET` déclaré dans le dossier mais absent du dépôt audité")

        for leg_code in sorted(detected_legacy):
            if leg_code not in declared_techs:
                mismatches.append(f"composant legacy `{leg_code}` présent dans le code mais absent du dossier")

        if flags.get("unit_tests") is True and int(inventory.get("summary_counts", {}).get("test_files", 0)) == 0:
            mismatches.append("`Tests unitaires = Oui` dans le dossier mais aucun fichier de test détecté dans le dépôt")

        if flags.get("gitlab") is True and not any(
            ci.get("kind") == "gitlab_ci" for ci in inventory.get("ci_cd", [])
        ):
            mismatches.append("`GitLab = Oui` dans le dossier mais aucun `.gitlab-ci.yml` détecté dans le dépôt")

        if flags.get("unstructured_logs") is True and flags.get("structured_logs") is False:
            mismatches.append("logs déclarés non structurés (texte), non conformes à STD-022")

        if heuristics is not None:
            triggered_ids = {h.get("rule_id") for h in heuristics.get("heuristics", [])}
            if flags.get("rgpd_sensitive") is False and ("RGPD-001" in triggered_ids or "RGPD-003" in triggered_ids):
                mismatches.append("RGPD déclaré `Non` alors que des indices PII (`RGPD-001`/`RGPD-003`) apparaissent dans le code")
            if flags.get("encryption") is False and "RGPD-002" in triggered_ids:
                mismatches.append("chiffrement à `Non` confirmé par des indices de transport non chiffré (`RGPD-002`)")

        if mismatches:
            issues.append(
                {
                    "rule_id": "VAP-006",
                    "req_id": "STD-028",
                    "severity": Severity.HIGH.value,
                    "confidence": Confidence.HIGH.value,
                    "path": doc_label,
                    "message": (
                        f"Écarts déclaratif ↔ code détectés pour '{doc_label}' : "
                        + "; ".join(mismatches)
                        + "."
                    ),
                }
            )
            questions.append(
                f"[{doc_label}] Expliquer les divergences constatées entre le dossier et le code/dépôt : "
                + "; ".join(mismatches)
                + "."
            )

    return issues, questions


def analyze_vap_dat_documents(
    source_path: str | Path,
    ref: str | None = None,
    arch_doc_paths: Sequence[str | Path] = (),
    inventory: dict[str, Any] | None = None,
    heuristics: dict[str, Any] | None = None,
    cross_check_code: bool = True,
    extra_excludes: Sequence[str] = (),
) -> dict[str, Any]:
    """Analyse les dossiers VAP/DAT (`.docx`/`.md`) et les confronte aux faits du dépôt."""
    descriptor = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    use_isolated = descriptor.kind == SourceKind.GIT_REMOTE or (
        ref is not None and descriptor.kind == SourceKind.GIT_LOCAL
    )
    ctx = (
        IsolatedWorkspace(descriptor, extra_excludes=extra_excludes)
        if use_isolated
        else nullcontext(Path(descriptor.resolved_root))
    )

    with ctx as root:
        root_path = Path(root).resolve()
        files = list(iter_audit_files(root_path, extra_excludes=extra_excludes))
        docs_found = discover_arch_documents(root_path, files, extra_doc_paths=arch_doc_paths)

        eff_inventory = inventory
        eff_heuristics = heuristics
        if docs_found and cross_check_code:
            if eff_inventory is None:
                eff_inventory = collect_repository_inventory(
                    source_path=root_path,
                    extra_excludes=extra_excludes,
                    include_git_hotspots=False,
                )
            if eff_heuristics is None:
                eff_heuristics = run_heuristics_scan(
                    source_path=root_path,
                    stack="auto",
                    extra_excludes=extra_excludes,
                )

        documents_out: list[dict[str, Any]] = []
        all_issues: list[dict[str, Any]] = []
        all_questions: list[str] = []

        for doc_path, doc_label in docs_found:
            try:
                raw_text, table_rows = _extract_text_content(doc_path)
            except Exception as exc:  # noqa: BLE001
                all_issues.append(
                    {
                        "rule_id": "VAP-000",
                        "req_id": "STD-029",
                        "severity": Severity.LOW.value,
                        "confidence": Confidence.MEDIUM.value,
                        "path": doc_label,
                        "message": f"Impossible d'analyser '{doc_label}' : {exc}",
                    }
                )
                continue

            claims = _parse_vap_claims(raw_text, table_rows)
            doc_issues, doc_questions = _evaluate_document_findings(
                doc_label=doc_label,
                claims=claims,
                inventory=eff_inventory,
                heuristics=eff_heuristics,
            )
            all_issues.extend(doc_issues)
            all_questions.extend(doc_questions)

            documents_out.append(
                {
                    "path": doc_label,
                    "format": doc_path.suffix.lower().lstrip("."),
                    "is_draft": claims["is_draft"],
                    "contractual_risk": claims["contractual_risk"],
                    "placeholders": claims["placeholders"],
                    "uncertainties": claims["uncertainties"],
                    "flags": claims["flags"],
                    "frequencies": claims["frequencies"],
                    "technologies": claims["technologies"],
                    "excerpt": redact_text(raw_text[:400]).text,
                }
            )

    return {
        "source": descriptor.model_dump(mode="json"),
        "documents": documents_out,
        "issues": all_issues,
        "audit_questions": all_questions,
        "summary": {
            "documents_count": len(documents_out),
            "issues_count": len(all_issues),
            "questions_count": len(all_questions),
        },
    }
