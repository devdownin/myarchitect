"""Contrats écrits dans des fichiers : ``.proto`` et ``.avsc``, copiés d'un dépôt à l'autre puis modifiés d'un seul côté."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
import json
import re
from typing import Any

# Types protobuf qui s'écrivent de la même façon sur le fil : passer de l'un à l'autre ne casse pas la lecture.
_WIRE = {**dict.fromkeys(("int32", "uint32", "int64", "uint64", "bool"), "varint"), **dict.fromkeys(("sint32", "sint64"), "zigzag"), **dict.fromkeys(("string", "bytes"), "texte"),
         **dict.fromkeys(("fixed32", "sfixed32"), "fixe32"), **dict.fromkeys(("fixed64", "sfixed64"), "fixe64")}
_SCALARS = frozenset((*_WIRE, "double", "float"))
_FIELD_RE = re.compile(r"(?:^|[;{}])\s*(repeated\s+|optional\s+|required\s+)?(map\s*<[^>]+>|[\w.]+)\s+(\w+)\s*=\s*(\d+)\s*(?:\[[^\]]*\])?\s*(?=;)")
_RPC_RE = re.compile(r"\brpc\s+(\w+)\s*\(\s*(stream\s+)?([\w.]+)\s*\)\s*returns\s*\(\s*(stream\s+)?([\w.]+)\s*\)")


@dataclass
class Proto:
    """Les services et messages d'un composant ; ``lines`` situe chaque nom."""

    services: dict[str, dict[str, tuple[str, str, str, str]]] = field(default_factory=dict)  # service -> méthode -> (demande, réponse, flux, preuve)
    packages: dict[str, tuple[str, str]] = field(default_factory=dict)  # service -> (package, preuve)
    messages: dict[str, dict[int, tuple[str, str, str]]] = field(default_factory=dict)  # message -> numéro -> (nom, type, preuve)
    enums: set[str] = field(default_factory=set)
    twice: set[str] = field(default_factory=set)  # nom déclaré deux fois : rien n'est comparé


def _blocks(text: str, start: int, end: int) -> Iterator[tuple[str, str, int, int, int]]:
    pos = start
    while m := re.compile(r"\b(message|enum|service|oneof)\s+(\w+)\s*\{").search(text, pos, end):
        depth, i = 1, m.end()
        while i < end and depth:
            depth += (text[i] == "{") - (text[i] == "}")
            i += 1
        yield m[1], m[2], m.start(), m.end(), i - 1
        pos = i


def read_proto(proto: Proto, path: str, text: str) -> None:
    text = re.sub(r"/\*.*?\*/|//[^\n]*", lambda m: re.sub(r"[^\n]", " ", m[0]), text, flags=re.S)
    package = m[1] if (m := re.search(r"^\s*package\s+([\w.]+)\s*;", text, re.M)) else ""

    def at(pos: int) -> str:
        return f"{path}:{text.count(chr(10), 0, pos) + 1}"

    def visit(start: int, end: int) -> None:
        for kind, name, opened, first, last in _blocks(text, start, end):
            if kind == "service":
                if name in proto.services:
                    proto.twice.add(name)
                proto.packages[name] = (package, at(opened))
                proto.services[name] = {r[1]: (r[3].rpartition(".")[2], r[5].rpartition(".")[2], f"{'>' if r[2] else '-'}{'>' if r[4] else '-'}", at(r.start()))
                                        for r in _RPC_RE.finditer(text, first, last)}
            elif kind == "enum":
                proto.enums.add(name)
            elif kind == "message":
                body = text[first:last]
                for k, _n, o, f, end_ in _blocks(text, first, last):
                    if k == "oneof":  # ses champs sont ceux du message
                        body = body[: o - first] + " " * (f - o) + body[f - first : end_ - first] + ";" + body[end_ - first + 1 :]
                    else:
                        body = body[: o - first] + re.sub(r"[^\n]", " ", body[o - first : end_ - first]) + ";" + body[end_ - first + 1 :]
                if name in proto.messages:
                    proto.twice.add(name)
                proto.messages[name] = {int(x[4]): (x[3], ("repeated " if (x[1] or "").startswith("repeated") else "") + re.sub(r"\s", "", x[2]), at(first + x.start(3)))
                                        for x in _FIELD_RE.finditer(";" + body[1:] if body[:1].isspace() else body)}
                visit(first, last)

    visit(0, len(text))


