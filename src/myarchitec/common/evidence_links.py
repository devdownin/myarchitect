"""Preuves cliquables : ``chemin:ligne`` mène au fichier, au commit analysé, sur la forge du dépôt.

Un lien n'est posé que s'il est sûr d'aboutir au bon endroit : forge reconnue, commit publié, fichier présent dans ce
commit. Sinon la preuve reste du texte.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import html
from pathlib import Path
import re
from typing import Literal
from urllib.parse import quote, urlsplit

Forge = Literal["github", "gitlab", "bitbucket", "azure"]
_LINE = {"github": ("#L{a}", "#L{a}-L{b}"), "gitlab": ("#L{a}", "#L{a}-{b}"), "bitbucket": ("#lines-{a}", "#lines-{a}:{b}")}
_REF_RE = re.compile(r"^(?P<path>[^\s:`<>\"|]+?)(?::(?P<a>\d+)(?:[-–](?P<b>\d+))?)?$")
_CODE_RE = re.compile(r"(<a\b[^>]*>.*?</a>|<(script|style|pre|svg|textarea)\b.*?</\2>)|<code>(.*?)</code>", re.S | re.I)


def normalize_remote(url: str) -> str | None:
    """Adresse web d'un dépôt, sans identifiant ni jeton."""
    raw = url.strip()
    if m := re.match(r"^(?:ssh://)?[\w.+-]+@([\w.-]+)(?::(\d+)/|[:/])(.+)$", raw):
        host, path = m[1], m[3]
    else:
        parts = urlsplit(raw)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        host, path = parts.hostname, parts.path
        if parts.port:
            host += f":{parts.port}"
    if host == "ssh.dev.azure.com":  # v3/organisation/projet/dépôt
        bits = path.strip("/").split("/")
        return f"https://dev.azure.com/{bits[1]}/{bits[2]}/_git/{bits[3]}" if len(bits) == 4 else None
    return f"https://{host}/{path.strip('/').removesuffix('.git')}"


def detect_forge(url: str) -> Forge | None:
    host = (urlsplit(url).hostname or "").lower()
    if host == "github.com" or host.startswith("github."):
        return "github"
    if host == "gitlab.com" or host.startswith("gitlab."):
        return "gitlab"
    if host == "bitbucket.org":
        return "bitbucket"
    return "azure" if host == "dev.azure.com" else None


@dataclass(frozen=True)
class EvidenceLinker:
    base: str
    forge: Forge
    commit: str
    files: frozenset[str] = field(repr=False)
    # Le chemin du dossier analysé dans le dépôt (« services/billing/ »), vide à la racine : les preuves
    # sont relatives au dossier analysé, la forge attend un chemin depuis la racine.
    prefix: str = ""

    def url(self, ref: str) -> str | None:
        m = _REF_RE.match(ref.strip())
        if not m:
            return None
        path = m["path"].removeprefix("./")
        if "/…/" in path:  # chemin abrégé dans un tableau : suivi seulement s'il désigne un seul fichier
            head, _, tail = path.partition("/…/")
            found = [f for f in self.files if f.startswith(head + "/") and f.endswith("/" + tail)]
            path = found[0] if len(found) == 1 else path
        if path not in self.files:
            return None
        a, b = m["a"], m["b"]
        path = self.prefix + path
        safe = quote(path)
        if self.forge == "azure":
            lines = f"&line={a}&lineEnd={int(b or a) + 1}&lineStartColumn=1&lineEndColumn=1" if a else ""
            return f"{self.base}?path=/{quote(path, safe='/')}&version=GC{self.commit}{lines}"
        if path.lower().endswith((".md", ".adoc", ".rst")) and a and self.forge == "github":
            safe += "?plain=1"  # sans quoi GitHub affiche le rendu, sans numéros de ligne
        middle = {"github": "blob", "gitlab": "-/blob", "bitbucket": "src"}[self.forge]
        anchor = _LINE[self.forge][1 if b and b != a else 0].format(a=a, b=b) if a else ""
        return f"{self.base}/{middle}/{self.commit}/{safe}{anchor}"

    def html(self, page: str) -> str:
        """Pose les liens sur les ``<code>`` d'une page, hors scripts, schémas, blocs de code et liens existants."""

        def repl(m: re.Match[str]) -> str:
            if m[3] is None:
                return m[0]
            text = html.unescape(re.sub(r"<wbr\s*/?>|\u200b", "", m[3]))
            target = self.url(text) if "<" not in text else None
            return f'<a class="evidence" href="{html.escape(target, quote=True)}" target="_blank" rel="noopener noreferrer">{m[0]}</a>' if target else m[0]

        return _CODE_RE.sub(repl, page)


def build_linker(root: Path, commit: str, *, repository_url: str | None = None, forge: str | None = None,
                 require_published: bool = True, working_tree: bool = False) -> EvidenceLinker | None:
    """Liens pour un dépôt Git lu sur disque, ou ``None`` si un lien pourrait ne pas aboutir."""
    from .workspace import _run_git

    url = repository_url
    if not url:
        proc = _run_git(root, ["config", "--get", "remote.origin.url"], timeout_sec=5)
        url = proc.stdout.strip() if proc.returncode == 0 else ""
    base = normalize_remote(url or "")
    kind = forge or (detect_forge(base) if base else None)
    if not base or kind not in ("github", "gitlab", "bitbucket", "azure"):
        return None
    if require_published:
        seen = _run_git(root, ["branch", "-r", "--contains", commit, "--format=%(refname)"], timeout_sec=30)
        if seen.returncode != 0 or not seen.stdout.strip():
            return None
    # Sans --full-tree : les fichiers du dossier analysé, relatifs à lui, comme le sont les preuves.
    listed = _run_git(root, ["ls-tree", "-r", "--name-only", "-z", commit], timeout_sec=60)
    if listed.returncode != 0:
        return None
    files = set(filter(None, listed.stdout.split("\0")))
    if working_tree:  # un fichier modifié localement n'a plus les mêmes lignes que le commit
        files -= set(_run_git(root, ["diff", "--relative", "--name-only", "-z", "HEAD"], timeout_sec=60).stdout.split("\0"))
    prefix = _run_git(root, ["rev-parse", "--show-prefix"], timeout_sec=5).stdout.strip()
    return EvidenceLinker(base, kind, commit, frozenset(files), prefix)


@dataclass(frozen=True)
class CompositeEvidenceLinker:
    """Relie chaque preuve ``<service>/<chemin>:<ligne>`` au dépôt et au commit de son service."""

    linkers: dict[str, EvidenceLinker]

    def url(self, ref: str) -> str | None:
        raw = ref.strip().removeprefix("./")
        service, sep, remainder = raw.partition("/")
        if not sep or not remainder:
            return None
        linker = self.linkers.get(service)
        return linker.url(remainder) if linker is not None else None

    def html(self, page: str) -> str:
        def repl(m: re.Match[str]) -> str:
            if m[3] is None:
                return m[0]
            text = html.unescape(re.sub(r"<wbr\s*/?>|\u200b", "", m[3]))
            target = self.url(text) if "<" not in text else None
            return f'<a class="evidence" href="{html.escape(target, quote=True)}" target="_blank" rel="noopener noreferrer">{m[0]}</a>' if target else m[0]

        return _CODE_RE.sub(repl, page)

