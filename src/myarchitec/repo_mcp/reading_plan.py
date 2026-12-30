"""Ce qu'un LLM a intérêt à lire dans un dépôt, et ce qu'il reste à lire.

L'extraction statique trouve les points d'entrée, les règles et les appels ; elle ne dit pas ce qu'ils font. Le plan
donne, dans l'ordre d'utilité, chaque passage à expliquer avec ses lignes, puis suit l'avancement.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.application_story import CHAPTERS, load_story, story_names
from myarchitec.common.code_notes import MAX_TAKEAWAY, QUALITIES, CodeNote, current_notes, find_note, load_notes, parse_ref, passages, record_notes
from myarchitec.common.dossier_text import dossier_texts, still_written
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import ensure_within_root, iter_audit_files
from myarchitec.common.llm_usage import DEPTH_FR, DEPTH_LINES, record_usage, resolve_depth
from myarchitec.common.pagination import paginate_items
from myarchitec.common.project import load_project
from myarchitec.common.redaction import redact_text
from myarchitec.common.table_takeaways import KIND as TAKEAWAY, folder_tables, sort_notes
from myarchitec.common.workspace import IsolatedWorkspace, prepare_output_dir, resolve_source

from .application_map import INFRA_RE, map_root, repositories_of, source_label
from .architecture_reading import answer_targets, architecture_targets, claims_to_check, unknown_blocks
from .db_access import is_test_path
from .spec_surfaces import extract_specification_surfaces

_ERROR_RE = re.compile(r"@(?:Rest)?ControllerAdvice|@ExceptionHandler|IExceptionHandler|IExceptionFilter|UseExceptionHandler|@app\.exception_handler|"
                       r"\.errorhandler\(|app\.use\(\s*\(\s*err\b|implements\s+ExceptionFilter|ExceptionMapper<|@CircuitBreaker|@Retry(?:able|Topic)?\b|DeadLetter")
_OPERATION_RE = re.compile(r"@PreDestroy|DisposableBean|addShutdownHook|IHostedService|BackgroundService|CommandLineRunner|ApplicationRunner|"
                           r"HealthIndicator|IHealthCheck|AddHealthChecks|SIGTERM")
_MAX_SCAN = 1_000_000
_MAX_BODY = 200
# Lectures d'un même fichier rapprochées d'affilée : au-delà, un gros fichier repousserait tout le reste.
_SAME_FILE = 4
_NEAR = 10
_MAX_SLICE = 600
_ACCESSOR_RE = re.compile(r"(?:get|set|is)[A-Z]\w*$")
_ORDER = ("purpose", "exchange", "rule", "flow", "error", "security", "operation")
_ASK = {
    "purpose": "À quoi sert l'application, pour qui, et ce qu'elle ne fait pas.",
    "exchange": "Pourquoi ces deux composants se parlent, ce qui passe entre eux, ce qui se produit si l'un des deux est absent ou change son contrat. Lire les deux côtés.",
    "flow": "Ce que fait ce traitement, étape par étape, ses contrôles, ses erreurs et ses effets. Remplir `steps`, `errors`, `preconditions`, `postconditions`.",
    "rule": "La règle métier appliquée, ses valeurs limites et ce qui se passe quand elle échoue.",
    "error": "Quelles erreurs sont traitées, ce que voit l'appelant, ce qui est repris ou perdu.",
    "security": "Qui a accès à quoi, et ce qui reste ouvert.",
    "operation": "Ce que l'exploitation doit savoir au démarrage, à l'arrêt ou en surveillance.",
    "usecase": "Ce que l'utilisateur vient faire, d'un bout à l'autre. Une lecture par intention : `subject` est un verbe et son objet (« Inscrire un propriétaire »), "
               "`covers` réunit les routes qui y servent, formulaire et enregistrement compris. Remplir `preconditions`, `steps`, `errors`, `postconditions`.",
    "term": "Les mots du métier. Une lecture par notion : `subject` est le mot français, `statement` sa définition telle que le code l'applique, "
            "`covers` les noms du code (classe, table, segment de route). Passer les noms purement techniques.",
    "procedure": "Un brouillon de procédure par identifiant (`covers` : `OPS-001`…), tiré des manifestes cités : `preconditions`, `steps` avec la commande entre accents graves, "
                 "`postconditions` (contrôle de réussite), `errors` (conduite en cas d'échec). Ce que le dépôt ne dit pas s'écrit `<à préciser>`.",
    "incident": "Un brouillon de fiche par scénario (`covers`) : `statement` dit ce qu'on voit et pourquoi dans cette application, `steps` le diagnostic puis la remédiation, "
                "en lecture seule d'abord, `postconditions` le retour à la normale.",
    "component": "Ce dont ce bloc est responsable. `subject` est son nom exact, `errors` ce qui s'arrête sans lui.",
    "external": "Une lecture par système que l'équipe ne maîtrise pas (API, fournisseur, messagerie, annuaire). `covers` : les blocs qui l'appellent, `preconditions` : ce qui lui est envoyé et ce "
                "qu'il rend, `errors` : ce qui ne marche plus s'il tombe. Une base ou un outil déployé avec l'application n'en est pas un.",
    "strategy": "Une lecture par grand principe (découpage, persistance, configuration, résilience, exposition) : ce qui est fait, et le problème que cela règle ici. Quatre au plus, en phrases.",
    "decision": "De trois à six choix qui engagent l'architecture. `subject` : le choix, `preconditions` : le contexte, `statement` : la décision telle que le code l'applique, `postconditions` : ses "
                "conséquences, bonnes et mauvaises, `covers` : les autres voies possibles. Avec contexte et conséquences, elle devient une ADR proposée. Ne pas prêter d'intention à l'équipe : `certainty` vaut `deduction`.",
    "scenario": "Deux ou trois parcours techniques entre blocs : démarrage, appel de bout en bout, panne d'un service. `covers` : les blocs traversés dans l'ordre, `steps`, `errors` : ce qui se passe quand un maillon manque.",
    "constraint": "Ce que le code impose à toute évolution : version de plateforme, cadre logiciel, ordre de démarrage, format d'échange, hébergement. De deux à six lectures. `statement` : la contrainte, "
                  "`postconditions` : ce qu'elle interdit ou oblige à faire.",
    "data": "Quelles données ce bloc détient, dans quel stockage, qui d'autre les lit ou les écrit. `subject` : le nom du bloc, `errors` : ce qui peut les perdre ou les rendre fausses.",
    "concept": "Comment l'application traite ce sujet, de façon commune ou différente selon les blocs. Une lecture par thème (`covers` : `to_cover`). `statement` : la règle suivie et où elle s'applique, "
               "`errors` : ce qu'elle ne couvre pas, `postconditions` : ce qu'un nouveau bloc doit respecter.",
    "quality": "De trois à huit scénarios. `covers` : un attribut parmi " + ", ".join(QUALITIES) + ". `preconditions` : la situation (panne, charge, attaque, évolution), `statement` : ce que fait l'application, "
               "`postconditions` : la mesure écrite dans le code (délai, seuil, taille), ou « aucune mesure dans le code ». Ne jamais inventer un objectif.",
    "risk": "Les faiblesses visibles en lisant, propres à cette application. `statement` : le constat, `postconditions` : la conséquence concrète.",
    "deployment": "Ce que la charte Helm déploie réellement avec ses valeurs par défaut : charges, instances, exposition, secrets, stockage, conditions qui activent ou coupent un composant. "
                  "Trois lectures au plus, `covers` : les charges ou clés nommées dans les lignes citées, `errors` : ce qui diffère de Docker Compose.",
    "answer": "Une réponse proposée à cette question ouverte, telle que le code la laisse deviner. `covers` : son identifiant (`to_cover`), `statement` : la réponse, "
              "`preconditions` : ce que son destinataire doit encore confirmer. Si les lignes ne disent rien, passer la question.",
    "takeaway": f"Une seule phrase, de 180 caractères environ et jamais plus de {MAX_TAKEAWAY}, qui dit ce que ce tableau du DAA montre et pourquoi cela compte, pour qui ne lira pas ses lignes : une concentration, une exception, un manque. `covers` : `to_cover`. "
                "Ne pas décrire le tableau ni répéter son titre ; recompter tout nombre dans `daa.md`. `quote` vient d'une des lignes de code que le tableau cite.",
}
_CROSS_CHECK = ("Relire ces phrases des dossiers contre le code cité, comme un contradicteur. N'enregistrer que les écarts, par une note `contradiction` : `preconditions` recopie la phrase du dossier, "
                "`statement` dit ce que fait le code, `postconditions` la correction. Rien à enregistrer si tout est juste.")


def source_reader(root: Path) -> Any:
    """Lit un fichier du dépôt par son chemin relatif, sans jamais en sortir."""

    def read(rel: str) -> bytes | None:
        try:
            path = ensure_within_root(root, root / rel)
        except AuditError:
            return None
        return path.read_bytes() if path.is_file() else None

    return read


def _span(item: dict[str, Any]) -> str:
    start = max(1, int(item.get("start_line") or item.get("line") or 1))
    end = max(start, int(item.get("end_line") or start))
    return f"{item['path']}:{start}-{end}" if end != start else f"{item['path']}:{start}"


def _whole(root: Path, span: str) -> str:
    """Étend une plage au corps complet de la méthode ou de la classe : l'extraction n'en donne que les premières lignes."""
    path, _, lines = span.rpartition(":")
    start, _, end = lines.partition("-")
    first, last = int(start), int(end or start)
    try:
        text = (root / path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return span
    if path.endswith(".py"):
        head = next((i for i in range(first - 1, min(first + 10, len(text))) if re.match(r"\s*(?:async\s+def|def|class)\b", text[i])), None)
        if head is None:
            return span
        indent = len(text[head]) - len(text[head].lstrip())
        stop = next((i for i in range(head + 1, len(text)) if text[i].strip() and len(text[i]) - len(text[i].lstrip()) <= indent
                     and not text[i].lstrip().startswith(")")), len(text))
        last = max(last, stop)
    else:
        depth, opened = 0, False
        for i in range(first - 1, min(first - 1 + _MAX_BODY, len(text))):
            # Les accolades d'une chaîne (`"/owners/{id}"`) ou d'un commentaire ne délimitent rien.
            code = re.sub(r'"(?:\\.|[^"\\])*"|//.*', "", text[i])
            if not opened and ";" in code and "{" not in code:
                break  # déclaration sans corps
            depth += code.count("{") - code.count("}")
            opened = opened or "{" in code
            if opened and depth <= 0:
                last = max(last, i + 1)
                break
        else:
            last = max(last, min(len(text), first - 1 + _MAX_BODY)) if opened else last
    last = min(last, len(text), first + _MAX_BODY - 1)
    return f"{path}:{first}-{last}" if last > first else f"{path}:{first}"


def _around(root: Path, span: str) -> str:
    """Une adresse de service tient sur une ligne : ce qu'on en fait est écrit juste après."""
    path, _, line = span.rpartition(":")
    total = len((root / path).read_text(encoding="utf-8", errors="replace").splitlines())
    return f"{path}:{max(1, int(line) - 5)}-{min(total, int(line) + 35)}"


