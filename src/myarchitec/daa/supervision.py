"""Recommandations de supervision applicative, déduites de ce que fait le code et de ce qui n'y a pas été lu.

Le chapitre « Supervision applicative » du DAA dit d'abord ce qui existe, avec ses preuves. Ce module propose le reste :
que mettre en place, quels KPI suivre, quoi surveiller, quelles métriques métier ajouter. Trois règles :

- une recommandation n'apparaît que si le code la justifie (une base, un topic, une route d'écriture) ;
- aucun seuil chiffré n'est inventé : la condition d'alerte se lit par rapport à l'objectif de service ou à l'habitude ;
- rien n'est présenté comme existant : l'état actuel de chaque indicateur est donné à côté.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import re
from typing import Any

from myarchitec.repo_mcp.csharp_events import CONSUMER_KIND

_RELATIONAL = re.compile(r"PostgreSQL|MySQL|MariaDB|SQL Server|Oracle|H2|DB2|HSQL|Derby", re.I)
_CONSUMER = re.compile(r"listen|consum|subscri", re.I)
_WRITES = {"POST": "created", "PUT": "updated", "PATCH": "updated", "DELETE": "deleted"}
# Un dernier segment de route qui nomme une action, pas une ressource.
_VERBS = {"new": "created", "create": "created", "add": "created", "edit": "updated", "update": "updated", "delete": "deleted", "remove": "deleted"}
_SAID = {"created": "Combien de `{x}` sont créés, et combien de tentatives échouent ?", "updated": "Combien de `{x}` sont modifiés, et combien de tentatives échouent ?",
         "deleted": "Combien de `{x}` sont supprimés, et ce volume est-il habituel ?",
         "requests": "Combien de demandes `{x}` aboutissent, sont refusées, échouent ?"}
_GENERIC_METHOD = re.compile(r"(?:handle|consume|on|listen|receive|process|execute|run)(?:Message|Event|Async|Internal)*$", re.I)
_PARAM = re.compile(r"^[{:<*]")
_ONESELF = ("me", "self", "current")
_MAX_BUSINESS_KPIS = 4

_EXPOSE = {
    "spring": "Ajouter `spring-boot-starter-actuator` et `micrometer-registry-prometheus`, puis ouvrir `health` et `prometheus` dans `management.endpoints.web.exposure.include`.",
    "quarkus": "Ajouter l'extension `quarkus-micrometer-registry-prometheus` : les métriques sont servies sur `/q/metrics`.",
    "micronaut": "Ajouter `micronaut-micrometer-registry-prometheus` et `micronaut-management`.",
    "java": "Ajouter Micrometer et un registre d'export, ou l'agent OpenTelemetry Java, qui ne demande aucun changement de code.",
    "dotnet": "Ajouter `OpenTelemetry.Extensions.Hosting`, les instrumentations ASP.NET Core et Runtime, et un export OTLP ou Prometheus.",
    "python": "Ajouter `prometheus_client`, ou l'instrumentation OpenTelemetry du framework web, et un point de collecte.",
    "node": "Ajouter `prom-client` avec `collectDefaultMetrics()` et une route `/metrics`.",
    "go": "Ajouter `client_golang` et servir `promhttp.Handler()` sur `/metrics`.",
}
_HEALTH = {
    "spring": "Actuator sert `/actuator/health` ; activer `management.endpoint.health.probes.enabled` sépare vivacité et disponibilité.",
    "quarkus": "Ajouter `quarkus-smallrye-health` : `/q/health/live` et `/q/health/ready`.",
    "micronaut": "Ajouter `micronaut-management` : `/health/liveness` et `/health/readiness`.",
    "dotnet": "`AddHealthChecks()` avec un contrôle de la base, puis `MapHealthChecks(\"/health\")`.",
}
_LOGS = {
    "spring": "Spring Boot 3.4 et plus : `logging.structured.format.console=ecs`. Avant : `logstash-logback-encoder`.",
    "quarkus": "Ajouter l'extension `quarkus-logging-json`.",
    "dotnet": "`AddJsonConsole()` dans la configuration des journaux.",
    "python": "`structlog` ou `python-json-logger`.",
    "node": "`pino`, qui écrit en JSON par défaut.",
    "go": "`slog.NewJSONHandler` de la bibliothèque standard.",
}
_TRACES = {
    "spring": "Spring Boot 4 : `spring-boot-starter-opentelemetry`. Spring Boot 3 : `micrometer-tracing-bridge-otel` et `opentelemetry-exporter-otlp`.",
    "quarkus": "Ajouter l'extension `quarkus-opentelemetry`.",
    "dotnet": "`AddOpenTelemetry().WithTracing(...)` avec les instrumentations ASP.NET Core et HttpClient.",
    "node": "`@opentelemetry/sdk-node` et `@opentelemetry/auto-instrumentations-node`.",
}
_OTHER_HEALTH = "Une route de vivacité, qui ne teste que le processus, et une de disponibilité, qui teste la base et les dépendances indispensables."
_OTHER_LOGS = "Écrire une ligne JSON par événement, avec niveau, composant et identifiant de corrélation."
_OTHER_TRACES = "SDK OpenTelemetry du langage, avec propagation de l'en-tête `traceparent` d'un appel à l'autre."


def _how(table: dict[str, str], apps: Sequence[dict[str, Any]], other: str = "") -> str:
    """L'exemple de chaque pile concernée, sans répétition."""
    return " ".join(dict.fromkeys(table.get(a["stack"], other) or other for a in apps)).strip()


