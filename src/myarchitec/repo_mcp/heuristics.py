"""Détection déterministe d'indices architecturaux selon `heuristiques-detection.md`."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Literal

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source


@dataclass(frozen=True)
class HeuristicRule:
    rule_id: str
    stack: str
    title: str
    requirements: tuple[str, ...]
    file_extensions: tuple[str, ...]
    pattern: re.Pattern[str]
    exclude_test_paths: bool = True


RULES: tuple[HeuristicRule, ...] = (
    # Java / Spring Boot
    HeuristicRule(
        rule_id="JAVA-001",
        stack="java",
        title="Injection sur champ (@Autowired)",
        requirements=("STD-005",),
        file_extensions=(".java", ".kt"),
        pattern=re.compile(r"@Autowired\s*(?:$|private\b|protected\b)"),
    ),
    HeuristicRule(
        rule_id="JAVA-002",
        stack="java",
        title="Client HTTP sortant (vérifier timeouts)",
        requirements=("STD-016",),
        file_extensions=(".java", ".kt"),
        pattern=re.compile(
            r"\b(?:new\s+RestTemplate\s*\(|RestTemplateBuilder\b|WebClient\.(?:create|builder)|HttpClient\.newHttpClient)"
        ),
    ),
    HeuristicRule(
        rule_id="JAVA-003",
        stack="java",
        title="@Transactional potentiellement inefficace (private/final)",
        requirements=("STD-011",),
        file_extensions=(".java", ".kt"),
        pattern=re.compile(r"@Transactional\b"),
    ),
    HeuristicRule(
        rule_id="JAVA-004",
        stack="java",
        title="Génération automatique de schéma Hibernate (ddl-auto)",
        requirements=("STD-010",),
        file_extensions=(".yml", ".yaml", ".properties"),
        pattern=re.compile(r"ddl-auto\s*[:=]\s*['\"]?(?:update|create|create-drop)\b", re.I),
    ),
    HeuristicRule(
        rule_id="JAVA-005",
        stack="java",
        title="Open-in-view actif ou FetchType.EAGER",
        requirements=("STD-012",),
        file_extensions=(".java", ".kt", ".yml", ".yaml", ".properties"),
        pattern=re.compile(r"open-in-view\s*[:=]\s*true|FetchType\.EAGER"),
    ),
    HeuristicRule(
        rule_id="JAVA-006",
        stack="java",
        title="Exposition large des endpoints Actuator",
        requirements=("STD-024",),
        file_extensions=(".yml", ".yaml", ".properties"),
        pattern=re.compile(r"exposure\.include\s*[:=]\s*['\"]?\*"),
    ),
    HeuristicRule(
        rule_id="JAVA-007",
        stack="java",
        title="Configuration sécurité permissive (CSRF désactivé, permitAll, CORS *)",
        requirements=("STD-020",),
        file_extensions=(".java", ".kt"),
        pattern=re.compile(
            r"csrf\s*\(\s*\)\s*\.disable\s*\(|\.permitAll\s*\(\)|@CrossOrigin\s*\(\s*origins\s*=\s*\"\*\""
        ),
    ),
    HeuristicRule(
        rule_id="JAVA-008",
        stack="java",
        title="Bloc catch potentiellement muet",
        requirements=("STD-006",),
        file_extensions=(".java", ".kt", ".cs"),
        pattern=re.compile(r"catch\s*\([^)]*\)\s*\{\s*\}"),
    ),
    HeuristicRule(
        rule_id="JAVA-009",
        stack="java",
        title="Sortie console directe (System.out / printStackTrace)",
        requirements=("STD-022",),
        file_extensions=(".java", ".kt"),
        pattern=re.compile(r"System\.(?:out|err)\.print|\.printStackTrace\s*\("),
    ),
    HeuristicRule(
        rule_id="JAVA-010",
        stack="java",
        title="Traitement asynchrone/planifié (@Async / @Scheduled)",
        requirements=("STD-018",),
        file_extensions=(".java", ".kt"),
        pattern=re.compile(r"@(?:Async|Scheduled)\b"),
    ),
    # Kafka
    HeuristicRule(
        rule_id="KAFKA-001",
        stack="kafka",
        title="Auto-commit Kafka activé",
        requirements=("STD-013", "STD-014"),
        file_extensions=(".yml", ".yaml", ".properties", ".java", ".cs"),
        pattern=re.compile(r"enable[.-]auto[.-]commit\s*[:=]\s*['\"]?true", re.I),
    ),
    HeuristicRule(
        rule_id="KAFKA-002",
        stack="kafka",
        title="Désérialisation Kafka trusted.packages=*",
        requirements=("STD-020",),
        file_extensions=(".yml", ".yaml", ".properties", ".java"),
        pattern=re.compile(r"trusted\.packages\s*[:=]\s*['\"]?\*"),
    ),
    HeuristicRule(
        rule_id="KAFKA-003",
        stack="kafka",
        title="Retry Kafka potentiellement infini (UNLIMITED_ATTEMPTS)",
        requirements=("STD-014",),
        file_extensions=(".java", ".kt"),
        pattern=re.compile(r"UNLIMITED_ATTEMPTS"),
    ),
    # .NET
    HeuristicRule(
        rule_id="DOTNET-001",
        stack="dotnet",
        title="Instanciation directe new HttpClient()",
        requirements=("STD-016", "STD-017"),
        file_extensions=(".cs",),
        pattern=re.compile(r"\bnew\s+HttpClient\s*\("),
    ),
    HeuristicRule(
        rule_id="DOTNET-002",
        stack="dotnet",
        title="Blocage synchrone sur tâche async (.Result / .Wait())",
        requirements=("STD-011", "STD-018"),
        file_extensions=(".cs",),
        pattern=re.compile(r"\.\s*(?:Result\b|Wait\s*\()"),
    ),
    HeuristicRule(
        rule_id="DOTNET-003",
        stack="dotnet",
        title="Sécurité ASP.NET permissive (AllowAnyOrigin / [AllowAnonymous])",
        requirements=("STD-020",),
        file_extensions=(".cs",),
        pattern=re.compile(r"AllowAnyOrigin\s*\(|\[AllowAnonymous\]"),
    ),
    HeuristicRule(
        rule_id="DOTNET-004",
        stack="dotnet",
        title="Migration/création schéma au démarrage (EnsureCreated / Database.Migrate)",
        requirements=("STD-010",),
        file_extensions=(".cs",),
        pattern=re.compile(r"\b(?:EnsureCreated|Database\.Migrate)\s*\("),
    ),
    # Conteneurs
    HeuristicRule(
        rule_id="CONTAINER-001",
        stack="container",
        title="Image de base Docker avec tag :latest ou sans tag",
        requirements=("STD-021",),
        file_extensions=("dockerfile",),
        pattern=re.compile(r"^\s*FROM\s+[^\s:]+(?::latest)?\s*$", re.I),
        exclude_test_paths=False,
    ),
    HeuristicRule(
        rule_id="CONTAINER-003",
        stack="container",
        title="Variable ENV/ARG sensible potentielle dans Dockerfile",
        requirements=("STD-019",),
        file_extensions=("dockerfile",),
        pattern=re.compile(r"^\s*(?:ENV|ARG)\s+[A-Z0-9_]*(?:PASSWORD|SECRET|TOKEN|API_KEY)", re.I),
        exclude_test_paths=False,
    ),
    # RGPD
    HeuristicRule(
        rule_id="RGPD-001",
        stack="rgpd",
        title="Journalisation potentielle de données personnelles (PII) en clair",
        requirements=("STD-030", "STD-022"),
        file_extensions=(".java", ".kt", ".cs", ".ts", ".js", ".py"),
        pattern=re.compile(
            r"(?:log(?:ger)?\.(?:info|debug|warn|error|trace)|Console\.WriteLine|System\.out\.print).*?\b(?:email|iban|bic|nir|ssn|immatriculation|plaque|badge|obu|telephone|phone|adresse|dateNaissance|birthDate|creditCard|cardNumber)\b",
            re.I,
        ),
    ),
    HeuristicRule(
        rule_id="RGPD-002",
        stack="rgpd",
        title="Protocole ou transport réseau non chiffré (FTP/Telnet/SSL désactivé)",
        requirements=("STD-030", "STD-020"),
        file_extensions=(".java", ".kt", ".cs", ".yml", ".yaml", ".properties", ".json", ".xml", ".sh"),
        pattern=re.compile(
            r"\bnew\s+FTPClient\b|(?:ftp|telnet)://|(?:useSSL|ssl|encrypt)\s*[:=]\s*['\"]?false\b",
            re.I,
        ),
    ),
    HeuristicRule(
        rule_id="RGPD-003",
        stack="rgpd",
        title="Export ou écriture fichier de champs potentiellement PII sans masquage",
        requirements=("STD-030", "STD-031"),
        file_extensions=(".java", ".kt", ".cs", ".py", ".ts"),
        pattern=re.compile(
            r"(?:FileWriter|Files\.write|CsvWriter|PrintWriter|StreamWriter).*?\b(?:email|iban|immatriculation|plaque|badge|obu|telephone|adresse)\b",
            re.I,
        ),
    ),
    # Batch & Legacy
    HeuristicRule(
        rule_id="BATCH-001",
        stack="batch_legacy",
        title="Traitement batch ou ordonnanceur détecté (vérifier supervision & idempotence)",
        requirements=("STD-032", "STD-018"),
        file_extensions=(".java", ".kt", ".cs", ".yml", ".yaml", ".sh"),
        pattern=re.compile(
            r"\b(?:JobBuilder|StepBuilder|FlatFileItemReader|JobExecutionContext|IHostedService|Hangfire)\b|@EnableBatchProcessing\b|\bcrontab\b"
        ),
    ),
    HeuristicRule(
        rule_id="BATCH-002",
        stack="batch_legacy",
        title="Échange fichier / passerelle MFT détecté (vérifier AR, intégrité & rejeu)",
        requirements=("STD-032", "STD-013"),
        file_extensions=(".java", ".kt", ".cs", ".sh", ".py"),
        pattern=re.compile(
            r"\b(?:ChannelSftp|SftpClient|JSch|FTPClient|FileSystemWatcher|FlatFileItemReader)\b"
        ),
    ),
    HeuristicRule(
        rule_id="LEGACY-001",
        stack="batch_legacy",
        title="Référence à un composant legacy ou middleware à risque (Oracle Forms, DataStage, Struts...)",
        requirements=("STD-033", "STD-034"),
        file_extensions=(".java", ".kt", ".cs", ".xml", ".yml", ".yaml", ".properties", ".sh", ".sql"),
        pattern=re.compile(
            r"\b(?:oracle\.forms|frmservlet|webutil|datastage|dsjob|org\.apache\.struts|weblogic|websphere)\b",
            re.I,
        ),
    ),
    # Obsolescence & dette technologique
    HeuristicRule(
        rule_id="OBS-001",
        stack="obsolescence",
        title="Dépendance non épinglée ou version SNAPSHOT/LATEST détectée",
        requirements=("STD-034", "STD-021"),
        file_extensions=(".xml", ".gradle", ".kts", ".csproj", ".props"),
        pattern=re.compile(
            r"-SNAPSHOT\b|<version>\s*(?:LATEST|RELEASE)\s*</version>|Version\s*=\s*\"[^\"]*\*[^\"]*\""
        ),
    ),
)


def _is_test_path(rel_posix: str) -> bool:
    parts = [p.lower() for p in Path(rel_posix).parts]
    return "test" in parts or "tests" in parts or "src/test" in rel_posix.lower()


def _matches_extension(path: Path, expected_exts: tuple[str, ...]) -> bool:
    name_lower = path.name.lower()
    if "dockerfile" in expected_exts and (
        name_lower == "dockerfile" or name_lower.startswith("dockerfile.")
    ):
        return True
    return path.suffix.lower() in expected_exts


def run_heuristics_scan(
    source_path: str | Path,
    ref: str | None = None,
    stack: Literal["auto", "java", "dotnet", "all"] = "auto",
    extra_excludes: Sequence[str] = (),
    max_matches_per_rule: int = 50,
) -> dict[str, Any]:
    """Scanne le dépôt avec les heuristiques statiques et masque tout secret dans les extraits."""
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
        root_path = Path(root)
        files = list(iter_audit_files(root_path, extra_excludes=extra_excludes))

        if stack == "auto":
            has_java = any(p.suffix.lower() in (".java", ".kt") or p.name.lower() == "pom.xml" for p in files)
            has_dotnet = any(p.suffix.lower() in (".cs", ".csproj", ".sln") for p in files)
            active_stacks = {"kafka", "container", "rgpd", "batch_legacy", "obsolescence"}
            if has_java:
                active_stacks.add("java")
            if has_dotnet:
                active_stacks.add("dotnet")
            if not has_java and not has_dotnet:
                active_stacks.update({"java", "dotnet"})
        elif stack == "all":
            active_stacks = {"java", "dotnet", "kafka", "container", "rgpd", "batch_legacy", "obsolescence"}
        else:
            active_stacks = {stack, "kafka", "container", "rgpd", "batch_legacy", "obsolescence"}

        rule_matches: dict[str, list[dict[str, Any]]] = {}
        rule_totals: Counter[str] = Counter()
        extra_findings: dict[str, list[dict[str, Any]]] = {"CONTAINER-002": [], "K8S-001": [], "SEC-001": []}
        extra_totals: Counter[str] = Counter()

        for path in files:
            rel_posix = path.relative_to(root_path).as_posix()
            is_test = _is_test_path(rel_posix)
            text = path.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines()

            # Règles regex standard
            for rule in RULES:
                if rule.stack not in active_stacks:
                    continue
                if rule.exclude_test_paths and is_test:
                    continue
                if not _matches_extension(path, rule.file_extensions):
                    continue

                for idx, line in enumerate(lines, start=1):
                    if rule.pattern.search(line):
                        rule_totals[rule.rule_id] += 1
                        bucket = rule_matches.setdefault(rule.rule_id, [])
                        if len(bucket) < max_matches_per_rule:
                            safe_line = redact_text(line.strip()).text
                            bucket.append(
                                {
                                    "path": rel_posix,
                                    "line": idx,
                                    "excerpt": safe_line[:240],
                                }
                            )

            # Dockerfile sans USER
            name_lower = path.name.lower()
            if name_lower == "dockerfile" or name_lower.startswith("dockerfile."):
                if not re.search(r"^\s*USER\s+\S+", text, re.M):
                    extra_totals["CONTAINER-002"] += 1
                    if len(extra_findings["CONTAINER-002"]) < max_matches_per_rule:
                        extra_findings["CONTAINER-002"].append(
                            {"path": rel_posix, "line": 1, "excerpt": "Aucune directive USER détectée."}
                        )

            # Manifests K8s sans resources / probes / runAsNonRoot
            if path.suffix.lower() in (".yml", ".yaml") and "apiVersion:" in text and re.search(
                r"kind:\s*(?:Deployment|StatefulSet|DaemonSet)\b", text
            ):
                missing: list[str] = []
                if "limits:" not in text or "requests:" not in text:
                    missing.append("resources.requests/limits")
                if "readinessProbe:" not in text:
                    missing.append("readinessProbe")
                if "livenessProbe:" not in text:
                    missing.append("livenessProbe")
                if "runAsNonRoot" not in text:
                    missing.append("securityContext.runAsNonRoot")
                if missing:
                    extra_totals["K8S-001"] += 1
                    if len(extra_findings["K8S-001"]) < max_matches_per_rule:
                        extra_findings["K8S-001"].append(
                            {
                                "path": rel_posix,
                                "line": 1,
                                "excerpt": f"Éléments absents: {', '.join(missing)}",
                            }
                        )

            # Détection de secrets (toujours masqués dans la sortie)
            if not is_test:
                for idx, line in enumerate(lines, start=1):
                    red = redact_text(line)
                    if red.redaction_count > 0:
                        extra_totals["SEC-001"] += 1
                        if len(extra_findings["SEC-001"]) < max_matches_per_rule:
                            extra_findings["SEC-001"].append(
                                {
                                    "path": rel_posix,
                                    "line": idx,
                                    "secret_types": red.secret_types,
                                    "excerpt": red.text.strip()[:240],
                                }
                            )

    results: list[dict[str, Any]] = []
    req_index: dict[str, set[str]] = {}

    for rule in RULES:
        total = rule_totals.get(rule.rule_id, 0)
        if total == 0:
            continue
        for req_id in rule.requirements:
            req_index.setdefault(req_id, set()).add(rule.rule_id)
        results.append(
            {
                "rule_id": rule.rule_id,
                "stack": rule.stack,
                "title": rule.title,
                "requirements": list(rule.requirements),
                "total_occurrences": total,
                "matches": rule_matches[rule.rule_id],
                "note": "Indice heuristique à confirmer par lecture du contexte.",
            }
        )

    extra_meta = {
        "CONTAINER-002": ("container", "Dockerfile sans directive USER non-root", ["STD-021"]),
        "K8S-001": ("container", "Manifeste Kubernetes incomplet (probes/resources/non-root)", ["STD-018", "STD-021", "STD-024"]),
        "SEC-001": ("security", "Secret potentiel détecté (extrait masqué)", ["STD-019"]),
    }
    for rid, (rstack, rtitle, rreqs) in extra_meta.items():
        total = extra_totals.get(rid, 0)
        if total == 0:
            continue
        for req_id in rreqs:
            req_index.setdefault(req_id, set()).add(rid)
        results.append(
            {
                "rule_id": rid,
                "stack": rstack,
                "title": rtitle,
                "requirements": rreqs,
                "total_occurrences": total,
                "matches": extra_findings[rid],
                "note": "Indice heuristique à confirmer par lecture du contexte.",
            }
        )

    return {
        "source": descriptor.model_dump(mode="json"),
        "active_stacks": sorted(active_stacks),
        "rules_triggered": len(results),
        "total_hits": sum(r["total_occurrences"] for r in results),
        "heuristics": results,
        "by_requirement": {k: sorted(v) for k, v in sorted(req_index.items())},
    }