def _target(kind: str, subject: str, read: Iterable[str], names: Iterable[str] = (), weight: int = 0) -> dict[str, Any]:
    return {"kind": kind, "subject": subject, "read": list(dict.fromkeys(read))[:6], "_names": [subject, *names], "_weight": weight}


def _signals(root: Path) -> list[dict[str, Any]]:
    """Gestion d'erreurs et points d'exploitation, que l'extraction des surfaces ne relève pas."""
    out: list[dict[str, Any]] = []
    for path in iter_audit_files(root):
        rel = path.relative_to(root).as_posix()
        if path.suffix.lower() not in {".java", ".kt", ".cs", ".py", ".ts", ".js"} or is_test_path(rel) or path.stat().st_size > _MAX_SCAN:
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for kind, pattern in (("error", _ERROR_RE), ("operation", _OPERATION_RE)):
            hits = [i for i, line in enumerate(lines, 1) if pattern.search(line) and not line.lstrip().startswith(("import ", "using "))]
            if hits:
                out.append(_target(kind, path.stem, [f"{rel}:{hits[0]}-{min(len(lines), max(hits[0] + 40, min(hits[-1] + 15, hits[0] + 160)))}"], weight=len(hits)))
    return out


def _purpose(root: Path, path: str, name: str, fallback: Sequence[dict[str, Any]]) -> tuple[str, list[str]]:
    """Le README, ou à défaut les premiers points d'entrée : ce qu'une partie offre dit à quoi elle sert."""
    folder = root if path == "." else root / path
    readme = next((p for p in sorted(folder.iterdir()) if p.is_file() and p.name.lower().startswith("readme")), None)
    if readme is None:
        inside = "" if path == "." else path + "/"
        return name, [_span(x) for x in fallback if x["path"].startswith(inside)][:3]
    lines = len(readme.read_text(encoding="utf-8", errors="replace").splitlines())
    return name, [f"{readme.relative_to(root).as_posix()}:1-{max(1, min(120, lines))}"]


