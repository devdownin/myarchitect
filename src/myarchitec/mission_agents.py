"""Les agents qui déroulent une mission depuis la ligne de commande : Claude Code, ou l'agent Argos.

L'agent pilote, Argos Architect répond. Avec Claude Code, la boucle tourne ici, faute de processus résident : un appel
sans outil par étape. Avec Argos Supervisor, cette commande ne fait que lui confier la mission et en suivre l'avancement.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from typing import Any
import urllib.error
import urllib.request

from myarchitec.common.errors import AuditError, ErrorCode

from .mission import PHASES, next_mission_step, start_mission, submit_mission_step

AGENTS = ("claude", "argos")
ARGOS_URL_ENV = "MYARCHITEC_ARGOS_URL"
ARGOS_TOKEN_ENV = "MYARCHITEC_ARGOS_TOKEN"
MAX_ERRORS = 3
_CALL_TIMEOUT_S = 600


@dataclass
class Reply:
    """Ce qu'un moteur rend. Un nombre inconnu reste absent de ``usage``."""

    answer: dict[str, Any] | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    error: str = ""


Engine = Callable[[str, dict[str, Any], float], Reply]


def claude_engine(model: str | None = None) -> Engine:
    """Claude Code sans interface, sans outil et hors du dépôt : ni son CLAUDE.md ni ses fichiers ne changent la réponse."""
    binary = shutil.which("claude")
    if binary is None:
        raise AuditError(ErrorCode.TOOL_UNAVAILABLE, "Claude Code est introuvable : l'installer, ou lancer la mission dans l'agent Argos avec `--ai argos`.")

    def ask(prompt: str, schema: dict[str, Any], max_usd: float) -> Reply:
        command = [binary, "-p", "--output-format", "json", "--json-schema", json.dumps(schema), "--tools", "", "--setting-sources", "", "--strict-mcp-config",
                   "--no-session-persistence", "--max-budget-usd", f"{max(max_usd, 0.01):.2f}", *(["--model", model] if model else [])]
        with tempfile.TemporaryDirectory(prefix="myarchitec-mission-") as empty:
            try:
                # L'invite passe par l'entrée : elle dépasse souvent la taille permise à un argument.
                done = subprocess.run(command, input=prompt, capture_output=True, text=True, encoding="utf-8", timeout=_CALL_TIMEOUT_S, cwd=empty, check=False)
            except subprocess.TimeoutExpired:
                return Reply(error=f"pas de réponse de Claude Code en {_CALL_TIMEOUT_S} secondes")
        return read_claude(done.stdout, done.stderr)

    return ask


