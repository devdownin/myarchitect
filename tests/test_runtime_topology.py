"""Déploiement déclaré : Kubernetes, Kustomize, Helm, Compose, et questions ouvertes du DAT."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from myarchitec.dat import generate_dat
from myarchitec.dat.models import RuntimeTopology, RuntimeWorkload
from myarchitec.dat.runtime_topology import build_runtime_topology, environment_of

K8S = """apiVersion: v1
kind: Service
metadata: {name: db}
spec: {ports: [{port: 5432}], selector: {app: pg}}
---
apiVersion: apps/v1
kind: StatefulSet
metadata: {name: pg}
spec:
  template:
    metadata: {labels: {app: pg}}
    spec: {containers: [{name: pg, image: "postgres:17"}]}
---
apiVersion: v1
kind: Service
metadata: {name: web}
spec: {ports: [{port: 80, targetPort: 8080}], selector: {app: web}}
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata: {name: web}
spec:
  tls: [{hosts: [shop.example.org]}]
  rules:
    - host: shop.example.org
      http: {paths: [{path: /, backend: {service: {name: web, port: {number: 80}}}}]}
---
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata: {name: web}
spec: {scaleTargetRef: {name: web}, minReplicas: 2, maxReplicas: 6}
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: web}
spec:
  replicas: 2
  template:
    metadata: {labels: {app: web}}
    spec:
      serviceAccountName: shop
      containers:
        - name: web
          image: registry.local:5000/shop
          env:
            - {name: DB_URL, value: "jdbc:postgresql://db:5432/shop"}
            - {name: DB_PASSWORD, value: "hunter2-visible"}
            - name: API
              valueFrom: {secretKeyRef: {name: shop-api, key: k}}
          readinessProbe: {httpGet: {path: /ready, port: 8080}}
---
apiVersion: batch/v1
kind: CronJob
metadata: {name: purge}
spec:
  schedule: "0 3 * * *"
  jobTemplate: {spec: {template: {spec: {containers: [{name: p, image: "shop-purge:1.2"}]}}}}
