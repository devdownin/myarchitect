"""Messages RabbitMQ entre applications : qui publie, quelle file les reçoit, qui la lit.

Un nom de file, d'échange ou de clé est une chaîne, une constante du dépôt ou une propriété de configuration. Celui qui
ne se résout pas est ignoré : un lien n'est donné que si les deux bouts sont lus.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
import re
from typing import Any

import yaml

from .service_links import _sources

_CODE = {".java", ".kt", ".cs", ".py", ".ts", ".tsx", ".js", ".go"}
_USES_RE = re.compile(r"rabbit|amqp|\bpika\b", re.I)
_CONST_RE = re.compile(r"\b(\w+)\s*(?::\s*[\w.]+\s*)?:?=\s*[\"'`]([^\"'`\n]+)[\"'`]\s*[;,\n)]")
_VALUE_RE = re.compile(r"@Value\(\s*\"([^\"]+)\"\s*\)\s*(?:(?:private|protected|public|final|static|lateinit|va[lr])\s+)*(?:String\s+)?(\w+)")
_PLACEHOLDER_RE = re.compile(r"[$#]\{([\w.-]+)(?::([^}]*))?\}")
_CALL_RE = re.compile(r"(?:\.|@)(convertAndSend|convertSendAndReceive|basicPublish|BasicPublish(?:Async)?|basic_publish|sendToQueue|publish|Publish(?:WithContext)?|"
                      r"RabbitListener|setQueueNames|basicConsume|BasicConsume(?:Async)?|basic_consume|consume|Consume|"
                      r"queueBind|QueueBind(?:Async)?|queue_bind|bindQueue)\s*\(")
_BEAN_RE = re.compile(r"\b(\w+)\s*\([^)]*\)\s*\{\s*return\s+(?:new\s+(Queue|\w*Exchange)|(Queue|Exchange)Builder\s*\.\s*\w+)\s*\(\s*([^,)]+)")
_BIND_RE = re.compile(r"\.bind\(\s*(\w+)[^)]*\)+\s*\.to\(\s*(\w+)(?:\(\))?\s*\)(?:\s*\.with\(\s*([^)]+)\))?")
_NAMED_RE = re.compile(r"^(\w+)\s*[:=]\s*(?!=)(.*)$", re.S)
_PUBLISH = {"basicpublish", "basicpublishasync", "basic_publish", "publish", "publishwithcontext"}
_CONSUME = {"basicconsume", "basicconsumeasync", "basic_consume", "consume"}
_BIND = {"queuebind", "queuebindasync", "queue_bind", "bindqueue"}


def _arguments(text: str, start: int) -> list[str]:
    """Arguments d'un appel dont la parenthèse vient de s'ouvrir."""
    out, depth, quote, last = [], 0, "", start
    for i in range(start, min(len(text), start + 2000)):
        c = text[i]
        if quote:
            quote = "" if c == quote and text[i - 1] != "\\" else quote
        elif c in "\"'`":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                return [a.strip() for a in [*out, text[last:i]] if a.strip()]
            depth -= 1
        elif c == "," and depth == 0:
            out.append(text[last:i])
            last = i + 1
    return []


def _flat(data: Any, prefix: str = "") -> dict[str, str]:
    if isinstance(data, dict):
        return {k: v for key, below in data.items() for k, v in _flat(below, f"{prefix}{key}.").items()}
    return {prefix[:-1]: str(data)} if isinstance(data, (str, int)) else {}


class _Names:
    """Chaînes d'une application : constantes, champs ``@Value`` et propriétés."""

    def __init__(self, files: Sequence[tuple[str, str]]) -> None:
        self.settings: dict[str, str] = {}
        self.fields: dict[str, dict[str, set[str]]] = {}
        for rel, text in files:
            suffix = Path(rel).suffix.lower()
            if suffix == ".properties":
                self.settings.update((m[1], m[2].strip()) for m in re.finditer(r"^\s*([\w.-]+)\s*[=:]\s*(.+)$", text, re.M))
            elif suffix in (".yml", ".yaml") and Path(rel).name.lower().startswith(("application", "bootstrap")):
                try:
                    for doc in yaml.safe_load_all(text):
                        self.settings.update(_flat(doc))
                except yaml.YAMLError:
                    pass
            elif suffix in _CODE:
                here = self.fields.setdefault(rel, {})
                for name, value in [(m[1], m[2]) for m in _CONST_RE.finditer(text)] + [(m[2], m[1]) for m in _VALUE_RE.finditer(text)]:
                    here.setdefault(name, set()).add(value)

    def _expand(self, text: str, depth: int = 0) -> str | None:
        if depth > 4:
            return None
        for m in _PLACEHOLDER_RE.finditer(text):
            value = self.settings.get(m[1], m[2])
            if value is None or (value := self._expand(value, depth + 1)) is None:
                return None
            text = text.replace(m[0], value)
        return None if re.search(r"[${}]", text) else text

    def read(self, raw: str, rel: str) -> str | None:
        raw = raw.strip()
        if m := re.fullmatch(r"[\"'`]([^\"'`]*)[\"'`]", raw):
            return self._expand(m[1])
        if not re.fullmatch(r"[\w.]+", raw):
            return None
        name = raw.rpartition(".")[2]
        # Le fichier d'abord ; ailleurs dans le dépôt, un nom qui a plusieurs valeurs ne dit rien.
        values = self.fields.get(rel, {}).get(name) or {v for f in self.fields.values() for v in f.get(name, ())}
        return self._expand(next(iter(values))) if len(values) == 1 else None


