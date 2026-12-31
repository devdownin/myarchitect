"""Topologie de déploiement déclarée dans le dépôt : Kubernetes, Kustomize, Helm, Docker Compose et AppHost .NET Aspire.

Lecture seule des manifestes, sans accès à un cluster. Ce que le dépôt déclare est ``DECLARED`` ; une charte Helm,
rendue avec les seules valeurs du dépôt, et les liens déduits d'un nom d'hôte sont ``INFERRED``.
Aucune valeur de secret ou de variable n'est conservée : seuls les noms le sont.
"""

from __future__ import annotations

from collections.abc import Iterator
import copy
from pathlib import Path, PurePosixPath
import re
from typing import Any, Literal

import yaml

from myarchitec.common.environments import ENVIRONMENTS, NOT_OPERATED, environment_of
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.repo_mcp.aspire import read_app_host
from myarchitec.repo_mcp.helm_render import WORKLOADS as WORKLOAD_KINDS
from myarchitec.repo_mcp.helm_render import Release, chart_releases, is_subchart

from .c4_builder import render_c4_mermaid, sanitize_mermaid_id, validate_mermaid_diagram
from .models import (
    C4DiagramSpec,
    C4Element,
    C4Relation,
    FactQualification,
    RuntimeExposure,
    RuntimeFinding,
    RuntimeLink,
    RuntimeTopology,
    RuntimeWorkload,
)

MAX_DIAGRAMS = 3
MAX_NODES = 24
_IMAGE_ROLES = (
    ("database", re.compile(r"postgres|mysql|mariadb|mssql|sqlserver|oracle|mongo|redis|valkey|elasticsearch|opensearch"
                            r"|cassandra|couchdb|influxdb|timescale|cockroach|minio|memcached|clickhouse|azurite|sql-edge|database|-db$", re.I)),
    ("broker", re.compile(r"kafka|rabbitmq|activemq|artemis|nats|pulsar|zookeeper|redpanda|mosquitto|servicebus", re.I)),
    ("platform", re.compile(r"prometheus|grafana|jaeger|zipkin|otel|opentelemetry|loki|tempo|fluent|kibana|logstash|adminer"
                            r"|pgadmin|phpmyadmin|mailhog|mailpit|maildev|nginx|traefik|haproxy|keycloak|vault|consul|seq\b"
                            r"|mailcatcher|busybox|curl|akhq|kafdrop|kafka-ui|portainer", re.I)),
)
_SECRET_NAME_RE = re.compile(r"passw(?:or)?d|pwd$|secret|token|api_?key|private_?key|credential", re.I)
_TEST_PATH_RE = re.compile(r"(?:^|/)(?:src/test|tests?|testdata|e2e|examples?|samples?|node_modules|vendor|\.github)/", re.I)


# Un outil de construction ou une tâche ponctuelle n'est pas un service qui tourne.
ONE_SHOT, TOOLCHAIN = "tâche ponctuelle", "outil de construction"
# Un AppHost sans cible de publication ne fait que lancer l'application sur le poste, comme Docker Compose.
DEV_PLATFORMS = frozenset({"compose", "aspire-local"})
PLATFORMS_FR = {"kubernetes": "Kubernetes", "helm": "Helm, valeurs par défaut", "compose": "Docker Compose", "aspire": ".NET Aspire",
                "aspire-local": ".NET Aspire, poste de développement"}
_TOOLCHAIN_RE = re.compile(r"(?:^|/)(?:maven|gradle|node|golang|rust|sdk|dotnet/sdk|buildpack-deps)(?::|@|$)", re.I)
_ONE_SHOT_NAME_RE = re.compile(r"(?:^|[-_])(?:init|setup|seed|seeder|prefetch|migrate|migration|migrations|probe|bootstrap|download)(?:[-_]|$)|[-_]models?$", re.I)
_ASIDE_ENVS = frozenset({"ci", "test", "demo"})


class _Loader(yaml.SafeLoader):
    """Accepte les étiquettes propres à un outil (``!reset``, ``!vault``) sans les interpréter."""


