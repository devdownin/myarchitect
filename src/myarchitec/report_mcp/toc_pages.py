"""Numéros de page des sommaires Word, lus dans une mise en page LibreOffice.

Word recalcule ses champs à l'ouverture, mais un aperçu, une conversion ou un lecteur léger montrait « — ».
Sans ``soffice``, le sommaire reste tel quel : Word le complète.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from docx import Document
from docx.oxml.ns import qn

_PENDING = "—"
_KIDS_RE = re.compile(rb"/Type/Pages\b.*?/Kids\s*\[([^\]]*)\]|/Kids\s*\[([^\]]*)\]", re.S)
_ENTRY_RE = re.compile(rb"/Title\s*<FEFF([0-9A-Fa-f]*)>\s*/Dest\s*\[\s*(\d+) 0 R")


def _key(text: str) -> str:
    return re.sub(r"\W+", "", text).casefold()


def _outline(pdf: Path) -> list[tuple[str, int]]:
    """``[(titre, page)]`` des signets, dans l'ordre du document."""
    raw = pdf.read_bytes()
    kids = _KIDS_RE.search(raw)
    if not kids:
        return []
    pages = {int(n): i for i, n in enumerate(re.findall(rb"(\d+) 0 R", kids[1] or kids[2]), 1)}
    return [(bytes.fromhex(t.decode()).decode("utf-16-be", "replace"), pages[int(p)]) for t, p in _ENTRY_RE.findall(raw) if int(p) in pages]


def _entries(doc) -> list[tuple[str, object]]:
    """``[(titre, texte du numéro)]`` des lignes de sommaire encore sans numéro."""
    out = []
    for link in doc.element.body.iter(qn("w:hyperlink")):
        if not any("PAGEREF" in (i.text or "") for i in link.iter(qn("w:instrText"))):
            continue
        texts = list(link.iter(qn("w:t")))
        if len(texts) >= 2 and texts[-1].text == _PENDING:
            out.append((texts[0].text or "", texts[-1]))
    return out


def run_soffice_to_pdf(soffice: str, sources: Iterable[Path], outdir: Path, timeout: int = 120) -> str:
    """Convertit des Word en PDF dans ``outdir`` ; rend ce que LibreOffice a dit, utile s'il manque un PDF.

    Chaque appel a son profil jetable. Le profil par défaut vit dans ``$HOME`` : LibreOffice ne démarre pas s'il
    est en lecture seule (pré-audit isolé), et deux conversions simultanées se le disputent, l'une rendant 0 sans PDF.
    """
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        try:
            proc = subprocess.run([soffice, f"-env:UserInstallation={Path(profile).as_uri()}", "--headless", "--convert-to", "pdf",
                                   "--outdir", str(outdir), *map(str, sources)],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=timeout)
        except subprocess.TimeoutExpired:
            return f"délai de {timeout} s dépassé"
        except OSError as exc:
            return str(exc)
    return (proc.stderr.strip() or proc.stdout.strip() or f"code de sortie {proc.returncode}")[-500:]


def fill_toc_page_numbers(paths: Iterable[str | Path | None], timeout: int = 120) -> int:
    """Écrit les numéros de page dans le sommaire de chaque Word ; rend le nombre de documents complétés."""
    soffice = shutil.which("soffice")
    found = {Path(p).resolve() for p in paths if p and str(p).endswith(".docx") and Path(p).is_file()}
    docs = [(p, d) for p in sorted(found) if _entries(d := Document(str(p)))] if soffice else []
    if not docs:
        return 0
    done = 0
    with tempfile.TemporaryDirectory() as tmp:
        sources = []
        for i, (path, _doc) in enumerate(docs):
            sources.append(Path(tmp) / f"{i}.docx")  # deux livrables peuvent porter le même nom
            shutil.copyfile(path, sources[-1])
        run_soffice_to_pdf(soffice, sources, Path(tmp), timeout)  # en cas d'échec, les documents déjà convertis servent
        for source, (path, doc) in zip(sources, docs, strict=True):
            pdf = source.with_suffix(".pdf")
            outline = _outline(pdf) if pdf.is_file() else []
            at, changed = 0, False
            for title, cell in _entries(doc):
                hit = next((i for i in range(at, len(outline)) if _key(outline[i][0]) == _key(title)), None)
                if hit is not None:
                    cell.text, at, changed = str(outline[hit][1]), hit + 1, True
            if changed:
                try:
                    doc.save(str(path))
                    done += 1
                except PermissionError:
                    continue  # ouvert dans Word : il calculera lui-même ses numéros
    return done
