"""Moteur de template Handlebars-compatible strict pour Argos Architect Auto-DAT Engine.

Grammaire unique supportée :
- `{{path}}` (échappé si mode HTML, nettoyé en Markdown)
- `{{{path}}}` (brut, ex. blocs YAML/Mermaid pré-validés)
- `{{!-- commentaire --}}`
- `{{#if expr}}...{{else}}...{{/if}}`
- `{{#unless expr}}...{{else}}...{{/unless}}`
- `{{#each list}}...{{else}}...{{/each}}` avec `this`, `@index`, `@first`, `@last` et `../`

Invariants bloquants :
- Syntaxe mixte (`#IF`, `#EACH`, `ELSE` hors balises Handlebars) rejetée à la compilation.
- Balises non fermées ou fermetures croisées rejetées à la compilation.
- Collections vides / valeurs absentes / `None` gérés explicitement (jamais `"None"`).
- Zéro balise mal formée dans le texte du template. Les valeurs ne sont pas concernées : un `{{ VAR }}` lu dans un
  dépôt (Jinja, Ansible, Helm) est une donnée, restituée telle quelle et jamais réinterprétée.
- Zéro secret non masqué (`contains_unredacted_secret`) dans le rendu final.
"""

from __future__ import annotations

from dataclasses import dataclass
import html
import re
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.redaction import contains_unredacted_secret

_TOKEN_RE = re.compile(
    r"\{\{!--.*?--\}\}|\{\{\{([^{}]+?)\}\}\}|\{\{([^{}]+?)\}\}",
    re.DOTALL,
)
_LEGACY_DIRECTIVE_RE = re.compile(r"(?m)^\s*#(?:IF|EACH|ENDIF|ENDEACH|ELSE)\b")
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_MALFORMED_TAG_RE = re.compile(r"\{\{[^\n]{0,120}")


class TemplateRenderError(AuditError):
    """Erreur de compilation ou de rendu d'un template DAT."""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.VALIDATION_FAILED, message, details)


@dataclass
class _TextNode:
    text: str


@dataclass
class _VarNode:
    expr: str
    raw: bool


@dataclass
class _BlockNode:
    kind: str  # "if" | "unless" | "each"
    expr: str
    body: list[Any]
    else_body: list[Any]


def _is_truthy(val: Any) -> bool:
    if val is None or val is False:
        return False
    if isinstance(val, (str, list, tuple, dict, set)):
        return len(val) > 0
    return bool(val)


def _resolve_expr(expr: str, stack: list[dict[str, Any]]) -> Any:
    raw = expr.strip()
    if not raw:
        return None
    if raw == "this":
        return stack[-1].get("this")

    depth = 0
    path = raw
    while path.startswith("../"):
        depth += 1
        path = path[3:]

    frame_idx = len(stack) - 1 - depth
    if frame_idx < 0:
        return None

    parts = path.split(".")
    # Cherche dans le frame ciblé, puis remonte la pile si non préfixé par ../
    search_indices = [frame_idx] if depth > 0 else list(range(len(stack) - 1, -1, -1))
    for idx in search_indices:
        frame = stack[idx]
        cur: Any = frame
        # Special meta keys like @index, @first, @last
        if len(parts) == 1 and parts[0] in frame:
            return frame[parts[0]]
        # Try frame["this"] first if frame["this"] is a dict/object
        target = frame.get("this")
        if isinstance(target, dict) and parts[0] in target:
            cur = target
        elif parts[0] in frame:
            cur = frame
        else:
            continue

        found = True
        for part in parts:
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            elif hasattr(cur, part) and not part.startswith("_"):
                cur = getattr(cur, part)
            else:
                found = False
                break
        if found:
            return cur
    return None


