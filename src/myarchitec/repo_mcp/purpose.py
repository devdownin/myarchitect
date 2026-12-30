"""À quoi sert l'application, d'après ce que le dépôt déclare : catalogue, README ou manifeste. Cité tel quel, jamais déduit."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
import json
from pathlib import Path
import re
from typing import Any
from xml.etree import ElementTree

import yaml

from myarchitec.common.exclusions import is_excluded
from myarchitec.common.models import SourceKind
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import IsolatedWorkspace, is_git_remote_url, resolve_source

MAX_CHARS = 420
_MAX_BYTES = 512 * 1024
# Texte d'un générateur ou d'un modèle : il ne décrit pas l'application.
_BOILERPLATE = re.compile(r"bootstrapped with|generated (?:by|with|using)|This (?:application|project) was (?:generated|created)|create-react-app|"
                          r"lorem ipsum|\b(?:is|are) required\b|TODO|demo project for spring boot|parent pom|table of contents|is no longer maintained|"
                          r"^(?:note|warning|important|attention|remarque)\b", re.I)
_SETUP = re.compile(r"^(?:to |pour |run|install|prerequisites|prérequis|clone|download|make sure|you (?:need|can|must)|see |voir |please|if you|"
                    r"these instructions|follow|before you|build status|copyright|licen[sc]ed?|documentation)\b", re.I)


_ABOUT = re.compile(r"about|overview|introduction|what is|description|présentation|objet|à propos|purpose|goal", re.I)


def _clean(text: str) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)|<!--.*?-->|<[^>]+>", " ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\](?:\([^)]*\)|\[[^\]]*\])", r"\1", text)
    text = re.sub(r"(\*\*|__|`|~~)", "", text)
    text = re.sub(r"(?<!\w)[*_](\S(?:.*?\S)?)[*_](?!\w)", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def _shorten(text: str) -> str:
    """Coupe à une fin de phrase ; sinon, le dit par des points de suspension."""
    if len(text) <= MAX_CHARS:
        return text
    head = text[:MAX_CHARS]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s)", head)]
    return head[: ends[-1]] if ends and ends[-1] > 80 else head.rsplit(" ", 1)[0] + "…"


def _usable(text: str) -> bool:
    menu = len(re.findall(r"[•·|]|&\w+;", text)) >= 2 or "://" in text or text.startswith("=")
    sentence = re.search(r"[.!?。！？](?:\s|$)", text) and not text.endswith((":", "："))
    return len(text) >= 30 and len(text.split()) >= 5 and not menu and bool(sentence) and not _BOILERPLATE.search(text) and not _SETUP.match(text)


def readme_purpose(text: str) -> tuple[str, int] | None:
    """Premier paragraphe rédigé du README, sous le titre ou une rubrique de présentation, et sa ligne."""
    lines = text.splitlines()
    fence = comment = False
    headings = 0
    block: list[str] = []
    start = 0
    slogan: tuple[str, int] | None = None
    for i, line in enumerate([*lines, ""]):
        s = line.strip()
        if s.startswith(("```", "~~~")):
            fence, block = not fence, []
            continue
        comment = (comment or "<!--" in s) and "-->" not in s
        underline = bool(re.fullmatch(r"=+|-{3,}", s))
        structural = not s or s.startswith(("#", "|", ">", "- ", "* ", "+ ", "[!", "![", "<", "===", "---")) or bool(re.match(r"\d+\. |\[[^\]]+\]:", s))
        if fence or comment or underline:
            headings += underline and bool(block) and not _ABOUT.search(" ".join(block))
            block = []
            continue
        if structural:
            if block and _usable(found := _clean(raw := " ".join(block))):
                # Tout en gras ou en italique : une accroche. Un paragraphe rédigé, s'il suit, dit mieux à quoi sert l'application.
                if not re.fullmatch(r"(\*\*|__|\*|_)(?:(?!\1).)+\1", raw):
                    return _shorten(found), start
                slogan = slogan or (_shorten(found), start)
            block = []
            if s.startswith("#"):
                # « ### Explore. Investigate. » sous le titre : une devise, pas une rubrique.
                headings += not _ABOUT.search(s) and not (headings and s.endswith((".", "!", "?")))
                if headings > 1:
                    return slogan
            continue
        if not block:
            start = i + 1
        block.append(s)
    return slogan


def _candidates(root: Path, extra_excludes: Sequence[str]) -> list[tuple[str, str, int]]:
    def read(name: str) -> str | None:
        path = root / name
        if is_excluded(name, extra_excludes) or not path.is_file() or not path.resolve().is_relative_to(root.resolve()) \
                or path.stat().st_size > _MAX_BYTES:
            return None
        return path.read_text(encoding="utf-8-sig", errors="replace")

    def line_of(text: str, needle: str) -> int:
        return text[: max(0, text.find(needle))].count("\n") + 1

    out: list[tuple[str, str, int]] = []
    for name in ("catalog-info.yaml", "catalog-info.yml"):
        if raw := read(name):
            try:
                docs = [d for d in yaml.safe_load_all(raw) if isinstance(d, dict)]
            except yaml.YAMLError:
                continue
            for d in docs:
                desc = (d.get("metadata") or {}).get("description") if isinstance(d.get("metadata"), dict) else None
                if isinstance(desc, str) and d.get("kind") in ("Component", "System"):
                    out.append((desc, name, line_of(raw, "description:")))
    names = {p.name.lower(): p.name for p in root.iterdir() if p.is_file()}
    for key in ("readme.fr.md", "readme.md", "readme.markdown", "readme.rst", "readme.adoc", "readme"):
        if key in names and (raw := read(names[key])) and (found := readme_purpose(raw)):
            out.append((found[0], names[key], found[1]))
    if raw := read("pom.xml"):
        try:
            node = ElementTree.fromstring(raw) if "<!ENTITY" not in raw else None
            desc = node.findtext("{*}description") if node is not None else None
        except ElementTree.ParseError:
            desc = None
        if desc:
            out.append((desc, "pom.xml", line_of(raw, desc.strip()[:40])))
    if raw := read("package.json"):
        try:
            desc = json.loads(raw).get("description")
        except (ValueError, AttributeError):
            desc = None
        if isinstance(desc, str):
            out.append((desc, "package.json", line_of(raw, '"description"')))
    return out


def read_purpose(source_path: str | Path, ref: str | None = None, extra_excludes: Sequence[str] = ()) -> dict[str, Any] | None:
    """``{"text", "evidence"}`` de la première description exploitable, ou ``None``."""
    if not is_git_remote_url(source_path) and not Path(source_path).expanduser().is_dir():
        return None  # manifeste multi-dépôts
    desc = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    isolated = desc.kind == SourceKind.GIT_REMOTE or ref is not None and desc.kind == SourceKind.GIT_LOCAL
    with IsolatedWorkspace(desc, extra_excludes=extra_excludes) if isolated else nullcontext(Path(str(desc.resolved_root))) as root:
        for text, path, line in _candidates(Path(root), extra_excludes):
            cleaned = _shorten(_clean(text))
            if _usable(cleaned):
                return {"text": redact_text(cleaned).text, "evidence": f"{path}:{line}"}
    return None