def read_claude(stdout: str, stderr: str = "") -> Reply:
    try:
        data = json.loads(stdout)
        used = data.get("usage") or {}
    except (ValueError, AttributeError):
        return Reply(error="Claude Code n'a pas rendu de JSON : " + (" ".join((stderr or stdout).split())[:200] or "sortie vide"))
    usage: dict[str, Any] = {"model": next(iter(data.get("modelUsage") or {}), "")}
    if "output_tokens" in used:
        usage["input_tokens"] = sum(int(used.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        usage["output_tokens"] = int(used["output_tokens"])
    if data.get("stop_reason"):
        usage["finish_reason"] = str(data["stop_reason"])
    if isinstance(data.get("total_cost_usd"), int | float):
        usage["cost_usd"] = data["total_cost_usd"]
    answer = data.get("structured_output")
    if data.get("is_error") or not isinstance(answer, dict):
        return Reply(usage=usage, error=" ".join(str(data.get("result") or data.get("subtype") or "réponse sans résultat structuré").split())[:300])
    return Reply(answer=answer, usage=usage)


def run_with_engine(source: str, output_dir: str | Path, engine: Engine, *, ref: str | None = None, depth: str | None = None, budget_usd: float | None = None,
                    progress: Callable[[str], None] | None = None, challenger: Engine | None = None) -> dict[str, Any]:
    """Déroule la mission jusqu'au bout, au budget, ou à la troisième panne de suite du modèle."""
    say = progress or (lambda _text: None)
    opened = start_mission(source, output_dir, ref=ref, depth=depth, budget_usd=budget_usd)
    folder, errors = opened["output_dir"], 0
    while True:
        step = next_mission_step(folder)
        if step["status"] == "done":
            return step
        money = step["progress"]["spending"]
        say(f"{PHASES[step['phase']]} : {step['title'][:100]} ({money['known_cost_usd']:.2f} $)")
        if not step["needs_model"]:
            while submit_mission_step(folder, step["step_id"])["status"] == "working":
                pass  # chaque appel attend déjà l'analyse
            continue
        ask = challenger if challenger and step["phase"] == "challenge" else engine
        reply = ask(step["prompt"], step["answer_schema"], money["limit_usd"] - money["known_cost_usd"])
        got = submit_mission_step(folder, step["step_id"], reply.answer, usage=reply.usage, error=reply.error)
        for r in got["refused"]:
            say(f"  refusé, {r['about'][:60]} : {r['reason'][:160]}")
        errors = errors + 1 if reply.error and not got.get("split") else 0
        if errors >= MAX_ERRORS:
            raise AuditError(ErrorCode.TOOL_UNAVAILABLE, f"Mission arrêtée, le modèle échoue : {reply.error}. Ce qui est fait est gardé ; relancer la même commande reprend ici.")


def _argos(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    base = os.environ.get(ARGOS_URL_ENV, "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise AuditError(ErrorCode.INVALID_INPUT, f"Adresse de l'agent Argos absente : renseigner {ARGOS_URL_ENV}, par exemple http://localhost:8081.")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token := os.environ.get(ARGOS_TOKEN_ENV, "").strip():
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(base + path, method=method, headers=headers, data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return dict(json.loads(response.read()))
    except urllib.error.HTTPError as exc:
        hints = {401: f"accès refusé, vérifier {ARGOS_TOKEN_ENV}", 403: "ce compte n'a pas le rôle OPERATOR", 404: "les missions y sont désactivées (`kex.agent.architect-mission.enabled`)"}
        detail = ""
        try:
            detail = str(json.loads(exc.read()).get("detail") or "")
        except (ValueError, AttributeError):
            pass
        raise AuditError(ErrorCode.TOOL_UNAVAILABLE, f"L'agent Argos répond {exc.code} : {detail or hints.get(exc.code, 'demande refusée')}.") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise AuditError(ErrorCode.TOOL_UNAVAILABLE, f"L'agent Argos ne répond pas à {base}.") from exc


def run_with_argos(source: str, output_dir: str | Path, *, ref: str | None = None, depth: str | None = None, budget_usd: float | None = None,
                   progress: Callable[[str], None] | None = None, every_s: float = 5.0) -> dict[str, Any]:
    """Confie la mission à l'agent Argos. Les chemins sont ceux que voit le serveur MCP auquel il est raccordé."""
    say = progress or (lambda _text: None)
    asked = {"source": source, "outputDir": str(output_dir), "ref": ref, "depth": depth, "budgetUsd": budget_usd}
    mission = _argos("POST", "/api/agent/architect/missions", {k: v for k, v in asked.items() if v is not None})
    said = ""
    while mission["status"] == "RUNNING":
        line = f"{mission.get('phase') or 'Démarrage'} : {mission.get('title') or ''}"
        if line != said:
            say(line)
            said = line
        time.sleep(every_s)
        mission = _argos("GET", f"/api/agent/architect/missions/{mission['id']}")
    if mission["status"] != "DONE":
        raise AuditError(ErrorCode.TOOL_UNAVAILABLE, f"L'agent Argos a arrêté la mission : {mission.get('message') or mission['status']}. La relancer reprend où elle s'est arrêtée.")
    return {"status": "done", "output_dir": mission["outputDir"], "agent": "argos", "mission_id": mission["id"], "progress": mission.get("progress") or {}}


__all__ = ["AGENTS", "Engine", "Reply", "claude_engine", "read_claude", "run_with_argos", "run_with_engine"]