def _endpoint_name(ep: dict[str, Any]) -> str:
    det = ep.get("details") or {}
    return f"{str(det.get('method') or '').upper()} {det.get('route') or ''}".strip() or str(det.get("tool_name") or ep.get("symbol") or "")


def _business_targets(endpoints: Sequence[dict[str, Any]], models: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cas d'usage par intention, à partir des routes d'une même classe, et vocabulaire du métier."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for ep in endpoints:
        groups.setdefault(str(ep.get("symbol") or ep["path"]).rsplit(".", 1)[0], []).append(ep)
    out = []
    for owner, eps in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0])):
        out.append({**_target("usecase", f"Intentions servies par {owner}", [_span(e) for e in eps]), "to_cover": list(dict.fromkeys(map(_endpoint_name, eps)))})
    names = {str(m.get("symbol") or ""): m for m in models if re.fullmatch(r"[A-Z]\w+", str(m.get("symbol") or ""))
             and not re.search(r"^(?:Base|Abstract|I[A-Z])|(?:Entity|Dto|DTO|Request|Response|Mapper|Repository)$", str(m.get("symbol")))}
    for chunk in (list(names.items())[i : i + 6] for i in range(0, min(len(names), 60), 6)):
        out.append({**_target("term", "Notions : " + ", ".join(n for n, _m in chunk), [_span(m) for _n, m in chunk]), "to_cover": [n for n, _m in chunk]})
    return out


# Ce que des manifestes permettent d'écrire. Restaurer ou basculer dépend d'une organisation que le dépôt ne décrit pas.
_DRAFTABLE = ("OPS-001", "OPS-002", "OPS-003", "OPS-004", "OPS-005", "OPS-006", "OPS-010")
_NOT_DRAFTABLE = ("OPS-013", "OPS-014", "OPS-020")
_DRAFT_INCIDENTS = ("indisponibilite", "base", "regression", "erreurs-latence", "dependance-externe", "messagerie")
_RUNBOOK_RE = re.compile(r"(?:^|/)(?:docker-)?compose[\w.-]*\.ya?ml$|(?:^|/)Dockerfile[\w.-]*$|(?:^|/)\.github/workflows/[^/]+\.ya?ml$|(?:^|/)\.gitlab-ci\.yml$|(?:^|/)Jenkinsfile$|\.service$", re.I)
_K8S_RE = re.compile(r"^kind:\s*(?:Deployment|StatefulSet|DaemonSet|CronJob)\b", re.M)
_SETTINGS_RE = re.compile(r"(?:^|/)(?:application|bootstrap)(?:-[\w.-]+)?\.(?:ya?ml|properties)$|(?:^|/)appsettings[\w.-]*\.json$", re.I)


