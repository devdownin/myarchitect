---
name: spec-java-spring
description: "Skill spécialisé Java / Kotlin / Spring Boot : lecture des contrôleurs Spring MVC/WebFlux, Spring AI MCP, @ConfigurationProperties, Flink/Kafka, résilience et packaging Maven/Gradle."
---

# Skill Spécialisé : Écosystème Java & Spring Boot (`spec-java-spring`)

Active une lecture experte des applications JVM (Java/Kotlin, Spring Boot 3.x/4.x, Maven/Gradle).

## Points de vigilance spécifiques Java / Spring
1. **Configuration & activation conditionnelle** :
   - Croiser `application*.yml|properties` avec les `@ConfigurationProperties`, `@ConditionalOnProperty`, `@Value` et classes `@Configuration` pour distinguer les fonctionnalités actives par défaut de celles opt-in.
2. **Contrôleurs & transversalité Spring** :
   - Relever `@RestController`, `@Controller`, `@ControllerAdvice` / `@RestControllerAdvice`, filtres servlet (`OncePerRequestFilter`, `SecurityFilterChain`), `WebMvcConfigurer` (CORS, `Cache-Control` SPA vs assets hashés).
3. **Traitements asynchrones & moteurs embarqués** :
   - Examiner `@Scheduled`, `@Async`, `ExecutorService` dédiés, `@PreDestroy` (arrêts gracieux, fermeture bornée des clients Kafka/JDBC), moteurs embarqués (ex. Apache Flink, Caffeine, H2).
4. **Clients HTTP & persistance** :
   - Distinguer JPA/Hibernate (`@Entity`, `open-in-view`) du JDBC pur (`DriverManager`, `JdbcTemplate`), vérifier `HttpClient`/`RestClient`/`WebClient` pour timeouts et désactivation des redirections.
5. **Qualité & build Maven/Gradle** :
   - Extraire versions Java/Spring/librairies depuis `pom.xml`/`build.gradle*`, profils Surefire/Failsafe, Testcontainers, ArchUnit, JaCoCo, Docker multi-stage + CDS.
