---
name: spec-dotnet
description: "Skill spécialisé .NET / C# / VB.NET : analyse des solutions `.sln`/`.csproj`, contrôleurs ASP.NET Core & Minimal APIs, EF Core, BackgroundService, Polly/Resilience et NetArchTest."
---

# Skill Spécialisé : Écosystème .NET & C# (`spec-dotnet`)

Active une lecture experte des solutions `.NET` (`.sln`, `.csproj`, ASP.NET Core, Worker Services).

## Points de vigilance spécifiques .NET
1. **Topologie `.sln` / `.csproj`** :
   - Identifier les projets API, domaine/application, infrastructure, workers et projets de tests (`xUnit`, `NUnit`, `MSTest`, `NetArchTest`).
   - Relever `<TargetFramework>` (`net8.0`, `net9.0`, `net10.0`), packages NuGet clés et statuts EOL.
2. **Exposition HTTP & pipeline Middleware** :
   - Recenser contrôleurs `[ApiController]` + `[Http*]` ET Minimal APIs (`MapGet`/`MapPost`/groups) dans `Program.cs` / modules d'endpoints.
   - Lire l'ordre exact des middlewares dans `Program.cs` (`UseAuthentication`, `UseAuthorization`, `UseCors`, `UseExceptionHandler` / `IExceptionHandler` / `ProblemDetails`).
3. **Données, messaging & workers** :
   - Inspecter `DbContext`, `DbSet<T>`, configurations Fluent API (`IEntityTypeConfiguration<T>`), migrations EF Core (`Migrations/`).
   - Inspecter `BackgroundService` / `IHostedService`, consommateurs `MassTransit` / `Confluent.Kafka` / `MediatR` handlers.
4. **Configuration, résilience & sécurité** :
   - Analyser `appsettings*.json` + `IOptions<T>` / `ValidateDataAnnotations()`, `AddHttpClient().AddStandardResilienceHandler()` / `Polly`, attributs `[Authorize]` / `[AllowAnonymous]`.
5. **Bases legacy VB.NET (`.vb`)** :
   - Si le sidecar optionnel `repowise` MCP est connecté, utiliser ses outils lecture seule (`get_symbol`, `get_execution_flows`) en complément de la lecture des sources pour obtenir un graphe d'appels Tree-sitter sur VB.NET, puis vérifier chaque référence avec `validate_and_render_specs(..., verify_references=True)`.
