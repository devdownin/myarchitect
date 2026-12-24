"""Ce qu'il faut lire pour écrire les chapitres d'architecture du DAT : rôle des blocs, systèmes externes, choix, scénarios."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from typing import Any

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


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith(("//", "*", "/*", "#", "<!--"))


def architecture_targets(root: Path, parts: Sequence[dict[str, Any]], ordered: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Passages utiles aux chapitres du DAT. ``ordered`` : les lectures déjà au plan, sur lesquelles celles-ci s'appuient."""
    outside: list[tuple[int, str]] = []
    settings, composes, builds, mains = [], [], [], []
    for path in iter_audit_files(root):
        rel = path.relative_to(root.resolve()).as_posix()
        # Pages, pilotes de publication et réglages de poste ne disent rien de l'architecture en service.
        if is_test_path(rel) or rel.startswith((".github/", ".devcontainer/", ".vscode/")) or path.stat().st_size > _MAX_SIZE:
            continue
        build = bool(_BUILD_RE.match(rel))
        if path.suffix.lower() not in _CODE and not build or path.name == "package-lock.json" or rel.endswith((".min.js", ".schema.json")):
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if not lines:
            continue
        whole = f"{rel}:1-{min(len(lines), 200)}"
        if build:
            builds.append(whole)
            continue
        is_settings = bool(_SETTINGS_RE.search(rel))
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
    return out


def unknown_blocks(raw: dict[str, Any], parts: Sequence[str], cited: str) -> str:
    """Motif de refus quand une lecture fait intervenir un bloc que ni le dépôt ni les lignes citées ne nomment."""
    from myarchitec.dat.code_reading import block_named

    covers = raw.get("covers")
    if len(parts) < 2 or not isinstance(covers, list) or not all(isinstance(c, str) for c in covers):
        return ""
    text = cited.casefold()
    absent = [c for c in covers if block_named(c, parts) is None and (raw.get("kind") == "external" or c.strip().casefold() not in text)]
    return f"`covers` : bloc(s) inconnu(s) {', '.join(absent)} ; blocs du dépôt : {', '.join(parts)}" if absent else ""
