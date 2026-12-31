"""Détection déterministe d'indices architecturaux selon `heuristiques-detection.md`."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Literal

from myarchitec.common.dockerfiles import is_dev_dockerfile, is_dockerfile
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.redaction import FALLBACK_KIND, redact_text
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source
from myarchitec.common.scan_cache import digest, remember, tree_digest

from .code_tables import created_tables
from .db_access import is_test_path
from .python_rules import python_hits


# Fichiers source : affecter `autreVariable` à `password` y est du code, pas un secret.
SOURCE_CODE_EXTENSIONS = frozenset(
    {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".java", ".kt", ".scala", ".groovy", ".cs", ".vb", ".py", ".go", ".razor", ".vue", ".php", ".rb", ".rs", ".graphql", ".swift", ".dart", ".fs", ".cshtml", ".svelte", ".mts", ".cts", ".tf"}
)


@dataclass(frozen=True)
class HeuristicRule:
    rule_id: str
    stack: str
    title: str
    requirements: tuple[str, ...]
    file_extensions: tuple[str, ...]
    pattern: re.Pattern[str]
    exclude_test_paths: bool = True
    # Filtre contextuel optionnel (lignes du fichier, n° de ligne 1-based, chemin relatif) -> True si l'indice est confirmé.
    confirm: Callable[[list[str], int, str], bool] | None = None


_JAVA_TYPE_DECL_RE = re.compile(r"^\s*(?:public\s+|protected\s+|private\s+|abstract\s+|sealed\s+|non-sealed\s+|static\s+)*(@?interface|class|record|enum)\s+\w+")
_ANNOTATION_LINE_RE = re.compile(r"^\s*@\w+(?:\.\w+)*(?:\(.*\))?\s*$")


def _enclosing_is_interface(lines: list[str], idx: int) -> bool:
    """Vrai si la dernière déclaration de type avant la ligne `idx` est une interface Java."""
    for line in reversed(lines[: idx - 1]):
        m = _JAVA_TYPE_DECL_RE.match(line)
        if m:
            return m.group(1) == "interface"
    return False


def _confirm_transactional_private_or_final(lines: list[str], idx: int, rel_path: str) -> bool:
    """JAVA-003 : ne retient @Transactional que s'il annote une méthode `private` ou `final`.

    Les annotations de classe, les méthodes publiques et les méthodes d'interface (implicitement
    publiques) sont ignorées : ce sont les principaux faux positifs de la règle regex.
    """
    if _enclosing_is_interface(lines, idx):
        return False
    for line in lines[idx - 1 : idx + 6]:
        stripped = line.strip()
        if not stripped or stripped.startswith("//") or stripped.startswith("*"):
            continue
        # Retire l'annotation @Transactional(...) en tête de ligne puis les autres annotations isolées.
        stripped = re.sub(r"^@Transactional\b(?:\([^)]*\))?\s*", "", stripped)
        if not stripped or _ANNOTATION_LINE_RE.match(stripped):
            continue
        if _JAVA_TYPE_DECL_RE.match(stripped):
            return False
        if "(" in stripped:
            signature = stripped.split("(", 1)[0]
            tokens = set(signature.split())
            if rel_path.endswith(".kt"):
                return "private" in tokens
            return "private" in tokens or "final" in tokens
        return False
    return False


_POM_SECTION_RE = re.compile(r"<(dependencies|dependencyManagement|build|properties|profiles|modules|reporting)>")


def _confirm_not_own_project_version(lines: list[str], idx: int, rel_path: str) -> bool:
    """OBS-001 : ignore la version SNAPSHOT du projet lui-même (pom.xml / Gradle `version =`).

    Une version `-SNAPSHOT` du projet audité est normale en développement ; seule une
    *dépendance* (ou un parent) non épinglée est un indice d'obsolescence/reproductibilité.
    """
    line = lines[idx - 1]
    name = rel_path.rsplit("/", 1)[-1].lower()
    if name.endswith((".gradle", ".gradle.kts")) or name.endswith(".kts"):
        return not re.match(r"^\s*version\s*=", line)
    if name == "pom.xml" and "<version>" in line:
        in_parent = False
        for prev in lines[: idx - 1]:
            if "<parent>" in prev:
                in_parent = True
            if "</parent>" in prev:
                in_parent = False
            if _POM_SECTION_RE.search(prev):
                return True  # La version est dans une section de dépendances/plugins/propriétés.
        return in_parent  # Hors <parent> et avant toute section : version propre du projet.
    return True


def _confirm_web_actuator(lines: list[str], idx: int, rel_path: str) -> bool:
    """JAVA-006 : `include: "*"` ne compte que sous `exposure` de `endpoints.web`, écrit à plat ou en arbre YAML."""
    keys = [lines[idx - 1].strip()]
    indent = len(lines[idx - 1]) - len(lines[idx - 1].lstrip())
    if not rel_path.endswith(".properties"):
        for line in reversed(lines[: idx - 1]):
            if line.startswith("---"):
                break
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            here = len(line) - len(line.lstrip())
            if here < indent:
                keys.append(line.strip().split(":", 1)[0])
                indent = here
    path = ".".join(reversed(keys))
    return "exposure" in path and "jmx" not in path


_OPEN_ALL_RE = re.compile(r"""(?:anyRequest\s*\(\s*\)|(?:Matchers|pathMatchers)\s*\(\s*"/\*\*"\s*\))\s*\.permitAll""")


def _confirm_permissive_security(lines: list[str], idx: int, rel_path: str) -> bool:
    """JAVA-007 : ouvrir `/health` ou `/login` est normal ; ouvrir tout le reste ne l'est pas."""
    if "permitAll" not in lines[idx - 1] or re.search(r"csrf|CrossOrigin|allowedOrigin", lines[idx - 1]):
        return True
    return bool(_OPEN_ALL_RE.search(" ".join(x.strip() for x in lines[max(0, idx - 3) : idx])))


