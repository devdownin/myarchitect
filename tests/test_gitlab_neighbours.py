"""Inclusions GitLab d'un autre projet, lues quand ce projet est cloné à côté."""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from myarchitec.repo_mcp.conformity import assess
from myarchitec.repo_mcp.conformity_gitlab import read_pipeline
from myarchitec.repo_mcp.gitlab_neighbours import neighbour_reader

SCAN = "scan:\n  script:\n    - trivy fs --exit-code 1 .\n  rules:\n    - if: $CI_PIPELINE_SOURCE == \"merge_request_event\"\n"
CI = "include:\n  - project: acme/outils/ci\n    ref: v1\n    file: /securite.yml\n"


def _git(folder: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.org", *args], check=True, capture_output=True)


def _repo(folder: Path, remote: str, files: dict[str, str]) -> Path:
    folder.mkdir(parents=True)
    _git(folder, "init", "-b", "main")
    _git(folder, "remote", "add", "origin", remote)
    _commit(folder, files)
    return folder


def _commit(folder: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, encoding="utf-8")
    _git(folder, "add", "-A")
    _git(folder, "commit", "-m", "x")
    _git(folder, "update-ref", "refs/remotes/origin/main", "HEAD")


@pytest.fixture
def pair(tmp_path: Path) -> tuple[Path, Path]:
    app = _repo(tmp_path / "shop" / "orders", "git@gitlab.acme.io:acme/shop/orders.git", {".gitlab-ci.yml": CI})
    tools = _repo(tmp_path / "gabarits", "https://gitlab.acme.io/acme/outils/ci.git", {"securite.yml": SCAN})
    _git(tools, "tag", "v1")
    return app, tools


def _proof(root: Path) -> tuple[list[str], list[str]]:
    found = assess(root)["STD-021"]
    return ([p["text"] for p in found["proved"] if p["text"].startswith("analyse des vuln")],
            [m["why"] for m in found["missing"] if m["text"].startswith("analyse des vuln")])


def test_la_version_demandee_est_lue_et_nommee(pair: tuple[Path, Path]) -> None:
    app, tools = pair
    _commit(tools, {"securite.yml": SCAN.replace("--exit-code 1 .", ". || true")})  # après l'étiquette demandée
    proved, _ = _proof(app)
    assert proved == ["analyse des vulnérabilités dans la CI (écrit dans `acme/outils/ci@v1:/securite.yml`, lu dans la copie locale de ce projet)"]
    site = next(p["sites"] for p in assess(app)["STD-021"]["proved"] if p["text"].startswith("analyse des vuln"))
    assert site == [{"path": ".gitlab-ci.yml", "line": 2}]  # la preuve citée reste dans le dépôt audité
    (app / ".gitlab-ci.yml").write_text(CI.replace("    ref: v1\n", ""), encoding="utf-8")
    assert _proof(app)[0] == []  # sans `ref`, la branche par défaut : son contrôle ne bloque plus


def test_ce_qui_manque_reste_non_lu(pair: tuple[Path, Path]) -> None:
    app, tools = pair
    (app / ".gitlab-ci.yml").write_text(CI.replace("v1", "v2"), encoding="utf-8")
    assert "securite.yml absent de la copie locale en version v2" in _proof(app)[1][0]
    (tools / "brouillon.yml").write_text(SCAN, encoding="utf-8")  # jamais enregistré dans Git
    (app / ".gitlab-ci.yml").write_text(CI.replace("securite", "brouillon"), encoding="utf-8")
    assert "brouillon.yml absent de la copie locale" in _proof(app)[1][0]
    (app / ".gitlab-ci.yml").write_text(CI.replace("acme/outils/ci", "acme/autre"), encoding="utf-8")
    assert "acme/autre@v1:/securite.yml (à cloner à côté du dépôt pour être lu)" in _proof(app)[1][0]


def test_un_projet_d_une_autre_instance_n_est_pas_pris(pair: tuple[Path, Path]) -> None:
    app, tools = pair
    _git(tools, "remote", "set-url", "origin", "https://gitlab.com/acme/outils/ci.git")
    assert neighbour_reader(app)("acme/outils/ci", "v1", "securite.yml")[0] is None


@pytest.mark.parametrize("ref", ["--help", "../x", "a b", "main:x", "v1^{tree}"])
def test_une_version_douteuse_n_atteint_pas_git(pair: tuple[Path, Path], ref: str) -> None:
    assert neighbour_reader(pair[0])("acme/outils/ci", ref, "securite.yml")[0] is None


def test_inclusions_en_chaine_et_parametres() -> None:
    files = {("acme/ci", "v1", "a.yml"): "include:\n  - local: /b.yml\nlint:\n  script: make lint\n", ("acme/ci", "v1", "b.yml"): SCAN,
             ("acme/ci", "v1", "c.yml"): "$[[ inputs.nom ]]:\n  script: x\n"}
    pipeline = read_pipeline({".gitlab-ci.yml": "include:\n  - project: acme/ci\n    ref: v1\n    file: [a.yml, c.yml]\n"
                                                "  - {project: acme/ci, file: a.yml, inputs: {x: 1}}\nlint:\n  allow_failure: true\n"}.get,
                             projects=lambda p, r, f: (files.get((p, r, f)), "absent"))
    assert pipeline is not None
    jobs = {j.name: j for j in pipeline.jobs}
    assert (jobs["scan"].path, jobs["scan"].borrowed, jobs["scan"].run) == (".gitlab-ci.yml", "acme/ci@v1:/b.yml", "trivy fs --exit-code 1 .")
    assert jobs["lint"].optional  # le dépôt qui inclut l'emporte
    assert pipeline.unread == ["acme/ci@v1:/c.yml (paramètres `inputs` non remplacés)", "acme/ci"]
    assert pipeline.paths == [".gitlab-ci.yml"]
