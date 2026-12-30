"""Rendu des chartes Helm : le langage des gabarits, les valeurs par environnement, et ce qui n'est pas rendu."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from myarchitec.dat.runtime_topology import build_runtime_topology
from myarchitec.dex.facts import collect_facts
from myarchitec.repo_mcp.conformity import assess
from myarchitec.repo_mcp.helm_render import chart_releases, render_chart

HELPERS = """{{- define "shop.fullname" -}}
{{- if contains .Chart.Name .Release.Name }}{{ .Release.Name }}{{ else }}{{ printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" }}{{ end }}
{{- end }}
"""
DEPLOYMENT = """{{- range $name, $svc := .Values.services }}
{{- if ne (toString $svc.enabled) "false" }}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ include "shop.fullname" $ }}-{{ $name }}
spec:
  replicas: {{ $svc.replicas | default $.Values.replicas }}
  template:
    spec:
      containers:
        - name: {{ $name }}
          image: "{{ $.Values.registry }}/{{ $name }}:{{ $svc.tag | default $.Chart.AppVersion }}"
          {{- with $svc.probes }}
          livenessProbe: {httpGet: {path: {{ .live | quote }}, port: 8080}}
          readinessProbe: {httpGet: {path: {{ .ready | quote }}, port: 8080}, periodSeconds: 5}
          {{- end }}
          resources:
            {{- toYaml $.Values.resources | nindent 12 }}
          env:
            - {name: DB_PASSWORD, valueFrom: {secretKeyRef: {name: shop-db, key: password}}}
{{- end }}
{{- end }}
"""
VALUES = """registry: registry.acme.io
replicas: 1
resources: {requests: {cpu: 100m, memory: 256Mi}, limits: {memory: 512Mi}}
services:
  orders: {tag: '2.1', probes: {live: /live, ready: /ready}}
  billing: {}
  legacy: {enabled: false}
