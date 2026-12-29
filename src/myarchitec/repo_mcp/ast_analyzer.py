"""Analyse AST multi-lignes (Java & C#) via `tree-sitter` sans faux positifs dans commentaires/chaînes."""

from __future__ import annotations

import ast as py_ast
from collections import Counter
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path
import re
from typing import Any

from tree_sitter import Language, Node, Parser
import tree_sitter_c_sharp as ts_csharp
import tree_sitter_java as ts_java

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source
from myarchitec.common.scan_cache import digest, remember, tree_digest

from .heuristics import is_audit_test_path, task_names

JAVA_LANGUAGE = Language(ts_java.language())
CSHARP_LANGUAGE = Language(ts_csharp.language())

JAVA_BRANCH_NODES = frozenset(
    {
        "if_statement",
        "for_statement",
        "enhanced_for_statement",
        "while_statement",
        "do_statement",
        "catch_clause",
        "ternary_expression",
        "switch_block_statement_group",
        "switch_rule",
    }
)

CS_BRANCH_NODES = frozenset(
    {
        "if_statement",
        "for_statement",
        "foreach_statement",
        "while_statement",
        "do_statement",
        "catch_clause",
        "conditional_expression",
        "switch_section",
        "switch_expression_arm",
    }
)

COMMENT_NODE_TYPES = frozenset({"line_comment", "block_comment", "comment"})


def _node_text(node: Node, src_bytes: bytes) -> str:
    return src_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _excerpt_line(text_lines: list[str], start_line: int, end_line: int | None = None) -> str:
    s = max(1, start_line)
    e = min(len(text_lines), end_line or start_line)
    raw = "\n".join(text_lines[s - 1 : min(e, s + 4)])
    return redact_text(raw).text[:240]


