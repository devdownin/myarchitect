"""Matrice des hotspots de dette technique (Churn Git × Couplage × Complexité AST × Heuristiques)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from contextlib import nullcontext
from itertools import combinations
from pathlib import Path
import re
import subprocess
from typing import Any

from myarchitec.common.exclusions import is_excluded, iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .ast_analyzer import analyze_code_ast
from .coverage import discover_and_parse_coverage, match_file_coverage
from .dependencies import extract_dependency_graph
from .heuristics import run_heuristics_scan

JAVA_PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z0-9_.]+)\s*;", re.M)
CS_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([A-Za-z0-9_.]+)\s*(?:\{|;)", re.M)


def _git_churn_by_file(git_root: Path, extra_excludes: Sequence[str]) -> Counter[str]:
    proc = subprocess.run(
        ["git", "log", "--relative", "--format=", "--name-only", "-n", "500"],
        cwd=git_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    counts: Counter[str] = Counter()
    if proc.returncode != 0:
        return counts
    for line in proc.stdout.splitlines():
        rel = line.strip().replace("\\", "/")
        if rel and not is_excluded(rel, extra_excludes):
            counts[rel] += 1
    return counts


def _is_test_rel(rel: str) -> bool:
    parts_lower = [p.lower() for p in Path(rel).parts]
    return "test" in parts_lower or "tests" in parts_lower


def _git_cochange_couplings(
    git_root: Path,
    extra_excludes: Sequence[str],
    min_cochanges: int = 2,
    max_files_per_commit: int = 30,
) -> list[dict[str, Any]]:
    proc = subprocess.run(
        ["git", "log", "--relative", "--format=COMMIT:%H", "--name-only", "-n", "300"],
        cwd=git_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        return []

    commits: list[set[str]] = []
    current: set[str] = set()
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("COMMIT:"):
            if current:
                commits.append(current)
                current = set()
            continue
        rel = stripped.replace("\\", "/")
        if rel and not is_excluded(rel, extra_excludes) and not _is_test_rel(rel):
            current.add(rel)
    if current:
        commits.append(current)

    file_commits: Counter[str] = Counter()
    pair_counts: Counter[tuple[str, str]] = Counter()
    for files_in_commit in commits:
        if len(files_in_commit) < 2 or len(files_in_commit) > max_files_per_commit:
            continue
        sorted_files = sorted(files_in_commit)
        for f in sorted_files:
            file_commits[f] += 1
        for fa, fb in combinations(sorted_files, 2):
            pair_counts[(fa, fb)] += 1

    couplings: list[dict[str, Any]] = []
    for (fa, fb), co_count in pair_counts.items():
        if co_count < min_cochanges:
            continue
        ca = file_commits[fa]
        cb = file_commits[fb]
        ratio = round(co_count / max(1, min(ca, cb)), 2)
        cross_pkg = Path(fa).parent.as_posix() != Path(fb).parent.as_posix()
        couplings.append(
            {
                "file_a": fa,
                "file_b": fb,
                "co_changes": co_count,
                "commits_a": ca,
                "commits_b": cb,
                "coupling_ratio": ratio,
                "cross_package": cross_pkg,
            }
        )

    couplings.sort(key=lambda x: (-x["co_changes"], -x["coupling_ratio"], x["file_a"], x["file_b"]))
    return couplings[:15]


def compute_debt_hotspots(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    top_n: int = 15,
    coverage_paths: Sequence[str | Path] = (),
    min_cochanges: int = 2,
) -> dict[str, Any]:
    """Croise taille, churn Git, complexité/alertes AST, heuristiques, couplage et couverture."""
    descriptor = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    use_isolated = descriptor.kind == SourceKind.GIT_REMOTE or (
        ref is not None and descriptor.kind == SourceKind.GIT_LOCAL
    )
    ctx = (
        IsolatedWorkspace(descriptor, extra_excludes=extra_excludes)
        if use_isolated
        else nullcontext(Path(descriptor.resolved_root))
    )

    with ctx as root:
        root_path = Path(root)
        ast_res = analyze_code_ast(root_path, extra_excludes=extra_excludes)
        heur_res = run_heuristics_scan(root_path, stack="auto", extra_excludes=extra_excludes)
        deps_res = extract_dependency_graph(
            root_path, granularity="package", extra_excludes=extra_excludes
        )

        churn = (
            _git_churn_by_file(root_path, extra_excludes)
            if descriptor.kind in (SourceKind.GIT_LOCAL, SourceKind.GIT_REMOTE)
            else Counter()
        )
        co_changes = (
            _git_cochange_couplings(root_path, extra_excludes, min_cochanges=min_cochanges)
            if descriptor.kind in (SourceKind.GIT_LOCAL, SourceKind.GIT_REMOTE)
            else []
        )
        coverage_data = discover_and_parse_coverage(root_path, coverage_paths=coverage_paths)
        cov_files_map: dict[str, float] = coverage_data.get("files", {})

        # Couplage par package/namespace
        pkg_coupling: dict[str, int] = {}
        for m in deps_res.get("package_graph", {}).get("metrics", []):
            pkg_coupling[m["node"]] = int(m.get("fan_in", 0)) + int(m.get("fan_out", 0))

        # Heuristiques par fichier
        heur_by_file: Counter[str] = Counter()
        for rule in heur_res.get("heuristics", []):
            for match in rule.get("matches", []):
                heur_by_file[match["path"]] += 1

        # Métriques AST par fichier
        ast_by_file: dict[str, dict[str, Any]] = {
            m["path"]: m for m in ast_res.get("file_metrics", [])
        }

        items: list[dict[str, Any]] = []
        for path in iter_audit_files(root_path, extra_excludes=extra_excludes):
            if path.suffix.lower() not in (".java", ".cs", ".kt", ".py", ".ts", ".js"):
                continue
            rel = path.relative_to(root_path).as_posix()
            parts_lower = [p.lower() for p in Path(rel).parts]
            if "test" in parts_lower or "tests" in parts_lower:
                continue

            text = path.read_text(encoding="utf-8", errors="replace")
            line_count = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
            pkg_m = (
                JAVA_PACKAGE_RE.search(text)
                if path.suffix.lower() == ".java"
                else CS_NAMESPACE_RE.search(text)
            )
            pkg_name = pkg_m.group(1) if pkg_m else None
            coupling = pkg_coupling.get(pkg_name, 0) if pkg_name else 0

            ast_m = ast_by_file.get(rel, {})
            max_comp = int(ast_m.get("max_complexity", 1))
            ast_issues = int(ast_m.get("issues_count", 0))
            heur_hits = int(heur_by_file.get(rel, 0))
            git_touches = int(churn.get(rel, 0))
            cov_pct = match_file_coverage(rel, cov_files_map) if cov_files_map else None
            cov_penalty = round((50.0 - cov_pct) * 0.3, 1) if (cov_pct is not None and cov_pct < 50.0) else 0.0

            # Score transparent 0..100 (pondération taille + churn + complexité + alertes + couplage + sous-couverture)
            score = min(
                100.0,
                round(
                    min(20.0, line_count / 25.0)
                    + min(25.0, git_touches * 5.0)
                    + min(25.0, max(0, max_comp - 1) * 2.5)
                    + min(20.0, (ast_issues + heur_hits) * 4.0)
                    + min(10.0, coupling * 2.0)
                    + cov_penalty,
                    1,
                ),
            )

            reasons: list[str] = []
            if max_comp >= 10:
                reasons.append(f"complexité={max_comp}")
            if ast_issues + heur_hits > 0:
                reasons.append(f"alertes={ast_issues + heur_hits}")
            if git_touches > 1:
                reasons.append(f"churn={git_touches}")
            if coupling >= 2:
                reasons.append(f"couplage={coupling}")
            if cov_pct is not None and cov_pct < 50.0:
                reasons.append(f"couverture={cov_pct:.0f}%")
            if line_count >= 250:
                reasons.append(f"lignes={line_count}")

            items.append(
                {
                    "path": rel,
                    "lines": line_count,
                    "git_touches": git_touches,
                    "max_complexity": max_comp,
                    "ast_issues": ast_issues,
                    "heuristic_hits": heur_hits,
                    "total_alerts": ast_issues + heur_hits,
                    "package_coupling": coupling,
                    "line_coverage_pct": cov_pct,
                    "debt_risk_score": score,
                    "rationale": ", ".join(reasons) or "Fichier standard",
                }
            )

        items.sort(key=lambda x: (-x["debt_risk_score"], -x["total_alerts"], -x["lines"], x["path"]))
        return {
            "source": descriptor.model_dump(mode="json"),
            "total_files_scored": len(items),
            "coverage_summary": {
                "reports_parsed": coverage_data["reports_parsed"],
                "overall_line_coverage_pct": coverage_data["overall_line_coverage_pct"],
                "covered_lines": coverage_data["covered_lines"],
                "missed_lines": coverage_data["missed_lines"],
                "files_count": coverage_data["files_count"],
            },
            "co_change_couplings": co_changes,
            "hotspots": items[:top_n],
        }
