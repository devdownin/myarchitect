"""Publication des manifestes dans le dépôt des manifestes (ARGOS A1.5)."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path

from myarchitec.common.manifest_hash import with_content_hash
from myarchitec.common.manifest_publish import events_as_key_value_lines, publish_manifests

FIXTURE = Path(__file__).parent / "fixtures" / "supervision-manifest" / "v1.json"


class FakeRepository:
    """Le dépôt de la pile de démo : un fichier par chemin, jamais réécrit, écriture sous jeton."""

    def __init__(self, token: str = "s3cret") -> None:
        self.token = token
        self.files: dict[str, bytes] = {}

    def __call__(self, method: str, url: str, body: bytes | None, token: str | None) -> tuple[int, bytes]:
        path = url.removeprefix("http://repo")
        if method == "GET":
            return (200, self.files[path]) if path in self.files else (404, b"")
        if token != self.token:
            return 401, b""
        if path in self.files:
            return 409, b""
        self.files[path] = body or b""
        return 201, b""


def _manifest(directory: Path, name: str = "order-service", commit: str = "3f2a9c1", **change) -> Path:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["source"]["commit"] = commit
    data.update(change)
    manifest = with_content_hash(data).model_dump(mode="json", exclude_none=True)
    path = directory / f"{name}.supervision-manifest.json"
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def _now() -> datetime:
    return datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def test_publie_le_manifeste_sa_signature_et_rend_l_evenement(tmp_path: Path) -> None:
    path = _manifest(tmp_path)
    path.with_name(path.name + ".sigstore.json").write_text("{}", encoding="utf-8")
    repo = FakeRepository()

    result = publish_manifests(tmp_path, "http://repo/", "s3cret", transport=repo, now=_now)

    assert result["published"] == 1
    assert set(repo.files) == {"/manifests/order-service/3f2a9c1.json", "/manifests/order-service/3f2a9c1.json.sigstore.json"}
    [event] = result["events"]
    assert event["location"] == "/manifests/order-service/3f2a9c1.json"
    assert event["signature"] == "/manifests/order-service/3f2a9c1.json.sigstore.json"
    assert event["published_at"] == "2026-12-10T12:00:00Z"
    key, value = events_as_key_value_lines(result["events"]).rstrip("\n").split("\t")
    assert key == "order-service" and json.loads(value)["content_hash"] == event["content_hash"]


def test_un_rejeu_ne_change_rien_et_n_emet_pas(tmp_path: Path) -> None:
    _manifest(tmp_path)
    repo = FakeRepository()
    publish_manifests(tmp_path, "http://repo", "s3cret", transport=repo, now=_now)

    again = publish_manifests(tmp_path, "http://repo", "s3cret", transport=repo, now=_now)

    assert again["already_published"] == 1 and again["events"] == []
    assert again["refused"] == 0


def test_meme_commit_autre_contrat_est_refuse(tmp_path: Path) -> None:
    repo = FakeRepository()
    _manifest(tmp_path / "a")
    publish_manifests(tmp_path / "a", "http://repo", "s3cret", transport=repo)
    _manifest(tmp_path / "b", environments={})

    result = publish_manifests(tmp_path / "b", "http://repo", "s3cret", transport=repo)

    assert result["refused"] == 1
    assert "un commit n'a qu'un contrat" in result["results"][0]["reason"]


def test_un_fichier_modifie_apres_l_export_n_est_pas_publie(tmp_path: Path) -> None:
    path = _manifest(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["nfrs"][0]["threshold"]["value"] = 999999
    path.write_text(json.dumps(data), encoding="utf-8")
    repo = FakeRepository()

    result = publish_manifests(tmp_path, "http://repo", "s3cret", transport=repo)

    assert result["refused"] == 1 and repo.files == {}
    assert "modifié après l'export" in result["results"][0]["reason"]


def test_sans_jeton_le_depot_refuse_et_aucun_evenement(tmp_path: Path) -> None:
    _manifest(tmp_path)

    result = publish_manifests(tmp_path, "http://repo", None, transport=FakeRepository())

    assert result["refused"] == 1 and result["events"] == []
    assert "401" in result["results"][0]["reason"]
