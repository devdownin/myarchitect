"""Ce qu'il faut lire pour écrire les chapitres du DAT, répondre à ses questions ouvertes, puis le contredire s'il le faut."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.answers import READABLE_TOPICS
from myarchitec.common.code_notes import CONCEPTS
from myarchitec.common.dossier_text import dossier_texts
from myarchitec.common.exclusions import iter_audit_files

from .db_access import is_test_path

_SETTINGS_RE = re.compile(r"(?:^|/)(?:application|bootstrap)(?:-[\w.-]+)?\.(?:ya?ml|properties)$|(?:^|/)appsettings[\w.-]*\.json$|(?:^|/)(?:settings|config)\.py$", re.I)
_COMPOSE_RE = re.compile(r"^(?:.*/)?(?:docker-)?compose[\w.-]*\.ya?ml$", re.I)
_BUILD_RE = re.compile(r"^(?:pom\.xml|build\.gradle(?:\.kts)?|settings\.gradle(?:\.kts)?|package\.json|pyproject\.toml|go\.mod|[\w.-]+\.sln)$")
_CODE = {".java", ".kt", ".cs", ".py", ".ts", ".js", ".go", ".yml", ".yaml", ".properties", ".json", ".tf"}
_MAIN_RE = re.compile(r"@SpringBootApplication|WebApplication\.CreateBuilder|\bFastAPI\(|\bFlask\(|\bexpress\(\)|func main\(|if __name__ == .__main__.")
# Une clé d'API, un client de service hébergé ou une adresse publique : l'application dépend de quelqu'un d'autre.
_SERVICE_RE = re.compile(r"\b\w*API_?KEY\b|\bapi-key\b|\bopenai\b|\banthropic\b|\bsmtp\b|spring\.mail|JavaMailSender|\bstripe\b|\btwilio\b|\bsendgrid\b|\bpaypal\b|\bslack\b"
                         r"|\bamazonaws\b|\bblob\.core\.windows\.net\b", re.I)
_URL_RE = re.compile(r"https?://((?:[a-z0-9-]+\.)+[a-z]{2,})", re.I)
_ORDINARY_RE = re.compile(r"(?:^|\.)(?:w3|apache|spring|maven|gradle|npmjs|yarnpkg|github|githubusercontent|gitlab|docker|jetbrains|mozilla|opensource|json-schema|schemastore|"
                          r"microsoft|jquery|jsdelivr|unpkg|webjars|wikipedia|stackoverflow|gnu|creativecommons|example)\.(?:org|io|com|net|fr)$|\.(?:local|internal|test|invalid|localhost)$", re.I)
_MAX_SIZE = 200_000
_WORKLOAD_RE = re.compile(r"^kind:\s*(?:Deployment|StatefulSet|DaemonSet|CronJob)\b", re.M)
_EXPOSED_RE = re.compile(r"^kind:\s*(?:Ingress|NetworkPolicy|HorizontalPodAutoscaler|PodDisruptionBudget)\b", re.M)
_CLAIM_REF_RE = re.compile(r"`([^`\s]+?:\d+(?:-\d+)?)`")
MAX_CLAIMS = 12
# Où le code traite chaque sujet transverse. Sans indice, le thème n'est pas demandé : une absence ne se cite pas.
_CONCEPT_RES = {k: re.compile(v, re.I) for k, v in {
    "persistance": r"@Transactional|@Entity\b|JpaRepository|DbContext|sessionmaker|create_engine|datasource\b|jdbc:|mongodb:|TransactionScope",
    "communication": r"RestTemplate|WebClient|RestClient|FeignClient|HttpClient|KafkaTemplate|@KafkaListener|RabbitTemplate|\brequests\.(?:get|post)|\bhttpx\.|\baxios\b|\blb://|\bgrpc\b",
    "erreurs": r"ControllerAdvice|@ExceptionHandler|IExceptionHandler|UseExceptionHandler|@app\.exception_handler|\.errorhandler\(|@ResponseStatus|ProblemDetail",
    "resilience": r"CircuitBreaker|@Retry|\bRetry\b|TimeLimiter|Bulkhead|\bPolly\b|\bfallback\b|(?:connect|read|response)-?timeout",
    "acces": r"SecurityFilterChain|@PreAuthorize|@Secured|AddAuthentication|\[Authorize|HTTPBearer|OAuth2|\bpassport\b|oidc|jwt",
    "configuration": r"spring\.config|config:\s*$|configserver:|@ConfigurationProperties|@Value\(|os\.environ|BaseSettings|IOptions<|process\.env|secretKeyRef|configMapRef",
    "observabilite": r"MeterRegistry|@Timed|\bactuator\b|management:|opentelemetry|prometheus|zipkin|\bSerilog\b|logback|structlog",
    "cache": r"@Cacheable|@EnableCaching|IMemoryCache|IDistributedCache|\bcaffeine\b|lru_cache|\bredis\b",
    "asynchrone": r"@Async\b|@Scheduled|CompletableFuture|BackgroundService|\bcelery\b|\bHangfire\b|\bQuartz\b",
    "validation": r"@Valid\b|@NotNull|@NotBlank|@NotEmpty|AbstractValidator|field_validator|implements Validator|ModelState",
}.items()}
_DATA_RE = re.compile(r"@Entity\b|@Document\b|@Table\(|DbSet<|__tablename__|declarative_base|CREATE TABLE|models\.Model\b", re.I)


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith(("//", "*", "/*", "#", "<!--"))


def architecture_targets(root: Path, parts: Sequence[dict[str, Any]], ordered: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Passages utiles aux chapitres du DAT. ``ordered`` : les lectures déjà au plan, sur lesquelles celles-ci s'appuient."""
    outside: list[tuple[int, str]] = []
    settings, composes, builds, mains = [], [], [], []
    concepts: dict[str, list[tuple[int, str]]] = {k: [] for k in CONCEPTS}
    stored: dict[str, list[tuple[int, str]]] = {}
    for path in iter_audit_files(root):
        rel = path.relative_to(root.resolve()).as_posix()
        # Pages, pilotes de publication et réglages de poste ne disent rien de l'architecture en service.
        if is_test_path(rel) or rel.startswith((".github/", ".devcontainer/", ".vscode/")) or path.stat().st_size > _MAX_SIZE:
            continue
        build = bool(_BUILD_RE.match(rel))
        if path.suffix.lower() not in _CODE and not build and path.suffix.lower() != ".sql" or path.name == "package-lock.json" or rel.endswith((".min.js", ".schema.json")):
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if not lines:
            continue
        whole = f"{rel}:1-{min(len(lines), 200)}"
        if at := [i for i, line in enumerate(lines, 1) if _DATA_RE.search(line) and not _is_comment(line)]:
            owner = next((p["name"] for p in parts if p["path"] != "." and rel.startswith(p["path"] + "/")), "application")
            stored.setdefault(owner, []).append((-len(at), f"{rel}:{max(1, at[0] - 3)}-{min(len(lines), at[0] + 45)}"))
        if path.suffix.lower() == ".sql":
            continue
        if build:
            builds.append(whole)
            continue
        is_settings = bool(_SETTINGS_RE.search(rel))
        # Un tableau de bord Grafana ou un jeu de données parle de tout sans rien appliquer.
        for theme, pattern in _CONCEPT_RES.items() if is_settings or path.suffix.lower() != ".json" else ():
            if at := [i for i, line in enumerate(lines, 1) if pattern.search(line) and not _is_comment(line) and not line.lstrip().startswith(("import ", "using ", "from "))]:
                concepts[theme].append((-min(len(at), 6) - 2 * is_settings, f"{rel}:{max(1, at[0] - 5)}-{min(len(lines), at[0] + 35)}"))
        if is_settings:
            settings.append(whole)
        elif _COMPOSE_RE.match(rel):
            composes.append(whole)
        elif any(_MAIN_RE.search(line) for line in lines):
            mains.append(whole)
        hits = [i for i, line in enumerate(lines, 1) if not _is_comment(line)
                # Une adresse dans un réglage sert à l'exécution, même sur un hôte banal (configuration tirée de GitHub).
                and (_SERVICE_RE.search(line) or any(is_settings or not _ORDINARY_RE.search(h) for h in _URL_RE.findall(line)))]
        if hits:
            outside.append((0 if is_settings else 1 if _COMPOSE_RE.match(rel) else 2, f"{rel}:{max(1, hits[0] - 5)}-{min(len(lines), hits[0] + 30)}"))

    # Le fichier principal porte le nom le plus court : `docker-compose.yml` avant ses variantes.
    for found in (settings, composes, builds):
        found.sort(key=lambda s: (s.count("/"), len(s.rpartition(":")[0].rpartition("/")[2]), s))
    out: list[dict[str, Any]] = []

    def add(kind: str, subject: str, read: Sequence[str], *, enough: int = 1, names: Sequence[str] = ()) -> None:
        if read:
            out.append({"kind": kind, "subject": subject, "read": list(dict.fromkeys(read))[:6], "_names": [subject, *names], "_weight": 0,
                        **({"_enough": enough} if enough else {})})

    several = len(parts) > 1
    if several and (intro := next((p for p in sorted(root.iterdir()) if p.is_file() and p.name.lower().startswith("readme")), None)):
        n = len(intro.read_text(encoding="utf-8", errors="replace").splitlines())
        add("purpose", "Ensemble de l'application", [f"{intro.name}:1-{min(120, n)}"] if n else [], enough=0)
    told = {t["subject"] for t in ordered if t["kind"] == "purpose"}
    for p in parts if several else ():
        inside = p["path"] + "/"
        if p["name"] not in told:
            add("component", p["name"], [s for s in (*mains, *settings) if s.startswith(inside)][:3], enough=0)
    add("external", "Systèmes extérieurs à l'application", [span for _rank, span in sorted(outside)])
    readme = next((f"{p.name}:1-{min(120, n)}" for p in sorted(root.iterdir()) if p.is_file() and p.name.lower().startswith("readme")
                   and (n := len(p.read_text(encoding="utf-8", errors="replace").splitlines()))), None)
    reads = {k: [t["read"] for t in ordered if t["kind"] == k] for k in ("exchange", "flow", "error")}
    errors = [r[0] for r in reads["error"][:2]]
    # Le bloc le plus relié aux autres porte la plupart des choix : son réglage passe d'abord.
    ends = [n for t in ordered if t["kind"] == "exchange" for n in t["subject"].split(" → ")]
    hub = max(dict.fromkeys(ends), key=ends.count, default="")
    tuned = sorted(settings, key=lambda s: not (hub and f"{hub}/" in s))
    add("strategy", "Stratégie de solution", [*([readme] if readme else []), *composes[:1], *builds[:1], *tuned[:1]], enough=2)
    add("decision", "Décisions visibles dans le code", [*tuned[:2], *errors, *composes[:1], *builds[:1]], enough=3 if several else 1)
    paths = [s for r in (reads["exchange"] or reads["flow"])[:2] for s in r[:2]]
    if paths or composes:
        add("scenario", "Scénarios de bout en bout", [*composes[:1], *paths, *errors[:1]], enough=2 if several else 1)
    add("constraint", "Contraintes imposées par le code", [*builds[:1], *composes[:1], *tuned[:1]], enough=2)
    for owner, spans in sorted(stored.items()):
        add("data", owner, [s for _w, s in sorted(spans)[:4]], enough=0)
    for theme, spans in concepts.items():
        if spans:
            # Un fichier par bloc d'abord : une règle commune se juge sur plusieurs blocs, pas sur un seul.
            ranked, seen = [], set()
            for _w, s in sorted(spans):
                ranked.append((s.partition("/")[0] in seen, s))
                seen.add(s.partition("/")[0])
            add("concept", CONCEPTS[theme], [s for _again, s in sorted(ranked, key=lambda r: r[0])[:4]], enough=0)
            out[-1]["to_cover"] = [theme]
    add("quality", "Scénarios de qualité", [*(s for t in ("resilience", "cache", "observabilite") for _w, s in sorted(concepts[t])[:1]), *errors[:1], *tuned[:1]], enough=3)
    add("risk", "Points d'attention", [*errors, *(s for t in ("persistance", "communication", "acces") for _w, s in sorted(concepts[t])[:1]), *tuned[:1]], enough=2)
    for chart in charts(root):
        found = _chart_reads(root, chart)
        add("deployment", f"Charte Helm {chart.name}", [*found, *composes[:1]], enough=min(3, len(found)))
    return out


