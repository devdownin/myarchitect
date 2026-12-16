"""Déclencheurs hors HTTP : opérations WCF, jobs Quartz (.NET et Java), services hébergés .NET, JMS et RabbitMQ.

Une application sans contrôleur a aussi des cas d'usage : ils partent d'un message, d'un horaire ou d'un
contrat SOAP. Ce module lit ces points de départ ; rien n'est exécuté ni deviné.
"""

from __future__ import annotations

from collections.abc import Iterator
import os.path
import re
from typing import Any

from tree_sitter import Node

from myarchitec.common.redaction import redact_text

MAX_XML_BYTES = 1_000_000
_XML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_XML_JOB_RE = re.compile(r"<job>(.*?)</job>", re.DOTALL)
_XML_TRIGGER_RE = re.compile(r"<(cron|simple|calendar-interval|daily-time-interval)>(.*?)</\1>", re.DOTALL)
_QUOTED_RE = re.compile(r'"([^"]*)"')
_NAMED_ARG_RE = re.compile(r'\b(\w+)\s*=\s*"([^"]*)"')


def _text(node: Node | None, raw: bytes) -> str:
    return raw[node.start_byte : node.end_byte].decode("utf-8", errors="replace") if node else ""


def _entry(kind: str, symbol: str, rel: str, start: int, end: int, details: dict[str, Any]) -> dict[str, Any]:
    return {"kind": kind, "symbol": symbol, "path": rel, "start_line": start, "end_line": end, "details": details}


# --- C# ---------------------------------------------------------------------------------------------


def cs_attributes(node: Node, raw: bytes) -> str:
    """Les attributs portés par une déclaration, et eux seuls (ni ceux de la voisine, ni un commentaire)."""
    return "\n".join(_text(c, raw) for c in node.children if c.type == "attribute_list")


def cs_base_types(node: Node, raw: bytes) -> list[str]:
    """Les noms simples des types de base : ``Quartz.IJob`` → ``IJob``."""
    bases = next((c for c in node.children if c.type == "base_list"), None)
    if bases is None:
        return []
    return [re.split(r"[<(]", _text(c, raw))[0].split(".")[-1].strip() for c in bases.children if c.is_named]


def _cs_modifiers(node: Node, raw: bytes) -> set[str]:
    return {_text(c, raw) for c in node.children if c.type == "modifier"}


def _cs_methods(node: Node) -> Iterator[Node]:
    body = node.child_by_field_name("body")
    for member in body.children if body else ():
        if member.type == "method_declaration":
            yield member


def extract_csharp_triggers(node: Node, raw: bytes, rel: str, buckets: dict[str, list[dict[str, Any]]]) -> None:
    """Jobs et services hébergés (classe), opérations WCF (interface ``[ServiceContract]``)."""
    name = _text(node.child_by_field_name("name"), raw)
    start, end = node.start_point[0] + 1, node.end_point[0] + 1

    if node.type == "interface_declaration":
        attributes = cs_attributes(node, raw)
        # Un contrat généré par « Ajouter une référence de service » est un service appelé, pas exposé.
        if "ServiceContract" not in attributes or "GeneratedCode" in attributes:
            return
        for method in _cs_methods(node):
            attrs = cs_attributes(method, raw)
            if "OperationContract" not in attrs:
                continue
            args = dict(_NAMED_ARG_RE.findall(attrs))
            details: dict[str, Any] = {
                "contract": name,
                "operation": args.get("Name") or _text(method.child_by_field_name("name"), raw),
                "one_way": bool(re.search(r"IsOneWay\s*=\s*true", attrs)),
            }
            if args.get("UriTemplate"):
                details["uri_template"] = args["UriTemplate"]
            first = method.start_point[0] + 1
            buckets["endpoints"].append(
                _entry(
                    "wcf_operation",
                    f"{name}.{_text(method.child_by_field_name('name'), raw)}",
                    rel,
                    first,
                    method.end_point[0] + 1,
                    details,
                )
            )
        return

    if node.type != "class_declaration" or "abstract" in _cs_modifiers(node, raw):
        return
    bases = cs_base_types(node, raw)
    if any(b in ("IJob", "IInterruptableJob", "IStatefulJob") for b in bases):
        execute = next((m for m in _cs_methods(node) if _text(m.child_by_field_name("name"), raw) == "Execute"), None)
        first, last = (execute.start_point[0] + 1, execute.end_point[0] + 1) if execute else (start, end)
        buckets["scheduled_and_async_jobs"].append(
            _entry("quartz_job", f"{name}.Execute" if execute else name, rel, first, min(last, first + 15), {"class": name})
        )
    elif any(b == "IHostedService" or b.endswith(("BackgroundService", "HostedService")) for b in bases):
        buckets["scheduled_and_async_jobs"].append(
            _entry("dotnet_hosted_service", name, rel, start, min(end, start + 10), {})
        )


# --- Java -------------------------------------------------------------------------------------------