def apps_of(evidence: str, apps: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Les applications qui embarquent le module d'une preuve ``chemin:ligne``."""
    path = evidence.rpartition(":")[0] or evidence
    modules = sorted({m for a in apps for m in a["modules"]}, key=len, reverse=True)
    module = next((m for m in modules if not m or path.startswith(m + "/")), None)
    return [a for a in apps if module in a["modules"]]


def _slug(text: str) -> str:
    """`RabbitMQEventBus` → `rabbit.mq.event.bus` ; la minuscule isolée d'`eShop` reste attachée au mot."""
    return re.sub(r"[^a-z0-9]+", ".", re.sub(r"(?<=[A-Za-z0-9][a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", ".", text).lower()).strip(".")


def _treatment(name: str) -> str:
    """Ce que fait un traitement, d'après sa classe : `OrderListener.onMessage` → `Order`, `sendReport` garde son nom."""
    owner, _, method = name.split("(")[0].strip().rpartition(".")
    said = owner if owner and _GENERIC_METHOD.match(method) else method
    return re.sub(r"(?:Integration|Domain)?(?:Event|Message|Command)?(?:Handler|Consumer|Listener)$|(?:Hosted|Background)Service$", "", said) or said


def _names_action(parts: Sequence[str], method: str) -> bool:
    """Le dernier segment est une action s'il suit une collection (`orders/cancel`) ou un élément (`orders/{id}/cancel`)."""
    if len(parts) < 2 or _PARAM.match(parts[-1]) or parts[-1].lower().endswith("s") or parts[-1].lower() in _ONESELF:
        return False
    if _PARAM.match(parts[-2]):
        return method == "POST" and len(parts) > 2
    return parts[-2].lower().endswith("s")


def _business(k: dict[str, Any], apps: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Une métrique par écriture ou traitement que rien ne mesure, nommée d'après la route ou la classe."""
    metered = {e["path"] for m in k["metrics"]["custom"] for e in m["evidence"]}
    events = {m["evidence"] for m in k["interfaces"]["messages"] if m["kind"] == CONSUMER_KIND}
    modules = {n["id"] for n in k["components"]["nodes"]} if k["components"]["level"] == "module" else set()
    out: dict[str, dict[str, Any]] = {}

    def add(name: str, kind: str, question: str, component: str, evidence: str) -> None:
        owners = apps_of(evidence, apps)
        # Le nom de l'application sépare deux services qui écrivent la même ressource.
        # Un projet hors de la supervision lue (application mobile) garde son propre nom.
        folder = next((p for p in evidence.split("/") if p in modules), "") if not owners else ""
        prefix = _slug(owners[0]["name"] if len(owners) == 1 else folder or k["project_name"])
        full = f"{prefix}.{name}"
        out.setdefault(full, {"name": full, "type": kind, "question": question, "component": component, "evidence": evidence,
                              "apps": [a["name"] for a in owners]})

    for e in k["interfaces"]["endpoints"]:
        path = e["evidence"].rpartition(":")[0]
        if e["method"] not in _WRITES or path in metered:
            continue
        parts = [p for p in e["route"].split("?")[0].split("/") if p and not re.fullmatch(r"api|v\d+", p, re.I)]
        last = parts[-1] if parts else ""
        named = [p for p in parts if not _PARAM.match(p)]
        action = _VERBS.get(last.lower()) or _WRITES[e["method"]]
        if last.lower() in _VERBS:
            named = named[:-1]
        elif e["method"] in ("POST", "PUT", "PATCH") and _names_action(parts, e["method"]):
            # /orders/{id}/cancel ou /orders/cancel : la route nomme l'action.
            resource = next((p for p in reversed(parts[:-1]) if not _PARAM.match(p)), e["domain"])
            add(f"{_slug(resource)}.{_slug(last)}", "compteur", f"Combien de fois l'action `{last}` aboutit-elle, est-elle refusée, échoue-t-elle ?",
                e["handler"] or e["route"], e["evidence"])
            continue
        resource = named[-1] if named else e["domain"]
        if e["method"] == "POST" and last.lower() not in _VERBS and not e["entities"] and not resource.lower().endswith("s"):
            action = "requests"  # /chatclient, /login : rien ne dit qu'une ressource est créée
        if _slug(resource):
            add(f"{_slug(resource)}.{action}", "compteur", _SAID[action].format(x=resource), e["handler"] or e["route"], e["evidence"])
    for u in k["metrics"]["unmetered"]:
        if u["covered_by"]:
            continue
        short = _slug(_treatment(u["name"]))
        if u["nature"] == "accès au cache":
            add(f"{short}.duree", "minuteur", "Le cache répond-il, et en combien de temps ?", u["name"], u["evidence"])
        elif u["nature"] == "message" and u["evidence"] in events:
            add("evenements.traites", "minuteur", "Combien d'événements sont traités, rejetés, et en combien de temps ? Une étiquette `evenement` les distingue.", u["name"], u["evidence"])
        elif u["nature"] == "appel sortant":
            add(f"{short}.appels", "minuteur", "Le système appelé répond-il, et en combien de temps ?", u["name"], u["evidence"])
        elif u["nature"] == "message":
            add(f"{short}.messages", "minuteur", "Combien de messages sont traités, rejetés, et en combien de temps ?", u["name"], u["evidence"])
        else:
            add(f"{short}.execution", "minuteur", "Le traitement a-t-il tourné, combien de temps, et combien d'éléments a-t-il traités ?", u["name"], u["evidence"])
    return list(out.values())


def _indicators(k: dict[str, Any], apps: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ce qu'il faut suivre, selon ce que l'application fait vraiment."""
    i = k["interfaces"]
    metrics = {(p["set"], a): p["metrics"].split(",")[0].strip() for p in k["metrics"]["packages"] if not p["disabled"] for a in p["apps"]}
    out: list[dict[str, Any]] = []

    def owners(evidences: Sequence[str]) -> list[dict[str, Any]]:
        names = {a["name"] for e in evidences for a in apps_of(e, apps)}
        return [a for a in apps if a["name"] in names]

    def add(key: str, subject: str, concerned: Sequence[dict[str, Any]], sets: Sequence[str], indicator: Callable[[str], str], fallback: str, alert: str, first_look: str) -> None:
        if not concerned:
            return
        names = {a["name"]: next((metrics[s, a["name"]] for s in sets if (s, a["name"]) in metrics), None) for a in concerned}
        ready = [a["name"] for a in concerned if names[a["name"]] and a["exposure"]["status"] == "oui"]
        kept = [a["name"] for a in concerned if names[a["name"]] and a["name"] not in ready]
        missing = [n for n, metric in names.items() if not metric]
        parts = [(ready, "collecté"), (kept, "mesuré, collecte non lue"), (missing, "**à créer**")]
        said = [(n, text) for n, text in parts if n]
        known = list(dict.fromkeys(m for m in names.values() if m))
        out.append({"key": key, "subject": subject, "indicator": " ; ".join(indicator(m) for m in known) or fallback, "apps": [a["name"] for a in concerned],
                    "status": said[0][1] if len(said) == 1 else " ; ".join(f"{text} ({len(n)})" for n, text in said), "alert": alert, "first_look": first_look})

    healthy = [a for a in apps if a["observability"]["health"]]
    if i["endpoints"] or healthy or i["messages"] or i["jobs"]:
        out.append({"key": "availability", "subject": "Disponibilité", "indicator": "contrôle de santé, interrogé de l'extérieur", "apps": [a["name"] for a in apps],
                    "status": "route de santé lue" if len(healthy) == len(apps) else "**à créer**" if not healthy else f"route de santé lue ({len(healthy)}) ; **à créer** ({len(apps) - len(healthy)})",
                    "alert": "plusieurs échecs de suite", "first_look": "dernier déploiement, puis base et dépendances"})
    http = owners([e["evidence"] for e in i["endpoints"]])
    http_sets = ("HTTP entrant", "HTTP", "Django")
    add("http_errors", "Erreurs HTTP", http, http_sets, lambda m: f"part des réponses 5xx de `{m}`", "part des réponses 5xx, par route",
        "la part dépasse l'objectif de service", "journaux d'erreur de la route touchée")
    add("http_latency", "Temps de réponse", http, http_sets, lambda m: f"95e centile de `{m}`, par route", "95e centile de la durée, par route",
        "le 95e centile dépasse l'objectif de service", "attente de connexion à la base, puis appels sortants")
    bases = [d for d in i["datastores"] if _RELATIONAL.search(d["name"])]
    # Un simple script de déploiement cite la base sans l'utiliser : seule une application lue compte.
    pooled = [a for a in apps if "Pool de connexions" in a.get("set_names", [])]
    base_apps = pooled or (owners([f"{f}:1" for d in bases for f in d["evidence_files"] if not re.search(r"(?:^|/)(?:k8s|charts|deploy|docker)/|compose", f)]) if bases else [])
    add("db_pool", "Connexions à la base", base_apps, ("Pool de connexions", "Django"),
        lambda m: "`hikaricp.connections.pending` et `hikaricp.connections.active`" if m.startswith(("jdbc", "hikari")) else f"`{m}`",
        "connexions actives et en attente", "des demandes restent en attente de connexion", "requêtes lentes, transactions longues")
    consumers = [m for m in i["messages"] if _CONSUMER.search(f"{m['kind']} {m['component'] or ''}")]
    add("consumer_lag", "Retard de consommation", owners([m["evidence"] for m in consumers]), ("Kafka", "RabbitMQ", "JMS"),
        lambda m: "`kafka.consumer.fetch.manager.records.lag`" if m.startswith("kafka") else f"`{m}`", "messages en attente, par file ou topic",
        "le retard augmente sans redescendre", "erreurs du consommateur, message rejoué en boucle")
    add("jobs", "Traitements planifiés", owners([j["evidence"] for j in i["jobs"]]), ("Tâches planifiées", "Spring Batch"), lambda m: f"`{m}`",
        "date du dernier succès et durée", "aucun succès depuis plus d'une période", "journal du dernier passage")
    add("outbound", "Appels sortants", owners([f"{o['path']}:{o['line']}" for o in i["outbound"]]), ("HTTP sortant", "Clients Feign", "HTTP", "Resilience4j"),
        lambda m: f"erreurs et durée de `{m}`", "erreurs et durée, par système appelé", "les erreurs ou la durée s'écartent de l'habitude", "état du système appelé, délais d'attente")
    runtime = [a for a in apps if a["stack"]]
    add("runtime", "Mémoire et processeur", runtime, ("JVM", "JVM et système", "Processus et .NET", "Moteur .NET", "Processus et Python", "Processus et Node.js", "Processus et Go", "MicroProfile"),
        lambda m: f"`{m}` et processeur", "mémoire et processeur du processus", "la mémoire reste haute après nettoyage", "volume traité, puis fuite depuis le dernier déploiement")
    add("log_errors", "Erreurs dans les journaux", runtime, ("Journaux",), lambda m: f"`{m}` au niveau `error`", "nombre d'erreurs par composant",
        "le nombre s'écarte de l'habitude", "première erreur de la série")
    return out


def _kpis(k: dict[str, Any], apps: Sequence[dict[str, Any]], business: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ce que le métier et le responsable de service regardent sur la durée. Un indicateur alerte ; un KPI se compare à un objectif."""
    i = k["interfaces"]
    metrics = {(p["set"], a): p["metrics"].split(",")[0].strip() for p in k["metrics"]["packages"] if not p["disabled"] for a in p["apps"]}
    http = next((metrics[s, a["name"]] for s in ("HTTP entrant", "HTTP", "Django") for a in apps if (s, a["name"]) in metrics), None)
    said = f"`{http}`" if http else "métrique HTTP à créer"
    out: list[dict[str, Any]] = []

    def add(kpi: str, family: str, formula: str, source: str, period: str, owner: str) -> None:
        out.append({"kpi": kpi, "family": family, "formula": formula, "source": source, "period": period, "owner": owner})

    # Le métier d'abord : créations, puis actions nommées, puis le reste.
    ranked = sorted((b for b in business if b["type"] == "compteur"), key=lambda b: (not b["name"].endswith(".created"), b["name"].endswith((".updated", ".deleted", ".requests"))))
    # Une métrique que l'équipe a écrite dit déjà ce qui compte pour elle.
    known = [m for m in k["metrics"]["custom"] if m["name_resolved"] and m["type"] in ("compteur", "minuteur", "observation")][:_MAX_BUSINESS_KPIS]
    for m in known:
        add(f"Activité `{m['name']}`", "Métier", "nombre d'opérations, comparé à la même période passée", f"`{m['name']}`, déjà dans le code (`{m['evidence'][0]['path']}:{m['evidence'][0]['line']}`)",
            "jour, semaine", "Responsable métier")
    for b in ranked[:_MAX_BUSINESS_KPIS - len(known)]:
        resource, action = b["name"].split(".")[-2:]
        what = {"created": f"`{resource}` créés", "updated": f"`{resource}` modifiés", "deleted": f"`{resource}` supprimés", "requests": f"Demandes `{resource}` abouties"}.get(
            action, f"`{resource}` : action `{action}` aboutie")
        add(what, "Métier", "nombre de `resultat=succes`, comparé à la même période passée", f"`{b['name']}`, à créer", "jour, semaine", "Responsable métier")
    if ranked:
        add("Taux de réussite des opérations métier", "Métier", "`resultat=succes` / total, par opération", "métriques métier ci-dessous, à créer", "jour", "Responsable métier")
    if i["endpoints"]:
        add("Disponibilité vue de l'utilisateur", "Service", "requêtes sans erreur 5xx / requêtes totales", said, "mois", "Responsable applicatif")
        add("Part des réponses rapides", "Service", "requêtes sous la durée visée / requêtes totales", said + (", histogrammes à activer" if http and not all(a["observability"]["histograms"] for a in apps) else ""),
            "semaine", "Responsable applicatif")
    if any(_CONSUMER.search(f"{m['kind']} {m['component'] or ''}") for m in i["messages"]):
        add("Fraîcheur du traitement des messages", "Service", "part des messages traités dans le délai visé, de la publication à la fin du traitement", "minuteur à créer dans le consommateur", "jour", "Responsable applicatif")
    if i["jobs"]:
        add("Ponctualité des traitements planifiés", "Service", "passages réussis dans leur créneau / passages prévus", "date du dernier succès, à créer", "semaine", "Exploitation")
    if out:
        add("Temps de rétablissement", "Exploitation", "durée entre la détection et le retour à la normale, médiane des incidents", "outil d'incidents, hors du code", "trimestre", "Exploitation")
    return out


def _actions(k: dict[str, Any], apps: Sequence[dict[str, Any]], business: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Les manques lus, dans l'ordre où les combler : collecter, sonder, comprendre, alerter."""
    m, i = k["metrics"], k["interfaces"]
    platform = m["platform"]
    out: list[dict[str, Any]] = []

    def add(action: str, why: str, concerned: Sequence[dict[str, Any]], how: str, evidence: str | None = None) -> None:
        if concerned:
            out.append({"action": action, "why": why, "apps": [a["name"] for a in concerned], "how": how, "evidence": evidence})

    def at(concerned: Sequence[dict[str, Any]]) -> str | None:
        return next((a["exposure"]["evidence"][0] for a in concerned if a["exposure"]["evidence"]), None)

    bare = [a for a in apps if not a["sets"] and not a["custom"]]
    add("Produire et exposer des métriques", "Aucune métrique n'a été lue, ni du code ni d'une librairie.", bare, _how(_EXPOSE, bare, "SDK OpenTelemetry du langage, avec un export OTLP."))
    closed = [a for a in apps if a not in bare and a["exposure"]["status"] == "non"]
    spring = [a for a in closed if a["stack"] == "spring"]
    others = [a for a in closed if a["stack"] != "spring"]
    add("Collecter les métriques déjà produites", "Elles existent, mais aucun export n'a été lu : elles se perdent à chaque redémarrage.", spring,
        "Ajouter `micrometer-registry-prometheus`, ouvrir `prometheus` dans `management.endpoints.web.exposure.include`, puis déclarer la cible dans Prometheus.", at(spring))
    add("Collecter les métriques déjà produites", "Elles existent, mais aucun point de collecte n'a été lu.", others, _how(_EXPOSE, others, "Un endpoint de collecte ou un export OTLP."), at(others))
    unsure = [a for a in apps if a["exposure"]["status"] in ("à vérifier", "partiel")]
    add("Vérifier que la collecte fonctionne", "Le dépôt ne permet pas de le lire : la configuration est ailleurs, ou partielle.", unsure,
        "Interroger l'endpoint de métriques en production, et vérifier la cible dans l'outil de collecte.", at(unsure))
    wide = [a for a in apps if a["observability"]["open_endpoints"]]
    add("Restreindre les endpoints d'administration", "Tous les endpoints Actuator sont ouverts, y compris ceux qui montrent la configuration ou la mémoire.", wide,
        "Remplacer `*` par `health,info,prometheus`, et servir l'administration sur un port interne (`management.server.port`).", wide[0]["observability"]["open_endpoints"] if wide else None)
    sick = [a for a in apps if not a["observability"]["health"]]
    dev = [a for a in sick if a["observability"].get("health_development")]
    add("Servir le contrôle de santé hors développement", "La route de santé existe, mais seulement sous `IsDevelopment()` : la production n'en a aucune.", dev,
        "Sortir `MapHealthChecks` de la condition, sur un port interne ou derrière une autorisation.", dev[0]["observability"]["health_development"] if dev else None)
    sick = [a for a in sick if a not in dev]
    add("Ajouter un contrôle de santé", "Aucune route de santé n'a été lue : une panne partielle ne se verrait que par les utilisateurs.", sick, _how(_HEALTH, sick, _OTHER_HEALTH))
    if platform["workloads"] and not platform["probes"]:
        add("Déclarer les sondes Kubernetes", "Des déploiements sont décrits sans sonde : un conteneur bloqué continue de recevoir des requêtes.", apps,
            "`readinessProbe` sur la disponibilité, `livenessProbe` sur la vivacité seule, sans y tester la base.", platform["workloads"][0])
    served = {a["name"] for e in i["endpoints"] for a in apps_of(e["evidence"], apps)}
    flat = [a for a in apps if a["stack"] == "spring" and a["name"] in served and a["sets"] and not a["observability"]["histograms"]]
    add("Activer les histogrammes de durée", "Sans eux, le temps de réponse n'est connu qu'en moyenne et en maximum, pas au 95e centile.", flat,
        "`management.metrics.distribution.percentiles-histogram.http.server.requests=true`.")
    if len(apps) > 1 or i["outbound"] or i["messages"] or k["service_links"]:
        # Un serveur de configuration ou d'annuaire n'est pas sur le chemin d'une requête métier.
        sites = [*(e["evidence"] for e in i["endpoints"]), *(x["evidence"] for x in i["messages"]), *(f"{o['path']}:{o['line']}" for o in i["outbound"])]
        on_path = {a["name"] for e in sites for a in apps_of(e, apps)}
        blind = [a for a in apps if a["name"] in on_path and not a["observability"]["traces"]]
        add("Suivre une requête d'un système à l'autre", "L'application échange avec d'autres systèmes, et aucune trace distribuée n'a été lue.", blind, _how(_TRACES, blind, _OTHER_TRACES))
    plain = [a for a in apps if not a["observability"]["logs"]]
    add("Structurer les journaux", "Aucun format structuré n'a été lu : chercher par requête ou par composant demande d'analyser du texte.", plain, _how(_LOGS, plain, _OTHER_LOGS))
    if business:
        names = {n for b in business for n in b["apps"]}
        add("Mesurer l'activité métier", f"Il manque une mesure propre à {len(business)} opération(s) métier. Une métrique technique compte des appels ; elle ne dit pas si l'opération a abouti.",
            [a for a in apps if a["name"] in names] or list(apps), "Voir « métriques métier à ajouter » : commencer par les deux ou trois que le métier regarderait chaque matin.")
    lacking = [name for name, key in (("aucune règle d'alerte", "alerts"), ("aucun tableau de bord", "dashboards")) if not platform[key]]
    if lacking:
        add("Versionner alertes et tableaux de bord", f"Le dépôt ne contient {' et '.join(lacking)}, mais il peut en exister ailleurs.", apps,
            "Garder les règles à côté du code. Chaque alerte cite un destinataire et la procédure du DEX.")
    for n, a in enumerate(out, 1):
        a["id"] = f"SUP-{n:02d}"
    return out


def _summary(k: dict[str, Any], apps: Sequence[dict[str, Any]], actions: Sequence[dict[str, Any]], business: Sequence[dict[str, Any]]) -> str:
    """Deux ou trois phrases : ce que l'exploitation verrait aujourd'hui, et par où commencer."""
    collected = [a for a in apps if a["exposure"]["status"] == "oui"]
    if len(collected) == len(apps):
        now = "Les métriques techniques sont collectées."
    elif any(a["sets"] or a["custom"] for a in apps):
        now = "Des métriques sont produites, mais leur collecte n'a pas été lue" + (" partout." if collected else ".")
        if all(a["exposure"]["status"] in ("non", "sans objet") for a in apps):
            now += " En l'état, leur historique ne serait pas disponible après un incident."
    else:
        now = "Rien, dans le dépôt, ne permet de voir de l'extérieur si l'application fonctionne."
    custom = k["metrics"]["summary"]["custom"]
    trade = " Aucune de ces métriques ne parle du métier : une panne qui laisse l'application debout ne se verrait pas." if business and not custom and any(a["sets"] for a in apps) else ""
    first = f" Commencer par {actions[0]['id']}" + (f" et {actions[1]['id']}" if len(actions) > 1 else "") + "." if actions else ""
    return now + trade + first


def supervision_advice(k: dict[str, Any]) -> dict[str, Any]:
    """Les recommandations de supervision du DAA ; ``origin`` rappelle que ce ne sont pas des constats."""
    apps = k["metrics"]["applications"]
    if not apps:
        return {"origin": "recommendation", "summary": "", "actions": [], "kpis": [], "indicators": [], "business": []}
    business = _business(k, apps)
    actions = _actions(k, apps, business)
    return {"origin": "recommendation", "summary": _summary(k, apps, actions, business), "actions": actions, "kpis": _kpis(k, apps, business),
            "indicators": _indicators(k, apps), "business": business}


__all__ = ["apps_of", "supervision_advice"]