def _parameters(args: Sequence[str], order: Sequence[str]) -> dict[str, str]:
    """Arguments par nom, qu'ils soient nommés (C#, Python) ou dans l'ordre."""
    out, place = {}, 0
    for a in args:
        if (m := _NAMED_RE.match(a)) and not a.startswith(("\"", "'")):
            out[m[1].replace("_", "").lower()] = m[2].strip()
        else:
            if place < len(order):
                out[order[place]] = a
            place += 1
    return out


def _listener_queues(body: str) -> tuple[list[str], list[tuple[str, str, str]]]:
    """Files d'un ``@RabbitListener`` et ses liaisons ``(file, échange, clé)``, en expressions."""
    part = r"(?:(?:value|name)\s*=\s*)?([\"'][^\"']+[\"']|[\w.]+)"
    declared = re.findall(r"@Queue\(\s*" + part, body)
    exchanges, keys = re.findall(r"@Exchange\(\s*" + part, body), re.findall(r"\bkey\s*=\s*\{?\s*([\"'][^\"']*[\"']|[\w.]+)", body)
    plain = re.search(r"\bqueues\s*=\s*(\{[^}]*\}|[\"'][^\"']+[\"']|[\w.]+)", body)
    queues = re.findall(r"[\"'][^\"']+[\"']|[\w.]+", plain[1]) if plain else []
    bound = [(declared[0], exchanges[0], k) for k in keys or [""]] if len(declared) == len(exchanges) == 1 else []
    return [*declared, *queues], bound


def _routes(pattern: str | None, key: str | None) -> bool:
    """La clé d'un message passe-t-elle par une liaison ? Une clé illisible ne dément pas l'échange commun."""
    if not pattern or key is None:
        return True
    rx = "".join({"*": r"[^.]+", "#": r".*", ".": r"\."}.get(p, re.escape(p)) for p in re.split(r"([*#.])", pattern))
    return re.fullmatch(rx, key) is not None or re.fullmatch(rx.replace(r"\..*", r"(?:\..*)?"), key) is not None