"""
CHART = {
    "charts/shop/Chart.yaml": "apiVersion: v2\nname: shop\nversion: 1.0.0\nappVersion: '3.0'\n",
    "charts/shop/values.yaml": VALUES,
    "charts/shop/templates/_helpers.tpl": HELPERS,
    "charts/shop/templates/apps.yaml": DEPLOYMENT,
}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _render(template: str, values: str = "", **files: str) -> list[dict[str, Any]]:
    out = render_chart({"Chart.yaml": "name: t\n", "values.yaml": values, "templates/x.yaml": "kind: X\n" + template, **files})
    assert not out.unread, out.unread
    return [d for _f, _l, d in out.docs]


@pytest.mark.parametrize(("template", "values", "expected"), [
    ("v: {{ .Values.a.b | default 3 }}", "a: {}", 3),
    ("v: {{ if and .Values.a (not .Values.b) }}yes_{{ else if .Values.b }}no_{{ else }}none_{{ end }}", "a: true", "yes_"),
    ("v:{{ range $i, $x := .Values.l }}\n- {{ $i }}{{ $x | upper }}{{ end }}", "l: [a, b]", ["0A", "1B"]),
    ("v:\n  {{- toYaml .Values.m | nindent 2 }}", "m: {b: [1], a: x}", {"a": "x", "b": [1]}),
    ("v: {{ $x := 1 }}{{ range .Values.l }}{{ $x = add $x . }}{{ end }}{{ $x }}", "l: [2, 3]", 6),
    ("v: {{ tpl .Values.t . | quote }}", "t: '{{ .Values.n }}-b'\nn: a", "a-b"),
    ("v: {{ ternary \"a\" \"b\" (eq .Values.n 1) }}", "n: 1", "a"),
    ("v: {{ required \"n requis\" .Values.n }}", "n: 7", 7),
    ("v: {{ (.Values.a).b }}", "a: {b: 2}", 2),
    ("v: {{/* note */}}{{ `{{brut}}` | quote }}", "", "{{brut}}"),
    ("v: {{ printf \"%s:%d\" .Values.a 8080 }}", "a: h", "h:8080"),
    ("v: {{ .Values.vide }}", "", None),
])
def test_langage_des_gabarits(template: str, values: str, expected: object) -> None:
    assert _render(template, values)[0]["v"] == expected


@pytest.mark.parametrize(("template", "reason"), [
    ("v: {{ inconnue 1 }}", "fonction `inconnue` non lue"),
    ("v: {{ include \"commun.nom\" . }}", "gabarit « commun.nom » absent du dépôt"),
    ("v: {{ required \"image requise\" .Values.image }}", "image requise"),
    ("v: {{ .Values.a.b.c }}", "lu sur une valeur absente"),
    ("{{ if .Values.a }}", "`if` sans fin"),
])
def test_ce_qui_n_est_pas_rendu_est_dit(template: str, reason: str) -> None:
    out = render_chart({"Chart.yaml": "name: t\n", "templates/x.yaml": "kind: X\n" + template, "templates/y.yaml": "kind: Y\n"})
    assert [d["kind"] for _f, _l, d in out.docs] == ["Y"]  # un gabarit illisible n'empêche pas de lire les autres
    assert reason in out.unread["templates/x.yaml"]


@pytest.mark.parametrize("template", [
    "{{ range until 100000000 }}x{{ end }}",
    "{{ define \"a\" }}{{ include \"a\" . }}{{ end }}{{ include \"a\" . }}",
    "{{ range until 5000 }}{{ range until 5000 }}x{{ end }}{{ end }}",
    "v: {{ regexMatch \"(a+)+$\" \"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa!\" }}",
    "v: {{ repeat 1000000000 \"x\" }}",
])
def test_un_gabarit_sans_fin_est_arrete(template: str) -> None:
    assert "templates/x.yaml" in render_chart({"Chart.yaml": "name: t\n", "templates/x.yaml": template}).unread


def test_sous_charte_condition_et_dependance_absente() -> None:
    files = {
        "Chart.yaml": "name: app\ndependencies:\n- {name: cache, condition: cache.enabled}\n- {name: base, condition: base.enabled}\n- {name: postgresql}\n",
        "values.yaml": "global: {tier: gold}\ncache: {size: 3}\nbase: {enabled: false}\n",
        "charts/cache/Chart.yaml": "name: cache\n", "charts/cache/values.yaml": "size: 1\nport: 6379\n",
        "charts/cache/templates/c.yaml": "kind: Cache\nv: {{ .Values.global.tier }}-{{ .Values.size }}-{{ .Values.port }}\n",
        "charts/base/Chart.yaml": "name: base\n", "charts/base/templates/b.yaml": "kind: Base\n",
    }
    out = render_chart(files)
    assert [(d["kind"], d.get("v")) for _f, _l, d in out.docs] == [("Cache", "gold-3-6379")]
    assert out.absent == ["postgresql"]


def test_topologie_d_une_charte_rendue(tmp_path: Path) -> None:
    _write(tmp_path, {**CHART, "charts/shop/values-prod.yaml": "replicas: 3\nservices: {legacy: {enabled: true, tag: '1.0'}}\n",
                      "charts/shop/values-dev.yaml": "services: {billing: {tag: latest}}\n"})
    topo, _ = build_runtime_topology(tmp_path)
    assert topo is not None
    found = {(w.environment, w.name): w for w in topo.workloads}
    assert sorted(n for e, n in found if e is None) == ["shop-billing", "shop-orders"]
    assert sorted(n for e, n in found if e == "prod") == ["shop-billing", "shop-legacy", "shop-orders"]
    orders = found[("prod", "shop-orders")]
    assert (orders.platform, orders.kind, orders.replicas, orders.images, orders.secrets) == ("helm", "Deployment", 3, ["registry.acme.io/orders:2.1"], ["shop-db"])
    assert orders.probes == ["vivacité", "disponibilité"] and orders.qualification.value == "INFERRED"
    assert orders.evidence == "charts/shop/templates/apps.yaml:5"
    # La production est décrite : ni les valeurs par défaut (une instance) ni celles de développement (`latest`) ne se jugent.
    titles = {f.title: f.detail for f in topo.findings}
    assert titles == {"Pas de sonde de disponibilité": "shop-billing, shop-legacy"}
    assert not topo.unrendered_charts and any("rendue(s) avec les seules valeurs du dépôt" in x for x in topo.limits)


def test_un_gabarit_non_rendu_reste_dit(tmp_path: Path) -> None:
    _write(tmp_path, {**CHART, "charts/shop/templates/job.yaml": "kind: Job\nmetadata: {name: {{ include \"commun.nom\" . }}}\n"})
    topo, _ = build_runtime_topology(tmp_path)
    assert topo is not None and len(topo.workloads) == 2
    assert any("charts/shop/templates/job.yaml (gabarit « commun.nom » absent du dépôt)" in x for x in topo.limits)


def test_le_dex_lit_les_sondes_d_une_charte(tmp_path: Path) -> None:
    facts = collect_facts(_write(tmp_path, CHART))
    probes = {w["name"]: w["probes"] for w in facts["workloads"]}
    assert probes["shop-orders"]["disponibilité"] == "HTTP /ready sur 8080, toutes les 5 s" and probes["shop-billing"] == {}
    assert any(p["name"] == "DB_PASSWORD" and p["sensitive"] for p in facts["parameters"])


def test_l_audit_juge_les_charges_rendues(tmp_path: Path) -> None:
    texts = lambda found: {p["text"] for p in found["ECO-001"]["proved"]}  # noqa: E731
    _write(tmp_path, CHART)
    assert "demandes et limites de ressources sur chaque conteneur" in texts(assess(tmp_path))
    # Les valeurs de production retirent la limite de mémoire : c'est elles qui comptent.
    _write(tmp_path, {"charts/shop/values-prod.yaml": "resources: {limits: {memory: null}}\n"})
    assert "demandes et limites de ressources sur chaque conteneur" not in texts(assess(tmp_path))


def test_une_charge_non_rendue_bloque_la_conclusion(tmp_path: Path) -> None:
    _write(tmp_path, {**CHART, "charts/shop/templates/d.yaml": "kind: Deployment\nmetadata: {name: {{ include \"commun.nom\" . }}}\n"})
    why = next(m["why"] for m in assess(tmp_path)["STD-024"]["missing"] if m["text"].startswith("chaque application"))
    assert why == "manifestes en gabarit, valeurs non lues : charts/shop/templates/d.yaml"


def test_environnements_ranges_en_dossiers(tmp_path: Path) -> None:
    _write(tmp_path, {"Chart.yaml": "name: a\n", "values.yaml": "n: 1\n", "environments/prod/values.yaml": "n: 2\n", "ci/test-values.yaml": "n: 3\n",
                      "templates/x.yaml": "kind: X\nn: {{ .Values.n }}\n"})
    assert [(r.environment, r.rendered.docs[0][2]["n"], r.judged) for r in chart_releases(tmp_path)] == [(None, 1, False), ("prod", 2, True)]
