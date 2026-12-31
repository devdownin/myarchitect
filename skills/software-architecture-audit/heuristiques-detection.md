# Heuristiques de détection

Chaque pattern est un **indice**, pas une preuve : lire le contexte avant tout constat. Vérifier qu'une configuration n'est pas surchargée par profil (`application-prod.yml`, variables d'environnement, Helm values).

Certaines règles ne signalent qu'une **présence** (`JAVA-002`, `JAVA-010`, `BATCH-001`, `BATCH-002`, `AI-H02`, `DOTNET-005`, `FE-H03`, `SQL-001`) : le constat a le statut `observation` et l'exigence reste « non vérifiable ». Lire le code, puis poser le statut avec `set_compliance_status`.

## Java / Spring Boot

| Indice | Commande indicative | Exigences |
|---|---|---|
| Injection sur champ | `grep -rnE '@Autowired\s*$\|@Autowired\s+(private\|protected)' src/main` | STD-005 |
| Appel sortant sans timeout | `grep -rnE 'new RestTemplate\(\)\|RestTemplateBuilder\|WebClient\.(create\|builder)\|HttpClient\.newHttpClient' src/main` puis chercher `connectTimeout/readTimeout/responseTimeout` | STD-016 |
| `@Transactional` inefficace (méthode privée, auto-invocation, `final`) | `grep -rn '@Transactional' src/main` + lecture | STD-011 |
| Entités exposées par l'API | contrôleurs retournant des classes annotées `@Entity` | STD-008 |
| Open-in-view actif (défaut `true`) | clé `spring.jpa.open-in-view` absente ou `true` | STD-012 |
| Schéma auto-généré | `spring.jpa.hibernate.ddl-auto` = `update\|create\|create-drop` hors profil test | STD-010 |
| N+1 potentiel | `FetchType.EAGER`, boucles appelant un repository, `findAll()` sans `Pageable` | STD-012 |
| Actuator exposé | `management.endpoints.web.exposure.include: "*"` ; `management.endpoint.health.probes.enabled` absent | STD-024 |
| Sécurité désactivée / permissive | `csrf().disable()`, `.permitAll()` large, `@CrossOrigin(origins = "*")`, absence de `SecurityFilterChain` | STD-020 |
| Secrets en dur | `password\|secret\|token\|api[-_]?key` dans `*.yml\|*.properties\|*.java\|Dockerfile\|*.env` ; clés `AKIA`, `-----BEGIN` | STD-019 |
| `@Async`/`@Scheduled` sans exécuteur configuré ni verrou distribué | lecture config + multi-instances | STD-018 |
| Catch muet | `catch\s*\(.*\)\s*\{\s*\}` | STD-006 |
| Pas de gestion centralisée d'erreurs | absence de `@RestControllerAdvice` / `ProblemDetail` | STD-006, STD-009 |
| Résilience | présence/absence de `resilience4j`, `@CircuitBreaker`, `@Retry` | STD-017 |
| Logs | `System.out`, `printStackTrace`, absence de pattern JSON, logging de payloads/PII | STD-022 |
| Corrélation | `micrometer-tracing`, `opentelemetry`, MDC | STD-023 |
| Tests | ratio fichiers `*Test`/`*IT` ; `Testcontainers` ; ArchUnit ; tests sans `assert`/`verify` | STD-025 à STD-027 |
| Versions | `pom.xml`/`build.gradle` : parent Boot, JDK (`<java.version>`, toolchain) vs fin de support ; dépendances `SNAPSHOT`/plages de versions | STD-021 |

## Kafka (Spring Kafka / clients)

| Indice | Exigences |
|---|---|
| `enable.auto.commit=true` ou `AckMode` implicite avec traitement non idempotent | STD-013, STD-014 |
| Absence de `DefaultErrorHandler`/`DeadLetterPublishingRecoverer`/`@RetryableTopic` | STD-014 |
| Retry infini (`FixedBackOff` avec `UNLIMITED_ATTEMPTS`) sans DLT | STD-014 |
| Écriture BDD puis `kafkaTemplate.send` dans la même méthode (double écriture) sans outbox | STD-015 |
| Clés de message nulles sur topics où l'ordre compte ; `JsonSerializer` avec `trusted.packages=*` | STD-013, STD-020 |
| Absence de Schema Registry / de version dans le payload | STD-015 |
| `acks`, `enable.idempotence`, `min.insync.replicas` non définis côté producteur | STD-013 |

## .NET

| Indice | Exigences |
|---|---|
| `new HttpClient()` en dur (épuisement de sockets) au lieu de `IHttpClientFactory` ; absence de `Timeout`/Polly | STD-016, STD-017 |
| `DbContext` singleton, `.Result`/`.Wait()` (blocage async) | STD-011, STD-018 |
| `AllowAnyOrigin`, `[AllowAnonymous]` large, secrets dans `appsettings*.json` | STD-019, STD-020 |
| `EnsureCreated()` / `Database.Migrate()` au démarrage en prod sans contrôle | STD-010 |
| Absence de `AddHealthChecks`, de `ProblemDetails`, de `ILogger` structuré | STD-022, STD-024 |
| `DOTNET-006` : `Console.Write` dans un service ou un contrôleur (hors programme en ligne de commande) | STD-022 |

## Python, Node et toutes piles

| Indice | Exigences |
|---|---|
| `SEC-002` : mot de passe de repli, `${DB_PASSWORD:petclinic}`, `getenv("DB_PASSWORD", "x")`, `GetEnvironmentVariable("DB_PASSWORD") ?? "x"` ; un exemple dans une documentation ne compte pas | STD-019 |
| `SQL-001` : valeur variable dans le texte d'une requête, à vérifier : vient-elle de l'extérieur ? (concaténation, `$"…{x}"`, `f"…{x}"`, `` `…${x}` ``) ; `FromSqlInterpolated`, `sql` et `Prisma.sql` ne comptent pas | STD-008 |
| `TLS-001` : certificat non vérifié (`DangerousAcceptAnyServerCertificateValidator`, `NoopHostnameVerifier`, `verify=False`, `rejectUnauthorized: false`) | STD-020 |
| `CORS-001` : toutes origines acceptées en Python ou Node (Java : `JAVA-007`, C# : `DOTNET-003`) | STD-020 |
| `PY-001` : `requests`, `urllib` ou `httpx` sans délai | STD-016 |
| `PY-002` : `pickle`, `yaml.load` sans `SafeLoader` | STD-008 |
| `PY-003` : `create_all` (SQLAlchemy) ; `NODE-001` : `synchronize: true` (TypeORM), `sync({ force })` (Sequelize) | STD-010 |
| `PY-004` : mode debug de Django ou Flask, hors réglages de développement | STD-020 |
| `except: pass`, `except:` nu et `catch {}` ; fonctions et classes Python ou TypeScript trop longues ou complexes | STD-006, STD-004 |

## Risques d'architecture

Lus dans l'ensemble du dépôt (`repo_mcp/architecture_risks.py`), et non sur une ligne isolée.

| Indice | Exigences |
|---|---|
| `ARCH-001` : route POST, PUT, PATCH ou DELETE sans contrôle lu sur la route, dans la méthode ni pour toute l'application ; muet dès qu'un filtre ou une règle globale existe | STD-020 |
| `ARCH-002` : la documentation dit que l'application n'authentifie pas, et le code a des routes d'écriture | STD-020 |
| `ARCH-003` : filtre `Retry` de Spring Cloud Gateway sur POST ou PATCH ; `ARCH-004` : `AddStandardResilienceHandler()` sans `DisableForUnsafeHttpMethods` | STD-017 |
| `ARCH-005` : une base de l'AppHost Aspire utilisée par plusieurs applications | STD-002 |
| `ARCH-006` : `Database.Migrate()` joué au démarrage, hors environnement de développement | STD-010 |

## Conteneurs / K8s / CI

| Indice | Exigences |
|---|---|
| `FROM …:latest` ; absence de `USER` ; `ADD` d'URL distante ; secrets en `ENV`/`ARG` | STD-019, STD-021 |
| Manifestes sans `resources.requests/limits`, `readinessProbe`/`livenessProbe`, `securityContext.runAsNonRoot` | STD-018, STD-021, STD-024 |
| `Secret` K8s en clair (base64 versionné) | STD-019 |
| Pipeline sans scan de dépendances/images/secrets, sans tests, sans quality gate | STD-021, STD-027 |

## Graphe de dépendances internes (indice rapide)
- Java : extraire les `import <package-racine>…` par package, construire le graphe, détecter les cycles (Tarjan) via script Python.
- Maven/Gradle : modules et dépendances inter-modules depuis les manifestes.
- .NET : `ProjectReference` dans les `*.csproj`.

## Conformité croisée VAP / DAT

| Indice | Exigences |
|---|---|
| Document `VAP*.docx`/`.md` ou `DAT*` au statut `BROUILLON`, placeholders (`A compléter`, `xx vv`, `[P. NOM]`, `?`) | STD-029 |
| Contradiction interne : `Multi-Tenant = Non` avec `Locataires externes = Oui` ou fréquences incohérentes (mensuelle vs quinzaine) | STD-029 |
| Cases critiques laissées vides (RGPD/sensibilité, sécurisation des flux E/S, APM, tests de performance) | STD-029, STD-030 |
| Risque contractuel/financier déclaré avec PRA, supervision, chiffrement ou réversibilité à `Non` | STD-029, STD-033 |
| Écart déclaratif ↔ code réel : technologie ou usine logicielle déclarée absente du code, composant legacy/code absent du dossier, logs texte vs structurés | STD-028 |

## Conformité RGPD

| Indice | Exigences |
|---|---|
| `RGPD-001` : journalisation de champs PII (`email`, `iban`, `immatriculation`, `plaque`, `badge`, `obu`, `nir`, `telephone`) en clair | STD-030, STD-022 |
| `RGPD-002` : transfert ou connexion non chiffrée (`ftp://`, `telnet://`, `new FTPClient`, `useSSL=false`, `encrypt=false`) | STD-030, STD-020 |
| `RGPD-003` : export fichier plat contenant des champs PII sans anonymisation/chiffrement | STD-030, STD-031 |
| PII détectées sans mécanisme de purge/rétention/anonymisation ni cloisonnement locataire (`tenant_id`, `sca_id`, `concession_id`) | STD-031 |

## Supervision d'exploitation batch & Risque legacy

| Indice | Exigences |
|---|---|
| `BATCH-001` : batch/ordonnanceur (`JobBuilder`, `StepBuilder`, `@EnableBatchProcessing`, `IHostedService`, `Hangfire`, `crontab`) | STD-032, STD-018 |
| `BATCH-002` : client fichier/MFT (`ChannelSftp`, `SftpClient`, `JSch`, `FTPClient`, `FlatFileItemReader`, `FileSystemWatcher`) sans suivi AR/idempotence/alerting | STD-032, STD-013 |
| `LEGACY-001` & extensions `.fmb`/`.mmb`/`.pll`/`.dsx`/`.isx` : présence d'Oracle Forms, IBM DataStage, Struts, WebLogic/WebSphere | STD-033, STD-034 |

## Obsolescence & dette technologique

| Indice | Exigences |
|---|---|
| Runtimes/frameworks en fin de support ou proches EOL (`Java`, `Spring Boot`, `.NET`, `Angular`, `Node.js`, `Oracle Forms`) via `eol_assessment` | STD-034, STD-021 |
| `OBS-001` : versions non épinglées (`-SNAPSHOT`, `LATEST`, `RELEASE`, wildcard `*`) ou stack déclarée sans version dans le VAP/DAT | STD-034, STD-021 |
| Hotspots de dette technique (`analyze_debt_hotspots`) : complexité élevée × churn Git × faible couverture sans plan de remédiation | STD-035 |

## Packs thématiques (`ai-mcp`, `supply-chain-nis2`, `frontend-rgaa`, `finops-greenit`)

| Indice | Exigences |
|---|---|
| `AI-H01` : `subprocess(..., shell=True)` ou `eval`/`exec` dans un service IA/MCP (hors tests) | AI-001 |
| `AI-H02` : instanciation directe de client LLM (`OpenAI`, `Anthropic`, `ChatOpenAI`, `GenerativeModel`) sans revue budget/timeout/PII | AI-002, AI-003 |
| `SC-H01` : téléchargement exécuté directement en shell (`curl ... \| sh` / `wget ... \| bash`) dans CI, shell ou Dockerfile | SC-001, SC-002 |
| `SC-H02` : action GitHub dans `.github/workflows/*.yml` référencée par tag flottant au lieu d'un commit SHA 40 caractères | SC-002 |
| `FE-H01` : injection DOM brute (`dangerouslySetInnerHTML`, `v-html`, `.innerHTML =`) | FE-002 |
| `FE-H03` : protection d'Angular contournée (`bypassSecurityTrustHtml`…), à vérifier | FE-002 |
| `FE-H02` : balise `<img ...>` sans attribut `alt` dans les templates frontend | FE-001 |
| `ECO-H01` : Dockerfile Java dépourvu de borne mémoire conteneur (`MaxRAMPercentage`, `InitialRAMPercentage` ou `-Xmx`) | ECO-001 |

## Preuves de conformité (`conformity`)

L'audit conclut « conforme » seulement si **tous** les critères ci-dessous sont prouvés dans le dépôt et si aucun indice ne contredit l'exigence. Un critère non lu (gabarit Helm que l'outil ne rend pas, serveur de configuration, inclusion GitLab d'un projet qui n'est pas cloné à côté du dépôt, CI autre que GitHub Actions et GitLab, langage non couvert) laisse l'exigence « non vérifiable », avec ce qui manque. La conclusion porte `origin="deterministic"` et reste à confirmer en revue. Dans un dépôt à plusieurs langages, chacun doit prouver le critère.

| Exigence | Critères, tous nécessaires | Portée |
|---|---|---|
| STD-003 | Paquets `domain` (Java, Python) ou projets `*.Domain` (C#) sans import web, ORM ni broker ; domaine présent dans chaque module métier et porteur de logique | Java, C#, Python |
| STD-005 | Dépendances reçues par le constructeur ; aucun état statique modifiable | Java, C# |
| STD-006 | Gestionnaire central dans chaque API ; chaque exception capturée est relancée ou journalisée avec sa cause | Java, C#, Python (FastAPI, Flask, DRF) |
| STD-008 | Chaque entrée typée ou validée ; aucun type d'échange ne mène à une entité | Java (`@RestController`), C# (`[ApiController]`, hors routes minimales) |
| STD-009 | Format RFC 9457 dans chaque API ; aucune erreur écrite à part | Java, C# |
| STD-010 | Migrations versionnées pour chaque accès aux données ; aucun schéma créé par l'application, dans aucun profil | Java (Flyway, Liquibase), C# (EF Core), Python (Alembic, Django) |
| STD-021 | Dépendances et images à version fixe ; conteneurs non root ; analyse des vulnérabilités bloquante dans la CI | Toutes piles |
| STD-024 | Manifeste pour chaque application ; sondes distinctes ; Actuator limité à l'état et aux métriques | Kubernetes, Spring, .NET |
| STD-025 | Une assertion dans chaque test ; un test unitaire pour chaque classe ou fonction de service | Java, C#, Python |
| STD-026 | Chaque moteur essayé avec Testcontainers ; aucun substitut en mémoire ; requêtes appelées par un test ; essais lancés à chaque demande de fusion | Java, C#, Python ; GitHub Actions, GitLab CI |
| STD-027 | Règles d'architecture et porte de qualité à chaque demande de fusion | ArchUnit, NetArchTest, import-linter… |
| SC-001 | SBOM conservé et signature dans chaque chaîne qui publie | GitHub Actions, GitLab CI |
| SC-002 | Actions fixées par empreinte ; `permissions` restreintes ; aucun secret statique | GitHub Actions seul : GitLab règle ces droits hors du dépôt |
| ECO-001 | Demandes et limites sur chaque conteneur ; mémoire de la JVM réglée | Kubernetes |

Les exigences qui demandent un jugement ou une mesure (STD-016, STD-018, STD-019, STD-020, STD-030…) ne sont jamais conclues : l'audit cite les éléments favorables trouvés, sans changer leur statut.