_TIMEOUT_RE = re.compile(r"(?:connect|read|response|request|call)[A-Za-z]*Timeout|\btimeout\s*\(", re.I)


def _confirm_no_timeout_in_file(lines: list[str], idx: int, rel_path: str) -> bool:
    return not any(_TIMEOUT_RE.search(line) for line in lines)


_TASK_DECL_RE = re.compile(r"\b(?:Value)?Task(?:<[^;=()]*>)?\s+(\w+)\s*[,)=;]|\bvar\s+(\w+)\s*=\s*(?!await\b)[^;]*Async\s*\(")


def task_names(text: str) -> set[str]:
    """Variables et paramètres C# qui portent une tâche, d'après leur déclaration."""
    return {a or b for a, b in _TASK_DECL_RE.findall(text)}


def _confirm_blocking_task(lines: list[str], idx: int, rel_path: str) -> bool:
    """DOTNET-002 : `.Result` d'un appel ou d'une tâche, pas la propriété `Result` d'un autre objet (`context.Result`)."""
    line = lines[idx - 1]
    if re.search(r"\.\s*Wait\s*\(", line) or re.match(r"^\s*\.\s*Result\b", line):
        return True
    if re.search(r"\(\s*await\b[^;]*\)\s*\.\s*Result\b", line):
        return False
    if re.search(r"(?:\)|\w*[Tt]ask\w*)\s*\.\s*Result\b", line):
        return True
    return bool(set(re.findall(r"\b(\w+)\s*\.\s*Result\b", line)) & task_names("\n".join(lines)))


_STAGE_RE = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", re.I)


def _confirm_untagged_image(lines: list[str], idx: int, rel_path: str) -> bool:
    """CONTAINER-001 : ignore `scratch`, une étape précédente, une image en variable ou fixée par empreinte."""
    m = _STAGE_RE.match(lines[idx - 1])
    if not m:
        return False
    image = m[1]
    stages = {s[2].lower() for line in lines[: idx - 1] if (s := _STAGE_RE.match(line)) and s[2]}
    if image.lower() == "scratch" or image.lower() in stages or "$" in image or "@" in image:
        return False
    _, _, tag = image.rsplit("/", 1)[-1].partition(":")
    return tag in ("", "latest")


# Images officielles dont le compte par défaut n'est pas root.
_NON_ROOT_IMAGE_RE = re.compile(r"nonroot|unprivileged|(?:^|/)(?:grafana/grafana|prom/|bitnami/|jenkins/jenkins|keycloak/keycloak)", re.I)


def _root_container(lines: list[str]) -> tuple[int, str] | None:
    """Ligne et raison si l'étape livrée (la dernière) tourne en root ; une étape hérite du compte de celle dont elle part."""
    stages: dict[str, tuple[int, str | None]] = {}
    name, user, line_no, found = "", None, 1, False
    for i, line in enumerate(lines, 1):
        if m := _STAGE_RE.match(line):
            image, name = m[1], (m[2] or "").lower()
            _, user = stages.get(image.lower(), (0, "image" if _NON_ROOT_IMAGE_RE.search(image) else None))
            line_no, found = i, True
        elif m := re.match(r"^\s*USER\s+(\S+)", line, re.I):
            user, line_no = m[1], i
        if name:
            stages[name] = (line_no, user)
    if user is None:
        return line_no if found else 1, "Aucune directive USER détectée."
    if user.split(":", 1)[0].lower() in ("root", "0"):
        return line_no, "Le conteneur livré tourne avec le compte root."
    return None


_PII = (r"email|e_mail|iban|\bbic\b|\bnir\b|getNir|\bssn\b|immatriculation|plaque|\bbadge|\bobu\b|telephone|\bphone|adresse"
        r"|dateNaissance|birthDate|creditCard|cardNumber")