def _wire(kind: str, proto: Proto) -> str:
    many, simple = kind.startswith("repeated "), kind.removeprefix("repeated ").rpartition(".")[2]
    return ("liste " if many else "") + ("varint" if simple in proto.enums else _WIRE.get(simple, simple))


def compare_message(name: str, writer: Proto, reader: Proto, seen: set[str] | None = None, prefix: str = "") -> list[dict[str, Any]]:
    """Champs protobuf du même numéro qui ne portent plus le même type, et champs lus que l'émetteur ne connaît pas."""
    seen = seen if seen is not None else set()
    if name in seen or name in writer.twice | reader.twice or name not in writer.messages or name not in reader.messages:
        return []
    seen.add(name)
    sent, read, out = writer.messages[name], reader.messages[name], []
    for number, (label, kind, where) in sorted(read.items()):
        if number not in sent:
            moved = next((n for n, (other, _k, _w) in sent.items() if other == label), None)
            out.append({"code": "number" if moved else "missing", "field": prefix + label, "severity": "élevée" if moved else "moyenne",
                        "text": f"`{prefix}{label}` porte le numéro {number} chez le lecteur et {moved} chez l'émetteur" if moved
                        else f"`{prefix}{label}` (numéro {number}) est lu mais l'émetteur ne l'envoie pas", "writer": sent[moved][2] if moved else "", "reader": where})
            continue
        other, given, there = sent[number]
        if _wire(kind, reader) != _wire(given, writer):
            out.append({"code": "type", "field": prefix + label, "severity": "élevée", "writer": there, "reader": where,
                        "text": f"le champ numéro {number} est `{given} {other}` chez l'émetteur et `{kind} {label}` chez le lecteur"})
        elif (inner := kind.removeprefix("repeated ").rpartition(".")[2]) not in _SCALARS:
            out += compare_message(inner, writer, reader, seen, f"{prefix}{label}.")
    return out


# --- Avro ----------------------------------------------------------------------------------------------------

_PROMOTED = {("int", "long"), ("int", "float"), ("int", "double"), ("long", "float"), ("long", "double"), ("float", "double"), ("string", "bytes"), ("bytes", "string")}


def read_avro(text: str) -> dict[str, dict[str, Any]]:
    """``{nom du record: {champ: (type, a une valeur par défaut)}}``, records imbriqués compris."""
    out: dict[str, dict[str, Any]] = {}

    def kind(schema: Any) -> str:
        if isinstance(schema, list):
            return "|".join(sorted(kind(s) for s in schema))
        if isinstance(schema, dict):
            t = schema.get("type")
            if t == "record" and isinstance(schema.get("fields"), list):
                name = str(schema.get("name")).rpartition(".")[2]
                fields = out.setdefault(name, {})
                for f in schema["fields"]:
                    if isinstance(f, dict) and "name" in f:
                        fields[str(f["name"])] = (kind(f.get("type")), "default" in f, [str(a) for a in f.get("aliases") or []])
                return name
            if t in ("enum", "fixed"):
                return str(schema.get("name")).rpartition(".")[2]
            return f"array<{kind(schema.get('items'))}>" if t == "array" else f"map<{kind(schema.get('values'))}>" if t == "map" else kind(t)
        return str(schema).rpartition(".")[2]

    try:
        kind(json.loads(text))
    except (ValueError, RecursionError):
        return {}
    return out


def compare_avro(writer: Mapping[str, Any], reader: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Règles de résolution d'Avro : un champ lu et non écrit doit avoir une valeur par défaut."""
    out = []
    for name, (kind, default, aliases) in reader.items():
        given = next((writer[n] for n in (name, *aliases) if n in writer), None)
        if given is None:
            if not default:
                out.append({"code": "missing", "field": name, "severity": "élevée", "text": f"`{name}` est attendu sans valeur par défaut et n'est pas dans le schéma de l'émetteur"})
        elif unread := [t for t in given[0].split("|") if not any(t == r or (t, r) in _PROMOTED for r in kind.split("|"))]:
            out.append({"code": "type", "field": name, "severity": "élevée" if len(unread) == len(given[0].split("|")) else "moyenne",
                        "text": f"`{name}` est `{given[0]}` chez l'émetteur et `{kind}` chez le lecteur"})
    return out


__all__ = ["Proto", "compare_avro", "compare_message", "read_avro", "read_proto"]