def _walk(node: Node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        if current.child_count:
            stack.extend(reversed(current.children))


def _cyclomatic_complexity(node: Node, src_bytes: bytes, branch_types: frozenset[str]) -> int:
    complexity = 1
    for cur in _walk(node):
        if cur.type in branch_types:
            complexity += 1
        elif cur.type == "binary_expression":
            txt = _node_text(cur, src_bytes)
            # Compter uniquement si opérateur logique direct
            for child in cur.children:
                if child.type in ("&&", "||"):
                    complexity += 1
                    break
            else:
                if "&&" in txt or "||" in txt:
                    # Ne compter que si aucun enfant n'est déjà un opérateur identifié
                    if any(c.type in ("&&", "||") for c in cur.children):
                        complexity += 1
    return complexity


def _is_empty_block(block_node: Node | None) -> bool:
    if block_node is None:
        return False
    for child in block_node.children:
        if child.type in ("{", "}", ";") or child.type in COMMENT_NODE_TYPES:
            continue
        return False
    return True


_ACCESSOR_RE = re.compile(r"^(?:get|set|is|has|with)[A-Z]|^(?:equals|hashCode|toString)$")


def _own_methods(methods: list[Node], raw: bytes) -> int:
    """Méthodes hors accesseurs : une entité de 100 lignes avec ses getters et setters n'est pas une classe volumineuse."""
    return sum(1 for m in methods if not ((name := m.child_by_field_name("name")) and _ACCESSOR_RE.match(_node_text(name, raw))
                                          and m.end_point[0] - m.start_point[0] <= 6))


def _is_blocking_receiver(node: Node | None, raw: bytes, tasks: set[str]) -> bool:
    """`.Result` bloque sur une tâche : le résultat d'un appel, ou une variable nommée comme une tâche. `context.Result` est une propriété."""
    if node is None:
        return False
    if node.type == "parenthesized_expression":
        return not any(c.type == "await_expression" for c in node.children)
    name = _node_text(node, raw)
    return node.type == "invocation_expression" or name in tasks or bool(re.search(r"[Tt]ask\w*$", name))


# Migrations Entity Framework : du code écrit par l'outil, dont la longueur ne dit rien de l'équipe.
_GENERATED_RE = re.compile(r"(?:^|/)Migrations/(?:.*/)?(?:\d{14}_[^/]+|[^/]*ModelSnapshot)\.cs$", re.I)


def _java_entity_names(files: list[Path]) -> set[str]:
    entities: set[str] = set()
    parser = Parser(JAVA_LANGUAGE)
    for path in files:
        if path.suffix.lower() != ".java":
            continue
        raw = path.read_bytes()
        tree = parser.parse(raw)
        for node in _walk(tree.root_node):
            if node.type == "class_declaration":
                mods = next((c for c in node.children if c.type == "modifiers"), None)
                name_node = node.child_by_field_name("name")
                if mods and name_node:
                    mod_txt = _node_text(mods, raw)
                    if re.search(r"@(?:jakarta\.persistence\.|javax\.persistence\.)?Entity\b", mod_txt):
                        entities.add(_node_text(name_node, raw))
    return entities


def _analyze_java_file(
    path: Path,
    rel_posix: str,
    entity_names: set[str],
    complexity_threshold: int,
    max_method_lines: int,
    max_class_lines: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    raw = path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    parser = Parser(JAVA_LANGUAGE)
    tree = parser.parse(raw)

    issues: list[dict[str, Any]] = []
    max_comp = 0
    method_count = 0

    for node in _walk(tree.root_node):
        if node.type == "class_declaration":
            name_node = node.child_by_field_name("name")
            cls_name = _node_text(name_node, raw) if name_node else path.stem
            cls_start = node.start_point[0] + 1
            cls_end = node.end_point[0] + 1
            cls_lines = cls_end - cls_start + 1

            body = node.child_by_field_name("body")
            cls_methods = (
                [c for c in body.children if c.type == "method_declaration"]
                if body is not None
                else []
            )
            if cls_lines > max_class_lines or _own_methods(cls_methods, raw) > 15:
                issues.append(
                    {
                        "rule_id": "AST-GOD-CLASS",
                        "req_id": "STD-004",
                        "language": "java",
                        "path": rel_posix,
                        "start_line": cls_start,
                        "end_line": cls_end,
                        "symbol": cls_name,
                        "message": f"Classe volumineuse ({cls_lines} lignes, {len(cls_methods)} méthodes).",
                        "excerpt": _excerpt_line(lines, cls_start),
                    }
                )

            mods = next((c for c in node.children if c.type == "modifiers"), None)
            is_controller = bool(
                mods and re.search(r"@(?:RestController|Controller)\b", _node_text(mods, raw))
            )
            if is_controller and entity_names:
                for m_node in cls_methods:
                    ret_node = m_node.child_by_field_name("type")
                    m_name_node = m_node.child_by_field_name("name")
                    if ret_node:
                        ret_txt = _node_text(ret_node, raw)
                        for ent in entity_names:
                            if re.search(rf"\b{re.escape(ent)}\b", ret_txt):
                                ln = m_node.start_point[0] + 1
                                issues.append(
                                    {
                                        "rule_id": "AST-ENTITY-EXPOSED",
                                        "req_id": "STD-008",
                                        "language": "java",
                                        "path": rel_posix,
                                        "start_line": ln,
                                        "end_line": ln,
                                        "symbol": _node_text(m_name_node, raw) if m_name_node else cls_name,
                                        "message": f"Le contrôleur '{cls_name}' expose directement l'entité '{ent}' ({ret_txt}).",
                                        "excerpt": _excerpt_line(lines, ln),
                                    }
                                )
                                break

        elif node.type == "method_declaration":
            method_count += 1
            m_name_node = node.child_by_field_name("name")
            m_name = _node_text(m_name_node, raw) if m_name_node else "method"
            m_start = node.start_point[0] + 1
            m_end = node.end_point[0] + 1
            m_lines = m_end - m_start + 1

            comp = _cyclomatic_complexity(node, raw, JAVA_BRANCH_NODES)
            max_comp = max(max_comp, comp)
            if comp >= complexity_threshold:
                issues.append(
                    {
                        "rule_id": "AST-COMPLEXITY",
                        "req_id": "STD-004",
                        "language": "java",
                        "path": rel_posix,
                        "start_line": m_start,
                        "end_line": m_end,
                        "symbol": m_name,
                        "complexity": comp,
                        "message": f"Complexité cyclomatique élevée ({comp} >= {complexity_threshold}) sur '{m_name}'.",
                        "excerpt": _excerpt_line(lines, m_start),
                    }
                )
            if m_lines > max_method_lines:
                issues.append(
                    {
                        "rule_id": "AST-LONG-METHOD",
                        "req_id": "STD-004",
                        "language": "java",
                        "path": rel_posix,
                        "start_line": m_start,
                        "end_line": m_end,
                        "symbol": m_name,
                        "message": f"Méthode longue ({m_lines} lignes > {max_method_lines}) : '{m_name}'.",
                        "excerpt": _excerpt_line(lines, m_start),
                    }
                )

            mods = next((c for c in node.children if c.type == "modifiers"), None)
            if mods:
                mod_txt = _node_text(mods, raw)
                if "@Transactional" in mod_txt and (
                    re.search(r"\bprivate\b", mod_txt) or re.search(r"\bfinal\b", mod_txt)
                ):
                    issues.append(
                        {
                            "rule_id": "AST-TRANSACTIONAL-INVALID",
                            "req_id": "STD-011",
                            "language": "java",
                            "path": rel_posix,
                            "start_line": m_start,
                            "end_line": m_start + 2,
                            "symbol": m_name,
                            "message": f"@Transactional sur méthode private/final '{m_name}' (ignoré par proxy Spring AOP).",
                            "excerpt": _excerpt_line(lines, m_start, m_start + 2),
                        }
                    )

        elif node.type == "catch_clause":
            body = node.child_by_field_name("body")
            if _is_empty_block(body):
                c_start = node.start_point[0] + 1
                c_end = node.end_point[0] + 1
                issues.append(
                    {
                        "rule_id": "AST-EMPTY-CATCH",
                        "req_id": "STD-006",
                        "language": "java",
                        "path": rel_posix,
                        "start_line": c_start,
                        "end_line": c_end,
                        "symbol": "catch",
                        "message": "Bloc catch vide (sans instruction exécutable).",
                        "excerpt": _excerpt_line(lines, c_start, c_end),
                    }
                )

    return issues, {
        "path": rel_posix,
        "language": "java",
        "lines": len(lines),
        "methods": method_count,
        "max_complexity": max_comp,
        "issues_count": len(issues),
    }


def _analyze_csharp_file(
    path: Path,
    rel_posix: str,
    complexity_threshold: int,
    max_method_lines: int,
    max_class_lines: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    raw = path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    tasks = task_names(text)
    parser = Parser(CSHARP_LANGUAGE)
    tree = parser.parse(raw)

    issues: list[dict[str, Any]] = []
    max_comp = 0
    method_count = 0

    for node in _walk(tree.root_node):
        if node.type == "class_declaration":
            name_node = node.child_by_field_name("name")
            cls_name = _node_text(name_node, raw) if name_node else path.stem
            cls_start = node.start_point[0] + 1
            cls_end = node.end_point[0] + 1
            cls_lines = cls_end - cls_start + 1
            body = node.child_by_field_name("body")
            cls_methods = (
                [c for c in body.children if c.type == "method_declaration"]
                if body is not None
                else []
            )
            if cls_lines > max_class_lines or len(cls_methods) > 15:
                issues.append(
                    {
                        "rule_id": "AST-GOD-CLASS",
                        "req_id": "STD-004",
                        "language": "csharp",
                        "path": rel_posix,
                        "start_line": cls_start,
                        "end_line": cls_end,
                        "symbol": cls_name,
                        "message": f"Classe volumineuse ({cls_lines} lignes, {len(cls_methods)} méthodes).",
                        "excerpt": _excerpt_line(lines, cls_start),
                    }
                )

        elif node.type == "method_declaration":
            method_count += 1
            m_name_node = node.child_by_field_name("name")
            m_name = _node_text(m_name_node, raw) if m_name_node else "Method"
            m_start = node.start_point[0] + 1
            m_end = node.end_point[0] + 1
            m_lines = m_end - m_start + 1

            comp = _cyclomatic_complexity(node, raw, CS_BRANCH_NODES)
            max_comp = max(max_comp, comp)
            if comp >= complexity_threshold:
                issues.append(
                    {
                        "rule_id": "AST-COMPLEXITY",
                        "req_id": "STD-004",
                        "language": "csharp",
                        "path": rel_posix,
                        "start_line": m_start,
                        "end_line": m_end,
                        "symbol": m_name,
                        "complexity": comp,
                        "message": f"Complexité cyclomatique élevée ({comp} >= {complexity_threshold}) sur '{m_name}'.",
                        "excerpt": _excerpt_line(lines, m_start),
                    }
                )
            if m_lines > max_method_lines:
                issues.append(
                    {
                        "rule_id": "AST-LONG-METHOD",
                        "req_id": "STD-004",
                        "language": "csharp",
                        "path": rel_posix,
                        "start_line": m_start,
                        "end_line": m_end,
                        "symbol": m_name,
                        "message": f"Méthode longue ({m_lines} lignes > {max_method_lines}) : '{m_name}'.",
                        "excerpt": _excerpt_line(lines, m_start),
                    }
                )

            mod_tokens = [_node_text(c, raw) for c in node.children if c.type == "modifier"]
            ret_node = node.child_by_field_name("returns")
            ret_txt = _node_text(ret_node, raw).strip() if ret_node else ""
            is_async = "async" in mod_tokens
            if is_async and ret_txt == "void":
                issues.append(
                    {
                        "rule_id": "AST-ASYNC-ANTIPATTERN",
                        "req_id": "STD-018",
                        "language": "csharp",
                        "path": rel_posix,
                        "start_line": m_start,
                        "end_line": m_start,
                        "symbol": m_name,
                        "message": f"Méthode 'async void {m_name}' (exceptions non capturables).",
                        "excerpt": _excerpt_line(lines, m_start),
                    }
                )

            body = node.child_by_field_name("body")
            if body is not None:
                for sub in _walk(body):
                    if sub.type == "member_access_expression":
                        member_name = sub.child_by_field_name("name")
                        member = _node_text(member_name, raw) if member_name else ""
                        if member == "Wait" or member == "Result" and _is_blocking_receiver(sub.child_by_field_name("expression"), raw, tasks):
                            ln = sub.start_point[0] + 1
                            issues.append(
                                {
                                    "rule_id": "AST-ASYNC-ANTIPATTERN",
                                    "req_id": "STD-018",
                                    "language": "csharp",
                                    "path": rel_posix,
                                    "start_line": ln,
                                    "end_line": ln,
                                    "symbol": m_name,
                                    "message": "Appel bloquant '.Result' / '.Wait()' (risque de deadlock / thread starvation).",
                                    "excerpt": _excerpt_line(lines, ln),
                                }
                            )

        elif node.type == "catch_clause":
            body = node.child_by_field_name("body")
            if _is_empty_block(body):
                c_start = node.start_point[0] + 1
                c_end = node.end_point[0] + 1
                issues.append(
                    {
                        "rule_id": "AST-EMPTY-CATCH",
                        "req_id": "STD-006",
                        "language": "csharp",
                        "path": rel_posix,
                        "start_line": c_start,
                        "end_line": c_end,
                        "symbol": "catch",
                        "message": "Bloc catch vide (sans instruction exécutable).",
                        "excerpt": _excerpt_line(lines, c_start, c_end),
                    }
                )

    return issues, {
        "path": rel_posix,
        "language": "csharp",
        "lines": len(lines),
        "methods": method_count,
        "max_complexity": max_comp,
        "issues_count": len(issues),
    }


def _py_cyclomatic(node: py_ast.AST) -> int:
    comp = 1
    for sub in py_ast.walk(node):
        if isinstance(sub, (py_ast.If, py_ast.For, py_ast.AsyncFor, py_ast.While, py_ast.ExceptHandler, py_ast.IfExp)):
            comp += 1
        elif isinstance(sub, py_ast.BoolOp):
            comp += max(1, len(sub.values) - 1)
        elif isinstance(sub, py_ast.comprehension):
            comp += 1 + len(sub.ifs)
        elif hasattr(py_ast, "match_case") and isinstance(sub, py_ast.match_case):
            comp += 1
    return comp


def _analyze_python_file(
    path: Path,
    rel_posix: str,
    complexity_threshold: int,
    max_method_lines: int,
    max_class_lines: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    issues: list[dict[str, Any]] = []
    max_comp = 0
    method_count = 0

    try:
        tree = py_ast.parse(text, filename=rel_posix)
    except SyntaxError:
        return issues, {
            "path": rel_posix,
            "language": "python",
            "lines": len(lines),
            "methods": 0,
            "max_complexity": 0,
            "issues_count": 0,
        }

    for node in py_ast.walk(tree):
        if isinstance(node, py_ast.ClassDef):
            c_start = node.lineno
            c_end = getattr(node, "end_lineno", c_start) or c_start
            if (c_end - c_start + 1) > max_class_lines:
                issues.append(
                    {
                        "rule_id": "AST-PY-003",
                        "req_ids": ["STD-002"],
                        "severity": "medium",
                        "path": rel_posix,
                        "start_line": c_start,
                        "end_line": c_end,
                        "symbol": node.name,
                        "message": f"God Class Python '{node.name}' ({c_end - c_start + 1} lignes > {max_class_lines}).",
                        "excerpt": _excerpt_line(lines, c_start),
                    }
                )
        elif isinstance(node, (py_ast.FunctionDef, py_ast.AsyncFunctionDef)):
            method_count += 1
            m_start = node.lineno
            m_end = getattr(node, "end_lineno", m_start) or m_start
            comp = _py_cyclomatic(node)
            max_comp = max(max_comp, comp)
            if comp > complexity_threshold:
                issues.append(
                    {
                        "rule_id": "AST-PY-001",
                        "req_ids": ["STD-002"],
                        "severity": "high" if comp >= complexity_threshold * 2 else "medium",
                        "path": rel_posix,
                        "start_line": m_start,
                        "end_line": m_end,
                        "symbol": node.name,
                        "message": f"Complexité cyclomatique élevée sur '{node.name}' ({comp} > {complexity_threshold}).",
                        "excerpt": _excerpt_line(lines, m_start),
                    }
                )
            if (m_end - m_start + 1) > max_method_lines:
                issues.append(
                    {
                        "rule_id": "AST-PY-002",
                        "req_ids": ["STD-002"],
                        "severity": "medium",
                        "path": rel_posix,
                        "start_line": m_start,
                        "end_line": m_end,
                        "symbol": node.name,
                        "message": f"Fonction Python longue '{node.name}' ({m_end - m_start + 1} lignes > {max_method_lines}).",
                        "excerpt": _excerpt_line(lines, m_start),
                    }
                )
        elif isinstance(node, py_ast.ExceptHandler):
            h_start = node.lineno
            h_end = getattr(node, "end_lineno", h_start) or h_start
            if node.type is None:
                issues.append(
                    {
                        "rule_id": "AST-PY-005",
                        "req_ids": ["STD-015"],
                        "severity": "medium",
                        "path": rel_posix,
                        "start_line": h_start,
                        "end_line": h_end,
                        "symbol": "except",
                        "message": "Clause `except:` sans type d'exception explicite.",
                        "excerpt": _excerpt_line(lines, h_start, h_end),
                    }
                )
            if len(node.body) == 1 and isinstance(node.body[0], py_ast.Pass):
                issues.append(
                    {
                        "rule_id": "AST-PY-004",
                        "req_ids": ["STD-015"],
                        "severity": "high",
                        "path": rel_posix,
                        "start_line": h_start,
                        "end_line": h_end,
                        "symbol": "except",
                        "message": "Bloc `except: pass` vide avalant l'erreur silencieusement.",
                        "excerpt": _excerpt_line(lines, h_start, h_end),
                    }
                )

    return issues, {
        "path": rel_posix,
        "language": "python",
        "lines": len(lines),
        "methods": method_count,
        "max_complexity": max_comp,
        "issues_count": len(issues),
    }


_TS_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_TS_LINE_COMMENT_RE = re.compile(r"//[^\n]*")
_TS_STRING_RE = re.compile(r"""(['"`])(?:\\.|(?!\1)[^\\\n])*\1""")
_TS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s+([A-Za-z_$][\w$]*)\s*\(|(?:public|private|protected)?\s*(?:static\s+)?(?:async\s+)?([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*(?::[^{;]+)?\{)"
)
_TS_BRANCH_RE = re.compile(r"\b(?:if|for|while|case|catch)\b|\?\s*[^:]+\s*:|&&|\|\|")
_TS_EMPTY_CATCH_RE = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}")
_TS_ANY_RE = re.compile(r":\s*any\b")


def _strip_ts_comments_and_strings(text: str) -> str:
    def _keep_newlines(m: re.Match[str]) -> str:
        return "\n" * m.group(0).count("\n")

    cleaned = _TS_BLOCK_COMMENT_RE.sub(_keep_newlines, text)
    cleaned = _TS_LINE_COMMENT_RE.sub("", cleaned)
    cleaned = _TS_STRING_RE.sub('""', cleaned)
    return cleaned


def _analyze_typescript_file(
    path: Path,
    rel_posix: str,
    complexity_threshold: int,
    max_method_lines: int,
    max_class_lines: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    raw_text = path.read_text(encoding="utf-8", errors="replace")
    lines = raw_text.splitlines()
    cleaned_lines = _strip_ts_comments_and_strings(raw_text).splitlines()
    issues: list[dict[str, Any]] = []
    max_comp = 0
    method_count = 0

    any_count = sum(len(_TS_ANY_RE.findall(ln)) for ln in cleaned_lines)
    if any_count >= 5:
        issues.append(
            {
                "rule_id": "AST-TS-005",
                "req_ids": ["STD-002"],
                "severity": "low",
                "path": rel_posix,
                "start_line": 1,
                "end_line": min(len(lines), 10),
                "symbol": path.stem,
                "message": f"Usage fréquent du type `any` ({any_count} occurrences) affaiblissant le typage statique.",
                "excerpt": _excerpt_line(lines, 1),
            }
        )

    cleaned_full = "\n".join(cleaned_lines)
    for m in _TS_EMPTY_CATCH_RE.finditer(cleaned_full):
        ln_no = cleaned_full[: m.start()].count("\n") + 1
        issues.append(
            {
                "rule_id": "AST-TS-004",
                "req_ids": ["STD-015"],
                "severity": "high",
                "path": rel_posix,
                "start_line": ln_no,
                "end_line": ln_no,
                "symbol": "catch",
                "message": "Bloc catch TypeScript vide (sans traitement d'erreur).",
                "excerpt": _excerpt_line(lines, ln_no),
            }
        )

    i = 0
    n_lines = len(cleaned_lines)
    while i < n_lines:
        ln = cleaned_lines[i]
        fm = _TS_FUNC_RE.match(ln)
        if fm and (fm.group(1) or fm.group(2)) not in ("if", "for", "while", "switch", "catch"):
            fname = fm.group(1) or fm.group(2)
            depth = ln.count("{") - ln.count("}")
            j = i
            while depth <= 0 and j + 1 < n_lines and "{" not in cleaned_lines[j]:
                j += 1
                depth += cleaned_lines[j].count("{") - cleaned_lines[j].count("}")
            while depth > 0 and j + 1 < n_lines:
                j += 1
                depth += cleaned_lines[j].count("{") - cleaned_lines[j].count("}")
            body_text = "\n".join(cleaned_lines[i : j + 1])
            comp = 1 + len(_TS_BRANCH_RE.findall(body_text))
            method_count += 1
            max_comp = max(max_comp, comp)
            if comp > complexity_threshold:
                issues.append(
                    {
                        "rule_id": "AST-TS-001",
                        "req_ids": ["STD-002"],
                        "severity": "high" if comp >= complexity_threshold * 2 else "medium",
                        "path": rel_posix,
                        "start_line": i + 1,
                        "end_line": j + 1,
                        "symbol": fname,
                        "message": f"Complexité cyclomatique élevée sur '{fname}' ({comp} > {complexity_threshold}).",
                        "excerpt": _excerpt_line(lines, i + 1),
                    }
                )
            if (j - i + 1) > max_method_lines:
                issues.append(
                    {
                        "rule_id": "AST-TS-002",
                        "req_ids": ["STD-002"],
                        "severity": "medium",
                        "path": rel_posix,
                        "start_line": i + 1,
                        "end_line": j + 1,
                        "symbol": fname,
                        "message": f"Fonction TypeScript longue '{fname}' ({j - i + 1} lignes > {max_method_lines}).",
                        "excerpt": _excerpt_line(lines, i + 1),
                    }
                )
        i += 1

    return issues, {
        "path": rel_posix,
        "language": "typescript",
        "lines": len(lines),
        "methods": method_count,
        "max_complexity": max_comp,
        "issues_count": len(issues),
    }


def analyze_code_ast(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    complexity_threshold: int = 10,
    max_method_lines: int = 80,
    max_class_lines: int = 400,
) -> dict[str, Any]:
    """Analyse AST précise (tree-sitter Java & C#) sans faux positifs dans commentaires/chaînes."""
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
        found = remember(
            digest("code-ast", tree_digest(root_path, extra_excludes), complexity_threshold, max_method_lines, max_class_lines),
            lambda: _analyze_tree(root_path, extra_excludes, complexity_threshold, max_method_lines, max_class_lines))
    return {"source": descriptor.model_dump(mode="json"), **found}


def _analyze_tree(root_path: Path, extra_excludes: Sequence[str], complexity_threshold: int, max_method_lines: int,
                  max_class_lines: int) -> dict[str, Any]:
    all_issues: list[dict[str, Any]] = []
    file_metrics: list[dict[str, Any]] = []
    rule_counts: Counter[str] = Counter()
    files = list(iter_audit_files(root_path, extra_excludes=extra_excludes))
    entity_names = _java_entity_names(files)

    for path in files:
        rel_posix = path.relative_to(root_path).as_posix()
        if is_audit_test_path(rel_posix) or _GENERATED_RE.search(rel_posix):
            continue

        suffix = path.suffix.lower()
        if suffix == ".java":
            issues, metrics = _analyze_java_file(
                path,
                rel_posix,
                entity_names,
                complexity_threshold,
                max_method_lines,
                max_class_lines,
            )
        elif suffix == ".cs":
            issues, metrics = _analyze_csharp_file(
                path,
                rel_posix,
                complexity_threshold,
                max_method_lines,
                max_class_lines,
            )
        elif suffix == ".py":
            issues, metrics = _analyze_python_file(
                path,
                rel_posix,
                complexity_threshold,
                max_method_lines,
                max_class_lines,
            )
        elif suffix in (".ts", ".tsx"):
            issues, metrics = _analyze_typescript_file(
                path,
                rel_posix,
                complexity_threshold,
                max_method_lines,
                max_class_lines,
            )
        else:
            continue

        file_metrics.append(metrics)
        all_issues.extend(issues)
        for iss in issues:
            rule_counts[iss["rule_id"]] += 1

    file_metrics.sort(key=lambda m: (-m["max_complexity"], -m["issues_count"], m["path"]))
    return {
        "files_analyzed": len(file_metrics),
        "total_issues": len(all_issues),
        "issues_by_rule": dict(sorted(rule_counts.items())),
        "issues": all_issues,
        "file_metrics": file_metrics,
    }
