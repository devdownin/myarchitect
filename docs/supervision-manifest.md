# Manifeste de supervision — règles de version et d'empreinte

> Fait partie de la [suite Argos](https://devdownin.github.io/Argos/) : [Argos Portal](https://github.com/devdownin/Argos) · [Argos Explorer](https://github.com/devdownin/Kafkaexplorer) · [Argos Supervisor](https://github.com/devdownin/Kex-anHarness) · **Argos Architect** · [Argos RAG](https://github.com/devdownin/SpectraLLM)

> **En bref — Étape 6 / 6 du parcours recommandé ([`parcours-utilisation.md`](./parcours-utilisation.md)) :**  
> Le manifeste de supervision transforme ce que l'équipe **déclare** (`catalog-info.yaml` + `argos-supervision.yaml`) en un contrat JSON immuable et signé (`content_hash` RFC 8785) transmis à **ARGOS / Argos Supervisor** pour vérifier que la production Kafka correspond bien à l'architecture prévue. Rien n'y est deviné depuis le code : les seuils lus dans la configuration restent des *ENF candidates* (`propose_nfr_candidates`) tant qu'un humain ne les a pas validés.

Ce document fixe les règles du `supervision-manifest` qu'Argos Architect produit pour Argos Supervisor
(projet ARGOS, action A0.6). Le modèle Pydantic est
`src/myarchitec/common/supervision_manifest.py` et le schéma généré
[`schemas/supervision-manifest.schema.json`](../schemas/supervision-manifest.schema.json) (A1.1) ;
l'empreinte est calculée par `manifest_hash`, les ENF sont lues par `extract_nfr_specs` (A1.3) et le
manifeste est exporté par `export_supervision_manifest` (A1.4).

## Cinq versions, cinq rôles

| Version | Porte sur | Qui la fixe |
|---|---|---|
| `schema_version` | Le format du fichier (SemVer) | Ce dépôt, avec le schéma JSON généré depuis Pydantic |
| `content_hash` | Le contrat de supervision | Calculée, jamais saisie |
| Version du composant | Ce que l'équipe publie | Le dépôt audité |
| `commit` | Le code analysé | Git (ou l'empreinte du dossier hors Git) |
| Version approuvée | Ce qu'un humain a validé dans Argos Supervisor | Argos Supervisor, à la validation |

Seuls `schema_version` et `content_hash` relèvent d'Argos Architect.

## Compatibilité du schéma

- **Mineure** : un champ optionnel ajouté, une valeur ajoutée à une énumération ouverte. Un lecteur
  de la version `N` lit un fichier `N+0.1` en ignorant ce qu'il ne connaît pas.
- **Majeure** : un champ retiré, renommé, rendu obligatoire, ou dont le type ou le sens change.
  Elle vient avec un script de migration du fichier `N-1` vers `N`, et Argos Supervisor accepte `N` et `N-1`.
- **Correctif** : une description ou une contrainte de format resserrée qu'aucun fichier valide
  n'enfreint.
- Le schéma se régénère et se contrôle comme les autres (`export_schemas --check`) ; un test
  conserve un manifeste de chaque version majeure publiée et vérifie qu'il se lit encore.

Deux règles du modèle tiennent à la compatibilité :

- **Champs inconnus ignorés**, pas refusés : le schéma n'a pas de `additionalProperties: false`,
  sans quoi un champ optionnel ajouté (changement mineur) ferait rejeter le fichier par tout
  lecteur plus ancien.
- **Nombres stricts** : un seuil écrit `"2000"` est refusé à la production, par le modèle comme par
  le schéma, au lieu d'être converti.

Le fichier `tests/fixtures/supervision-manifest/v1.json` est le manifeste conservé de la version
majeure 1.

## Calcul de `content_hash`

`content_hash = "sha256:" + hex(SHA-256(JCS(projection)))`, où JCS est la canonicalisation
RFC 8785 et `projection` l'objet suivant :

```json
{
  "component": { "component_id": "…", "system": "…" },
  "kafka": { … },
  "flow_links": [ … ],
  "nfrs": [ … ],
  "environments": { … }
}
```

Avant canonicalisation :

1. **Champs exclus** : tout l'objet `source` de tête (`repository`, `commit`, `source_file`),
   `component.owner`, `component.version`, `component.previous_ids` et tout champ `source`
   (citation `fichier:lignes`). Ils bougent à chaque refactoring sans changer le contrat.
2. **Absents et nuls** : un champ optionnel absent, `null`, une liste vide et un objet vide sont
   équivalents et retirés. Sans cette règle, deux producteurs du même contrat divergent sur un
   détail de sérialisation.
3. **Tableaux sans ordre métier** triés par leur clé naturelle :
   - `kafka.produces` par `(logical_topic, event_type)` ;
   - `kafka.consumes` par `(logical_topic, consumer_group)` ;
   - `flow_links` par `(process_id, step_name)` ;
   - `nfrs` par `id` ;
   - toute liste de chaînes (`applies_to`…) par ordre lexicographique, doublons
     retirés.
4. **Nombres** : sérialisés selon RFC 8785 (forme la plus courte d'un double IEEE 754), donc `2000`
   et `2000.0` donnent la même empreinte. Un seuil n'est jamais écrit en chaîne.
5. **Chaînes** : normalisées en Unicode NFC ; aucune autre transformation (pas de casse forcée), un
   nom de topic étant sensible à la casse.

Implémentation : `src/myarchitec/common/manifest_hash.py` (`content_hash`, `with_content_hash`, qui
recalcule toujours l'empreinte au lieu de croire celle fournie). La projection part du modèle
validé : une valeur par défaut (`scope: component`) et son absence donnent donc la même empreinte.
Une empreinte de référence est figée dans `tests/test_manifest_hash.py` ; la changer est un
changement majeur, puisqu'Argos Supervisor recalcule l'empreinte des manifestes déjà publiés.

`previous_ids` n'entre pas dans l'empreinte : il dit d'où vient un composant, pas ce qu'il doit
respecter. `component_id` y entre, donc un renommage produit une nouvelle empreinte.

Cas de test exigés à l'étape 1 : même contrat avec tableaux permutés, champs `source` modifiés,
`2000` contre `2000.0`, champ optionnel absent contre `null` — même empreinte ; `component_id`
renommé, seuil modifié, topic ajouté — empreinte différente.

## Ce que `kafka_flow_graph` fournit aujourd'hui (action A0.1)

Relevé le 9 décembre 2026 sur `main` (`f836219`), par lecture de `repo_mcp/kafka_flow.py` et
`repo_mcp/kafka_topics.py`, puis par un essai sur un projet Spring Kafka d'une classe :

| Donnée du manifeste | Fournie | Constat |
|---|---|---|
| Topics produits et consommés | Oui | `KafkaTemplate.send("t", …)`, `@KafkaListener(topics = …)`, configuration |
| Groupes de consommateurs | Oui | Avec leur site `fichier:ligne` |
| Types de messages | Partiellement | Le type du paramètre d'écoute (`Order`) ; rien côté producteur sur l'essai |
| Clé métier | **Non** | Seul le premier argument de `send` (le topic) est lu ; la clé Kafka (`order.getOrderId()` dans l'essai) n'apparaît nulle part |
| Identité du service | Non stable | Le service est nommé d'après le répertoire du module (`kfix` dans l'essai), pas d'après un identifiant déclaré |

Conséquences pour l'étape 1 :

- la clé métier (`business_key_path`) et l'identité (`component_id`, `system`, `previous_ids`) se
  **déclarent** dans `catalog-info.yaml` ; elles ne se déduisent pas du code ;
- en complément, lire l'expression du deuxième argument de `send` et de `new ProducerRecord<>`
  comme un **indice** proposé à la déclaration, jamais comme la clé métier elle-même : une clé
  Kafka peut être un identifiant technique, et un chemin JSON dans la valeur n'y figure pas.

## Identité déclarée : `catalog-info.yaml` (action A1.2)

Décision D1 (9 décembre 2026) : le modèle de référence vit dans un `catalog-info.yaml` au format
Backstage, dans chaque dépôt, sans outil Backstage. La compatibilité reste simple : un fichier que
Backstage accepte suffit, et rien de propre à Argos Architect n'y est exigé.

| Champ Backstage (`kind: Component`) | Champ lu |
|---|---|
| `metadata.name` | `component_id` |
| `spec.system` (référence d'entité acceptée : `system:default/shop` → `shop`) | `system` |
| `spec.owner` | `owner` |
| annotation facultative `argos.io/previous-ids` (liste séparée par des virgules) | `previous_ids` |

`discover_topology` ajoute `identity` à chaque application et `kafka_flow_graph` à chaque service,
avec le fichier le plus proche en remontant jusqu'à la racine du dépôt (ou du service, dans un
espace multi-dépôts). Deux modules sous un même fichier racine sont donc un seul composant ; un
fichier de module l'emporte sur celui de la racine. Le nom du service reste celui du répertoire,
pour ne pas casser les croisements existants.

`identity.status` vaut `declared`, `absent` (aucun fichier : aucun identifiant n'est déduit du nom
du répertoire), `ambiguous` (plusieurs `Component` dans le fichier, ou un service à cheval sur
plusieurs déclarations) ou `invalid` (fichier illisible ou champ requis manquant). Les autres
entités du fichier (`System`, `API`, `Resource`…) sont ignorées.

### Dépôts organisés en sous-répertoires

Un monorepo range ses composants à la profondeur qu'il veut (`apps/orders`,
`domains/ventes/devis-api`). Les règles suivantes le prennent en compte :

- **Un `catalog-info.yaml` qui déclare un `Component` marque une application, à toute profondeur.**
  `discover_topology` ajoute ce dossier s'il n'est ni déjà retenu, ni à l'intérieur ou au-dessus d'une
  application déjà retenue : un composant découpé en modules reste ses modules. Une déclaration
  invalide compte aussi, et son identité dit `invalid` et pourquoi.
- **Deux modules du même nom de dossier sont deux services.** `domains/ventes/api` et
  `domains/facturation/api` prennent leur chemin comme nom, dans `discover_topology` comme dans
  `kafka_flow_graph`. Un nom porté par un seul module reste le nom de son dossier.
- **Sans `catalog-info.yaml`, la structure suffit.** Sans manifeste racine, chaque enfant direct qui
  porte un manifeste (`backend/pom.xml`, `frontend/package.json`, `Dockerfile`…) est une application.
  Un dossier parent de dépôts est parcouru à travers ses dossiers de regroupement sans manifeste,
  jusqu'à 4 niveaux (`Backoffice/LAPI/tapass`). L'identité de ces applications reste `absent` : la
  structure découpe, elle ne déclare pas.
- **Un fichier qui ne contient que du contexte n'est l'identité de personne.** Un
  `catalog-info.yaml` racine qui ne déclare qu'une `Location` ou un `System` est sauté pendant la
  remontée. Un module sans fichier à lui est alors `absent`, et non `invalid`.

## ENF candidates : `propose_nfr_candidates` (action A0.2)

Le relevé A0.2 sur 7 applications métier réelles (.NET et Java) n'a trouvé **aucune ENF énoncée** :
ni SLA, ni SLO, ni temps de réponse, ni volumétrie dans les README. Les dépôts portent en revanche des
**seuils** : classes de délai lues par le code, tolérances d'horodatage, rétentions, bornes de campagne,
limites Kafka, reprises et disjoncteurs. Et leurs valeurs de production viennent souvent du déploiement
(variables Octopus `#{…}`, placeholders `${…}`), pas du dépôt.

Le bloc `nfrs` reste donc **déclaratif**, et `propose_nfr_candidates` l'amorce :

- chaque seuil reconnu devient une candidate avec `type`, `metric`, `unit`, `threshold` et
  `aggregation` proposés, et `source` = fichier:ligne ; une clé présente dans plusieurs fichiers
  (recette, transformation Octopus) reste une candidate, ses autres emplacements dans `also_in` et
  ses autres valeurs dans `other_values` ;
- une valeur posée au déploiement est signalée (`value_from_deployment`) : le dépôt ne donne alors au
  mieux qu'un défaut, et `to_validate` commence par « seuil réel en production » ;
- les réglages de mécanisme (buffers WCF, pools, threads, rétention des journaux, CI) ne sont jamais
  proposés : ils disent comment le composant marche, pas ce qu'on attend de lui ;
- une candidate n'a ni `data_source`, ni criticité, ni fenêtre. Elle n'entre dans le manifeste
  qu'après validation par un responsable du composant, qui la chiffre, la corrige ou la rejette.
  Sans `data_source`, une ENF validée reste visible en `NON_SUPERVISED`.

| Règle | Type | Métrique | Exemples de clés |
|---|---|---|---|
| `kafka_poll_interval`, `kafka_session_timeout` | `kafka` | `record_processing_time`, `consumer_heartbeat_gap` | `max.poll.interval.ms`, `session.timeout.ms` |
| `circuit_breaker` | `resilience` | `error_rate` | `failure-rate-threshold`, `slow-call-rate-threshold` |
| `tolerance` | `business` | `time_skew` | `ToleranceHorodatePassageMinutes` |
| `retention` | `architecture` | `retention` | `DureeDeRetentionEnHeurePhoto`, `retention-days` |
| `delay_class` | `application` | `latency` | `DelaiNormalMaxSeconds` |
| `volume`, `threshold` | `business` | `volume`, `threshold` | `VolumetrieCampagneMax`, `*Seuil*` |
| `max_retries` | `resilience` | `retries` | `NombreTentativesTechniqueMax`, `max-attempts` |

L'absence de candidate ne prouve pas l'absence d'exigence : une ENF peut vivre dans un document hors
dépôt ou dans l'outil de déploiement.

## Exigences tirées des recommandations du DAA : `supervision-candidates`

Le DAA recommande quoi surveiller (disponibilité, erreurs, temps de réponse, appels sortants…). Ces
recommandations ne mesurent rien tant qu'elles restent dans le document. La commande suivante les
rend sous la forme qu'Argos Supervisor sait mesurer :

```bash
myarchitec supervision-candidates ./mon-projet --out ./candidates
```

Elle écrit un brouillon `<composant>.nfr-candidates.yaml` par composant, **entièrement en commentaire** :
posé tel quel dans un dépôt, il ne déclare rien. L'équipe décommente dans `argos-supervision.yaml` les
exigences qui comptent, puis fixe le seuil, la fenêtre et la criticité. Argos Architect ne les propose pas :
le code ne les donne pas. L'export refuse une exigence laissée incomplète.

Chaque candidate dit aussi ce qu'il faut faire **avant** : créer la métrique, la faire collecter,
activer les histogrammes. Une métrique déjà déclarée n'est pas reproposée. Le même résultat s'obtient
par `propose_nfr_candidates(supervision=true)`, sous la clé `supervision`.

Le vocabulaire est fermé. Avec `data_source: prometheus`, Argos Supervisor ne lit que ces métriques, si
`kex.agent.argos.prometheus.enabled` est allumé chez lui :

| `metric` | `unit` | `aggregation` |
|---|---|---|
| `availability` | `ratio`, `%` | `avg`, `min` |
| `http_error_rate`, `outbound_error_rate`, `scheduled_task_error_rate` | `ratio`, `%` | `ratio` |
| `http_latency`, `outbound_latency` | `s`, `ms` | `p50`, `p90`, `p95`, `p99`, `avg` |
| `db_pool_pending` | `count` | `max`, `avg` |
| `heap_usage`, `cpu_usage` | `ratio`, `%` | `max`, `avg` |
| `log_error_count` | `count` | `sum` |

`consumer_time_lag` (`ms`, `max` ou `avg`) passe par `data_source: kafka_explorer` et demande que le
topic et le groupe soient déclarés dans `kafka.consumes`.

Trois limites :

- Argos Supervisor lit les noms de **Micrometer**, et ceux d'**OpenTelemetry** pour HTTP seulement. Une application
  qui mesure autrement (Python, Node.js, Go, `prometheus-net`) voit ces métriques listées comme non
  proposées, avec la raison ;
- les **métriques métier** du DAA ne sont pas couvertes ; leur nombre est rendu dans
  `business_metrics_not_covered` ;
- le label `job` de Prometheus doit valoir le `component_id`, ou être déclaré dans la configuration
  d'Argos Supervisor.

`tests/fixtures/prometheus-vocabulary.json` est le même fichier dans les deux dépôts, et chaque côté se
teste contre lui : un ajout se fait des deux côtés.

## ENF déclarées : `argos-supervision.yaml` et `extract_nfr_specs` (action A1.3)

Le bloc `nfrs` s'écrit dans `argos-supervision.yaml`, à côté du `catalog-info.yaml` du composant
(un par composant dans un monorepo). Le fichier ne contient qu'une clé, `nfrs`, dont chaque entrée
suit `NfrSpec` :

```yaml
nfrs:
  - id: NFR-LATENCE-TRANSFERT
    type: application          # infrastructure, kafka, application, business, architecture, resilience
    metric: latency
    unit: s
    aggregation: p95
    window: 5m
    threshold: {comparator: lte, value: 2}
    criticality: high
    data_source: prometheus    # facultatif : absent, l'ENF est NON_SUPERVISED
    config_key: DelaiNormalMaxSeconds   # facultatif : la clé de configuration qui porte ce seuil
```

`extract_nfr_specs` lit ces déclarations et applique cinq règles :

- **Typée ou refusée.** Chaque entrée est validée contre `NfrSpec`. Une entrée invalide est rendue
  dans `invalid`, avec sa ligne et ses erreurs. Elle n'est ni corrigée ni ignorée en silence.
- **Toujours sourcée.** Une ENF garde la `source` qu'elle déclare ; sinon, sa source est la ligne de
  la déclaration (`argos-supervision.yaml:12`).
- **Mesurée ou marquée.** Une ENF sans `data_source` porte `measurement: NON_SUPERVISED` et figure
  dans `non_supervised`. Elle reste visible, mais rien ne la mesure.
- **Confrontée à la configuration.** Une ENF qui nomme sa `config_key` est comparée au seuil que
  `propose_nfr_candidates` lit dans le dépôt. Le résultat est `agrees`, `disagrees`,
  `from_deployment` (valeur posée par Octopus ou `${…}`) ou `not_found`. Un désaccord est signalé,
  jamais tranché : la déclaration fait foi, l'écart est une question pour l'équipe.
- **Repli déclaratif.** Un composant sans déclaration n'a aucune ENF (`status: candidates_only`). Ses
  candidates sont listées dans `uncovered_candidates`, et aucune n'est promue d'office. Pour un
  composant déclaré, `uncovered_candidates` liste les seuils qu'aucune ENF ne reprend encore.

## Export : `export_supervision_manifest` (action A1.4)

Le même `argos-supervision.yaml` porte le reste du contrat, à côté de `nfrs` : `kafka` (`produces`,
`consumes`), `flow_links` et `environments`, aux formats du modèle. L'outil MCP
`export_supervision_manifest`, et la commande `myarchitec supervision-manifest <source> [--out DIR]
[--component ID]`, assemblent un manifeste par composant déclaré :

- `component` vient de `catalog-info.yaml` ; `source` donne le nom du dépôt, le commit (ou
  `sha256:<empreinte du dossier>` hors Git) et le chemin du `catalog-info.yaml` ;
- `kafka`, `flow_links`, `environments` et `nfrs` viennent de la déclaration. L'état
  `NON_SUPERVISED` et `config_key` servent à la lecture et n'entrent pas dans le manifeste ;
- `content_hash` est recalculé (`with_content_hash`), il n'est jamais repris d'un fichier ;
- **rien n'est déduit du code.** Les topics que `kafka_flow_graph` voit pour le service sont comparés
  aux topics déclarés (`observed.not_declared`, `observed.declared_not_observed`). Un écart est une
  question pour l'équipe, puisqu'un topic logique peut porter un autre nom physique (`environments`) ;
- **refus motivé.** Un composant dont l'identité n'est pas `declared`, dont la déclaration contient
  une entrée invalide, ou dont le manifeste assemblé ne passe pas le modèle n'est pas exporté. Ses
  `reasons` disent pourquoi, et la commande sort en code 1 : c'est ce qu'attendra la publication en CI
  (A1.5). Un composant sans `argos-supervision.yaml` n'a pas de manifeste et figure dans
  `without_declaration`.

## Publication : `publish-manifests` et le workflow `supervision-manifest.yml` (action A1.5)

La chaîne est **export → signature → publication → événement** :

1. `myarchitec supervision-manifest <dépôt> --out manifests-out` écrit un
   `<component_id>.supervision-manifest.json` par composant déclaré, et échoue sur un refus ;
2. la CI signe chaque fichier avec Sigstore, sans clé (`cosign sign-blob --bundle`), et range la
   preuve à côté (`….sigstore.json`) : c'est l'identité du workflow qui signe ;
3. `myarchitec publish-manifests manifests-out --repository <URL> [--events-out events.txt]` dépose
   chaque manifeste dans le dépôt des manifestes, à `/manifests/<component_id>/<commit>.json`, sa
   signature à côté, avec le jeton de `ARGOS_MANIFESTS_TOKEN` ;
4. les événements « manifeste publié » sont écrits une ligne `component_id<TAB>json` par manifeste
   nouvellement déposé, au format de `kafka-console-producer --property parse.key=true`.

Trois règles tiennent la publication honnête :

- **Rien n'est publié sans être revérifié.** Chaque fichier est relu par le modèle et son
  `content_hash` recalculé. Un fichier modifié après l'export est refusé : sinon il serait déposé
  sous une empreinte qui ne le décrit plus.
- **Un manifeste publié ne se remplace pas.** Le dépôt répond `409` à une seconde écriture. Le
  manifeste en place est alors relu : à empreinte égale, c'est un rejeu (`already_published`, aucun
  événement) ; à empreinte différente, c'est un refus, puisqu'un commit n'a qu'un contrat.
- **L'événement suit le dépôt.** Il n'est produit que pour un manifeste effectivement déposé, et il
  ne porte que l'adresse et l'empreinte : Argos Supervisor lit toujours le fichier dans le dépôt.

Le workflow réutilisable `.github/workflows/supervision-manifest.yml` enchaîne ces étapes. Le dépôt
décrit l'appelle sur un merge de sa branche principale (`permissions: id-token: write` pour la
signature), avec `repository_url`, le secret `manifests_token` et, s'il est joignable depuis le
runner, `kafka_bootstrap`. Sans `repository_url`, il exporte et signe seulement. Un runner hébergé
par GitHub n'atteint pas une pile lancée sur un poste : contre la pile de démarrage d'ARGOS, on
utilise un runner auto-hébergé à côté de la pile, ou les mêmes commandes en local :

```bash
myarchitec supervision-manifest ./mon-depot --out manifests-out
ARGOS_MANIFESTS_TOKEN=… myarchitec publish-manifests manifests-out \
  --repository http://localhost:8095 --events-out manifests-out/events.txt
docker compose exec -T kafka /opt/kafka/bin/kafka-console-producer.sh \
  --bootstrap-server localhost:9092 --topic argos.manifests.published \
  --property parse.key=true --property key.separator=$'\t' < manifests-out/events.txt
```

## Ce qu'Argos Supervisor en fait

La réception est le côté Argos Supervisor de cette chaîne (paquets `manifest/`, `architecture/`, `proposal/`,
`metricsync/` et `requirement/`, tous éteints par défaut, voir `docs/CONFIGURATION.md` d'Argos Supervisor) :

- **réception** par `POST /api/agent/supervision/manifests`, par l'événement et par un rattrapage
  du dépôt au démarrage. L'empreinte est recalculée en Java ; les vecteurs de `manifest_hash.py`
  fixent le résultat à l'octet près. Un écart est un `400`, un autre contrat pour un commit déjà reçu
  un `409`. Le manifeste publié le plus récemment de chaque composant est le seul `PENDING` ;
- **graphe attendu** des manifestes en vigueur, avec les incompatibilités entre déclarations
  (`CONSUMER_WITHOUT_PRODUCER`, `SHARED_CONSUMER_GROUP`…) et les composants touchés ;
- **proposition** par couple (composant, commit), approuvée ou refusée par un ADMIN ou par un
  principal déclaré pour le `spec.owner` du `catalog-info.yaml` (décision D2), jamais appliquée par
  celui qui l'a approuvée ;
- **application** à Argos Explorer des ENF `data_source: kafka_explorer` qui correspondent à un
  modèle de métrique, vérifiée par relecture, reprise sans doublon, puis contrôle de dérive ;
- **mesure** des ENF `data_source: prometheus` du dernier contrat approuvé (paquet `requirement/`), en
  lecture seule. Une exigence sans mesure exploitable n'est jamais dite tenue.

C'est pourquoi `component_id`, `spec.owner` et `data_source` comptent ici : ils décident qui valide
et ce qui sera mesuré.