def extract_rabbit_links(folders: Mapping[str, Sequence[Path]], extra_excludes: Sequence[str] = (),
                         prefixes: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """``[{source, target, queue, sends, receives}]`` ; ``prefixes`` replace les chemins cités sous la racine commune."""
    sent: list[tuple[str, str | None, str | None, str]] = []  # application, échange, clé, preuve
    read: dict[str, dict[str, list[str]]] = {}  # file -> application -> preuves
    bound: set[tuple[str, str, str | None]] = set()  # file, échange, clé
    for app, found in folders.items():
        for folder in found:
            files = [(rel, text) for rel, _name, text in _sources(folder, extra_excludes)]
            users = [(rel, text) for rel, text in files if Path(rel).suffix.lower() in _CODE and _USES_RE.search(text)]
            if not users:
                continue
            names = _Names(files)
            before = (prefixes or {}).get(app, "")
            for rel, text in users:
                value = lambda raw, rel=rel: names.read(raw, rel) if raw else None  # noqa: E731
                beans = {m[1]: (m[2] or m[3], m[4]) for m in _BEAN_RE.finditer(text)}
                for m in _BIND_RE.finditer(text):
                    queue, exchange = (value(beans[b][1]) if b in beans else None for b in (m[1], m[2]))
                    if not (queue and exchange):  # paramètres nommés autrement que les beans : sans ambiguïté s'il n'y en a qu'un
                        queues, exchanges = [e for k, e in beans.values() if k == "Queue"], [e for k, e in beans.values() if k != "Queue"]
                        queue, exchange = (value(x[0]) if len(x) == 1 else None for x in (queues, exchanges))
                    if queue and exchange:
                        bound.add((queue, exchange, value(m[3] or "")))
                for m in _CALL_RE.finditer(text):
                    verb, args = m[1].lower(), _arguments(text, m.end())
                    ref = f"{before}{rel}:{text.count(chr(10), 0, m.start()) + 1}"
                    listened: list[str | None] = []
                    if verb in ("convertandsend", "convertsendandreceive") and len(args) > 1:
                        first = value(args[0])
                        # Deux arguments : clé et message. Trois : échange, clé, message, ou clé, message, réglage.
                        sent.append((app, None, first, ref))
                        if len(args) > 2:
                            sent.append((app, first, value(args[1]), ref))
                    elif verb == "sendtoqueue" and args:
                        sent.append((app, None, value(args[0]), ref))
                    elif verb in _PUBLISH:
                        p = _parameters(args[1:] if verb == "publishwithcontext" else args, ("exchange", "routingkey"))
                        sent.append((app, value(p.get("exchange", "")) or None, value(p.get("routingkey", p.get("key", ""))), ref))
                    elif verb == "rabbitlistener":
                        queues, links = _listener_queues(", ".join(args))
                        listened = [value(q) for q in queues]
                        bound.update((q, e, value(k)) for a, b, k in links if (q := value(a)) and (e := value(b)))
                    elif verb == "setqueuenames":
                        listened = [value(a) for a in args]
                    elif verb in _CONSUME:
                        listened = [value(_parameters(args, ("queue",)).get("queue", ""))]
                    elif verb in _BIND:
                        p = _parameters(args, ("queue", "exchange", "routingkey"))
                        q, e = value(p.get("queue", "")), value(p.get("exchange", p.get("source", "")))
                        if q and e:
                            bound.add((q, e, value(p.get("routingkey", p.get("pattern", "")))))
                    for q in filter(None, listened):
                        read.setdefault(q, {}).setdefault(app, []).append(ref)
    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    for app, exchange, key, ref in sent:
        queues = {key} if exchange is None and key else {q for q, e, pattern in bound if exchange and e == exchange and _routes(pattern, key)}
        for q in sorted(queues):
            for reader, refs in sorted(read.get(q, {}).items()):
                if reader != app:
                    link = out.setdefault((app, reader, q), {"source": app, "target": reader, "queue": q, "sends": [], "receives": refs[:3]})
                    if ref not in link["sends"]:
                        link["sends"].append(ref)
    return [out[k] for k in sorted(out)]


__all__ = ["extract_rabbit_links"]