def charts(root: Path) -> list[Path]:
    """Dossiers des chartes Helm : l'outil rend leurs gabarits, un LLM dit ce que leurs conditions veulent dire."""
    return sorted({p.parent for p in iter_audit_files(root) if p.name == "Chart.yaml" and not is_test_path(p.relative_to(root.resolve()).as_posix())})


def _chart_reads(root: Path, chart: Path) -> list[str]:
    ranked: list[tuple[int, int, str]] = []
    for path in sorted((chart / "templates").rglob("*.y*ml")) if (chart / "templates").is_dir() else []:
        text = path.read_text(encoding="utf-8", errors="replace")
        rank = 0 if _WORKLOAD_RE.search(text) else 1 if _EXPOSED_RE.search(text) else None
        if rank is not None:
            lines = len(text.splitlines())
            ranked.append((rank, -lines, f"{path.relative_to(root).as_posix()}:1-{min(lines, 400)}"))
    if not ranked:
        return []
    values = chart / "values.yaml"
    lines = len(values.read_text(encoding="utf-8", errors="replace").splitlines()) if values.is_file() else 0
    return [*([f"{values.relative_to(root).as_posix()}:1-{min(lines, 250)}"] if lines else []), *(span for _r, _n, span in sorted(ranked)[:4])]