_PII_VALUE_RE = re.compile(_PII, re.I)
_PII_LABEL_RE = re.compile(rf"(?:{_PII})\s*[=:]?\s*(?:\{{|%[sd]|[\"'`]\s*[,+])", re.I)
_STRING_RE = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`''')


def _confirm_pii_value(lines: list[str], idx: int, rel_path: str) -> bool:
    """RGPD-001 : la donnée elle-même doit être journalisée ; le mot « email » dans une phrase n'en est pas une."""
    line = lines[idx - 1]
    if _PII_LABEL_RE.search(line):
        return True
    # Des chaînes, on ne garde que ce qui est interpolé : `{email}`, `${user.email}`.
    code = _STRING_RE.sub(lambda m: " ".join(re.findall(r"\{([^}]*)\}", m[0])), line)
    return bool(_PII_VALUE_RE.search(code))


def _confirm_dynamic_html(lines: list[str], idx: int, rel_path: str) -> bool:
    """FE-H01 : `innerHTML = ''` ou un texte constant n'injecte rien."""
    return not re.search(r"""\.innerHTML\s*=\s*(["'`])(?:(?!\1|\$\{).)*\1\s*;?\s*$""", lines[idx - 1])


# Une requête commence par un de ces mots ; la variable doit y tenir la place d'une valeur (`= …`, `LIKE …`, `VALUES (…`).
# Un nom de table ou de colonne assemblé est courant dans les outils de schéma et vient rarement de l'extérieur.
_SQL_HEAD = r"(?:(?:SELECT|select)\s.{1,400}?\s(?:FROM|from)\s|(?:INSERT|insert)\s+(?:INTO|into)\s|(?:UPDATE|update)\s+\S+\s+(?:SET|set)\s|(?:DELETE|delete)\s+(?:FROM|from)\s)"
_SQL_VALUE = r"(?:=|<|>|\b(?:LIKE|like)|\b(?:VALUES|values|IN|in)\s*\([^()]*)\s*[\"'%]*"
_SQL_PLUS_RE = re.compile(rf"""(?:["']\s*{_SQL_HEAD}|\b(?:WHERE|where)\s)[^"]*{_SQL_VALUE}["']\s*\+\s*([\w.]+(?:\(\))?)(?!\s*\()""")
_SQL_FORMAT_RE = re.compile(rf"""["']\s*{_SQL_HEAD}[^"]*{_SQL_VALUE}(?:%s[^"]*["']+\s*%\s*[\w(]|\{{\w*\}}[^"]*["']+\s*\.format\s*\()""")
_SQL_INSERT_RE = re.compile(rf"""(?P<open>(?<![\w])[fF]["']{{1,3}}|\$@?"|@\$"|(?<![\w)\]])`)\s*(?P<sql>{_SQL_HEAD}.*)""")
# Ces méthodes d'Entity Framework transforment l'interpolation en paramètres.
_SQL_BOUND_RE = re.compile(r"\b(?:FromSqlInterpolated|FromSql|ExecuteSqlInterpolated(?:Async)?|ExecuteSql(?:Async)?|SqlQuery)\s*(?:<[^>]*>)?\s*\(")


def _confirm_built_sql(lines: list[str], idx: int, rel_path: str) -> bool:
    """SQL-001 : une variable entre dans le texte de la requête. Une constante en majuscules (nom de table) n'en est pas une."""
    line = lines[idx - 1]
    if re.search(r"(?:^|/)migrations?/", rel_path):  # valeurs écrites par l'équipe, jouées une fois
        return False
    if re.search(r"\blog(?:ger)?\w*\s*\.|console\.", line, re.I):
        return False
    if m := _SQL_PLUS_RE.search(line):
        return _sql_outside_value(m[1])
    if rel_path.endswith(".py") and _SQL_FORMAT_RE.search(line):
        return True
    m = _SQL_INSERT_RE.search(line)
    if not m or _SQL_BOUND_RE.search(" ".join(lines[max(0, idx - 3) : idx])):
        return False
    if {"py": "f", "cs": "$"}.get(rel_path.rsplit(".", 1)[-1], "`") not in m["open"].lower():
        return False
    hole = r"\$\{([^{}]*)\}" if "`" in m["open"] else r"\{([^{}]*)\}"
    return any(_sql_outside_value(h.strip()) for h in re.findall(_SQL_VALUE + hole, m["sql"]))


def _sql_outside_value(expression: str) -> bool:
    """Une variable, un attribut ou un accesseur ; pas une constante, un identifiant technique ni un marqueur `p(1)`."""
    if not re.fullmatch(r"[\w.$?!\[\]]+(?:\.[gG]et\w+\(\))?", expression):
        return False
    last = re.split(r"[.]", expression)[-1]
    return not last.isupper() and not last.isdigit() and last.lower() not in ("getid()", "length", "size", "count")


def _confirm_unchecked_certificate(lines: list[str], idx: int, rel_path: str) -> bool:
    """TLS-001 : `verify=False` ne vise un certificat que dans un fichier qui fait des appels HTTP."""
    if rel_path.endswith(".py") and re.search(r"\bverify\s*=\s*False", lines[idx - 1]):
        return any(re.search(r"\b(?:requests|httpx|aiohttp|urllib3)\b", line) for line in lines)
    return True


def _confirm_field_injection(lines: list[str], idx: int, rel_path: str) -> bool:
    """JAVA-001 : seule sur sa ligne, l'annotation peut porter sur un constructeur ou une méthode, dont le nom est suivi de `(`."""
    after = re.sub(r"^.*?@Autowired\b(?:\s*\([^)]*\))?", "", lines[idx - 1])
    for line in [after, *lines[idx: idx + 8]]:
        code = re.sub(r"@\w[\w.]*(?:\([^)]*\))?|//.*$", "", line).strip()
        if code:
            return "(" not in re.split(r"[=;]", code, maxsplit=1)[0]
    return False


def _confirm_orm_sync(lines: list[str], idx: int, rel_path: str) -> bool:
    """NODE-001 : beaucoup d'objets ont une méthode `sync` ; seule celle de Sequelize touche au schéma."""
    return "synchronize" in lines[idx - 1] or any("sequelize" in line.lower() for line in lines)


def _confirm_shipped_debug(lines: list[str], idx: int, rel_path: str) -> bool:
    """PY-004 : `DEBUG = True` est normal dans un fichier de réglages réservé au développement."""
    return not re.search(r"(?:^|[/_.-])(?:local|dev|development|debug|example|sample)s?(?:[/_.-]|$)", rel_path.lower())


def _confirm_service_console(lines: list[str], idx: int, rel_path: str) -> bool:
    """DOTNET-006 : un programme en ligne de commande écrit à la console ; un service ou un contrôleur doit journaliser."""
    return any(re.search(r"\bILogger\b|\[ApiController\]|:\s*(?:Controller|ControllerBase|BackgroundService)\b|\bHttpContext\b|\bDbContext\b", line)
               for line in lines) and not rel_path.endswith("Program.cs")


# Présence à vérifier, pas un écart : un client HTTP ou un traitement planifié n'enfreint rien par lui-même. Pour SQL-001,
# la ligne ne dit pas si la valeur vient de l'extérieur.
LEAD_RULES = frozenset({"JAVA-002", "JAVA-010", "BATCH-001", "BATCH-002", "AI-H02", "DOTNET-005", "FE-H03", "SQL-001"})

RULES: tuple[HeuristicRule, ...] = (
    # Java / Spring Boot
    HeuristicRule(
        rule_id="JAVA-001",
        stack="java",
        title="Injection sur champ (@Autowired)",
        requirements=("STD-005",),
        file_extensions=(".java", ".kt"),
        pattern=re.compile(r"@Autowired\s*(?:$|private\b|protected\b)"),
        confirm=_confirm_field_injection,
    ),
    HeuristicRule(
        rule_id="JAVA-002",
        stack="java",
        title="Client HTTP sortant sans délai lu dans le fichier",
        requirements=("STD-016",),
        file_extensions=(".java", ".kt"),
        pattern=re.compile(
            r"\b(?:new\s+RestTemplate\s*\(|RestTemplateBuilder\b|WebClient\.(?:create|builder)|HttpClient\.newHttpClient)"
        ),
        confirm=_confirm_no_timeout_in_file,
    ),
    HeuristicRule(
        rule_id="JAVA-003",
        stack="java",
        title="@Transactional potentiellement inefficace (private/final)",
        requirements=("STD-011",),
        file_extensions=(".java", ".kt"),
        pattern=re.compile(r"@Transactional\b"),
        confirm=_confirm_transactional_private_or_final,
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
        pattern=re.compile(r"(?:exposure\.|^\s*)include\s*[:=]\s*['\"]?\*"),
        confirm=_confirm_web_actuator,
    ),
    HeuristicRule(
        rule_id="JAVA-007",
        stack="java",
        title="Configuration sécurité permissive (CSRF désactivé, permitAll, CORS *)",
        requirements=("STD-020",),
        file_extensions=(".java", ".kt"),
        pattern=re.compile(
            r"csrf\s*\(\s*\)\s*\.disable\s*\(|csrf\s*\(\s*(?:\w+\s*->\s*\w+\s*\.disable\s*\(|\w+::disable)"
            r"|\.permitAll\s*\(\)|@CrossOrigin\s*(?:$|\(\s*(?:origins\s*=\s*)?\"\*\")|allowedOrigins?(?:Patterns)?\s*\(\s*\"\*\""
        ),
        confirm=_confirm_permissive_security,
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
        confirm=_confirm_blocking_task,
    ),
    HeuristicRule(
        rule_id="DOTNET-003",
        stack="dotnet",
        title="Sécurité ASP.NET permissive (AllowAnyOrigin)",
        requirements=("STD-020",),
        file_extensions=(".cs",),
        pattern=re.compile(r"AllowAnyOrigin\s*\("),
    ),
    HeuristicRule(
        rule_id="DOTNET-005",
        stack="dotnet",
        title="Accès anonyme déclaré (vérifier que la route est publique)",
        requirements=("STD-020",),
        file_extensions=(".cs",),
        pattern=re.compile(r"\[AllowAnonymous\]|\.AllowAnonymous\s*\("),
    ),
    HeuristicRule(
        rule_id="DOTNET-004",
        stack="dotnet",
        title="Migration/création schéma au démarrage (EnsureCreated / Database.Migrate)",
        requirements=("STD-010",),
        file_extensions=(".cs",),
        pattern=re.compile(r"\b(?:EnsureCreated|Database\.Migrate)\s*\("),
    ),
    HeuristicRule(
        rule_id="DOTNET-006",
        stack="dotnet",
        title="Sortie console directe dans un service (Console.Write)",
        requirements=("STD-022",),
        file_extensions=(".cs",),
        pattern=re.compile(r"\bConsole\.(?:Write|WriteLine|Error\.Write\w*)\s*\("),
        confirm=_confirm_service_console,
    ),
    # Toutes piles
    HeuristicRule(
        rule_id="SQL-001",
        stack="security",
        title="Requête SQL assemblée avec une variable",
        requirements=("STD-008",),
        file_extensions=(".java", ".kt", ".cs", ".py", ".ts", ".js"),
        pattern=re.compile(r"\b(?:select|insert|update|delete|where)\s", re.I),
        confirm=_confirm_built_sql,
    ),
    HeuristicRule(
        rule_id="TLS-001",
        stack="security",
        title="Vérification du certificat TLS désactivée",
        requirements=("STD-020",),
        file_extensions=(".java", ".kt", ".cs", ".py", ".ts", ".js"),
        pattern=re.compile(
            r"DangerousAcceptAnyServerCertificateValidator|ServerCertificate(?:Custom)?ValidationCallback\s*\+?=.*(?:=>\s*true\b|return\s+true\b)"
            r"|\b(?:NoopHostnameVerifier|ALLOW_ALL_HOSTNAME_VERIFIER|TrustAllStrategy|InsecureTrustManagerFactory)\b(?!\s*;)"
            r"|ostnameVerifier\s*\(?\s*\(\s*\w+\s*,\s*\w+\s*\)\s*->\s*true\b|checkServerTrusted\s*\([^)]*\)[^{;]*\{\s*\}"
            r"|\bverify\s*=\s*False\b|_create_unverified_context|\bverify_mode\s*=\s*(?:ssl\.)?CERT_NONE|\bcheck_hostname\s*=\s*False\b"
            r"|\brejectUnauthorized\s*:\s*false\b|NODE_TLS_REJECT_UNAUTHORIZED[\"'\]]*\s*=\s*[\"']?0|\bstrictSSL\s*:\s*false\b"
        ),
        confirm=_confirm_unchecked_certificate,
    ),
    HeuristicRule(
        rule_id="CORS-001",
        stack="security",
        title="Appels acceptés depuis n'importe quel site (CORS, Python et Node)",
        requirements=("STD-020",),
        file_extensions=(".py", ".ts", ".js"),
        pattern=re.compile(
            r"allow_origins\s*=\s*\[\s*[\"']\*[\"']|\bCORS_(?:ORIGIN_ALLOW_ALL|ALLOW_ALL_ORIGINS)\s*=\s*True\b|\bCORS\(\s*app\s*\)"
            r"|\borigin\s*:\s*[\"']\*[\"']|\.enableCors\(\s*\)|\.use\(\s*cors\(\s*\)|Access-Control-Allow-Origin[\"']\s*[,:\]]\s*=?\s*[\"']\*"
        ),
    ),
    # Python (les règles PY-001 à PY-003 sont dans python_rules.py)
    HeuristicRule(
        rule_id="PY-004",
        stack="python",
        title="Mode debug actif (Django, Flask)",
        requirements=("STD-020",),
        file_extensions=(".py",),
        pattern=re.compile(r"^DEBUG\s*=\s*True\b|\bapp\.run\([^)]*\bdebug\s*=\s*True\b"),
        confirm=_confirm_shipped_debug,
    ),
    # Node / TypeScript
    HeuristicRule(
        rule_id="NODE-001",
        stack="node",
        title="Schéma de base modifié au démarrage (TypeORM synchronize, Sequelize sync)",
        requirements=("STD-010",),
        file_extensions=(".ts", ".js"),
        pattern=re.compile(r"^\s*synchronize\s*:\s*true\b|[{,]\s*synchronize\s*:\s*true\b|\.sync\(\s*\{[^}]*(?:force|alter)\s*:\s*true"),
        confirm=_confirm_orm_sync,
    ),
    # Conteneurs
    HeuristicRule(
        rule_id="CONTAINER-001",
        stack="container",
        title="Image de base Docker avec tag :latest ou sans tag",
        requirements=("STD-021",),
        file_extensions=("dockerfile",),
        pattern=re.compile(r"^\s*FROM\s+\S", re.I),
        exclude_test_paths=False,
        confirm=_confirm_untagged_image,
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
            r"(?:log(?:ger)?\.(?:info|debug|warn|error|trace)|Console\.WriteLine|System\.out\.print).*?(?:email|iban|bic|nir|ssn|immatriculation|plaque|badge|obu|telephone|phone|adresse|dateNaissance|birthDate|creditCard|cardNumber)",
            re.I,
        ),
        confirm=_confirm_pii_value,
    ),
    HeuristicRule(
        rule_id="RGPD-002",
        stack="rgpd",
        title="Protocole ou transport réseau non chiffré (FTP/Telnet/SSL désactivé)",
        requirements=("STD-030", "STD-020"),
        file_extensions=(".java", ".kt", ".cs", ".yml", ".yaml", ".properties", ".json", ".xml", ".sh"),
        pattern=re.compile(
            r"\bnew\s+FTPClient\b|(?<![a-z])(?:ftp|telnet)://|(?:useSSL|ssl|encrypt)\s*[:=]\s*['\"]?false\b",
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
        confirm=_confirm_not_own_project_version,
    ),
    # Packs thématiques (IA/MCP, Supply Chain/NIS2, Frontend/RGAA)
    HeuristicRule(
        rule_id="AI-H01",
        stack="ai_mcp",
        title="Exécution dynamique ou shell non sécurisée (risque injection de prompt / RCE outil MCP)",
        requirements=("AI-001",),
        file_extensions=(".py", ".ts", ".js"),
        pattern=re.compile(
            r"subprocess\.(?:run|Popen|call)\s*\([^)]*shell\s*=\s*True"
            r"|\bchild_process\.(?:exec|execSync)\s*\("
            r"|(?<!\.)\b(?:eval|exec)\s*\("
        ),
        exclude_test_paths=True,
    ),
    HeuristicRule(
        rule_id="AI-H02",
        stack="ai_mcp",
        title="Instanciation directe de client LLM (vérifier timeouts, budget tokens, PII et traçabilité)",
        requirements=("AI-002", "AI-003"),
        file_extensions=(".py", ".ts", ".js", ".java"),
        pattern=re.compile(
            r"\b(?:openai|anthropic|ChatOpenAI|OpenAI|Anthropic|GenerativeModel)\s*\("
        ),
        exclude_test_paths=True,
    ),
    HeuristicRule(
        rule_id="SC-H01",
        stack="supply_chain",
        title="Exécution distante via pipe shell (`curl|sh` / `wget|sh`) sans vérification d'intégrité",
        requirements=("SC-001", "SC-002"),
        file_extensions=(".sh", ".yml", ".yaml", "dockerfile"),
        pattern=re.compile(r"(?:curl|wget)\s+[^|\n]*\|\s*(?:sh|bash)\b"),
    ),
    HeuristicRule(
        rule_id="FE-H01",
        stack="frontend",
        title="Injection DOM brute potentielle (risque XSS : dangerouslySetInnerHTML / v-html / innerHTML)",
        requirements=("FE-002",),
        file_extensions=(".js", ".jsx", ".ts", ".tsx", ".vue", ".html"),
        pattern=re.compile(r"dangerouslySetInnerHTML|\bv-html\b|\.innerHTML\s*=(?!=)"),
        exclude_test_paths=True,
        confirm=_confirm_dynamic_html,
    ),
    HeuristicRule(
        rule_id="FE-H03",
        stack="frontend",
        title="Protection d'Angular contre l'injection contournée (bypassSecurityTrust…)",
        requirements=("FE-002",),
        file_extensions=(".ts",),
        pattern=re.compile(r"\.bypassSecurityTrust(?:Html|Script|Style|Url|ResourceUrl)\s*\("),
    ),
    HeuristicRule(
        rule_id="FE-H02",
        stack="frontend",
        title="Balise `<img>` sans attribut `alt` détectée (accessibilité RGAA / WCAG)",
        requirements=("FE-001",),
        file_extensions=(".jsx", ".tsx", ".vue", ".html"),
        pattern=re.compile(r"<img\b(?![^>]*\balt\s*=)[^>]*>", re.I),
        exclude_test_paths=True,
    ),
)


# Projet de tests .NET (`Orders.UnitTests/`), module `test_x.py`, `x_test.go`, dossiers `e2e` et `cypress`.
_TEST_DIR_RE = re.compile(r"(?:^|[._-])(?:unit|integration|functional|acceptance|e2e)?tests?$|^(?:e2e|cypress|testing|testfixtures|testdata|testsuite|__\w*(?:test|mock|snapshot|e2e)\w*__|\.semgrep)$", re.I)
_TEST_FILE_RE = re.compile(r"^(?:test_.*|conftest)\.py$|_test\.(?:go|py)$|\.(?:\w*test|spec|\w*e2e|stories)\.[cm]?[jt]sx?$|^tests?\.rs$|_tests?\.rs$", re.I)


_TRANSLATION_RE = re.compile(r"(?:^|/)(?:i18n|l10n|locales?|lang|translations?)/.*\.(?:json|ya?ml|properties|ts|js|xlf|xliff|resx|pot?)$|/messages(?:_\w+)?\.properties$", re.I)


# Couple de clés publié par la documentation d'AWS : masqué dans les textes, mais ce n'est le secret de personne.
_AWS_DOC_KEY_RE = re.compile(r"AKIA[0-9A-Z]{9}EXAMPLE|wJalrXUtnFEMI/K7MDENG/bPxRfiCY(?:EXAMPLE)?KEY")


def is_audit_test_path(rel_posix: str) -> bool:
    """Code de test, dans toutes les piles auditées : ses raccourcis ne sont pas des écarts de l'application."""
    *dirs, name = rel_posix.split("/")
    return is_test_path(rel_posix) or bool(_TEST_FILE_RE.search(name)) or any(_TEST_DIR_RE.search(d) for d in dirs)


def _without_comments(lines: list[str], suffix: str, name_lower: str) -> list[str]:
    """Vide les lignes de commentaire, sans changer la numérotation. Les secrets, eux, se cherchent aussi dans les commentaires."""
    if suffix in (".yml", ".yaml", ".properties", ".sh", ".py") or is_dockerfile(name_lower):
        return ["" if line.lstrip().startswith("#") else line for line in lines]
    if suffix in (".xml", ".html", ".vue", ".csproj", ".props"):
        start, end, single = "<!--", "-->", None
    elif suffix in SOURCE_CODE_EXTENSIONS or suffix in (".gradle", ".kts"):
        start, end, single = "/*", "*/", "//"
    else:
        return lines
    out, inside = [], False
    for line in lines:
        text = line.strip()
        # Un bloc ne s'ouvre qu'en début de ligne : `"/**"` dans une chaîne est un motif d'URL.
        if inside or text.startswith(start):
            head, closed, rest = (text if inside else text[len(start):]).partition(end)
            inside = not closed
            out.append(rest)
        else:
            out.append("" if single and text.startswith(single) else line)
    return out


def _incomplete_workloads(lines: list[str]) -> list[tuple[int, list[str]]]:
    """Charges Kubernetes incomplètes, document par document : la voisine bien réglée ne couvre pas les autres.

    Une rubrique confiée à un gabarit Helm (`resources: {{ toYaml … }}`) n'est pas dite absente : sa valeur n'est pas lue ici.
    """
    out: list[tuple[int, list[str]]] = []
    starts = [0, *(i + 1 for i, line in enumerate(lines) if line.startswith("---"))]
    for at, start in enumerate(starts):
        doc = lines[start : starts[at + 1] - 1 if at + 1 < len(starts) else len(lines)]
        kind = next((i for i, line in enumerate(doc) if re.match(r"kind:\s*(?:Deployment|StatefulSet|DaemonSet)\b", line)), None)
        if kind is None:
            continue
        text = "\n".join("" if line.lstrip().startswith("#") else line for line in doc)

        def templated(key: str) -> bool:
            return bool(re.search(rf"{key}:[ \t]*(?:\n[ \t]*)?\{{\{{", text))

        missing: list[str] = []
        if not ("limits:" in text and "requests:" in text) and not templated("resources"):
            missing.append("resources.requests/limits")
        missing += [probe for probe in ("readinessProbe", "livenessProbe") if f"{probe}:" not in text]
        if not re.search(r"runAsNonRoot:\s*[\"']?(?:true|\{\{)", text) and not templated("(?:s|podS)ecurityContext"):
            missing.append("securityContext.runAsNonRoot")
        if missing:
            out.append((start + kind + 1, missing))
    return out


def _matches_extension(path: Path, expected_exts: tuple[str, ...]) -> bool:
    name_lower = path.name.lower()
    if "dockerfile" in expected_exts and (
        is_dockerfile(name_lower)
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
        found = remember(digest("heuristics", tree_digest(root_path, extra_excludes), stack, max_matches_per_rule),
                         lambda: _scan_tree(root_path, stack, extra_excludes, max_matches_per_rule))
    return {"source": descriptor.model_dump(mode="json"), **found}


def _scan_tree(root_path: Path, stack: str, extra_excludes: Sequence[str], max_matches_per_rule: int) -> dict[str, Any]:
    files = list(iter_audit_files(root_path, extra_excludes=extra_excludes))

    common_stacks = {
        "kafka",
        "container",
        "rgpd",
        "batch_legacy",
        "obsolescence",
        "ai_mcp",
        "supply_chain",
        "frontend",
        "finops",
        "security",
        "python",
        "node",
    }
    if stack == "auto":
        has_java = any(p.suffix.lower() in (".java", ".kt") or p.name.lower() == "pom.xml" for p in files)
        has_dotnet = any(p.suffix.lower() in (".cs", ".csproj", ".sln") for p in files)
        active_stacks = set(common_stacks)
        if has_java:
            active_stacks.add("java")
        if has_dotnet:
            active_stacks.add("dotnet")
        if not has_java and not has_dotnet:
            active_stacks.update({"java", "dotnet"})
    elif stack == "all":
        active_stacks = {"java", "dotnet"} | common_stacks
    else:
        active_stacks = {stack} | common_stacks

    rule_matches: dict[str, list[dict[str, Any]]] = {}
    rule_totals: Counter[str] = Counter()
    extra_findings: dict[str, list[dict[str, Any]]] = {
        "CONTAINER-002": [],
        "K8S-001": [],
        "SEC-001": [],
        "SEC-002": [],
        "PY-001": [],
        "PY-002": [],
        "PY-003": [],
        "SQL-002": [],
        "SC-H02": [],
        "ECO-H01": [],
    }
    extra_totals: Counter[str] = Counter()

    for path in files:
        rel_posix = path.relative_to(root_path).as_posix()
        is_test = is_audit_test_path(rel_posix)
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        code_lines = _without_comments(lines, path.suffix.lower(), path.name.lower())

        # Règles regex standard
        for rule in RULES:
            if rule.stack not in active_stacks:
                continue
            if rule.exclude_test_paths and is_test:
                continue
            if not _matches_extension(path, rule.file_extensions):
                continue

            for idx, line in enumerate(code_lines, start=1):
                if rule.pattern.search(line):
                    if rule.confirm is not None and not rule.confirm(code_lines, idx, rel_posix):
                        continue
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

        # Dockerfile sans USER & FinOps Java sans borne mémoire conteneur
        name_lower = path.name.lower()
        # Une image de développement (.devcontainer, `Dockerfile.dev`) n'est pas livrée.
        if is_dockerfile(name_lower) and not is_dev_dockerfile(rel_posix):
            if root_user := _root_container(lines):
                extra_totals["CONTAINER-002"] += 1
                if len(extra_findings["CONTAINER-002"]) < max_matches_per_rule:
                    extra_findings["CONTAINER-002"].append(
                        {"path": rel_posix, "line": root_user[0], "excerpt": root_user[1]}
                    )
            if re.search(
                r"(?:\bjava\b|FROM\s+[^\n]*(?:jdk|jre|temurin|corretto|openjdk))", text, re.I
            ) and not re.search(r"(?:MaxRAMPercentage|InitialRAMPercentage|-Xmx)", text):
                extra_totals["ECO-H01"] += 1
                if len(extra_findings["ECO-H01"]) < max_matches_per_rule:
                    extra_findings["ECO-H01"].append(
                        {
                            "path": rel_posix,
                            "line": 1,
                            "excerpt": "Dockerfile Java sans option mémoire explicite (`MaxRAMPercentage` ou `-Xmx`).",
                        }
                    )

        # GitHub Actions : actions tierces non épinglées par commit SHA (40 hex)
        rel_lower = rel_posix.lower()
        if (rel_lower.startswith(".github/workflows/") or "/.github/workflows/" in rel_lower) and path.suffix.lower() in (
            ".yml",
            ".yaml",
        ):
            for idx, line in enumerate(lines, start=1):
                m_uses = re.match(r"^\s*(?:-\s*)?uses:\s*([^\s#]+)", line)
                if not m_uses:
                    continue
                action_ref = m_uses.group(1).strip().strip("\"'")
                if action_ref.startswith("./"):
                    continue
                if "@" not in action_ref:
                    unpinned = True
                else:
                    _, ref_part = action_ref.rsplit("@", 1)
                    unpinned = not bool(re.fullmatch(r"[0-9a-fA-F]{40}", ref_part))
                if unpinned:
                    extra_totals["SC-H02"] += 1
                    if len(extra_findings["SC-H02"]) < max_matches_per_rule:
                        extra_findings["SC-H02"].append(
                            {
                                "path": rel_posix,
                                "line": idx,
                                "excerpt": f"Action GitHub non épinglée au SHA complet : `{action_ref}`.",
                            }
                        )

        # Manifests K8s sans resources / probes / runAsNonRoot
        if path.suffix.lower() in (".yml", ".yaml") and "apiVersion:" in text and re.search(
            r"kind:\s*(?:Deployment|StatefulSet|DaemonSet)\b", text
        ):
            for line_no, missing in _incomplete_workloads(lines):
                extra_totals["K8S-001"] += 1
                if len(extra_findings["K8S-001"]) < max_matches_per_rule:
                    extra_findings["K8S-001"].append(
                        {
                            "path": rel_posix,
                            "line": line_no,
                            "excerpt": f"Éléments absents: {', '.join(missing)}",
                        }
                    )

        if path.suffix.lower() == ".py" and not is_test:
            for rid, line_no in python_hits(text):
                extra_totals[rid] += 1
                if len(extra_findings[rid]) < max_matches_per_rule:
                    extra_findings[rid].append({"path": rel_posix, "line": line_no, "excerpt": redact_text(lines[line_no - 1].strip()).text[:240]})

        if not is_test and (created := created_tables(text, path.suffix.lower())):
            extra_totals["SQL-002"] += len(created)
            extra_findings["SQL-002"] += [
                {"path": rel_posix, "line": t["line"], "excerpt": f"Table `{t['name']}` créée par le code ({t['orm']})."}
                for t in created[: max_matches_per_rule - len(extra_findings["SQL-002"])]]

        # Détection de secrets (toujours masqués dans la sortie)
        if not is_test:
            code_context = path.suffix.lower() in SOURCE_CODE_EXTENSIONS or path.name in ("Fastfile", "Jenkinsfile")
            for idx, line in enumerate(lines, start=1):
                red = redact_text(_AWS_DOC_KEY_RE.sub("", line), code_context=code_context)
                if red.redaction_count > 0:
                    # Une valeur de repli n'est pas le secret de production : règle à part.
                    # Dans une documentation, elle n'est qu'un exemple.
                    if red.secret_types == ["secret_assignment"] and _TRANSLATION_RE.search(rel_posix):
                        continue  # `"PASSWORD": "Mot de passe"` : un libellé traduit
                    only_default = red.secret_types == [FALLBACK_KIND]
                    if only_default and path.suffix.lower() in (".md", ".adoc", ".rst", ".txt", ".html"):
                        continue
                    rid = "SEC-002" if only_default else "SEC-001"
                    extra_totals[rid] += 1
                    if len(extra_findings[rid]) < max_matches_per_rule:
                        extra_findings[rid].append(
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
        "SEC-002": ("security", "Mot de passe par défaut écrit dans la configuration (extrait masqué)", ["STD-019"]),
        "PY-001": ("python", "Appel HTTP sortant sans délai (requests, urllib, httpx)", ["STD-016"]),
        "PY-002": ("python", "Désérialisation qui peut exécuter du code (pickle, yaml.load)", ["STD-008"]),
        "PY-003": ("python", "Schéma de base créé au démarrage (SQLAlchemy create_all)", ["STD-010"]),
        "SQL-002": ("data", "Table créée par le code, hors migration (JDBC, ADO.NET)", ["STD-010"]),
        "SC-H02": ("supply_chain", "Action GitHub Actions non épinglée par commit SHA complet", ["SC-002"]),
        "ECO-H01": ("finops", "Dockerfile Java sans borne mémoire conteneur (`MaxRAMPercentage` / `-Xmx`)", ["ECO-001"]),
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
        "active_stacks": sorted(active_stacks),
        "detected_stacks": sorted({r["stack"] for r in results if r["total_occurrences"] > 0}),
        "rules_triggered": len(results),
        "total_hits": sum(r["total_occurrences"] for r in results),
        "heuristics": results,
        "by_requirement": {k: sorted(v) for k, v in sorted(req_index.items())},
    }