def extract_java_triggers(node: Node, raw: bytes, text: str, rel: str, buckets: dict[str, list[dict[str, Any]]]) -> None:
    """Écouteurs JMS et RabbitMQ, jobs Quartz."""
    if node.type != "class_declaration":
        return
    name = _text(node.child_by_field_name("name"), raw)
    heritage = " ".join(_text(c, raw) for c in node.children if c.type in ("superclass", "super_interfaces"))
    is_jms = "jms" in text and bool(re.search(r"\bMessageListener\b|\bSessionAwareMessageListener\b", heritage))
    is_quartz = "org.quartz" in text and bool(re.search(r"\b(Job|InterruptableJob|QuartzJobBean)\b", heritage))
    body = node.child_by_field_name("body")
    for member in body.children if body else ():
        if member.type != "method_declaration":
            continue
        method = _text(member.child_by_field_name("name"), raw)
        mods = _text(next((c for c in member.children if c.type == "modifiers"), None), raw)
        first, last = member.start_point[0] + 1, member.end_point[0] + 1
        for annotation, kind, keys in (
            ("JmsListener", "jms_listener", ("destination",)),
            ("RabbitListener", "rabbit_listener", ("queues", "value")),
        ):
            m = re.search(rf"@{annotation}\s*\(([^)]*)\)", mods, re.DOTALL)
            if not m:
                continue
            named = re.search(rf"\b(?:{'|'.join(keys)})\s*=\s*([^=]+?)(?=,\s*\w+\s*=|$)", m.group(1), re.DOTALL)
            found = _QUOTED_RE.findall(named.group(1) if named else "")
            details = {"destination": ", ".join(found)} if found else {}
            buckets["messaging_and_events"].append(
                _entry(kind, f"{name}.{method}", rel, first, min(last, first + 5), details)
            )
        if is_jms and method == "onMessage":
            buckets["messaging_and_events"].append(
                _entry("jms_listener", f"{name}.onMessage", rel, first, min(last, first + 5), {})
            )
        if is_quartz and method in ("execute", "executeInternal"):
            buckets["scheduled_and_async_jobs"].append(
                _entry("quartz_job", f"{name}.{method}", rel, first, min(last, first + 15), {"class": name})
            )


# --- Planification Quartz.NET en XML ----------------------------------------------------------------


def parse_quartz_xml(text: str, rel: str) -> list[dict[str, Any]]:
    """Les jobs d'un fichier ``job-scheduling-data`` avec leurs horaires. Les commentaires sont ignorés."""
    if "<job-scheduling-data" not in text:
        return []
    # Les lignes sont gardées : une planification commentée ne compte pas, mais ne décale rien.
    text = _XML_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)

    def tag(block: str, name: str) -> str:
        m = re.search(rf"<{name}>\s*(.*?)\s*</{name}>", block, re.DOTALL)
        return " ".join(m.group(1).split()) if m else ""

    schedules: dict[str, list[str]] = {}
    for m in _XML_TRIGGER_RE.finditer(text):
        block = m.group(2)
        interval, unit = tag(block, "repeat-interval"), tag(block, "repeat-interval-unit")
        when = tag(block, "cron-expression")
        when = f"cron {when}" if when else (f"toutes les {interval} {unit or 'ms'}" if interval else m.group(1))
        schedules.setdefault(tag(block, "job-name"), []).append(when)
    jobs: list[dict[str, Any]] = []
    for m in _XML_JOB_RE.finditer(text):
        block = m.group(1)
        name = tag(block, "name")
        job_class = tag(block, "job-type").split(",")[0].split(".")[-1].strip()
        jobs.append(
            {
                "name": name,
                "class": job_class,
                "description": redact_text(tag(block, "description")).text,
                "schedules": schedules.get(name, []),
                "path": rel,
                "line": text[: m.start()].count("\n") + 1,
            }
        )
    return jobs


def link_quartz_schedules(jobs: list[dict[str, Any]], planned: list[dict[str, Any]]) -> None:
    """Rattache chaque planification XML à sa classe ; sans classe lue, la planification reste une entrée.

    Deux applications peuvent porter la même classe : la plus proche dans l'arborescence l'emporte.
    """
    by_class: dict[str, list[dict[str, Any]]] = {}
    for job in jobs:
        if job["kind"] == "quartz_job":
            by_class.setdefault(str(job["details"].get("class")), []).append(job)
    for plan in planned:
        site = f"{plan['path']}:{plan['line']}"
        candidates = by_class.get(plan["class"], [])
        if not candidates:
            details = {"class": plan["class"], "schedules": plan["schedules"], "scheduled_at": [site]}
            if plan["description"]:
                details["description"] = plan["description"]
            jobs.append(_entry("quartz_job", plan["class"] or plan["name"], plan["path"], plan["line"], plan["line"], details))
            by_class.setdefault(plan["class"], []).append(jobs[-1])
            continue
        shared = [len(os.path.commonpath([plan["path"], c["path"]])) if "/" in plan["path"] else 0 for c in candidates]
        details = candidates[shared.index(max(shared))]["details"]
        details.setdefault("scheduled_at", []).append(site)
        known = details.setdefault("schedules", [])
        known.extend(s for s in plan["schedules"] if s not in known)
        if plan["description"]:
            details.setdefault("description", plan["description"])