def answer_targets(root: Path, folder: Path) -> list[dict[str, Any]]:
    """Une lecture par question ouverte du DAT dont le dépôt porte des indices. Sans indice, la question reste entière."""
    data: dict[str, Any] = {}
    for path in (folder / "dat" / "dat-knowledge.json", folder / "dat-knowledge.json"):
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            break
    asked = {q["topic"]: q["question"] for q in data.get("open_questions") or [] if q.get("topic") in READABLE_TOPICS}
    if not asked:
        return []
    patterns = {t: re.compile(READABLE_TOPICS[t], re.I | re.M) for t in asked}
    hits: dict[str, list[tuple[int, str]]] = {t: [] for t in asked}
    for path in iter_audit_files(root):
        rel = path.relative_to(root.resolve()).as_posix()
        workflow = rel.startswith(".github/")
        if is_test_path(rel) or path.stat().st_size > _MAX_SIZE or path.suffix.lower() not in _CODE | {".tpl", ".sql", ".xml", ".gradle"} and path.name != "Dockerfile" \
                or path.name == "package-lock.json" or rel.endswith((".min.js", ".schema.json")):
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for topic, pattern in patterns.items():
            at = [i for i, line in enumerate(lines, 1) if pattern.search(line) and not line.lstrip().startswith(("import ", "using ", "//", "*", "/*"))]
            tuned = path.suffix.lower() in (".yml", ".yaml", ".properties", ".tpl") or workflow
            if at and not (tuned and topic == "donnees.sensibles"):  # les données personnelles sont dans les entités, pas dans les réglages
                # Un fichier dense en indices explique mieux qu'une mention isolée ; un réglage mieux qu'une classe.
                weight = min(len(at), 5) + 3 * tuned
                hits[topic].append((-weight, f"{rel}:{max(1, at[0] - 3)}-{min(len(lines), at[0] + 25)}"))
    return [{"kind": "answer", "subject": question, "read": [s for _w, s in sorted(hits[t])[:4]], "to_cover": [t], "_names": [question], "_weight": 0} for t, question in asked.items() if hits[t]]