def _any_tag(loader: yaml.SafeLoader, _suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else None


_Loader.add_multi_constructor("!", _any_tag)


def _documents(text: str) -> Iterator[tuple[int, yaml.Node, Any]]:
    loader = _Loader(text)
    try:
        while loader.check_node():
            node = loader.get_node()
            yield node.start_mark.line + 1, node, loader.construct_document(node)
    finally:
        loader.dispose()


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _role(images: list[str], name: str) -> str:
    # Les deux derniers segments : « mssql/server » ne se reconnaît pas à « server » seul.
    repo = " ".join("/".join(re.sub(r"[@:][^/]*$", "", i).split("/")[-2:]) for i in images) or name
    # Les outils d'abord : « kafka-ui » et « postgres-exporter » ne sont ni un broker ni une base.
    if re.search(r"exporter|kafka-ui|akhq|kafdrop|pgadmin|commander", repo, re.I):
        return "platform"
    # « kafka-sql-explorer » se connecte à Kafka, il n'en est pas un.
    if re.search(r"(?:kafka|rabbitmq|postgres|mysql|redis|mongo)[\w-]*?-?(?:explorer|consumer|producer|gateway|service|api|app|worker)$", repo, re.I):
        return "application"
    return next((role for role, rx in _IMAGE_ROLES if rx.search(repo)), "application")


def _env_names(env: Any) -> dict[str, str]:
    """``{NOM: valeur}`` d'un bloc d'environnement Compose ou Kubernetes ; usage interne, jamais publié."""
    if isinstance(env, dict):
        return {str(k): "" if v is None else str(v) for k, v in env.items()}
    out = {}
    for item in _list(env):
        if isinstance(item, dict) and item.get("name"):
            out[str(item["name"])] = str(item.get("value") or "")
        elif isinstance(item, str):
            k, _, v = item.partition("=")
            out[k.strip()] = v
    return out


def _literal_secrets(env: dict[str, str]) -> list[str]:
    return sorted(k for k, v in env.items() if _SECRET_NAME_RE.search(k) and v and not re.match(r"\$|/|<|\{\{", v)
                  and not k.upper().endswith(("_FILE", "_PATH", "_URL", "_NAME")) and v.lower() not in ("true", "false"))


def _resources(res: Any) -> str | None:
    bits = []
    for key, label in (("requests", "demande"), ("limits", "limite")):
        vals = _dict(_dict(res).get(key))
        if vals:
            bits.append(f"{label} " + ", ".join(f"{k} {v}" for k, v in sorted(vals.items())))
    return " ; ".join(bits) or None


class _Scan:
    def __init__(self, platform: Literal["kubernetes", "helm"] = "kubernetes") -> None:
        self.platform = platform  # d'où viennent les manifestes Kubernetes lus
        self.unjudged: set[int] = set()  # charges décrites, mais dont un environnement précise les valeurs
        self.workloads: list[RuntimeWorkload] = []
        self.exposures: list[RuntimeExposure] = []
        self.limits: list[str] = []
        self.policies: list[str] = []
        self.env: dict[int, dict[str, str]] = {}  # id(charge) -> variables, pour déduire les liens
        self.labels: dict[int, dict[str, str]] = {}
        self.selectors: dict[int, dict[str, str]] = {}
        self.literals: dict[str, list[str]] = {}
        self.privileged: list[tuple[str, str]] = []
        self.no_tls: list[tuple[str, str]] = []
        self.overrides: list[tuple[str, dict[str, str]]] = []  # variables d'un fichier Compose qui complète un service décrit ailleurs
        self.awaited: set[str] = set()  # services Compose dont un autre attend la fin

    # --- Kubernetes ------------------------------------------------------------------------------
    def kubernetes(self, doc: dict[str, Any], rel: str, line: int, env: str | None) -> None:
        kind, meta, spec = str(doc.get("kind") or ""), _dict(doc.get("metadata")), _dict(doc.get("spec"))
        if kind == "List":
            for item in _list(doc.get("items")):
                self.kubernetes(_dict(item), rel, line, env)
            return
        name, ns, ref = str(meta.get("name") or "?"), meta.get("namespace"), f"{rel}:{line}"
        env = env or (ENVIRONMENTS.get(str(ns).lower()) if ns else None)
        if kind in WORKLOAD_KINDS:
            self._workload(kind, name, ns, spec, ref, env)
        elif kind == "Service":
            typ = str(spec.get("type") or "ClusterIP")
            ports = [f"{p.get('port')}→{p.get('targetPort') or p.get('port')}" for p in _list(spec.get("ports")) if isinstance(p, dict)]
            exp = RuntimeExposure(name=name, kind=f"Service {typ}", platform=self.platform, environment=env, namespace=ns, ports=ports,
                                  external=typ in ("NodePort", "LoadBalancer"), evidence=ref)
            self.selectors[id(exp)] = {str(k): str(v) for k, v in _dict(spec.get("selector")).items()}
            self.exposures.append(exp)
        elif kind in ("Ingress", "Route", "HTTPRoute", "IngressRoute", "VirtualService"):
            self._ingress(kind, name, ns, spec, ref, env)
        elif kind == "HorizontalPodAutoscaler":
            target = str(_dict(spec.get("scaleTargetRef")).get("name") or "")
            for w in self.workloads:
                if w.name == target and w.environment == env:
                    w.autoscaling = f"{spec.get('minReplicas') or 1} à {spec.get('maxReplicas')}"
        elif kind in ("NetworkPolicy", "CiliumNetworkPolicy"):
            self.policies.append(ref)
        elif kind == "Secret" and self.platform == "kubernetes":  # celui d'une charte vient de ses valeurs, ou se tire au hasard
            keys = sorted(k for block in ("data", "stringData") for k, v in _dict(doc.get(block)).items()
                          if v and "{{" not in str(v) and _SECRET_NAME_RE.search(str(k)))
            if keys:
                self.literals.setdefault(ref, []).extend(f"{name}.{k}" for k in keys)

    def release(self, release: Release, base: str) -> None:
        """Manifestes d'une charte rendue. Les valeurs de ``values.yaml`` ne se jugent pas si un environnement les précise."""
        own = _Scan("helm")
        for rel, line, doc in sorted(release.rendered.docs, key=lambda d: d[2].get("kind") == "HorizontalPodAutoscaler"):
            own.kubernetes(doc, base + rel, line, release.environment)
        for w in own.workloads:
            # Un espace de noms ne dit pas l'environnement d'une charte : la commande de déploiement peut en choisir un autre.
            w.environment = release.environment
        self.workloads += own.workloads
        self.exposures += own.exposures
        self.policies += own.policies
        self.limits += own.limits
        self.env |= own.env
        self.labels |= own.labels
        self.selectors |= own.selectors
        if not release.judged:
            self.unjudged |= {id(w) for w in own.workloads}
            return
        self.literals |= own.literals
        self.privileged += own.privileged
        self.no_tls += own.no_tls

    def _workload(self, kind: str, name: str, ns: Any, spec: dict[str, Any], ref: str, env: str | None) -> None:
        tpl = _dict(_dict(spec.get("jobTemplate")).get("spec")) if kind == "CronJob" else spec
        pod_tpl = _dict(tpl.get("template"))
        pod = _dict(pod_tpl.get("spec"))
        containers = [c for c in _list(pod.get("containers")) if isinstance(c, dict)]
        images = [str(c["image"]) for c in containers if c.get("image")]
        if not images:
            self.limits.append(f"{ref} : {kind} « {name} » sans image (correctif partiel), non compté.")
            return
        secrets, configs, variables, volumes = set(), set(), {}, []
        for c in containers:
            variables.update(_env_names(c.get("env")))
            for e in _list(c.get("env")):
                src = _dict(_dict(e).get("valueFrom"))
                secrets.add(_dict(src.get("secretKeyRef")).get("name"))
                configs.add(_dict(src.get("configMapKeyRef")).get("name"))
            for e in _list(c.get("envFrom")):
                secrets.add(_dict(_dict(e).get("secretRef")).get("name"))
                configs.add(_dict(_dict(e).get("configMapRef")).get("name"))
            if _dict(c.get("securityContext")).get("privileged"):
                self.privileged.append((name, ref))
        for v in _list(pod.get("volumes")):
            v = _dict(v)
            sources = [v, *(_dict(s) for s in _list(_dict(v.get("projected")).get("sources")))]
            for s in sources:
                secrets.add(_dict(s.get("secret")).get("secretName") or _dict(s.get("secret")).get("name"))
                configs.add(_dict(s.get("configMap")).get("name"))
            if v.get("persistentVolumeClaim"):
                volumes.append(f"PVC {_dict(v['persistentVolumeClaim']).get('claimName')}")
            if v.get("hostPath"):
                volumes.append("hostPath")
        volumes += [f"PVC {_dict(_dict(t).get('metadata')).get('name')}" for t in _list(spec.get("volumeClaimTemplates"))]
        first = containers[0]
        w = RuntimeWorkload(
            name=name, kind=kind, platform=self.platform, environment=env, namespace=ns, role=_role(images, name), images=images,
            replicas=spec.get("replicas") if isinstance(spec.get("replicas"), int) else None,
            schedule=str(spec["schedule"]) if spec.get("schedule") else None,
            ports=[str(p.get("containerPort")) for c in containers for p in _list(c.get("ports")) if isinstance(p, dict)],
            probes=[lbl for key, lbl in (("livenessProbe", "vivacité"), ("readinessProbe", "disponibilité"),
                                         ("startupProbe", "démarrage")) if first.get(key)],
            resources=_resources(first.get("resources")), secrets=sorted(str(s) for s in secrets if s),
            configs=sorted(str(s) for s in configs if s), service_account=pod.get("serviceAccountName") or None,
            volumes=volumes, qualification=FactQualification.DECLARED if self.platform == "kubernetes" else FactQualification.INFERRED, evidence=ref)
        self.workloads.append(w)
        self.env[id(w)] = variables
        self.labels[id(w)] = {str(k): str(v) for k, v in _dict(_dict(pod_tpl.get("metadata")).get("labels")).items()}
        if lit := _literal_secrets(variables):
            self.literals.setdefault(ref, []).extend(f"{name}.{k}" for k in lit)

    def _ingress(self, kind: str, name: str, ns: Any, spec: dict[str, Any], ref: str, env: str | None) -> None:
        hosts = [str(h) for h in [spec.get("host"), *_list(spec.get("hostnames")), *_list(spec.get("hosts")),
                                  *(_dict(r).get("host") for r in _list(spec.get("rules")))] if h]
        backends = re.findall(r"'(?:serviceName|name)': '([\w.-]+)'", str(spec.get("rules")) + str(spec.get("defaultBackend"))
                              + str({"to": spec.get("to")}) + str(spec.get("routes")))
        tls = bool(spec.get("tls"))
        self.exposures.append(RuntimeExposure(name=name, kind=kind, platform=self.platform, environment=env, namespace=ns,
                                              hosts=list(dict.fromkeys(hosts)), tls=tls, external=True,
                                              targets=list(dict.fromkeys(backends)), evidence=ref))
        if not tls and kind in ("Ingress", "Route", "IngressRoute"):
            self.no_tls.append((name, ref))

    # --- Compose ---------------------------------------------------------------------------------
    def compose(self, doc: dict[str, Any], node: yaml.Node, rel: str) -> None:
        env = environment_of(rel)
        lines: dict[str, int] = {}
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                if k.value == "services" and isinstance(v, yaml.MappingNode):
                    lines = {str(sk.value): sk.start_mark.line + 1 for sk, _sv in v.value}
        services = _dict(doc.get("services"))
        for svc in services.values():
            waits = _dict(_dict(svc).get("depends_on"))
            self.awaited |= {str(d) for d, how in waits.items() if _dict(how).get("condition") == "service_completed_successfully"}
        for name, svc in services.items():
            svc, ref = _dict(svc), f"{rel}:{lines.get(str(name), 1)}"
            image, build = svc.get("image"), svc.get("build")
            if build in ("null", "~"):  # `build: !reset null` retire la construction du fichier de base
                build = None
            if not image and not build:
                self.overrides.append((str(name), _env_names(svc.get("environment"))))
                continue  # fragment de surcharge : le service est décrit dans le fichier de base
            images = [str(image)] if image else [f"construite depuis {_dict(build).get('context') or '.' if isinstance(build, dict) else build}"]
            deploy = _dict(svc.get("deploy"))
            published = []
            for p in _list(svc.get("ports")):
                published.append(f"{p.get('published') or '?'}→{p.get('target')}" if isinstance(p, dict)
                                 else str(p).replace(":", "→"))
            variables = _env_names(svc.get("environment"))
            stays = bool(published or svc.get("healthcheck") or str(svc.get("restart") or "no") not in ("no", "False"))
            kind = ("service" if stays else TOOLCHAIN if image and _TOOLCHAIN_RE.search(str(image))
                    else ONE_SHOT if _ONE_SHOT_NAME_RE.search(str(name)) else "service")
            w = RuntimeWorkload(
                name=str(name), kind=kind, platform="compose", environment=env, role=_role([str(image)] if image else [], str(name)),
                images=images, replicas=deploy.get("replicas") if isinstance(deploy.get("replicas"), int) else None,
                ports=published, probes=["santé"] if svc.get("healthcheck") else [], resources=_resources(deploy.get("resources")),
                secrets=[str(_dict(s).get("source") or s) for s in _list(svc.get("secrets"))],
                volumes=[str(_dict(v).get("source") or v).split(":")[0] for v in _list(svc.get("volumes"))],
                depends_on=[RuntimeLink(target=str(d), reason="depends_on", qualification=FactQualification.DECLARED)
                            for d in (svc.get("depends_on") or [])],
                qualification=FactQualification.DECLARED, evidence=ref)
            self.workloads.append(w)
            self.env[id(w)] = variables

    # --- .NET Aspire -----------------------------------------------------------------------------
    def aspire(self, host: dict[str, Any]) -> None:
        """Ressources d'un AppHost. Une image que l'AppHost ne nomme pas est celle du paquet Aspire : elle n'est pas devinée."""
        targets = [h["target"] for h in host["hosting"] if not h["optional"]]
        platform: Literal["aspire", "aspire-local"] = "aspire" if targets else "aspire-local"
        rows = {n: r for n, r in host["resources"].items() if r["kind"] not in ("external",) and not r["optional"] and not r.get("server")}
        label = {n: r["application"] or n for n, r in rows.items()}
        kinds = {"project": "projet", "database": "conteneur", "broker": "conteneur", "gateway": "passerelle", "identity": "conteneur", "container": "conteneur"}
        roles = {"database": "database", "broker": "broker", "identity": "platform"}
        for n, r in rows.items():
            named = [k for k, x in host["resources"].items() if x.get("server") == n and not x["optional"]]
            needs = [RuntimeLink(target=label[t], reason=x["key"] or "WithReference", qualification=FactQualification.DECLARED) for x in host["links"]
                     if x["source"] == n and not x["optional"] and (t := host["resources"][x["target"]].get("server") or x["target"]) in rows]
            image = f"{r['image']}:{r['tag']}" if r.get("image") and r.get("tag") else r.get("image")
            self.workloads.append(RuntimeWorkload(
                name=label[n], kind=kinds[r["kind"]], platform=platform, namespace=targets[0] if targets else None, role=roles.get(r["kind"], "application"),  # type: ignore[arg-type]
                images=[image] if image else [f"{r['engine']}, image fixée par le paquet Aspire" if r.get("engine") else "construite depuis le projet"],
                volumes=[f"base {x}" for x in named], depends_on=list({x.target: x for x in needs}.values()),
                qualification=FactQualification.DECLARED, evidence=f"{host['path']}:{r.get('image_line') or r['line']}"))
            if r["external"]:
                self.exposures.append(RuntimeExposure(name=label[n], kind="Point d'accès HTTP externe", platform=platform, namespace=targets[0] if targets else None,
                                                      external=True, targets=[label[n]], evidence=f"{host['path']}:{r['line']}"))
        optional = [n for n, r in host["resources"].items() if r["optional"]]
        where = f"cible de publication déclarée : {', '.join(targets)}" if targets else "aucune cible de publication déclarée, il ne décrit que le poste de développement"
        self.limits.append(f"AppHost .NET Aspire (`{host['path']}`) : {where}. Les réplicas, les sondes et les ressources se règlent ailleurs et ne sont pas lus.")
        if optional:
            self.limits.append(f"Ressources de l'AppHost créées sous condition, hors du schéma : {', '.join(optional)}.")

    # --- Helm ------------------------------------------------------------------------------------
    def helm(self, chart: dict[str, Any], values: dict[str, Any], env: str | None, ref: str) -> None:
        name = str(chart.get("name") or "?")
        blocks = [(name, values)] if _chart_image(values) else [
            (str(k), v) for k, v in values.items() if isinstance(v, dict) and _chart_image(v) and v.get("enabled") is not False]
        # Une image d'attente ou de test (curl, busybox) n'est pas une charge.
        blocks = [(k, v) for k, v in blocks if not re.search(r"curl|busybox", str(_chart_image(v)))]
        if len(blocks) == 1 and _role([str(_chart_image(blocks[0][1]))], blocks[0][0]) == "application":
            blocks = [(name, blocks[0][1])]
        for label, v in blocks:
            img = _chart_image(v)
            if isinstance(img, dict):
                repo = "/".join(str(x) for x in (img.get("registry"), img.get("repository") or img.get("name")) if x)
                tag = img.get("tag") or (chart.get("appVersion") if label == name else None)
                image = f"{repo}:{tag}" if tag else repo
            else:
                image = str(img)
            if not image.strip(":"):
                continue
            scaling = _dict(v.get("autoscaling"))
            count = v.get("replicaCount", v.get("replicas"))
            svc, ing = _dict(v.get("service")), _dict(v.get("ingress"))
            w = RuntimeWorkload(
                name=label, kind="charte Helm", platform="helm", environment=env, role=_role([image], label), images=[image],
                replicas=count if isinstance(count, int) else None,
                autoscaling=f"{scaling.get('minReplicas')} à {scaling.get('maxReplicas')}" if scaling.get("enabled") else None,
                ports=[str(svc["port"])] if svc.get("port") else [], resources=_resources(v.get("resources")),
                probes=[lbl for key, lbl in (("livenessProbe", "vivacité"), ("readinessProbe", "disponibilité")) if v.get(key)],
                qualification=FactQualification.INFERRED, evidence=ref)
            self.workloads.append(w)
            self.env[id(w)] = _env_names(v.get("env") or v.get("environment"))
            if ing.get("enabled"):
                hosts = [str(_dict(h).get("host") or h) for h in _list(ing.get("hosts"))] or [str(h) for h in [ing.get("host")] if h]
                self.exposures.append(RuntimeExposure(name=label, kind="Ingress", platform="helm", environment=env, hosts=hosts,
                                                      tls=bool(ing.get("tls")), external=True, targets=[label], evidence=ref))
            elif svc.get("type") in ("NodePort", "LoadBalancer"):
                self.exposures.append(RuntimeExposure(name=label, kind=f"Service {svc['type']}", platform="helm", environment=env,
                                                      external=True, targets=[label], evidence=ref))


def _chart_image(values: dict[str, Any]) -> Any:
    """Image d'un bloc de valeurs. Un registre ou un préfixe commun à plusieurs services n'en est pas une."""
    img = values.get("image") or values.get("containerImage")
    return img if not isinstance(img, dict) or img.get("repository") or img.get("name") else None


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def _load_one(path: Path) -> dict[str, Any]:
    try:
        return _dict(next((d for _l, _n, d in _documents(path.read_text(encoding="utf-8-sig", errors="replace")) if d), None))
    except (yaml.YAMLError, OSError):
        return {}


def _apply_overlay(scan: _Scan, k: dict[str, Any], rel_dir: str, bases: set[str]) -> None:
    """Copie les charges de base dans l'environnement de la surcouche, avec ses images, réplicas et namespace."""
    env = environment_of(f"{rel_dir}/x") or PurePosixPath(rel_dir).name
    images = {str(_dict(i).get("name")): _dict(i) for i in _list(k.get("images"))}
    replicas = {str(_dict(r).get("name")): _dict(r).get("count") for r in _list(k.get("replicas"))}
    for w in [w for w in scan.workloads if PurePosixPath(w.evidence.rsplit(":", 1)[0]).parent.as_posix() in bases]:
        new = []
        for img in w.images:
            repo = re.sub(r":[^/:]*$", "", img)
            o = images.get(repo)
            new.append(f"{o.get('newName') or repo}:{o['newTag']}" if o and o.get("newTag") else img)
        clone = w.model_copy(deep=True, update={
            "environment": env, "namespace": k.get("namespace") or w.namespace, "images": new,
            "replicas": replicas[w.name] if isinstance(replicas.get(w.name), int) else w.replicas})
        scan.workloads.append(clone)
        for store in (scan.env, scan.labels):
            store[id(clone)] = store.get(id(w), {})


def _links(scan: _Scan) -> None:
    """Relie services et charges ; un nom d'hôte cité dans une variable ou un secret vaut lien ``INFERRED``."""
    groups: dict[tuple[str, str | None], list[RuntimeWorkload]] = {}
    for w in scan.workloads:
        groups.setdefault((w.platform, w.environment), []).append(w)
    for (platform, env), members in groups.items():
        hosts: dict[str, str] = {w.name: w.name for w in members}
        for e in scan.exposures:
            if (e.platform, e.environment) != (platform, env):
                continue
            sel = scan.selectors.get(id(e))
            if sel:
                e.targets = [w.name for w in members if sel.items() <= scan.labels.get(id(w), {}).items()]
                for t in e.targets[:1]:
                    hosts[e.name] = t
        services = {e.name: e.targets for e in scan.exposures if e.kind.startswith("Service ") and e.environment == env}
        for e in scan.exposures:
            if e.environment == env and not e.kind.startswith("Service "):
                e.targets = list(dict.fromkeys(t for s in e.targets for t in (services.get(s) or [s])))
        for w in members:
            known = {link.target for link in w.depends_on} | {w.name}
            for var, value in scan.env.get(id(w), {}).items():
                for host in re.findall(r"(?<![\w.-])([a-z][a-z0-9-]*)(?=[:./]|$)", value):
                    target = hosts.get(host)
                    if target and target not in known and ("/" in value or ":" in value or re.search(r"HOST|SERVER|URL|URI|ADDR|SERVICE", var, re.I)):
                        known.add(target)
                        w.depends_on.append(RuntimeLink(target=target, reason=f"variable {var}", qualification=FactQualification.INFERRED))
            for secret in w.secrets:
                target = hosts.get(secret)
                if target and target not in known:
                    known.add(target)
                    w.depends_on.append(RuntimeLink(target=target, reason=f"secret {secret}", qualification=FactQualification.INFERRED))


def _near(w: RuntimeWorkload) -> tuple[int, int, str]:
    """Le fichier le plus proche de la racine, puis le nom le plus court : `hub.yml` avant `hub.gpu.yml`."""
    rel = w.evidence.rsplit(":", 1)[0]
    return rel.count("/"), len(rel), rel


def _findings(scan: _Scan) -> list[RuntimeFinding]:
    """Constats d'exploitation. Compose, d'ordinaire un poste de développement, n'est pas jugé."""
    out: list[RuntimeFinding] = []
    ops = [w for w in scan.workloads if w.platform not in DEV_PLATFORMS and w.environment not in NOT_OPERATED and id(w) not in scan.unjudged]
    k8s = [w for w in ops if w.platform != "aspire" and w.kind != "charte Helm" and w.kind not in ("Job", "CronJob")]
    apps = [w for w in k8s if w.role == "application"]

    def add(severity: str, title: str, items: list[tuple[str, str]], advice: str) -> None:
        if items:
            names = list(dict.fromkeys(n for n, _r in items))
            out.append(RuntimeFinding(finding_id=f"DEP-{len(out) + 1:02d}", severity=severity, title=title,
                                      detail=", ".join(names[:8]) + (f" et {len(names) - 8} autre(s)" if len(names) > 8 else ""),
                                      advice=advice, evidence=list(dict.fromkeys(r for _n, r in items))[:8]))

    add("high", "Secret écrit en clair dans un manifeste",
        [(n, ref) for ref, names in scan.literals.items() for n in names], "Sortir la valeur du dépôt et la renouveler.")
    add("high", "Conteneur privilégié", scan.privileged, "Retirer `privileged` ou justifier l'exception.")
    add("medium", "Exposition HTTP sans TLS déclaré", scan.no_tls, "Déclarer `tls`, ou préciser où TLS est terminé.")
    add("medium", "Image sans version fixe", [(w.name, w.evidence) for w in ops for i in w.images
                                              if re.search(r":latest$", i) or w.platform != "aspire" and ":" not in i.rsplit("/", 1)[-1] and "@" not in i],
        "Fixer une version ou une empreinte.")
    add("medium", "Une seule instance déclarée", [(w.name, w.evidence) for w in apps if w.replicas in (None, 1) and not w.autoscaling
                                                  and w.kind != "DaemonSet"], "Confirmer que l'arrêt pendant une mise à jour est accepté.")
    add("medium", "Pas de sonde de disponibilité", [(w.name, w.evidence) for w in apps if "disponibilité" not in w.probes],
        "Ajouter `readinessProbe`, sinon le trafic arrive avant que l'application soit prête.")
    add("low", "Pas de limite de ressources", [(w.name, w.evidence) for w in apps if "limite" not in (w.resources or "")],
        "Déclarer `resources.limits`.")
    return out


def _diagrams(topo: RuntimeTopology) -> list[C4DiagramSpec]:
    rank = {"kubernetes": 0, "helm": 1, "aspire": 2, "compose": 3, "aspire-local": 4}
    env_rank = {"prod": 0, "preprod": 1, "staging": 1, None: 2}
    groups: dict[tuple[str, str | None], list[RuntimeWorkload]] = {}
    for w in topo.workloads:
        groups.setdefault((w.platform, w.environment), []).append(w)
    if any(platform not in DEV_PLATFORMS for platform, _env in groups):
        groups = {g: ws for g, ws in groups.items() if g[0] not in DEV_PLATFORMS}  # le poste de développement est résumé en texte
    if len(groups) > 1:
        aside = {g for g in groups if g[0] == "compose" and g[1] in _ASIDE_ENVS}
        if len(aside) < len(groups):
            groups = {g: ws for g, ws in groups.items() if g not in aside}
            if aside:
                topo.limits.append(f"Fichiers Compose laissés hors des schémas : {', '.join(sorted(str(e) for _p, e in aside))}.")
    order = sorted(groups, key=lambda g: (rank[g[0]], env_rank.get(g[1], 3), g[1] or ""))
    out: list[C4DiagramSpec] = []
    for platform, env in order[:MAX_DIAGRAMS]:
        running = groups[(platform, env)]
        if platform == "compose":
            # Le fichier le plus proche de la racine décrit le service ; les autres le complètent.
            running = sorted(running, key=_near, reverse=True)
            running = [w for w in running if w.kind == "service"] or running
        members = sorted({w.name: w for w in running}.values(),
                         key=lambda w: ("application", "database", "broker", "platform").index(w.role))[:MAX_NODES]
        if platform == "compose":
            members.sort(key=_near)  # la pile principale d'abord
        stacks = {w.evidence.rsplit(":", 1)[0] for w in members}
        used: set[str] = set()
        ids = {w.name: sanitize_mermaid_id(w.name, used) for w in members}
        els, rels = [], []
        for e in [e for e in topo.exposures if (e.platform, e.environment) == (platform, env) and e.external][:8]:
            eid = sanitize_mermaid_id(f"exp_{e.name}", used)
            els.append(C4Element(id=eid, name=", ".join(e.hosts[:2]) or e.name, kind="external_system", technology=e.kind,
                                 boundary="Exposition", status="DECLARED" if platform != "helm" else "INFERRED"))
            rels += [C4Relation(source_id=eid, target_id=ids[t], label="Route vers", protocol="TLS" if e.tls else None,
                                status="DECLARED") for t in e.targets if t in ids]
        kinds = {"database": "database", "broker": "broker"}
        for w in members:
            image = re.sub(r"\$\{\w+:?-([^{}]*)\}", r"\1", w.images[0]).rsplit("/", 1)[-1]
            if platform.startswith("aspire") and ":" not in image:
                image = {"passerelle": "YARP", "projet": "projet .NET"}.get(w.kind, image.split(",")[0])
            count = f" ×{w.replicas}" if w.replicas and w.replicas > 1 else f" ×{w.autoscaling}" if w.autoscaling else ""
            els.append(C4Element(id=ids[w.name], name=f"{w.name}{count}", kind=kinds.get(w.role, "container"), technology=image,  # type: ignore[arg-type]
                                 boundary=w.evidence.rsplit(":", 1)[0] if platform == "compose" and len(stacks) > 1 else w.namespace or PLATFORMS_FR[platform].split(",")[0],
                                 status="DECLARED" if w.qualification == FactQualification.DECLARED else "INFERRED",
                                 evidence_refs=[w.evidence]))
            rels += [C4Relation(source_id=ids[w.name], target_id=ids[d.target], label="Utilise", status=d.qualification.value)  # type: ignore[arg-type]
                     for d in w.depends_on if d.target in ids]
        label = PLATFORMS_FR[platform]
        if env and platform == "helm":
            label = "Helm"
        spec = C4DiagramSpec(level="deployment", title=f"Déploiement — {label}" + (f" ({env})" if env else ""), elements=els, relations=rels)
        spec.mermaid_code = render_c4_mermaid(spec)
        spec.syntax_errors = validate_mermaid_diagram(spec.mermaid_code)
        spec.syntax_valid = not spec.syntax_errors
        out.append(spec)
    if len(order) > MAX_DIAGRAMS:
        topo.limits.append(f"{len(order) - MAX_DIAGRAMS} autre(s) cible(s) de déploiement sans diagramme ; leurs charges sont dans `dat-knowledge.json`.")
    return out


def build_runtime_topology(root: Path) -> tuple[RuntimeTopology | None, list[C4DiagramSpec]]:
    """Topologie déclarée sous ``root`` ; ``(None, [])`` si le dépôt n'a aucun manifeste de déploiement."""
    root = root.resolve()
    scan = _Scan()
    files = {f.relative_to(root).as_posix(): f for f in iter_audit_files(root) if f.suffix.lower() in (".yml", ".yaml")}
    files = {rel: f for rel, f in files.items() if not _TEST_PATH_RE.search(rel)}
    charts = {PurePosixPath(rel).parent.as_posix() for rel in files if PurePosixPath(rel).name == "Chart.yaml"}
    kustom = {PurePosixPath(rel).parent.as_posix(): f for rel, f in files.items()
              if PurePosixPath(rel).name.lower() in ("kustomization.yaml", "kustomization.yml")}
    late: list[tuple[dict[str, Any], str, int, str | None]] = []
    for rel, f in files.items():
        p = PurePosixPath(rel)
        if any(rel.startswith(f"{c}/") if c != "." else p.parts[0] in ("templates", "charts") for c in charts):
            continue
        text = f.read_text(encoding="utf-8-sig", errors="replace")
        is_compose = bool(re.match(r"^(?:docker-)?compose|.*docker-compose", p.name, re.I)) or (
            re.search(r"^services:\s*$", text, re.M) is not None and re.search(r"^\s{2,8}image:\s", text, re.M) is not None
            and "apiVersion:" not in text and "jobs:" not in text)
        is_k8s = re.search(r"^apiVersion:", text, re.M) is not None and re.search(r"^kind:", text, re.M) is not None
        if not is_compose and not is_k8s:
            continue
        try:
            for line, node, doc in _documents(text):
                if not isinstance(doc, dict):
                    continue
                if is_compose:
                    scan.compose(doc, node, rel)
                elif doc.get("kind") == "HorizontalPodAutoscaler":
                    late.append((doc, rel, line, environment_of(rel)))  # après la charge qu'il pilote
                else:
                    scan.kubernetes(doc, rel, line, environment_of(rel))
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            scan.limits.append(f"{rel}{f':{mark.line + 1}' if mark else ''} : YAML illisible, sans doute un gabarit.")
    for doc, rel, line, env in late:
        scan.kubernetes(doc, rel, line, env)
    unrendered: list[str] = []
    absent: list[str] = []
    rendered: list[str] = []
    for c in sorted(charts):
        if is_subchart(c, charts):
            continue
        base = "" if c == "." else f"{c}/"
        chart = _load_one(files[f"{base}Chart.yaml"])
        name = str(chart.get("name") or c)
        releases = chart_releases(root / c)
        missing = list(dict.fromkeys(x for r in releases for x in r.rendered.absent))
        absent += [f"{x} ({name})" for x in missing]
        lost = {base + f: why for r in releases for f, why in r.rendered.unread.items()}
        imageless = any(not re.search(r"'image': '", str(d)) for r in releases for _f, _l, d in r.workloads())
        if any(r.workloads() for r in releases) and not imageless:
            for r in releases:
                scan.release(r, base)
            if lost:
                scan.limits.append(f"Charte {name}, gabarit(s) non rendu(s) : " + " ; ".join(f"{f} ({why})" for f, why in sorted(lost.items())[:5]) + ".")
            used = [r.values for r in releases if r.values]
            rendered.append(f"{name} ({', '.join(used) or 'sans valeurs'})")
            continue
        # Aucune charge rendue : une charte sans gabarit, ou dont les gabarits viennent d'une dépendance. Restent ses valeurs.
        if (root / c / "templates").is_dir() and not lost and not imageless and not missing:
            continue
        values = _load_one(files[f"{base}{releases[0].values}"]) if f"{base}{releases[0].values}" in files else {}
        for r in releases:
            if f"{base}{r.values}" in files:
                scan.helm(chart, _merge(values, _load_one(files[base + r.values])) if r.environment else values, r.environment, f"{base}{r.values}:1")
        unrendered.append(name)
    if rendered:
        scan.limits.append(f"Charte(s) Helm rendue(s) avec les seules valeurs du dépôt : {', '.join(rendered)}. "
                           "Une valeur donnée au déploiement (`--set`, chaîne de livraison) n'est pas connue.")
    if unrendered:
        scan.limits.append(f"Charte(s) Helm non rendue(s) : {', '.join(unrendered)}. Seules leurs valeurs sont lues ; "
                           "une charge décrite uniquement par un gabarit manque.")
    if absent:
        scan.limits.append(f"Charte(s) dont dépend le déploiement, absentes du dépôt et non lues : {', '.join(absent)}.")
    for rel_dir, f in sorted(kustom.items()):
        k = _load_one(f)
        refs = {(Path(root) / rel_dir / str(r)).resolve() for r in [*_list(k.get("resources")), *_list(k.get("bases"))] if "://" not in str(r)}
        bases = {r.relative_to(root.resolve()).as_posix() for r in refs if r.is_dir() and r.is_relative_to(root.resolve())}
        if bases:
            _apply_overlay(scan, k, rel_dir, bases)
            if k.get("patches") or k.get("patchesStrategicMerge") or k.get("patchesJson6902"):
                scan.limits.append(f"{rel_dir} : correctifs Kustomize non appliqués (images, réplicas et namespace lus).")
    # L'AppHost décrit le poste, et la cible quand il en nomme une : un manifeste écrit pour l'exploitation passe avant lui.
    if host := read_app_host(root):
        scan.aspire(host)
    if not scan.workloads and not scan.exposures and not charts:
        return None, []
    for name, variables in scan.overrides:
        for w in scan.workloads:
            if w.platform == "compose" and w.name == name:
                scan.env[id(w)] = {**variables, **scan.env.get(id(w), {})}
    for w in scan.workloads:
        if w.platform == "compose" and w.name in scan.awaited:
            w.kind = ONE_SHOT
    _links(scan)
    topo = RuntimeTopology(workloads=scan.workloads, exposures=scan.exposures, findings=_findings(scan),
                           network_policies=scan.policies, unrendered_charts=unrendered, limits=list(dict.fromkeys(scan.limits)))
    return topo, _diagrams(topo)