def _runbook_targets(root: Path) -> list[dict[str, Any]]:
    """Procédures et fiches d'incident dont les manifestes donnent la matière. Sans déploiement décrit, rien à proposer."""
    deploy, settings = [], []
    for path in iter_audit_files(root):
        rel = path.relative_to(root.resolve()).as_posix()
        if is_test_path(rel) or rel.startswith(".devcontainer/") or path.stat().st_size > 100_000:
            continue
        if not (_RUNBOOK_RE.search(rel) or _SETTINGS_RE.search(rel) or rel.endswith((".yml", ".yaml"))):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = len(text.splitlines())
        if not lines:
            continue
        span = f"{rel}:1-{min(lines, 200)}"
        if _K8S_RE.search(text):
            deploy.insert(0, span)
        elif _RUNBOOK_RE.search(rel):
            deploy.append(span)
        elif _SETTINGS_RE.search(rel):
            settings.append(span)
    if not deploy:
        return []
    ops, incidents = _runbook_catalog(root)
    return [{**_target("procedure", "Procédures lisibles dans les manifestes", [*deploy[:4], *settings[:2]]), "to_cover": ops},
            {**_target("incident", "Incidents lisibles dans les manifestes et la configuration", [*deploy[:3], *settings[:3]]), "to_cover": incidents}]


def _runbook_catalog(root: Path) -> tuple[list[str], list[str]]:
    has_broker = bool(sum(count_terms(root, ["kafka", "rabbitmq", "activemq"]).values()))
    return list(_DRAFTABLE), [i for i in _DRAFT_INCIDENTS if i != "messagerie" or has_broker]


def _checked_covers(raw: dict[str, Any], known: Sequence[dict[str, Any]]) -> str:
    """Motif de refus quand une lecture prétend couvrir ce qui n'existe pas ; vide si tout est connu."""
    kind, covers = raw.get("kind"), raw.get("covers")
    if kind not in ("usecase", "procedure", "incident") or not isinstance(covers, list) or not all(isinstance(c, str) for c in covers):
        return ""
    if kind == "usecase":
        names = {n.casefold() for t in known if t["kind"] == "flow" for n in t["_names"] if n}
        allowed = "les noms donnés dans `to_cover`"
    else:
        from myarchitec.dex.standard import INCIDENTS, PROCEDURES

        if kind == "procedure" and (own := sorted(set(covers) & set(_NOT_DRAFTABLE))):
            return f"{', '.join(own)} : le dépôt ne dit pas comment restaurer ni basculer ; cette procédure revient à l'exploitation"
        names = {p.id.casefold() for p in PROCEDURES} if kind == "procedure" else {i.key for i in INCIDENTS}
        allowed = ", ".join(sorted(p.id for p in PROCEDURES if p.id not in _NOT_DRAFTABLE) if kind == "procedure" else [i.key for i in INCIDENTS])
    unknown = [c for c in covers if " ".join(c.split()).casefold() not in names]
    return f"`covers` inconnu : {', '.join(unknown)} ; attendu : {allowed}" if unknown else ""


