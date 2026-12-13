"""Connecteur Octopus Deploy lecture seule et registre de mapping Git/Déploiement validé.

Règles impératives (Sections 3.4, 3.6, 3.7, 5.3) :
- Le connecteur reste strictement en lecture seule (HTTP GET uniquement).
- Le mapping composant ↔ projet déploiement est explicite, versionné, historisé et doit être
  validé humainement (`status=VALIDATED`) avant d'utiliser les données comme preuves.
- Aucune correspondance n'est jamais déduite d'une simple similitude de nom.
- Aucune valeur de variable sensible (ou quelconque) Octopus n'est stockée ni rendue : seuls le
  nom, la sensibilité et la portée sont conservés.
- Une release créée n'est PAS une preuve de déploiement ; la version active d'un environnement
  est calculée exclusivement à partir du dernier déploiement terminé avec état `succeeded`.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.redaction import redact_text

from .models import (
    DeploymentArtifact,
    DeploymentExecution,
    DeploymentMapping,
    DeploymentRelease,
    DeploymentSnapshot,
    DeploymentSuccessMetrics,
    DeploymentVariableRef,
    EnvironmentActiveState,
    FactQualification,
    MappingHistoryEntry,
    MappingStatus,
)

_SENSITIVE_NAME_RE = re.compile(
    r"(?:secret|password|passwd|pwd|token|api[_-]?key|private[_-]?key|cert|credential|connectionstring|connstr)",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load_deployment_mappings(path: str | Path) -> list[DeploymentMapping]:
    """Charge la liste des mappings composant ↔ fournisseur de déploiement depuis YAML/JSON."""
    target = Path(path).expanduser().resolve()
    if not target.exists():
        return []
    raw_text = target.read_text(encoding="utf-8")
    data = yaml.safe_load(raw_text) if target.suffix.lower() in (".yml", ".yaml") else json.loads(raw_text)
    if not data:
        return []
    entries = data.get("mappings", []) if isinstance(data, dict) else data
    return [DeploymentMapping.model_validate(item) for item in entries if isinstance(item, dict)]


def save_deployment_mappings(path: str | Path, mappings: list[DeploymentMapping]) -> Path:
    """Enregistre le registre des mappings au format YAML lisible et versionnable."""
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "1.0.0",
        "mappings": [m.model_dump(mode="json") for m in mappings],
    }
    target.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return target


def manage_mapping_record(
    *,
    mapping_file: str | Path,
    action: str,
    component_id: str | None = None,
    provider: str = "octopus",
    instance_url: str | None = None,
    space_id: str | None = None,
    project_id: str | None = None,
    pipeline_ids: list[str] | None = None,
    actor: str = "architect",
    notes: str | None = None,
) -> dict[str, Any]:
    """Propose, valide, rejette ou liste les mappings Git ↔ Déploiement avec historique."""
    path = Path(mapping_file).expanduser().resolve()
    mappings = load_deployment_mappings(path)

    if action == "list":
        return {
            "mapping_file": str(path),
            "count": len(mappings),
            "mappings": [m.model_dump(mode="json") for m in mappings],
        }

    if not component_id or not component_id.strip():
        raise AuditError(ErrorCode.INVALID_INPUT, "Le paramètre `component_id` est requis pour gérer un mapping.")

    cid = component_id.strip()
    now = _now_iso()
    existing_idx = next(
        (
            i
            for i, m in enumerate(mappings)
            if m.component_id == cid
            and m.provider == provider
            and (project_id is None or m.project_id == project_id)
        ),
        None,
    )

    if action == "propose":
        if not project_id:
            raise AuditError(ErrorCode.INVALID_INPUT, "`project_id` est requis pour proposer un mapping.")
        if existing_idx is not None:
            m = mappings[existing_idx]
            prev = m.status
            m.instance_url = instance_url or m.instance_url
            m.space_id = space_id or m.space_id
            m.project_id = project_id
            if pipeline_ids is not None:
                m.pipeline_ids = list(pipeline_ids)
            m.status = MappingStatus.PROPOSED
            m.notes = notes or m.notes
            m.history.append(
                MappingHistoryEntry(
                    timestamp=now,
                    action="updated",
                    actor=actor,
                    previous_status=prev,
                    new_status=MappingStatus.PROPOSED,
                    notes=notes,
                )
            )
            updated = m
        else:
            updated = DeploymentMapping(
                component_id=cid,
                provider=provider,
                instance_url=instance_url,
                space_id=space_id,
                project_id=project_id,
                pipeline_ids=list(pipeline_ids or []),
                status=MappingStatus.PROPOSED,
                notes=notes,
                history=[
                    MappingHistoryEntry(
                        timestamp=now,
                        action="proposed",
                        actor=actor,
                        previous_status=None,
                        new_status=MappingStatus.PROPOSED,
                        notes=notes,
                    )
                ],
            )
            mappings.append(updated)
    elif action in ("validate", "reject"):
        if existing_idx is None:
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Aucun mapping existant pour le composant '{cid}' (provider='{provider}'). Proposez-le d'abord.",
            )
        updated = mappings[existing_idx]
        prev = updated.status
        new_status = MappingStatus.VALIDATED if action == "validate" else MappingStatus.REJECTED
        updated.status = new_status
        updated.validated_by = actor
        updated.validated_at = now
        if notes:
            updated.notes = notes
        updated.history.append(
            MappingHistoryEntry(
                timestamp=now,
                action="validated" if action == "validate" else "rejected",
                actor=actor,
                previous_status=prev,
                new_status=new_status,
                notes=notes,
            )
        )
    else:
        raise AuditError(ErrorCode.INVALID_INPUT, f"Action mapping inconnue : '{action}'.")

    save_deployment_mappings(path, mappings)
    return {
        "mapping_file": str(path),
        "action": action,
        "mapping": updated.model_dump(mode="json"),
    }


def resolve_component_mapping(
    component_id: str,
    mappings: list[DeploymentMapping],
    *,
    provider: str = "octopus",
) -> tuple[DeploymentMapping | None, list[str]]:
    """Résout le mapping d'un composant sans jamais inférer par similarité de nom.

    Retourne `(mapping_si_utilisable_ou_trouvé, liste_alertes)`.
    """
    issues: list[str] = []
    exact = [m for m in mappings if m.component_id == component_id and m.provider == provider]
    if not exact:
        issues.append(
            f"Aucun mapping explicite trouvé pour le composant '{component_id}' (fournisseur {provider}). "
            "Aucune déduction par similarité de nom n'est autorisée."
        )
        return None, issues

    validated = [m for m in exact if m.status == MappingStatus.VALIDATED]
    if len(validated) > 1:
        projects = ", ".join(str(m.project_id) for m in validated)
        issues.append(
            f"Mapping ambigu pour '{component_id}' : {len(validated)} projets validés ({projects}) "
            "sans consolidation explicite."
        )
        return validated[0], issues

    if len(validated) == 1:
        return validated[0], issues

    first = exact[0]
    if first.status == MappingStatus.PROPOSED:
        issues.append(
            f"Mapping proposé (non validé) pour '{component_id}' -> projet '{first.project_id}' : "
            "validation humaine requise avant d'utiliser les données comme preuves."
        )
    elif first.status == MappingStatus.REJECTED:
        issues.append(
            f"Mapping rejeté pour '{component_id}' -> projet '{first.project_id}' : "
            "les données de déploiement ne peuvent pas être rattachées."
        )
    return first, issues


def _normalize_state(raw_state: str | None) -> str:
    low = (raw_state or "").strip().lower()
    if low in ("success", "succeeded", "completed"):
        return "succeeded"
    if low in ("failed", "failure", "error"):
        return "failed"
    if low in ("executing", "running", "inprogress", "in_progress"):
        return "executing"
    if low in ("queued", "pending"):
        return "queued"
    if low in ("canceled", "cancelled"):
        return "canceled"
    if low in ("timedout", "timed_out", "timeout"):
        return "timed_out"
    return "unknown"


def _semver_key(version: str) -> tuple[int, ...] | None:
    nums = re.findall(r"\d+", version)
    if not nums:
        return None
    return tuple(int(n) for n in nums[:4])


def build_deployment_snapshot_from_raw(
    raw: dict[str, Any],
    *,
    provider: str = "octopus",
    period_days: int = 30,
) -> DeploymentSnapshot:
    """Normalise des données brutes Octopus (ou snapshot local) en modèle agnostique sans secrets."""
    releases: list[DeploymentRelease] = []
    for rel in raw.get("releases") or []:
        if not isinstance(rel, dict):
            continue
        pkgs = [
            DeploymentArtifact(
                package_id=str(p.get("package_id") or p.get("PackageId") or "unknown"),
                version=p.get("version") or p.get("Version"),
                feed=p.get("feed") or p.get("FeedId"),
            )
            for p in (rel.get("packages") or rel.get("SelectedPackages") or [])
            if isinstance(p, dict)
        ]
        releases.append(
            DeploymentRelease(
                release_id=str(rel.get("release_id") or rel.get("Id") or ""),
                version=str(rel.get("version") or rel.get("Version") or ""),
                channel=rel.get("channel") or rel.get("ChannelId"),
                created_at=rel.get("created_at") or rel.get("Assembled"),
                commit_sha=rel.get("commit_sha") or rel.get("CommitSha"),
                packages=pkgs,
            )
        )

    rel_by_id = {r.release_id: r for r in releases if r.release_id}

    executions: list[DeploymentExecution] = []
    for dep in raw.get("executions") or raw.get("deployments") or []:
        if not isinstance(dep, dict):
            continue
        rid = str(dep.get("release_id") or dep.get("ReleaseId") or "")
        rel_ref = rel_by_id.get(rid)
        rver = str(dep.get("release_version") or dep.get("ReleaseVersion") or (rel_ref.version if rel_ref else ""))
        csha = dep.get("commit_sha") or dep.get("CommitSha") or (rel_ref.commit_sha if rel_ref else None)
        executions.append(
            DeploymentExecution(
                deployment_id=str(dep.get("deployment_id") or dep.get("Id") or ""),
                release_id=rid,
                release_version=rver,
                environment=str(dep.get("environment") or dep.get("EnvironmentName") or dep.get("EnvironmentId") or "unknown"),
                channel=dep.get("channel") or dep.get("ChannelId") or (rel_ref.channel if rel_ref else None),
                state=_normalize_state(dep.get("state") or dep.get("State")),  # type: ignore[arg-type]
                started_at=dep.get("started_at") or dep.get("StartTime") or dep.get("Created"),
                completed_at=dep.get("completed_at") or dep.get("CompletedTime"),
                is_rollback=bool(dep.get("is_rollback") or dep.get("IsRollback") or False),
                commit_sha=csha,
                targets=[redact_text(str(t)).text for t in (dep.get("targets") or dep.get("SpecificMachineIds") or [])],
                target_roles=[redact_text(str(r)).text for r in (dep.get("target_roles") or dep.get("TargetRoles") or [])],
                steps=[redact_text(str(s)).text for s in (dep.get("steps") or dep.get("Steps") or [])],
            )
        )

    # Calcul des états actifs par environnement : UNIQUEMENT depuis les déploiements terminés `succeeded`
    by_env: dict[str, list[DeploymentExecution]] = {}
    for ex in executions:
        by_env.setdefault(ex.environment, []).append(ex)

    environments: list[EnvironmentActiveState] = []
    rollback_count = 0
    for env_name, env_execs in sorted(by_env.items()):
        ordered = sorted(env_execs, key=lambda e: e.completed_at or e.started_at or "")
        succeeded = [e for e in ordered if e.state == "succeeded"]
        # Détecter rollback si flag explicite ou régression de version semver par rapport au précédent succès
        env_rollback = any(e.is_rollback for e in ordered)
        if len(succeeded) >= 2:
            prev_v = _semver_key(succeeded[-2].release_version)
            curr_v = _semver_key(succeeded[-1].release_version)
            if prev_v and curr_v and curr_v < prev_v:
                succeeded[-1].is_rollback = True
                env_rollback = True
        rollback_count += sum(1 for e in ordered if e.is_rollback)

        last_attempt = ordered[-1] if ordered else None
        if succeeded:
            active = succeeded[-1]
            environments.append(
                EnvironmentActiveState(
                    environment=env_name,
                    active_version=active.release_version,
                    active_release_id=active.release_id,
                    active_deployment_id=active.deployment_id,
                    active_commit_sha=active.commit_sha,
                    deployed_at=active.completed_at or active.started_at,
                    last_attempt_state=last_attempt.state if last_attempt else None,
                    last_attempt_version=last_attempt.release_version if last_attempt else None,
                    rollback_detected=env_rollback,
                    qualification=FactQualification.OBSERVED,
                )
            )
        else:
            environments.append(
                EnvironmentActiveState(
                    environment=env_name,
                    active_version=None,
                    last_attempt_state=last_attempt.state if last_attempt else None,
                    last_attempt_version=last_attempt.release_version if last_attempt else None,
                    rollback_detected=env_rollback,
                    qualification=FactQualification.UNKNOWN,
                )
            )

    # Filtrage impératif des variables : JAMAIS de valeur conservée !
    variable_refs: list[DeploymentVariableRef] = []
    for var in raw.get("variables") or raw.get("variable_refs") or []:
        if not isinstance(var, dict):
            continue
        vname = str(var.get("name") or var.get("Name") or "").strip()
        if not vname:
            continue
        is_sens = bool(var.get("is_sensitive") or var.get("IsSensitive") or _SENSITIVE_NAME_RE.search(vname))
        raw_scopes = var.get("scopes") or var.get("Scope") or []
        if isinstance(raw_scopes, dict):
            scopes = [f"{k}:{','.join(str(x) for x in v)}" for k, v in raw_scopes.items() if v]
        elif isinstance(raw_scopes, list):
            scopes = [str(s) for s in raw_scopes]
        else:
            scopes = []
        variable_refs.append(
            DeploymentVariableRef(
                name=vname,
                is_sensitive=is_sens,
                scopes=scopes,
                usage=redact_text(str(var["usage"])).text if var.get("usage") else None,
            )
        )

    terminal = [e for e in executions if e.state in ("succeeded", "failed", "timed_out")]
    succ_n = sum(1 for e in terminal if e.state == "succeeded")
    fail_n = sum(1 for e in terminal if e.state in ("failed", "timed_out"))
    rate = round(100.0 * succ_n / len(terminal), 1) if terminal else None

    metrics = DeploymentSuccessMetrics(
        period_days=int(raw.get("period_days") or period_days),
        scope=str(raw.get("scope") or f"{len(environments)} environnement(s)"),
        total_deployments=len(terminal),
        succeeded_deployments=succ_n,
        failed_deployments=fail_n,
        rollback_count=rollback_count,
        success_rate_pct=rate,
    )

    return DeploymentSnapshot(
        provider=str(raw.get("provider") or provider),
        instance_url=raw.get("instance_url"),
        space_id=raw.get("space_id"),
        project_id=raw.get("project_id"),
        synced_at=str(raw.get("synced_at") or _now_iso()),
        releases=releases,
        executions=executions,
        environments=environments,
        variable_refs=variable_refs,
        success_metrics=metrics,
    )


def load_deployment_snapshot(path: str | Path) -> DeploymentSnapshot:
    """Charge un snapshot de déploiement local (JSON ou YAML) pour tests / air-gapped."""
    target = Path(path).expanduser().resolve()
    raw_text = target.read_text(encoding="utf-8")
    raw = yaml.safe_load(raw_text) if target.suffix.lower() in (".yml", ".yaml") else json.loads(raw_text)
    if not isinstance(raw, dict):
        raise AuditError(ErrorCode.INVALID_INPUT, f"Snapshot de déploiement invalide : '{target}'.")
    return build_deployment_snapshot_from_raw(raw)


class OctopusReadOnlyClient:
    """Client HTTP REST strictement en lecture seule (`GET` uniquement) pour Octopus Deploy."""

    def __init__(self, instance_url: str, api_key: str, *, timeout: int = 10) -> None:
        self.instance_url = instance_url.rstrip("/")
        self._api_key = api_key
        self.timeout = timeout

    def _get_json(self, path: str) -> Any:
        url = f"{self.instance_url}{path}"
        req = urllib.request.Request(
            url,
            headers={"X-Octopus-ApiKey": self._api_key, "Accept": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def fetch_project_snapshot(
        self,
        *,
        space_id: str,
        project_id: str,
        period_days: int = 30,
    ) -> DeploymentSnapshot:
        """Collecte releases, déploiements, environnements et noms de variables en lecture seule."""
        sp = urllib.parse.quote(space_id, safe="")
        pr = urllib.parse.quote(project_id, safe="")

        envs_payload = self._get_json(f"/api/{sp}/environments/all")
        env_names = {
            str(e.get("Id")): str(e.get("Name") or e.get("Id"))
            for e in (envs_payload if isinstance(envs_payload, list) else envs_payload.get("Items", []))
            if isinstance(e, dict)
        }

        rel_payload = self._get_json(f"/api/{sp}/projects/{pr}/releases?take=20")
        raw_releases = rel_payload.get("Items", []) if isinstance(rel_payload, dict) else []

        dep_payload = self._get_json(f"/api/{sp}/deployments?projects={pr}&take=40")
        raw_deps = dep_payload.get("Items", []) if isinstance(dep_payload, dict) else []
        for dep in raw_deps:
            if isinstance(dep, dict):
                eid = str(dep.get("EnvironmentId") or "")
                dep["EnvironmentName"] = env_names.get(eid, eid or "unknown")

        # Variables : récupérer uniquement les noms/scopes/sensibilité (jamais la valeur)
        raw_vars: list[dict[str, Any]] = []
        try:
            proj_payload = self._get_json(f"/api/{sp}/projects/{pr}")
            var_set_id = proj_payload.get("VariableSetId") if isinstance(proj_payload, dict) else None
            if var_set_id:
                vset = self._get_json(f"/api/{sp}/variables/{urllib.parse.quote(str(var_set_id), safe='')}")
                for v in (vset.get("Variables", []) if isinstance(vset, dict) else []):
                    if isinstance(v, dict):
                        raw_vars.append(
                            {
                                "Name": v.get("Name"),
                                "IsSensitive": bool(v.get("IsSensitive", False)),
                                "Scope": v.get("Scope") or {},
                            }
                        )
        except (urllib.error.URLError, OSError, ValueError):
            pass

        return build_deployment_snapshot_from_raw(
            {
                "provider": "octopus",
                "instance_url": self.instance_url,
                "space_id": space_id,
                "project_id": project_id,
                "synced_at": _now_iso(),
                "period_days": period_days,
                "releases": raw_releases,
                "deployments": raw_deps,
                "variables": raw_vars,
            },
            provider="octopus",
            period_days=period_days,
        )
