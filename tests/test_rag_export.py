"""Tests de l'export du corpus Markdown d'Argos Architect vers Argos RAG."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
import sys

import pytest

from myarchitec.cli import main as cli_main
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.rag_export import RAG_SCHEMA_VERSION, export_rag_corpus


def _fixed_now() -> datetime:
    return datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)


def _write_catalog(repo: Path, name: str = "order-service", system: str = "checkout", owner: str = "team-orders") -> None:
    (repo / "catalog-info.yaml").write_text(
        f"""apiVersion: backstage.io/v1alpha1
kind: Component
metadata:
  name: {name}
spec:
  type: service
  system: system:default/{system}
  owner: {owner}
""",
        encoding="utf-8",
    )


def _populate_audit(audit_dir: Path) -> None:
    (audit_dir / "dex").mkdir(parents=True)
    (audit_dir / "dex" / "dex.md").write_text("# Dossier d'exploitation\n\n## Procédure d'escalade\nRelancer le consumer.\n", encoding="utf-8")
    (audit_dir / "dex" / "dex.html").write_text("<html>ignored</html>", encoding="utf-8")
    (audit_dir / "dex" / "dex.docx").write_bytes(b"PK\x03\x04")
    (audit_dir / "dat").mkdir(parents=True)
    (audit_dir / "dat" / "dat.md").write_text("# DAT arc42\n\nFlux Kafka `orders.created`.\n", encoding="utf-8")
    (audit_dir / "daa").mkdir(parents=True)
    (audit_dir / "daa" / "daa.md").write_text("# DAA\n\nCouches applicatives.\n", encoding="utf-8")
    (audit_dir / "specs").mkdir(parents=True)
    (audit_dir / "specs" / "01-project-overview.md").write_text("# Vue d'ensemble\n", encoding="utf-8")
    (audit_dir / "adr").mkdir(parents=True)
    (audit_dir / "adr" / "ADR-001-kafka.md").write_text("# ADR 001\n", encoding="utf-8")
    (audit_dir / "work").mkdir(parents=True)
    (audit_dir / "work" / "scratch.md").write_text("# Doit être ignoré\n", encoding="utf-8")
    (audit_dir / "dossier-index.md").write_text("# Index du dossier\n", encoding="utf-8")


def test_export_rag_corpus_with_catalog_info_and_deduplication(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _write_catalog(repo)
    audit = tmp_path / "audit-output"
    _populate_audit(audit)

    result = export_rag_corpus(audit, source_path=repo, commit="abc1234", now=_fixed_now)

    assert result["schema"] == RAG_SCHEMA_VERSION
    assert result["component_id"] == "order-service"
    assert result["system"] == "checkout"
    assert result["owner"] == "team-orders"
    assert result["commit"] == "abc1234"
    assert result["exported_count"] == 6
    by_type = {d["source_file"]: d["doc_type"] for d in result["documents"]}
    assert by_type == {
        "adr/ADR-001-kafka.md": "ADR",
        "daa/daa.md": "DAA",
        "dat/dat.md": "DAT",
        "dex/dex.md": "DEX",
        "dossier-index.md": "DOSSIER",
        "specs/01-project-overview.md": "SPEC",
    }

    dex_out = audit / "rag" / "order-service" / "dex" / "dex.md"
    text = dex_out.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    assert 'argos_schema: "argos-rag-doc/v1"' in text
    assert 'argos_component_id: "order-service"' in text
    assert 'argos_system: "checkout"' in text
    assert 'argos_owner: "team-orders"' in text
    assert 'argos_doc_type: "DEX"' in text
    assert 'argos_commit_sha: "abc1234"' in text
    assert "## Procédure d'escalade" in text

    # Aucun doublon HTML/DOCX/work exporté
    assert not (audit / "rag" / "order-service" / "dex" / "dex.html").exists()
    assert not (audit / "rag" / "order-service" / "work").exists()
    assert (audit / "rag" / "order-service" / "_rag-manifest.json").is_file()


def test_export_rag_corpus_reconciles_stale_files_and_is_idempotent(tmp_path: Path) -> None:
    audit = tmp_path / "audit-output"
    _populate_audit(audit)
    rag_out = tmp_path / "rag-out"

    first = export_rag_corpus(audit, output_dir=rag_out, component_id="billing-api", commit="c1", now=_fixed_now)
    assert first["exported_count"] == 6
    assert first["removed_count"] == 0

    # Supprime un livrable et relance : l'ancien .md est nettoyé.
    (audit / "daa" / "daa.md").unlink()
    second = export_rag_corpus(audit, output_dir=rag_out, component_id="billing-api", commit="c2", now=_fixed_now)
    assert second["exported_count"] == 5
    assert second["removed"] == ["billing-api/daa/daa.md"]
    assert not (rag_out / "billing-api" / "daa" / "daa.md").exists()

    # Ré-export depuis un fichier portant déjà un frontmatter : pas de double frontmatter.
    (audit / "dex" / "dex.md").write_text(
        (rag_out / "billing-api" / "dex" / "dex.md").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    export_rag_corpus(audit, output_dir=rag_out, component_id="billing-api", commit="c3", now=_fixed_now)
    final_dex = (rag_out / "billing-api" / "dex" / "dex.md").read_text(encoding="utf-8")
    assert final_dex.count('argos_schema: "argos-rag-doc/v1"') == 1
    assert 'argos_commit_sha: "c3"' in final_dex


def test_export_rag_corpus_requires_declared_or_explicit_identity(tmp_path: Path) -> None:
    audit = tmp_path / "audit-output"
    _populate_audit(audit)

    with pytest.raises(AuditError) as exc_info:
        export_rag_corpus(audit)
    assert exc_info.value.code == ErrorCode.INVALID_INPUT


def test_export_rag_corpus_blocks_unredacted_secrets(tmp_path: Path) -> None:
    audit = tmp_path / "audit-output"
    (audit / "dex").mkdir(parents=True)
    # Token GitHub réaliste déclenchant contains_unredacted_secret
    (audit / "dex" / "dex.md").write_text(
        "# DEX\n\nTOKEN=ghp_1234567890abcdefghijklmnopqrstuvwxyz1234\n",
        encoding="utf-8",
    )

    with pytest.raises(AuditError) as exc_info:
        export_rag_corpus(audit, component_id="payments-api")
    assert exc_info.value.code == ErrorCode.SECRET_EXPOSURE_BLOCKED
    assert not (audit / "rag" / "payments-api").exists()


def test_cli_rag_export_json(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    audit = tmp_path / "audit-output"
    _populate_audit(audit)
    out = tmp_path / "rag-export"
    monkeypatch.setattr(sys, "argv", [
        "myarchitec", "rag-export", str(audit),
        "--out", str(out), "--component-id", "orders-api", "--system", "shop", "--json",
    ])
    code = cli_main()
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["component_id"] == "orders-api"
    assert payload["exported_count"] == 6