def reading_targets(source_path: str | Path, root: Path, ref: str | None = None) -> list[dict[str, Any]]:
    """Passages à expliquer, les plus utiles d'abord."""
    surfaces = extract_specification_surfaces(source_path, ref=ref, max_items_per_category=5000)["surfaces"]

    def kept(name: str) -> list[dict[str, Any]]:
        return [x for x in surfaces.get(name) or [] if x.get("path") and not is_test_path(x["path"])]

    amap = map_root(root, label=source_label(source_path), repositories=repositories_of(source_path))
    parts = amap["parts"]
    targets = [_target("purpose", *_purpose(root, p["path"], p["name"] if len(parts) > 1 else "application", kept("endpoints"))) for p in parts or [{"path": ".", "name": ""}]
               if len(parts) < 2 or not INFRA_RE.search(p["name"])]
    # Sans README ni point d'entrée, une partie garde sa ligne dans l'ensemble ; un dépôt seul n'a rien à y lire.
    targets = [t for t in targets if t["read"] or len(parts) > 1]
    pairs: dict[tuple[str, str], list[str]] = {}
    for x in amap["links"]:
        if not INFRA_RE.search(x["source"]) and not INFRA_RE.search(x["target"]):
            pairs.setdefault((x["source"], x["target"]), []).extend([*x["sends"][:2], *x["receives"][:2]])
    targets += [_target("exchange", f"{a} → {b}", refs, weight=len(refs)) for (a, b), refs in pairs.items()]
    for ep in kept("endpoints"):
        det = ep.get("details") or {}
        calls = det.get("calls") or []
        method, route, symbol = str(det.get("method") or "").upper(), str(det.get("route") or ""), str(ep.get("symbol") or "")
        name = f"{method} {route}".strip() or str(det.get("tool_name") or symbol)
        writes = method not in ("", "GET", "HEAD", "OPTIONS")
        targets.append(_target("flow", name, [_span(ep), *(f"{c['path']}:{c['line']}" for c in calls
                                                             if not _ACCESSOR_RE.search(c["symbol"].partition(".")[2]))], [symbol, route],
                               weight=10 * writes + len({c["symbol"].split(".")[0] for c in calls})))
    for ev in kept("messaging_and_events"):
        if re.search(r"consum|listen|subscri", str(ev.get("kind")), re.I):
            targets.append(_target("flow", str(ev.get("symbol") or ev["kind"]), [_span(ev)], weight=12))
    targets += [_target("flow", str(j.get("symbol") or j["kind"]), [_span(j)], weight=11) for j in kept("scheduled_and_async_jobs")]
    # Une contrainte de validation se lit telle quelle ; un composant de règles ou un état demande une explication.
    targets += [_target("rule", str(h.get("symbol") or h["kind"]), [_span(h)], weight=5 if h["kind"] == "rule_component" else 3)
                for h in kept("business_rules_hints") if h.get("kind") in ("rule_component", "state_enum", "threshold_constant")]
    targets += [_target("security", str(s.get("symbol") or s["kind"]), [_span(s)], weight=4) for s in kept("security_boundaries")]
    targets += _signals(root)
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for t in targets:
        unique.setdefault((t["kind"], t["subject"]), t)
    # À tour de rôle entre les natures : cent routes ne doivent pas repousser la seule gestion d'erreurs.
    queues = [sorted((t for t in unique.values() if t["kind"] == k), key=lambda t: (-t["_weight"], t["subject"])) for k in _ORDER]
    ordered: list[dict[str, Any]] = []
    while any(queues):
        ordered += [q.pop(0) for q in queues if q]
    for t in ordered:
        if t["kind"] not in ("purpose", "error", "operation"):
            t["read"] = [_around(root, span) if t["kind"] == "exchange" and ":" in span and "-" not in span.rpartition(":")[2]
                         else _whole(root, span) for span in t["read"]]
    # Ces lectures s'appuient sur les précédentes : elles viennent après.
    business = _business_targets(kept("endpoints"), kept("data_models"))
    for t in business:
        t["read"] = [_whole(root, span) for span in t["read"]]
    return ordered + architecture_targets(root, parts, ordered) + business + _runbook_targets(root)


def _requirements(folder: Path) -> list[dict[str, Any]]:
    """Exigences d'audit encore sans preuve, les bloquantes d'abord."""
    path = folder / "audit-results.json"
    if not path.is_file():
        return []
    try:
        matrix = json.loads(path.read_text(encoding="utf-8")).get("compliance_matrix") or []
    except (OSError, ValueError):
        return []
    left = [e for e in matrix if e.get("status") == "not_verifiable"]
    return [{"req_id": e["req_id"], "requirement": e["requirement"], "blocking": e.get("gate") == "blocking_cat"}
            for e in sorted(left, key=lambda e: (e.get("gate") != "blocking_cat", e["req_id"]))]


def _done(target: dict[str, Any], notes: Sequence[CodeNote]) -> bool:
    if to_cover := target.get("to_cover"):
        covered = {c.casefold() for n in notes if n.kind == target["kind"] for c in n.covers}
        target["to_cover"] = [c for c in to_cover if c.casefold() not in covered] or to_cover
        left = [c for c in to_cover if c.casefold() not in covered]
        # Une notion technique n'a pas de définition métier, un scénario peut ne pas exister ici : la moitié suffit.
        return len(left) <= len(to_cover) // 2 if target["kind"] in ("term", "incident") else not left
    if enough := target.get("_enough"):
        return sum(n.kind == target["kind"] for n in notes) >= enough
    if target["subject"] == "application":
        return any(n.kind == "purpose" for n in notes)
    if target["kind"] in ("purpose", "component", "data"):
        from myarchitec.dat.code_reading import block_named

        # `customers-service` désigne bien `petclinic-customers-service`.
        if any(n.kind == target["kind"] and block_named(n.subject, [target["subject"]]) for n in notes):
            return True
    return find_note(notes, target["kind"], names=target["_names"], ref=target["read"][0] if target["read"] and target["kind"] not in ("purpose", "exchange", "component") else "") is not None


def _unwritten(folder: Path) -> list[str]:
    stories = [s for name in story_names(folder) if (s := load_story(folder, name))]
    return sorted({c for s in stories for c in s.missing()}) if stories else list(CHAPTERS)


def _spans(target: dict[str, Any]) -> set[tuple[str, int]]:
    """Les lignes d'une lecture. Deux lectures d'un même passage ne le comptent qu'une fois."""
    lines: set[tuple[str, int]] = set()
    for span in target["read"]:
        try:
            path, start, end = parse_ref(span)
        except ValueError:
            continue
        lines.update((path, i) for i in range(start, end + 1))
    return lines


