"""Lecture de ``.gitlab-ci.yml`` : tâches réellement lancées, et pour quels événements.

Ce que le dépôt ne montre pas (projet, adresse ou composant inclus, règle à variables) n'est jamais supposé favorable.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import re
from typing import Any

import yaml

PULL, PUSH, TAG, SCHEDULE = "pull_request", "push", "tag", "schedule"
_ALL = frozenset({PULL, PUSH, TAG, SCHEDULE})
_RESERVED = {"default", "include", "stages", "variables", "workflow", "image", "services", "before_script", "after_script", "cache", "spec", "types"}


class _Loader(yaml.SafeLoader):
    """`!reference` est propre à GitLab : la valeur reste marquée comme non lue."""


UNREAD = "<!reference>"
_Loader.add_multi_constructor("!", lambda loader, suffix, node: UNREAD)


@dataclass
class Job:
    name: str
    path: str
    run: str
    events: frozenset[str]
    optional: bool
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class Pipeline:
    jobs: list[Job] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    templates: list[str] = field(default_factory=list)


def _load(text: str) -> dict[str, Any] | None:
    try:
        docs = [d for d in yaml.load_all(text, Loader=_Loader) if isinstance(d, dict)]  # noqa: S506 — dérivé de SafeLoader
    except (yaml.YAMLError, ValueError, RecursionError):
        return None
    return docs[-1] if docs else {}  # un en-tête `spec:` précède la configuration


def _condition(text: str) -> tuple[frozenset[str], bool]:
    """Événements qui satisfont une condition, et si elle a été comprise."""
    t = re.sub(r"\s+", " ", text).strip().strip("()")
    if "&&" in t or "||" in t:
        joined = [_condition(x) for x in re.split(r"&&|\|\|", t)]
        if "||" in t and "&&" not in t and all(ok for _, ok in joined):
            return frozenset().union(*(e for e, _ in joined)), True
        return frozenset(), False
    if m := re.fullmatch(r"""\$CI_PIPELINE_SOURCE == ["'](\w+)["']""", t):
        return {"merge_request_event": frozenset({PULL}), "push": frozenset({PUSH, TAG}), "schedule": frozenset({SCHEDULE})}.get(m[1], frozenset()), True
    if re.fullmatch(r"\$CI_MERGE_REQUEST_I?ID", t):
        return frozenset({PULL}), True
    if t == "$CI_COMMIT_TAG" or re.match(r"\$CI_COMMIT_TAG =~", t):
        return frozenset({TAG}), True
    if t == "$CI_COMMIT_BRANCH":  # une branche poussée est contrôlée avant sa demande de fusion
        return frozenset({PUSH, PULL, SCHEDULE}), True
    if re.match(r"""\$CI_COMMIT_(?:BRANCH|REF_NAME) == (?:\$CI_DEFAULT_BRANCH|["'])""", t):
        return frozenset({PUSH, SCHEDULE}), True
    return frozenset(), False


def _by_rules(rules: Any, manual: str = "on_success") -> tuple[frozenset[str], bool]:
    """Événements où la tâche tourne, et si elle est facultative ou conditionnée par ce qui n'est pas lu."""
    if not isinstance(rules, list):
        return frozenset(), True
    left, events, optional = set(_ALL), set(), False
    for rule in rules:
        if not isinstance(rule, dict):
            return frozenset(events), True
        when = str(rule.get("when", manual))
        found, understood = _condition(str(rule["if"])) if "if" in rule else (_ALL, True)
        if "changes" in rule or "exists" in rule:
            understood = False
        if not understood:
            # Doublons évités : la même demande de fusion a déjà son propre passage.
            if when == "never" and "$CI_OPEN_MERGE_REQUESTS" in str(rule.get("if")):
                continue
            optional = optional or when == "never"
            continue
        if when not in ("never", "manual", "delayed") and rule.get("allow_failure", False) is False:
            events |= found & left
        left -= found
    return frozenset(events), optional


def _by_refs(job: dict[str, Any]) -> tuple[frozenset[str], bool]:
    """Anciens mots-clés `only` et `except`."""
    names = {"merge_requests": {PULL}, "branches": {PUSH, PULL}, "tags": {TAG}, "schedules": {SCHEDULE}, "pushes": {PUSH, PULL}}

    def read(value: Any) -> tuple[set[str], bool]:
        plain = not isinstance(value, dict) or set(value) == {"refs"}
        refs = value.get("refs") or [] if isinstance(value, dict) else value
        refs = [refs] if isinstance(refs, str) else refs if isinstance(refs, list) else []
        return set().union(*(names.get(str(r), {PUSH}) for r in refs)), plain

    events, plain = read(job["only"]) if job.get("only") else ({PUSH, PULL, TAG}, True)
    if job.get("except"):
        without, clear = read(job["except"])
        value = job["except"]
        refs = value.get("refs") or [] if isinstance(value, dict) else [value] if isinstance(value, str) else value or []
        # `except: main` n'écarte que cette branche.
        events -= without if all(str(r) in names for r in refs) else {PUSH}
        plain = plain and clear
    return frozenset(events), not plain


def _script(value: Any) -> list[str]:
    if isinstance(value, list):
        return [line for v in value for line in _script(v)]
    return [str(value)] if value is not None else []


def read_pipeline(read: Callable[[str], str | None], start: str = ".gitlab-ci.yml") -> Pipeline | None:
    """Tâches de la chaîne GitLab. ``read`` rend le texte d'un fichier du dépôt, ou ``None``."""
    if read(start) is None:
        return None
    out = Pipeline()
    merged: dict[str, Any] = {}
    origin: dict[str, str] = {}

    def include(path: str, depth: int = 0) -> None:
        if path in out.paths:
            return
        text = read(path)
        doc = _load(text) if text is not None else None
        if doc is None or depth > 20:
            out.unread.append(path)
            return
        out.paths.append(path)
        items = doc.get("include") or []
        for item in items if isinstance(items, list) else [items]:
            if isinstance(item, str):
                item = {"remote" if "://" in item else "local": item}
            if not isinstance(item, dict):
                out.unread.append(str(item))
            elif "local" in item and not re.search(r"[*$]", str(item["local"])) and "rules" not in item:
                include(str(item["local"]).lstrip("/"), depth + 1)
            elif "template" in item:
                out.templates.append(str(item["template"]))
            else:
                out.unread.append(str(item.get("project") or item.get("remote") or item.get("component") or item.get("local") or "inclusion"))
        for key, value in doc.items():
            # Le fichier qui inclut l'emporte ; une tâche redéfinie se complète clé par clé.
            merged[key] = {**merged[key], **value} if isinstance(value, dict) and isinstance(merged.get(key), dict) else value
            origin[str(key)] = path

    include(start)

    def resolved(name: str, seen: tuple[str, ...] = ()) -> dict[str, Any] | None:
        node = merged.get(name)
        if not isinstance(node, dict) or name in seen:
            return None
        parents = node.get("extends") or []
        base: dict[str, Any] = {}
        for parent in [parents] if isinstance(parents, str) else parents:
            found = resolved(str(parent), (*seen, name))
            if found is None:
                return None
            base.update(found)
        return {**base, **node}

    raw_default = merged.get("default")
    default: dict[str, Any] = raw_default if isinstance(raw_default, dict) else {}
    workflow = merged.get("workflow")
    allowed, vague = _by_rules(workflow["rules"], "always") if isinstance(workflow, dict) and "rules" in workflow else (_ALL, False)
    for key in merged:
        name = str(key)
        if name.startswith(".") or name in _RESERVED or not isinstance(merged[key], dict):
            continue
        job = resolved(name)
        if job is None:
            out.unread.append(f"{name} (extends)")
            continue
        if "script" not in job:
            if "trigger" in job:
                out.unread.append(f"{name} (trigger)")
            continue
        lines = _script(job.get("before_script", default.get("before_script", merged.get("before_script")))) + _script(job["script"]) + _script(job.get("after_script"))
        when = str(job.get("when", "on_success"))
        events, unclear = _by_rules(job["rules"], when) if "rules" in job else _by_refs(job)
        optional = unclear or vague or job.get("allow_failure", False) is not False or "rules" not in job and when in ("manual", "never", "delayed") \
            or any(re.search(r"\|\|\s*(?:true|:|exit 0|echo)\b", x) for x in lines)
        run = "\n".join(x for line in lines for x in line.splitlines() if not x.lstrip().startswith("#"))
        out.jobs.append(Job(name, origin[name], run, events & allowed, optional, job))
    return out


__all__ = ["Job", "Pipeline", "UNREAD", "read_pipeline"]