def _compile_template(template: str) -> list[Any]:
    if _LEGACY_DIRECTIVE_RE.search(template):
        raise TemplateRenderError(
            "Syntaxe de template non conforme détectée (#IF/#EACH hors grammaire Handlebars)."
        )

    root: list[Any] = []
    # stack entries: (kind, expr, body_list, else_list, in_else)
    block_stack: list[list[Any]] = []

    def _current_target() -> list[Any]:
        if not block_stack:
            return root
        top = block_stack[-1]
        return top[3] if top[4] else top[2]

    pos = 0
    for match in _TOKEN_RE.finditer(template):
        start, end = match.span()
        if start > pos:
            _current_target().append(_TextNode(template[pos:start]))
        pos = end

        full = match.group(0)
        if full.startswith("{{!--"):
            continue
        raw_expr = match.group(1)
        if raw_expr is not None:
            _current_target().append(_VarNode(raw_expr.strip(), raw=True))
            continue

        tag = (match.group(2) or "").strip()
        if tag.startswith("#if "):
            block_stack.append(["if", tag[4:].strip(), [], [], False])
        elif tag.startswith("#unless "):
            block_stack.append(["unless", tag[8:].strip(), [], [], False])
        elif tag.startswith("#each "):
            block_stack.append(["each", tag[6:].strip(), [], [], False])
        elif tag == "else":
            if not block_stack:
                raise TemplateRenderError("Balise {{else}} rencontrée en dehors d'un bloc.")
            if block_stack[-1][4]:
                raise TemplateRenderError("Balise {{else}} dupliquée dans le même bloc.")
            block_stack[-1][4] = True
        elif tag.startswith("/"):
            close_kind = tag[1:].strip()
            if not block_stack:
                raise TemplateRenderError(f"Balise de fermeture inattendue '{{{{/{close_kind}}}}}' sans ouverture.")
            open_kind, expr, body, else_body, _ = block_stack.pop()
            if open_kind != close_kind:
                raise TemplateRenderError(
                    f"Fermeture croisée : bloc '{{{{#{open_kind}}}}}' fermé par '{{{{/{close_kind}}}}}'."
                )
            _current_target().append(_BlockNode(open_kind, expr, body, else_body))
        elif tag.startswith("#"):
            raise TemplateRenderError(f"Directive Handlebars inconnue : '{{{{{tag}}}}}'")
        else:
            _current_target().append(_VarNode(tag, raw=False))

    if pos < len(template):
        _current_target().append(_TextNode(template[pos:]))

    if block_stack:
        unclosed = ", ".join(f"{{{{#{b[0]} {b[1]}}}}}" for b in block_stack)
        raise TemplateRenderError(f"Bloc(s) Handlebars non fermé(s) : {unclosed}")

    return root


def _format_scalar(value: Any, *, raw: bool, escape_html: bool) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (list, tuple)):
        items = [str(x).strip() for x in value if x is not None and str(x).strip()]
        if len(items) > 1 and any(item.endswith(".") for item in items[:-1]):
            text = " ".join(items)
        else:
            text = ", ".join(items)
    else:
        text = str(value)
    if raw:
        return text
    if escape_html:
        return html.escape(text, quote=True)
    # En Markdown, éviter les sauts de ligne cassant les cellules de tableau sans altérer le texte normal
    return text


def _render_nodes(nodes: list[Any], stack: list[dict[str, Any]], *, escape_html: bool) -> str:
    out: list[str] = []
    for node in nodes:
        if isinstance(node, _TextNode):
            out.append(node.text)
        elif isinstance(node, _VarNode):
            val = _resolve_expr(node.expr, stack)
            out.append(_format_scalar(val, raw=node.raw, escape_html=escape_html))
        elif isinstance(node, _BlockNode):
            val = _resolve_expr(node.expr, stack)
            if node.kind == "if":
                branch = node.body if _is_truthy(val) else node.else_body
                out.append(_render_nodes(branch, stack, escape_html=escape_html))
            elif node.kind == "unless":
                branch = node.body if not _is_truthy(val) else node.else_body
                out.append(_render_nodes(branch, stack, escape_html=escape_html))
            elif node.kind == "each":
                if isinstance(val, (list, tuple)) and len(val) > 0:
                    total = len(val)
                    for idx, item in enumerate(val):
                        frame: dict[str, Any] = {
                            "this": item,
                            "@index": idx,
                            "@number": idx + 1,
                            "@first": idx == 0,
                            "@last": idx == total - 1,
                        }
                        if isinstance(item, dict):
                            frame.update(item)
                        stack.append(frame)
                        try:
                            out.append(_render_nodes(node.body, stack, escape_html=escape_html))
                        finally:
                            stack.pop()
                else:
                    out.append(_render_nodes(node.else_body, stack, escape_html=escape_html))
    return "".join(out)


def _static_text(nodes: list[Any]) -> str:
    """Le texte écrit dans le template, sans aucune valeur du contexte."""
    out: list[str] = []
    for node in nodes:
        if isinstance(node, _TextNode):
            out.append(node.text)
        elif isinstance(node, _BlockNode):
            out += [_static_text(node.body), _static_text(node.else_body)]
    return "".join(out)


def render_dat_template(
    template: str,
    context: dict[str, Any],
    *,
    escape_html: bool = False,
    forbid_residual_placeholders: bool = True,
    forbid_secrets: bool = True,
) -> str:
    """Compile et rend un template Handlebars DAT avec vérifications bloquantes."""
    ast = _compile_template(template)
    if forbid_residual_placeholders:
        # Sur le template seul : le rendu contient aussi des valeurs lues dans les dépôts, où `{{ VAR }}` est légitime.
        residuals = _MALFORMED_TAG_RE.findall(_FENCED_CODE_RE.sub("", _static_text(ast)))
        if residuals:
            raise TemplateRenderError(
                f"Balise(s) mal formée(s) dans le template DAT : {', '.join(residuals[:5])}",
                {"residuals": residuals[:10]},
            )

    root_frame = dict(context)
    root_frame["this"] = context
    rendered = _render_nodes(ast, [root_frame], escape_html=escape_html)

    if forbid_secrets:
        secrets = contains_unredacted_secret(rendered)
        if secrets:
            raise TemplateRenderError(
                f"Secret(s) non masqué(s) bloqué(s) dans le rendu DAT : {', '.join(secrets)}",
                {"secret_types": secrets},
            )

    return rendered