def _within(targets: Sequence[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    """Les lectures qui tiennent dans le budget. Le choix ne dépend pas de l'avancement : le plan reste le même jusqu'au bout."""
    if limit is None:
        return list(targets)
    # Cas d'usage et vocabulaire ferment le plan, mais remplissent les documents : ils partagent le budget avec le reste.
    late = [t for t in targets if t["kind"] not in _ORDER]
    early = [t for t in targets if t["kind"] in _ORDER]
    queue = [t for i in range(max(len(late), len(early))) for t in (*early[i : i + 1], *late[i : i + 1])]
    kept: set[int] = set()
    seen: set[tuple[str, int]] = set()
    for t in queue:
        new = _spans(t) - seen
        # Une seule lecture ne prend pas plus du tiers d'un petit budget, sauf l'objet de l'application.
        if len(seen) + len(new) <= limit and (t["kind"] == "purpose" or len(new) <= limit // 3):
            kept.add(id(t))
            seen |= new
    return [t for t in targets if id(t) in kept]


def _takeaway_targets(folder: Path, root: Path) -> list[dict[str, Any]]:
    """Une phrase par tableau du DAA déjà généré. Hors budget : la matière est le tableau, pas le code."""
    read, out = source_reader(root), []
    for t in folder_tables(folder):
        spans = []
        for span in t["read"]:
            path, start, end = parse_ref(span)
            if (data := read(path)) is not None and start <= (total := len(data.decode("utf-8", "replace").splitlines())):
                spans.append(f"{path}:{start}-{min(end, total)}")
        if spans:
            out.append({"kind": TAKEAWAY, "subject": t["title"], "read": spans, "to_cover": [t["key"]], "table": {"rows": t["rows"], "excerpt": t["excerpt"]},
                        "_names": [], "_weight": 0})
    return out


def _volume(root: Path, targets: Sequence[dict[str, Any]]) -> dict[str, int]:
    """Lignes distinctes à lire, et jetons que ce code représente (quatre caractères par jeton, à titre indicatif)."""
    lines = {x for t in targets for x in _spans(t)}
    read, size = source_reader(root), 0
    for path in {p for p, _i in lines}:
        text = (read(path) or b"").decode("utf-8", "replace").splitlines()
        size += sum(len(text[i - 1]) + 1 for p, i in lines if p == path and i <= len(text))
    return {"lines": len(lines), "estimated_tokens": size // 4}


def _by_file(targets: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Garde l'ordre d'utilité, et fait suivre une lecture par celles du même fichier : il n'est envoyé qu'une fois au modèle."""
    left, out = list(targets), []
    while left:
        first = left.pop(0)
        out.append(first)
        home = first["read"][0].rpartition(":")[0] if first["read"] else ""
        near = [t for t in left if home and t["read"] and t["read"][0].rpartition(":")[0] == home][:_SAME_FILE]
        out += near
        chosen = {id(t) for t in near}
        left = [t for t in left if id(t) not in chosen]
    return out


def _read_once(targets: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Les passages de plusieurs lectures, réunis quand ils se touchent, avec les sujets que chacun sert."""
    spans: dict[str, list[tuple[int, int, str]]] = {}
    for t in targets:
        for ref in t["read"]:
            try:
                path, start, end = parse_ref(ref)
            except ValueError:
                continue
            spans.setdefault(path, []).append((start, end, t["subject"]))
    out: list[dict[str, Any]] = []
    for path, found in spans.items():
        merged: list[tuple[int, int, list[str]]] = []
        for start, end, subject in sorted(found):
            last = merged[-1] if merged else None
            if last and start <= last[1] + _NEAR and max(end, last[1]) - last[0] < _MAX_SLICE:
                merged[-1] = (last[0], max(end, last[1]), [*last[2], subject])
            else:
                merged.append((start, end, [subject]))
        out += [{"read": f"{path}:{a}-{b}", "for": list(dict.fromkeys(subjects))} for a, b, subjects in merged]
    return out


def _changed_targets(root: Path, stale: Sequence[CodeNote]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Ce qu'il faut relire parce que le code cité a changé, et les lectures dont un fichier a disparu."""
    read = source_reader(root)
    again: list[dict[str, Any]] = []
    gone: list[dict[str, str]] = []
    for n in stale:
        spans = []
        for path, start, end in n.ranges():
            raw = read(path)
            if raw is None:
                continue
            lines = raw.decode("utf-8", "replace").splitlines()
            if not lines:
                continue
            # L'extrait cité retrouve le passage s'il a bougé ; à défaut, les anciennes lignes restent le meilleur point de départ.
            at = next((i for i, line in enumerate(lines, 1) if n.quote in " ".join(line.split())), None)
            first = max(1, at - (end - start) // 2) if at and not start <= at <= end else min(start, len(lines))
            spans.append(whole_span(root, f"{path}:{first}-{min(len(lines), first + end - start)}"))
        if spans:
            again.append({"kind": n.kind, "subject": n.subject, "read": list(dict.fromkeys(spans)), "previous": n.statement,
                          **({"to_cover": list(n.covers)} if n.covers else {}), "done": False})
        else:
            gone.append({"id": n.id, "kind": n.kind, "subject": n.subject})
    return again, gone


def build_reading_plan(source_path: str | Path, output_dir: str | Path | None = None, *, ref: str | None = None, limit: int = 10,
                       cursor: str | None = None, include_done: bool = False, depth: str | None = None,
                       changed_only: bool = False) -> dict[str, Any]:
    """Prochains passages à lire, avancement et exigences d'audit à instruire. ``changed_only`` : seulement ce que le code a rendu caduc."""
    if changed_only and output_dir is None:
        raise AuditError(ErrorCode.INVALID_INPUT, "`changed_only` demande `output_dir`, le dossier des lectures déjà faites.")
    folder = Path(output_dir).expanduser() if output_dir is not None else None
    # Les réglages sont lus dans le dépôt lui-même : la copie de travail ne les contient pas.
    chosen = resolve_depth(depth, folder, lambda: load_project(source_path, ref=ref).config.reading_depth)
    with IsolatedWorkspace(resolve_source(source_path, ref=ref)) as root:
        everything = reading_targets(source_path, root, ref) + (answer_targets(root, folder) if folder else [])
        targets = _within(everything, DEPTH_LINES[chosen])
        targets += _takeaway_targets(folder, root) if folder else []
        notes, stale = current_notes(load_notes(folder), source_reader(root)) if folder else ([], [])
        if folder:
            # Une phrase dont le tableau a changé est à refaire, même si le code qu'elle cite n'a pas bougé.
            fresh = {n.id for n in sort_notes(notes, folder_tables(folder))[0].values()}
            notes = [n for n in notes if n.kind != TAKEAWAY or n.id in fresh]
        for t in targets:
            t["done"] = _done(t, notes)
        again, gone = _changed_targets(root, stale) if changed_only else ([], [])
        claims = claims_to_check(folder, root, source_reader(root)) if folder and not changed_only and all(t["done"] for t in targets) else []
        to_read = _volume(root, again if changed_only else [t for t in targets if not t["done"]])
    kept = {id(t) for t in targets}
    left_out = [t for t in everything if id(t) not in kept]
    todo = _by_file(again if changed_only else [t for t in targets if include_done or not t["done"]])
    page = paginate_items(todo, cursor=cursor, limit=min(max(1, limit), 40))
    kinds = list(dict.fromkeys(t["kind"] for t in targets))
    left = _requirements(folder) if folder else []
    left_to_read = sum(not t["done"] for t in targets)
    unwritten = _unwritten(folder) if folder else []
    if left_to_read:
        step = "Lire ces passages, puis `record_code_notes`. Quand les traitements et les échanges principaux sont compris, écrire le récit : `get_story_brief`."
    elif unwritten:
        step = "Tout est lu. Écrire maintenant le récit de l'application : `get_story_brief`, puis `record_application_story`."
    else:
        step = "Tout est lu et raconté : régénérer les documents."
    if claims:
        step += " Puis les contre-lire : `cross_check`."
    if changed_only:
        step = ("Relire ces passages. `previous` dit ce qui avait été compris : l'enregistrer à nouveau s'il reste juste, le corriger sinon, avec `record_code_notes`. "
                "Puis `get_story_brief` pour les chapitres touchés." if again else "Aucune lecture à refaire : le code cité n'a pas changé.")
        if left_to_read:
            step += f" {left_to_read} passage(s) n'ont jamais été lus : reprendre sans `changed_only`."
    elif left_out:
        step += f" Lecture {DEPTH_FR[chosen]} : {len(left_out)} passage(s) laissé(s) de côté ; le dire dans la réponse, ou reprendre avec `depth=\"full\"`."
    return {
        "next_step": step,
        "budget": {"depth": chosen, "max_lines": DEPTH_LINES[chosen], "left_to_read": to_read, "left_out": len(left_out),
                   "left_out_by_kind": {k: n for k in _ASK if (n := sum(t["kind"] == k for t in left_out))}},
        "coverage": {"explained": sum(t["done"] for t in targets), "total": len(targets),
                     "by_kind": {k: f"{sum(t['done'] for t in targets if t['kind'] == k)}/{sum(t['kind'] == k for t in targets)}" for k in kinds}},
        "next": [{k: v for k, v in t.items() if not k.startswith("_")} for t in page["items"]],
        "read_once": _read_once(page["items"]),
        **({"gone": gone} if changed_only else {}), **({"cross_check": {"how": _CROSS_CHECK, "claims": claims}} if claims else {}),
        "remaining": len(again) if changed_only else left_to_read, "next_cursor": page["next_cursor"],
        "what_to_explain": {k: _ASK[k] for k in kinds if not changed_only or any(t["kind"] == k for t in page["items"])},
        "stale_notes": [{"id": n.id, "kind": n.kind, "subject": n.subject, "evidence": n.evidence} for n in stale[:20]],
        "requirements_without_evidence": {"total": len(left), "first": left[:10]},
    }


def _cited(raw: dict[str, Any], read: Any) -> str:
    """Texte des lignes citées ; vide si une référence est fausse, ce que le contrôle suivant dira mieux."""
    try:
        return "\n".join(text for _ref, _digest, text in passages([str(e) for e in raw.get("evidence") or []], read))
    except ValueError:
        return ""


def block_names(source_path: str | Path, root: Path) -> list[str]:
    return [p["name"] for p in map_root(root, label=source_label(source_path), repositories=repositories_of(source_path))["parts"]]


def record_source_notes(source_path: str | Path, output_dir: str | Path, notes: Sequence[dict[str, Any]], *, reader: str = "",
                        ref: str | None = None, depth: str | None = None) -> dict[str, Any]:
    """Enregistre des lectures contrôlées contre le dépôt, puis rappelle ce qu'il reste à lire."""
    if not 1 <= len(notes) <= 40:
        raise AuditError(ErrorCode.INVALID_INPUT, "`notes` attend de 1 à 40 lectures par appel.")
    local = Path(str(source_path)).expanduser()
    folder = prepare_output_dir(Path(output_dir), local if local.is_dir() else None, create_evidence=False, create_work=False)
    with IsolatedWorkspace(resolve_source(source_path, ref=ref)) as root:
        known = reading_targets(source_path, root, ref) if any(isinstance(n, dict) and n.get("kind") == "usecase" for n in notes) else []
        blocked = {i: why for i, n in enumerate(notes) if isinstance(n, dict) and (why := _checked_covers(n, known))}
        if any(isinstance(n, dict) and n.get("kind") in ("external", "scenario") for n in notes):
            blocks = block_names(source_path, root)
            blocked |= {i: why for i, n in enumerate(notes) if isinstance(n, dict) and n.get("kind") in ("external", "scenario")
                        and (why := unknown_blocks(n, blocks, _cited(n, source_reader(root))))}
        for i, n in enumerate(notes):
            if isinstance(n, dict) and n.get("kind") == "contradiction" and not still_written(str(n.get("preconditions") or ""), list(dossier_texts(folder).values())):
                blocked[i] = "`preconditions` ne se trouve ni dans `dat.md` ni dans `daa.md` : recopier la phrase exacte du dossier"
        result = record_notes(folder, notes, source_reader(root), reader=reader, blocked=blocked,
                              tables={t["key"]: t["print"] for t in folder_tables(folder)})
    refused = {r["index"] for r in result["refused"]}
    record_usage(folder, "reading", model=reader, accepted=len(result["accepted"]), refused=len(result["refused"]), depth=depth,
                 refs=[str(e) for i, n in enumerate(notes) if i not in refused for e in n["evidence"]])
    plan = build_reading_plan(source_path, folder, ref=ref, limit=5)
    return {**result, "coverage": plan["coverage"], "budget": plan["budget"], "next": [{"kind": t["kind"], "subject": t["subject"], "read": t["read"], **({"to_cover": t["to_cover"]} if t.get("to_cover") else {})} for t in plan["next"]]}


def count_terms(root: Path, terms: Sequence[str]) -> dict[str, int]:
    """Nombre de lignes, hors tests, qui contiennent chaque texte (casse ignorée)."""
    counts = dict.fromkeys(terms, 0)
    for path in iter_audit_files(root):
        if is_test_path(path.relative_to(root.resolve()).as_posix()) or path.stat().st_size > _MAX_SCAN:
            continue
        raw = path.read_bytes()
        if b"\0" in raw[:4096]:
            continue
        for line in raw.decode("utf-8", "replace").casefold().splitlines():
            for t in counts:
                counts[t] += t.casefold() in line
    return counts


def whole_span(root: Path, span: str) -> str:
    """Une ligne citée, étendue à sa méthode, ou à son voisinage dans un fichier de configuration."""
    path = span.rpartition(":")[0]
    return _around(root, span) if re.search(r"\.(?:ya?ml|properties|json|xml|toml|html?|tf|conf)$|Dockerfile", path) and "-" not in span.rpartition(":")[2] else _whole(root, span)


def search_code(source_path: str | Path, terms: Sequence[str], *, ref: str | None = None, path_contains: str = "", include_tests: bool = False,
                context: int = 0, limit: int = 40, cursor: str | None = None) -> dict[str, Any]:
    """Cherche des textes exacts (sans expression rationnelle, casse ignorée) dans les fichiers analysés."""
    wanted = [t.strip().casefold() for t in terms if t and t.strip()]
    if not wanted or len(wanted) > 10 or any(len(t) < 2 or len(t) > 120 for t in wanted):
        raise AuditError(ErrorCode.INVALID_INPUT, "`terms` attend de 1 à 10 textes, de 2 à 120 caractères chacun.")
    around, hits, files = max(0, min(context, 5)), [], set()
    with IsolatedWorkspace(resolve_source(source_path, ref=ref)) as root:
        for path in iter_audit_files(root):
            rel = path.relative_to(root.resolve()).as_posix()
            if (path_contains and path_contains.casefold() not in rel.casefold()) or (not include_tests and is_test_path(rel)) or path.stat().st_size > _MAX_SCAN:
                continue
            raw = path.read_bytes()
            if b"\0" in raw[:4096]:
                continue
            lines = raw.decode("utf-8", "replace").splitlines()
            for i, line in enumerate(lines, 1):
                low = line.casefold()
                if any(t in low for t in wanted):
                    files.add(rel)
                    first, last = max(1, i - around), min(len(lines), i + around)
                    hits.append((rel, i, lines[first - 1 : last], first))
    page = paginate_items(hits, cursor=cursor, limit=min(max(1, limit), 100))
    return {"total": page["total"], "files": len(files), "next_cursor": page["next_cursor"],
            "matches": [{"path": rel, "line": i, "text": redact_text("\n".join(x[:240] if not around else f"{first + k}: {x[:240]}" for k, x in enumerate(block))).text}
                        for rel, i, block, first in page["items"]]}


__all__ = ["block_names", "build_reading_plan", "count_terms", "reading_targets", "record_source_notes", "search_code", "source_reader", "whole_span"]
