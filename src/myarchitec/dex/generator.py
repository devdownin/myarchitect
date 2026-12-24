"""Production du dossier d'exploitation : ``dex.md``, ``dex-knowledge.json``, ``dex.docx`` et ``dex.html``.

Aucun LLM, aucune exécution, aucun accès réseau à la plateforme. Le dossier est toujours écrit, même non conforme :
c'est ce qui permet de le compléter. Seul un secret arrête la génération.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
import json
from pathlib import Path
from typing import Any

from myarchitec.common.code_notes import CodeNote
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.project import use_project
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.common.workspace import is_git_remote_url, prepare_output_dir

from .drafts import DRAFTS_FILENAME, drafts, drafts_yaml
from .facts import collect_facts
from .inputs import DEX_FILENAME, DexInput, load_dex_input, template
from .priorities import priorities
from .quality import assess, build_profile
from .render import render_dex_markdown
from .standard import STANDARD_REF, STANDARD_VERSION

SCHEMA_VERSION = "1.0"
DEX_FORMATS = ("md", "json", "docx", "html")
_ANSWER_TOPICS = ("application.objet", "application.criticite", "exploitation.deploiement", "exploitation.interruption", "exploitation.objectifs",
                  "exploitation.reprise", "securite.secrets", "securite.dependances", "securite.journalisation", "securite.reseau")


def generate_dex(source_path: str | Path, output_dir: str | Path, ref: str | None = None, extra_excludes: Sequence[str] = (),
                 project_name: str | None = None, formats: Sequence[str] | None = None, data_path: str | Path | None = None,
                 today: date | None = None) -> dict[str, Any]:
    """Écrit le DEX dans ``output_dir``, avec le fichier ``myarchitec.dex.yml`` à compléter s'il n'existe pas encore."""
    chosen = tuple(formats) if formats is not None else DEX_FORMATS
    if unknown := [f for f in chosen if f not in DEX_FORMATS]:
        raise AuditError(ErrorCode.INVALID_INPUT, f"Format(s) de DEX inconnu(s) : {', '.join(unknown)}. Attendu : {', '.join(DEX_FORMATS)}.")
    if not chosen:
        raise AuditError(ErrorCode.INVALID_INPUT, "Aucun format de DEX demandé.")
    day = today or date.today()
    local = None if is_git_remote_url(source_path) else Path(source_path).expanduser()
    local = local if local is not None and local.is_dir() else None
    out = prepare_output_dir(Path(output_dir), local, create_evidence=False, create_work=False)
    declared, input_file, notes = load_dex_input(local, out, data_path)
    with use_project(source_path, ref=ref, output_dirs=(out, out.parent)) as project:
        facts = collect_facts(source_path, ref=ref, extra_excludes=extra_excludes)
        facts["answers"] = {t: {**a.as_dict(), "stale": a.stale} for t in _ANSWER_TOPICS if (a := project.answers.get(t))}
        profile = build_profile(declared, facts)
        quality = assess(declared, facts, profile, day)
        quality["reserves"] = [*notes, *quality["reserves"]]
        need = quality["applicable"]
        proposed = {"procedures": drafts(project.code_notes, "procedure", need["procedures"], {p.id for p in declared.procedures}),
                    "incidents": drafts(project.code_notes, "incident", need["incidents"], {s.scenario for s in declared.incidents if s.scenario})}
        quality["priorities"] = priorities(declared, quality, proposed["procedures"], proposed["incidents"])
        k = {"schema_version": SCHEMA_VERSION, "standard": {"reference": STANDARD_REF, "version": STANDARD_VERSION},
             "project_name": project_name or declared.identity.name or project.config.project_name or facts["project_name"],
             "generated_at": day.isoformat(), "source": facts["source"], "input_file": input_file, "profile": profile, "quality": quality,
             "story": project.story.model_dump(mode="json", exclude_defaults=True) if project.story else None, "outdated_evidence": sorted(project.outdated),
             "code_notes": [n.model_dump(mode="json") for n in project.code_notes if n.kind in ("operation", "error", "security", "flow")],
             "drafts": {part: {key: n.model_dump(mode="json") for key, n in found.items()} for part, found in proposed.items()}}
        return _write(out, k, declared, facts, chosen, day)


def _write(out: Path, k: dict[str, Any], declared: DexInput, facts: dict[str, Any], formats: Sequence[str], day: date) -> dict[str, Any]:
    markdown = render_dex_markdown(k, declared, facts, day)
    files: dict[str, str] = {}
    warnings: list[str] = []
    if "md" in formats:
        (out / "dex.md").write_text(markdown, encoding="utf-8")
        files["md"] = str(out / "dex.md")
    if "json" in formats:
        payload = json.dumps({**k, "declared": declared.model_dump(mode="json", exclude_defaults=True), "facts": facts}, indent=2, ensure_ascii=False,
                             default=str)
        if found := contains_unredacted_secret(payload):
            raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, f"Secret détecté dans les données du DEX ({', '.join(found)}).")
        (out / "dex-knowledge.json").write_text(payload + "\n", encoding="utf-8")
        files["json"] = str(out / "dex-knowledge.json")
    if any(k["drafts"].values()):
        found = {part: {key: CodeNote.model_validate(n) for key, n in rows.items()} for part, rows in k["drafts"].items()}
        (out / DRAFTS_FILENAME).write_text(drafts_yaml(found["procedures"], found["incidents"]), encoding="utf-8")
        files["drafts"] = str(out / DRAFTS_FILENAME)
    else:
        (out / DRAFTS_FILENAME).unlink(missing_ok=True)
    if "docx" in formats:
        from .docx import write_dex_docx

        word = write_dex_docx(k, markdown, out)
        files["docx"] = word["path"]
        warnings += [word["warning"]] if word["warning"] else []
    if k["input_file"] is None:
        need = k["quality"]["applicable"]
        path = out / DEX_FILENAME
        path.write_text(template(need["procedures"], need["alerts"], need["incidents"]), encoding="utf-8")
        files["template"] = str(path)
    if "html" in formats:
        from .html import write_dex_html

        files["html"] = write_dex_html(k, render_dex_markdown(k, declared, facts, day, on_call_first=True), out)
    q = k["quality"]
    return {"project_name": k["project_name"], "generated_files": files, "warnings": warnings, "input_file": k["input_file"],
            "summary": {"score": q["score"], "level": q["level"], "verdict": q["verdict"], "status": q["status"], "ready": q["ready"],
                        "blocking": q["blocking"], "reserves": len(q["reserves"]), "missing_fields": q["missing_fields"], "deferred_fields": q["deferred_fields"], "priorities": [x["what"] for x in q["priorities"]],
                        "sections": [s["number"] for s in k["profile"]["sections"] if s["active"]]}}
