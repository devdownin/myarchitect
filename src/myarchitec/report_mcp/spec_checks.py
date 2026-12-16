"""Contrôles de contenu des spécifications fonctionnelles : identifiants, preuves, niveaux d'information.

Les sections et les citations peuvent être correctes dans un document qui ne dit rien, ou qui affirme
sans preuve. Ces contrôles portent sur chaque ``FEAT-*``, ``UC-*`` et ``RG-*`` défini dans
``02-functional-specifications.md``, qu'il vienne de ``spec_data`` ou d'une rédaction directe.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

from .spec_charts import parse_markdown_tables

# Types de fichiers qu'une citation peut viser. Une extension absente d'ici n'est pas vérifiable :
# elle est signalée, jamais ignorée en silence.
CITABLE_EXTENSIONS = (
    "java|kt|kts|groovy|scala|gradle|cs|vb|fs|razor|cshtml|vbhtml|aspx|ascx|asmx|svc|xaml|csproj|vbproj|fsproj|"
    "sln|slnx|props|targets|config|resx|py|ts|tsx|js|jsx|mjs|cjs|vue|svelte|go|rs|rb|php|c|h|cpp|hpp|"
    "yml|yaml|json|jsonc|xml|xsd|xsl|xslt|wsdl|sql|ddl|pks|pkb|properties|conf|cfg|cnf|ini|env|toml|tf|"
    "avsc|avdl|proto|graphql|graphqls|html|htm|css|scss|hbs|ftl|jsp|jspx|csv|sh|bash|bat|cmd|ps1|psm1|"
    "md|adoc|rst|txt"
)
CITABLE_NAMES = r"Dockerfile(?:\.[A-Za-z0-9_.\-]+)?|Jenkinsfile|Makefile|Procfile"
# `chemin/fichier.ext:10`, `chemin/fichier.ext:10-25`, `Dockerfile:10` — espaces et accents admis dans le chemin.
CODE_REF_RE = re.compile(
    rf"`((?:[^`|:\n/\\]+/)*(?:[^`|:\n/\\]*[^`|:\n/\\\s]\.(?:{CITABLE_EXTENSIONS})|{CITABLE_NAMES})):(\d+)(?:-(\d+))?`",
    re.IGNORECASE,
)
# Même forme, extension inconnue : un chemin avec au moins un dossier (exclut `hote.exemple:8080`).
UNCHECKED_REF_RE = re.compile(r"`((?:[^`|:\n/\\]+/)+[^`|:\n/\\]+\.[A-Za-z][A-Za-z0-9]{0,9}:\d+(?:-\d+)?)`")

INFO_LEVELS = ("fact", "deduction", "hypothesis")
DOC_SUFFIXES = (".md", ".adoc", ".rst", ".txt")

_ITEM_ID_RE = re.compile(r"^(FEAT|UC|RG)-\d+$")
_ITEM_HEADING_RE = re.compile(r"^(#{3,6})\s+`?((?:FEAT|UC|RG)-\d+)\b`?")
_HEADING_RE = re.compile(r"^(#{1,6})\s")
_LEVEL_RE = re.compile(r"\bniveau\b[^:\n]*:\s*`?([^\s`·|]+)", re.IGNORECASE)


@dataclass
class SpecItem:
    """Un élément défini par un titre (``### UC-001``) ou une ligne de tableau dont la colonne 1 est ``ID``."""

    item_id: str
    citations: list[str] = field(default_factory=list)
    level: str | None = None
    headings: int = 0
    rows: int = 0


def unchecked_references(md_text: str) -> list[str]:
    """Citations dont le type de fichier n'est pas reconnu : elles n'ont pas été vérifiées."""
    return [m.group(1) for m in UNCHECKED_REF_RE.finditer(md_text) if not CODE_REF_RE.fullmatch(m.group(0))]


def collect_items(md_text: str) -> dict[str, SpecItem]:
    """Les ``FEAT-*``, ``UC-*`` et ``RG-*`` définis (et non seulement mentionnés) dans le document."""
    items: dict[str, SpecItem] = {}

    def item(item_id: str) -> SpecItem:
        return items.setdefault(item_id, SpecItem(item_id))

    current: SpecItem | None = None
    current_level = 0
    in_code = False
    for line in md_text.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            defined = _ITEM_HEADING_RE.match(line)
            if defined:
                current, current_level = item(defined.group(2)), len(defined.group(1))
                current.headings += 1
            elif len(heading.group(1)) <= current_level:
                current = None
        if current is not None:
            current.citations.extend(m.group(1) for m in CODE_REF_RE.finditer(line))
            level = _LEVEL_RE.search(line)
            if level and current.level is None:
                current.level = level.group(1).lower()

    for table in parse_markdown_tables(md_text):
        headers = [h.strip("`* ").lower() for h in table["headers"]]
        if headers[0] not in ("id", "identifiant"):
            continue
        level_col = next((i for i, h in enumerate(headers) if h.startswith("niveau")), None)
        for row in table["rows"]:
            item_id = row[0].strip("`* ")
            if not _ITEM_ID_RE.match(item_id):
                continue
            entry = item(item_id)
            entry.rows += 1
            entry.citations.extend(m.group(1) for cell in row for m in CODE_REF_RE.finditer(cell))
            if level_col is not None and entry.level is None:
                entry.level = row[level_col].strip("`* ").lower() or None
    return items


def check_functional_content(md_text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Contrôle chaque élément : ``([(identifiant, erreur)], [avertissements])``."""
    errors: list[tuple[str, str]] = []
    warnings: list[str] = []
    items = collect_items(md_text)

    for prefix, label in (("FEAT", "fonctionnalité"), ("UC", "cas d'usage")):
        if not any(i.startswith(f"{prefix}-") for i in items):
            errors.append((prefix, f"Aucun élément `{prefix}-*` ({label}) défini : la spécification est vide."))
    if not any(i.startswith("RG-") for i in items):
        warnings.append("Aucune règle métier `RG-*` définie.")

    for item_id, entry in items.items():
        if entry.headings > 1 or entry.rows > 1:
            count = max(entry.headings, entry.rows)
            errors.append((item_id, f"Identifiant '{item_id}' défini {count} fois."))
        if not entry.citations:
            errors.append((item_id, f"'{item_id}' ne cite aucune preuve `fichier:ligne`."))
        elif entry.level == "fact" and all(c.lower().endswith(DOC_SUFFIXES) for c in entry.citations):
            errors.append(
                (
                    item_id,
                    f"'{item_id}' est un `fact` prouvé seulement par de la documentation : "
                    "citer le code, ou le déclarer `deduction` ou `hypothesis`.",
                )
            )
        if entry.level is not None and entry.level not in INFO_LEVELS:
            errors.append(
                (item_id, f"Niveau d'information inconnu '{entry.level}' pour '{item_id}' ({', '.join(INFO_LEVELS)}).")
            )
        elif entry.level is None and not item_id.startswith("FEAT-"):
            warnings.append(f"'{item_id}' n'a pas de niveau d'information ({', '.join(INFO_LEVELS)}).")
    return errors, warnings
