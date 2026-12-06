"""Découverte et parsing de rapports de couverture de tests (`JaCoCo` et `Cobertura` XML)."""

from __future__ import annotations

from collections.abc import Sequence
import os
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

SKIP_COVERAGE_WALK_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", "audit-output"})


def _is_coverage_xml_name(name: str) -> bool:
    low = name.lower()
    if not low.endswith(".xml"):
        return False
    return (
        low.startswith("jacoco")
        or "jacocotestreport" in low
        or low.startswith("cobertura")
        or low.startswith("coverage")
        or low == "coverage.cobertura.xml"
    )


def _discover_coverage_files(root_path: Path, explicit_paths: Sequence[str | Path]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()

    for raw in explicit_paths:
        p = Path(raw)
        if not p.is_absolute():
            p = (root_path / p).resolve()
        else:
            p = p.resolve()
        if p.is_file() and p not in seen:
            seen.add(p)
            found.append(p)

    for dirpath, dirnames, filenames in os.walk(root_path):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_COVERAGE_WALK_DIRS)
        for fname in sorted(filenames):
            if _is_coverage_xml_name(fname):
                candidate = (Path(dirpath) / fname).resolve()
                if candidate not in seen:
                    seen.add(candidate)
                    found.append(candidate)

    return found


def _parse_jacoco(root_elem: ET.Element) -> tuple[dict[str, float], int, int]:
    files: dict[str, float] = {}
    total_cov = 0
    total_miss = 0

    for pkg in root_elem.findall(".//package"):
        pkg_name = (pkg.attrib.get("name") or "").strip("/")
        for sf in pkg.findall("sourcefile"):
            sf_name = (sf.attrib.get("name") or "").strip("/")
            if not sf_name:
                continue
            rel = f"{pkg_name}/{sf_name}" if pkg_name else sf_name
            for counter in sf.findall("counter"):
                if counter.attrib.get("type") == "LINE":
                    missed = int(counter.attrib.get("missed") or 0)
                    covered = int(counter.attrib.get("covered") or 0)
                    total = missed + covered
                    if total > 0:
                        files[rel] = round((covered / total) * 100.0, 2)
                        total_cov += covered
                        total_miss += missed
                    break

    if total_cov + total_miss == 0:
        # Fallback sur les compteurs au niveau racine si pas de sourcefile détaillé
        for counter in root_elem.findall("./counter"):
            if counter.attrib.get("type") == "LINE":
                total_miss = int(counter.attrib.get("missed") or 0)
                total_cov = int(counter.attrib.get("covered") or 0)
                break

    return files, total_cov, total_miss


def _parse_cobertura(root_elem: ET.Element) -> tuple[dict[str, float], int, int]:
    files: dict[str, float] = {}
    total_cov = 0
    total_miss = 0

    # Agréger plusieurs <class> pointant vers le même filename
    per_file_counts: dict[str, list[int]] = {}
    per_file_rates: dict[str, float] = {}

    for cls in root_elem.findall(".//class"):
        filename = (cls.attrib.get("filename") or "").replace("\\", "/").lstrip("./")
        if not filename:
            continue
        lines_elem = cls.find("lines")
        if lines_elem is not None:
            line_elems = lines_elem.findall("line")
            if line_elems:
                cov = sum(1 for ln in line_elems if int(float(ln.attrib.get("hits") or 0)) > 0)
                miss = len(line_elems) - cov
                bucket = per_file_counts.setdefault(filename, [0, 0])
                bucket[0] += cov
                bucket[1] += miss
                continue
        if "line-rate" in cls.attrib:
            try:
                per_file_rates[filename] = round(float(cls.attrib["line-rate"]) * 100.0, 2)
            except ValueError:
                pass

    for fname, (cov, miss) in per_file_counts.items():
        total = cov + miss
        if total > 0:
            files[fname] = round((cov / total) * 100.0, 2)
            total_cov += cov
            total_miss += miss

    for fname, rate in per_file_rates.items():
        if fname not in files:
            files[fname] = rate

    if total_cov + total_miss == 0:
        lines_valid = root_elem.attrib.get("lines-valid")
        lines_covered = root_elem.attrib.get("lines-covered")
        if lines_valid is not None and lines_covered is not None:
            try:
                valid = int(lines_valid)
                cov = int(lines_covered)
                total_cov = cov
                total_miss = max(0, valid - cov)
            except ValueError:
                pass

    return files, total_cov, total_miss


def match_file_coverage(rel_path: str, files_map: dict[str, float]) -> float | None:
    """Associe un chemin source relatif à son taux de couverture (exact puis suffixe)."""
    norm = rel_path.replace("\\", "/").lstrip("./")
    if norm in files_map:
        return files_map[norm]
    best_len = 0
    best_val: float | None = None
    for key, pct in files_map.items():
        clean_k = key.replace("\\", "/").lstrip("./")
        if norm.endswith("/" + clean_k) or clean_k.endswith("/" + norm) or norm == clean_k:
            if len(clean_k) > best_len:
                best_len = len(clean_k)
                best_val = pct
    return best_val


def discover_and_parse_coverage(
    root_path: Path,
    coverage_paths: Sequence[str | Path] = (),
) -> dict[str, Any]:
    """Découvre et parse les rapports JaCoCo et Cobertura XML disponibles."""
    report_files = _discover_coverage_files(root_path.resolve(), coverage_paths)
    parsed_reports: list[str] = []
    merged_files: dict[str, float] = {}
    total_cov = 0
    total_miss = 0

    for rep in report_files:
        try:
            tree = ET.parse(rep)
        except (ET.ParseError, OSError):
            continue
        root_elem = tree.getroot()
        tag_low = root_elem.tag.lower().split("}")[-1]

        if tag_low == "report":
            files_map, cov, miss = _parse_jacoco(root_elem)
        elif tag_low == "coverage":
            files_map, cov, miss = _parse_cobertura(root_elem)
        else:
            continue

        try:
            rep_label = rep.relative_to(root_path.resolve()).as_posix()
        except ValueError:
            rep_label = rep.as_posix()
        parsed_reports.append(rep_label)
        merged_files.update(files_map)
        total_cov += cov
        total_miss += miss

    overall_pct: float | None = None
    if total_cov + total_miss > 0:
        overall_pct = round((total_cov / (total_cov + total_miss)) * 100.0, 2)
    elif merged_files:
        overall_pct = round(sum(merged_files.values()) / len(merged_files), 2)

    return {
        "reports_parsed": parsed_reports,
        "overall_line_coverage_pct": overall_pct,
        "covered_lines": total_cov,
        "missed_lines": total_miss,
        "files_count": len(merged_files),
        "files": merged_files,
    }