def claims_to_check(folder: Path, root: Path, read: Callable[[str], bytes | None]) -> list[dict[str, str]]:
    """Phrases des dossiers qui citent le code, réparties entre leurs chapitres : de quoi les contredire sans tout relire."""
    chapters: dict[tuple[str, str], list[dict[str, str]]] = {}

    def whole(ref: str) -> str | None:
        """La référence complète d'un chemin abrégé (`service/…/Fichier.java:3`), si elle existe et reste unique."""
        path, _, lines = ref.rpartition(":")
        head, short, tail = path.partition("/…/")
        if short:
            found = [p for p in files if p.startswith(head + "/") and p.endswith("/" + tail)]
            path = found[0] if len(found) == 1 else ""
        return f"{path}:{lines}" if path and read(path) is not None else None

    files = [p.relative_to(root.resolve()).as_posix() for p in iter_audit_files(root)]
    for name, text in dossier_texts(folder).items():
        title, fenced = "", False
        for line in text.splitlines():
            if line.startswith("```"):
                fenced = not fenced
            elif line.startswith("## "):
                title = line[3:].strip()
            elif not fenced and not line.startswith("#") and (refs := [r for x in _CLAIM_REF_RE.findall(line) if (r := whole(x))]):
                cells = [c.strip() for c in line.strip().strip("|").split(" | ")] if line.startswith("|") else [line.strip()]
                claim = max((re.split(r"\s*\((?:lu dans le code|déduit|hypothèse)\b", _CLAIM_REF_RE.sub("", c))[0].strip(" -") for c in cells), key=len)
                # Une phrase, pas un nom d'image ni une liste de métriques.
                if len(re.findall(r"\b[a-zà-ÿ]{2,}\b", re.sub(r"`[^`]*`", "", claim))) >= 6:
                    chapters.setdefault((name, title), []).append({"document": name, "chapter": title, "claim": claim[:400], "read": refs[0]})
    queues, out = list(chapters.values()), []
    while any(queues) and len(out) < MAX_CLAIMS:
        out += [q.pop(0) for q in queues if q]
    return out[:MAX_CLAIMS]


def unknown_blocks(raw: dict[str, Any], parts: Sequence[str], cited: str) -> str:
    """Motif de refus quand une lecture fait intervenir un bloc que ni le dépôt ni les lignes citées ne nomment."""
    from myarchitec.dat.code_reading import block_named

    covers = raw.get("covers")
    if len(parts) < 2 or not isinstance(covers, list) or not all(isinstance(c, str) for c in covers):
        return ""
    text = cited.casefold()
    absent = [c for c in covers if block_named(c, parts) is None and (raw.get("kind") == "external" or c.strip().casefold() not in text)]
    return f"`covers` : bloc(s) inconnu(s) {', '.join(absent)} ; blocs du dépôt : {', '.join(parts)}" if absent else ""
