"""Titre d'un cas d'usage : une action, puis la route ou l'outil entre parenthèses.

Le texte des développeurs passe d'abord. À défaut, le verbe vient du nom de la méthode ou du verbe HTTP, et l'objet
reste écrit comme dans le code, entre guillemets : rien n'est traduit ni deviné.
"""

from __future__ import annotations

import re
from typing import Any

MAX_TITLE = 110
_VERBS = {
    "Consulter": "get list find fetch read load show view retrieve", "Rechercher": "search query lookup", "Créer": "create add register new",
    "Enregistrer": "save store persist", "Modifier": "update edit modify patch set change", "Supprimer": "delete remove drop purge",
    "Lancer": "start launch run trigger execute", "Arrêter": "stop", "Annuler": "cancel", "Valider": "validate confirm", "Vérifier": "check verify",
    "Exporter": "export", "Importer": "import", "Télécharger": "download", "Déposer": "upload", "Envoyer": "send", "Publier": "publish",
    "Réinitialiser": "reset", "Tester": "test", "Générer": "generate", "Comparer": "compare", "Approuver": "approve",
    "Refuser": "reject", "Appliquer": "apply", "Retirer": "withdraw", "Activer": "activate enable", "Désactiver": "deactivate disable",
    "Basculer": "toggle", "Prévisualiser": "preview", "Analyser": "analyze analyse", "Construire": "build", "Oublier": "forget", "Rejouer": "replay",
    "Diagnostiquer": "diagnose", "Déduire": "infer deduce", "Proposer": "suggest", "Reprendre": "resume", "Décrire": "describe",
    "Rapprocher": "reconcile", "Calculer": "compute calculate", "Expédier": "ship", "Suivre": "trace track", "Actualiser": "refresh",
}
_BY_WORD = {word: verb for verb, words in _VERBS.items() for word in words.split()}
_BY_METHOD = {"GET": "Consulter", "HEAD": "Consulter", "PUT": "Modifier", "PATCH": "Modifier", "DELETE": "Supprimer"}
# Un nom déjà écrit en français se garde tel quel.
_FRENCH = frozenset("lister creer créer modifier supprimer rechercher consulter valider envoyer annuler enregistrer calculer obtenir ajouter".split())
_JOB_NOISE = re.compile(r"(?:Scheduler|Background|Hosted|Service|Worker|Job|Task|Runner)+$")


def words_of(name: str) -> list[str]:
    """`CancelOrderAsync` → cancel, order. Un sigle garde ses capitales."""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", re.sub(r"(?:Async|V\d+|Action)+$", "", name))
    return [w if w.isupper() and len(w) > 1 else w.lower() for w in re.sub(r"[_\W]+", " ", name).split()]


def _segments(route: str) -> list[str]:
    return [" ".join(words_of(re.sub(r"\.(?:html?|jspx?|aspx|do|json|xml)$", "", s))) for s in route.split("/") if s and "{" not in s and "*" not in s and not s.startswith((":", "<"))
            and not re.fullmatch(r"api|rest|v\d+(?:\.\d+)?", s, re.I)]


def first_sentence(text: str) -> str:
    """La première phrase, sans couper un mot : une description d'outil peut faire vingt lignes."""
    text = re.sub(r"\s+", " ", text).strip()
    text = re.split(r"(?<=[^\W\d_]{2}[.!?])\s+(?=[A-ZÀ-Ý`])", text, maxsplit=1)[0].rstrip(". ")
    if len(text) > MAX_TITLE:
        text = text[:MAX_TITLE].rsplit(" ", 1)[0].rstrip(",;:. ") + "…"
    return text[:1].upper() + text[1:]


def _action(symbol: str, method: str, route: str) -> str:
    words = words_of(symbol.rsplit(".", 1)[-1]) if "." in symbol else []
    parts = _segments(route)
    if len(words) > 1 and words[0] in _FRENCH:
        return " ".join(words).capitalize()
    verb = _BY_WORD.get(words[0], "") if words else ""
    # « GET /refresh-costs » lit des coûts d'actualisation, il n'actualise rien.
    if method in ("GET", "HEAD") and verb == "Actualiser":
        verb = ""
    if verb:
        if parts and (words[0] == parts[-1] or verb == _BY_WORD.get(parts[-1])):
            parts = parts[:-1]
        obj = " ".join(words[1:]) or " ".join(parts[-2:])
        if obj and verb == "Consulter" and len(words) < 2 and route.rstrip("/").endswith("}"):
            return f"Consulter un élément de « {obj} »"
        return f"{verb} « {obj} »" if obj else ""
    if verb := _BY_METHOD.get(method, ""):
        obj = " ".join(words) if len(words) > 1 else " ".join(parts[-2:])
        if obj and verb == "Consulter" and len(words) < 2 and route.rstrip("/").endswith("}"):
            return f"Consulter un élément de « {obj} »"
        return f"{verb} « {obj} »" if obj else ""
    if len(words) > 1:
        return " ".join(words)[:1].upper() + " ".join(words)[1:]
    return f"Soumettre « {' '.join(parts[-2:])} »" if method == "POST" and parts else ""


def http_title(det: dict[str, Any], method: str, route: str, symbol: str) -> str:
    label = f"{method} {route}"
    said = first_sentence(str(det.get("summary") or "")) or _action(symbol, method.upper(), route)
    return f"{said} ({label})" if said else label


def tool_title(det: dict[str, Any], tool: str, symbol: str) -> str:
    said = first_sentence(str(det.get("summary") or ""))
    if not said:
        words = words_of(symbol.rsplit(".", 1)[-1])
        verb = _BY_WORD.get(words[0], "") if len(words) > 1 else ""
        words = words[1:] if verb else words
        said = f"{verb or ('Consulter' if det.get('read_only') else 'Utiliser')} « {' '.join(words) or tool} »"
    return f"{said} (outil MCP {tool})"


def job_title(symbol: str) -> str:
    """`LagMetrics.refresh` → « Actualiser « lag metrics » » ; `PilotScheduler.cycle` → la tâche « pilot »."""
    owner, _, method = symbol.rpartition(".")
    owner = owner.rsplit(".", 1)[-1]
    name = " ".join(words_of(_JOB_NOISE.sub("", owner) or owner))
    words = words_of(method)
    verb = _BY_WORD.get(words[0], "") if words else ""
    if not name:
        return f"Tâche {symbol}"
    if verb and verb != "Lancer":
        return f"{verb} « {' '.join(words[1:]) or name} » (tâche {symbol})"
    return f"Exécuter la tâche « {name} » ({symbol})"
