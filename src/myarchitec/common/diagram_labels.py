"""Noms et regroupements communs aux schémas : ce qui se répète est dit une fois, rien n'est tronqué."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence

_WORDS = re.compile(r"[^-_.:/\s]+[-_.:/\s]*")
HUB_MIN_USERS = 4
HUB_SHARE = 0.6


def shared_prefix(names: Iterable[str]) -> str:
    """Début commun à tous les noms, coupé entre deux mots ; vide à moins de trois noms ou si un nom n'y survit pas."""
    split = [_WORDS.findall(n) for n in dict.fromkeys(names)]
    if len(split) < 3:
        return ""
    common: list[str] = []
    for words in zip(*split, strict=False):
        if len(set(words)) > 1:
            break
        common.append(words[0])
    # Le nom égal au préfixe (paquet racine) garderait un titre vide : on lui laisse son dernier mot.
    while common and any(len(w) <= len(common) for w in split):
        common.pop()
    return "".join(common)


def package_labels(names: Sequence[str]) -> dict[str, str]:
    """Fin de nom la plus courte qui distingue chaque paquet : ``customers.web`` et ``vets.web``, pas deux fois ``web``."""
    parts = {n: n.split(".") for n in names}
    out: dict[str, str] = {}
    for n, p in parts.items():
        out[n] = next((s for k in range(1, len(p) + 1)
                       if not any(o != n and (q == p[-k:] or q[-k:] == p[-k:]) for o, q in parts.items()) and (s := ".".join(p[-k:]))), n)
    return out


def shared_services(services: Sequence[str], links: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """Services que presque tous les autres appellent (configuration, annuaire) -> leurs appelants.

    Les dessiner comme les autres noie le schéma sous des flèches identiques : ils sont cités une fois. Rien n'est
    regroupé si le schéma y perdait tous ses liens entre services.
    """
    known = set(services)
    pairs = {(a, b) for a, b in links if a != b and {a, b} <= known}
    out: dict[str, list[str]] = {}
    while True:
        users: dict[str, set[str]] = defaultdict(set)
        for a, b in pairs:
            users[b].add(a)
        calls = {a for a, _b in pairs}
        hub = next((s for s in services if s not in calls and len(users[s]) >= max(HUB_MIN_USERS, HUB_SHARE * (len(known) - 1))), None)
        if hub is None:
            return out
        left = {p for p in pairs if p[1] != hub}
        if not left:
            return out
        out[hub] = [s for s in services if s in users[hub]]
        pairs = left


def users_note(users: Sequence[str], others: int, label: dict[str, str]) -> str:
    if len(users) >= others:
        return f"utilisé par les {others} autres"
    return "utilisé par " + ", ".join(label.get(u, u) for u in users)