"""


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


def _topo(root: Path) -> RuntimeTopology:
    topo, diagrams = build_runtime_topology(root)
    assert topo is not None and all(d.syntax_valid for d in diagrams)
    return topo


def _load(topo: RuntimeTopology, name: str, env: str | None = None) -> RuntimeWorkload:
    return next(w for w in topo.workloads if w.name == name and w.environment == env)


def test_kubernetes_charges_liens_et_exposition(tmp_path: Path) -> None:
    topo = _topo(_write(tmp_path, {"k8s/all.yaml": K8S}))
    web = _load(topo, "web")
    assert (web.replicas, web.autoscaling, web.probes, web.service_account) == (2, "2 à 6", ["disponibilité"], "shop")
    assert web.secrets == ["shop-api"] and web.evidence == "k8s/all.yaml:33"
    # « db » est le Service ; le lien mène à la charge qu'il sert.
    assert [(d.target, d.reason, d.qualification.value) for d in web.depends_on] == [("pg", "variable DB_URL", "INFERRED")]
    assert _load(topo, "pg").role == "database" and _load(topo, "purge").schedule == "0 3 * * *"
    (ingress,) = [e for e in topo.exposures if e.external]
    assert (ingress.hosts, ingress.tls, ingress.targets) == (["shop.example.org"], True, ["web"])


def test_constats_sans_jamais_publier_de_valeur(tmp_path: Path) -> None:
    topo = _topo(_write(tmp_path, {"k8s/all.yaml": K8S}))
    found = {f.title: f for f in topo.findings}
    assert found["Secret écrit en clair dans un manifeste"].detail == "web.DB_PASSWORD"
    assert found["Image sans version fixe"].detail == "web"  # le port du registre n'est pas une version
    assert "Une seule instance déclarée" not in found and "Exposition HTTP sans TLS déclaré" not in found
    assert "hunter2" not in topo.model_dump_json()


def test_kustomize_surcouche_par_environnement(tmp_path: Path) -> None:
    topo = _topo(_write(tmp_path, {
        "deploy/base/app.yaml": "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: api}\nspec:\n  replicas: 1\n"
                                "  template: {spec: {containers: [{name: api, image: 'acme/api:dev'}]}}\n",
        "deploy/base/kustomization.yaml": "resources: [app.yaml]\n",
        "deploy/overlays/prod/kustomization.yaml": "namespace: shop\nresources: [../../base]\nreplicas: [{name: api, count: 4}]\n"
                                                   "images: [{name: acme/api, newTag: '2.1'}]\n"}))
    prod = _load(topo, "api", "prod")
    assert (prod.replicas, prod.images, prod.namespace) == (4, ["acme/api:2.1"], "shop")


def test_helm_valeurs_par_environnement_en_infere(tmp_path: Path) -> None:
    topo = _topo(_write(tmp_path, {
        "chart/Chart.yaml": "apiVersion: v2\nname: api\nappVersion: '3.0'\n",
        "chart/values.yaml": "image: {repository: acme/api}\nreplicaCount: 1\ningress: {enabled: false}\n",
        "chart/values-prod.yaml": "replicaCount: 3\ningress: {enabled: true, hosts: [{host: api.example.org}]}\n",
        "chart/templates/d.yaml": "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: {{ .Release.Name }}}\n"}))
    assert (_load(topo, "api").images, _load(topo, "api").qualification.value) == (["acme/api:3.0"], "INFERRED")
    assert _load(topo, "api", "prod").replicas == 3
    assert [e.environment for e in topo.exposures] == ["prod"]
    assert any("non rendue(s)" in x for x in topo.limits)


def test_helm_prefixe_commun_n_est_pas_une_image(tmp_path: Path) -> None:
    topo = _topo(_write(tmp_path, {
        "chart/Chart.yaml": "name: shop\n",
        "chart/values.yaml": "image: {registry: docker.io, repositoryPrefix: acme/shop-, tag: latest}\nservices: {api: {}}\nwait: {image: {repository: curlimages/curl}}\n"}))
    # La charte existe : ne pas conclure « aucun manifeste », mais ne rien inventer non plus.
    assert topo.workloads == [] and topo.findings == [] and len(topo.limits) == 1


def test_compose_dependances_et_absence_de_jugement(tmp_path: Path) -> None:
    topo = _topo(_write(tmp_path, {"docker-compose.yml": "services:\n  api:\n    build: .\n    depends_on: [cache]\n"
                                                         "    ports: ['8080:80']\n  cache:\n    image: redis\n"}))
    api = _load(topo, "api")
    assert (api.evidence, api.ports, [d.target for d in api.depends_on]) == ("docker-compose.yml:2", ["8080→80"], ["cache"])
    assert topo.findings == []


def test_yaml_illisible_et_depot_sans_manifeste(tmp_path: Path) -> None:
    assert build_runtime_topology(tmp_path) == (None, [])
    topo = _topo(_write(tmp_path, {"a.yaml": K8S, "b.yaml": "apiVersion: v1\nkind: Service\nmetadata: {name: {{ x }}\n"}))
    assert any(x.startswith("b.yaml:") for x in topo.limits)


@pytest.mark.parametrize(("path", "env"), [("overlays/prod/x.yaml", "prod"), ("values-staging.yaml", "staging"),
                                           ("docker-compose.dev.yml", "dev"), ("k8s/product.yaml", None)])
def test_environnement_lu_dans_le_chemin(path: str, env: str | None) -> None:
    assert environment_of(path) == env


def test_dat_montre_le_deploiement_et_pose_les_questions(tmp_path: Path) -> None:
    repo = _write(tmp_path / "shop", {"k8s/all.yaml": K8S, "pom.xml": "<project><artifactId>shop</artifactId></project>",
                                      "src/main/java/A.java": "class A {}"})
    res = generate_dat(repo, tmp_path / "out")["generated_files"]
    md, html = (Path(res[k]).read_text(encoding="utf-8") for k in ("md", "html"))
    data = json.loads(Path(res["json"]).read_text(encoding="utf-8"))
    assert "Déploiement — Kubernetes" in md and "| **web** | Deployment, application |" in md
    assert "Traitement planifié purge" in md and "Flux synchrone nominal" not in md
    security = md[md.index("## 8.") : md.index("## 9.")]
    assert "UNKNOWN" not in security and "Comptes de service Kubernetes déclarés : shop." in security
    # L'inconnue quitte le document, pas les données.
    assert any(a["qualification"] == "UNKNOWN" for a in data["security"]["axes"])
    recipients = {q["recipient"] for q in data["open_questions"]}
    assert {"Exploitation", "Sécurité", "Responsable des données"} <= recipients
    assert all(q["question"] in md for q in data["open_questions"])
    assert 'aria-label="Déploiement — Kubernetes"' in html
    assert "hunter2" not in md + html + json.dumps(data)


def test_dat_sans_manifeste_demande_ou_l_application_est_deployee(tmp_path: Path) -> None:
    repo = _write(tmp_path / "lib", {"src/main/java/A.java": "class A {}"})
    data = json.loads(Path(generate_dat(repo, tmp_path / "out")["generated_files"]["json"]).read_text(encoding="utf-8"))
    assert data["runtime"] is None
    assert data["open_questions"][0]["question"].startswith("Où l'application est-elle déployée")
