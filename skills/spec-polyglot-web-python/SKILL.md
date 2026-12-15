---
name: spec-polyglot-web-python
description: "Skill spécialisé frontends SPA (React/TypeScript/Angular/Vite) et microservices Python (FastAPI/Flask/workers ML) : cartographie des écrans UI, parité contrats API et intégration conteneurisée."
---

# Skill Spécialisé : Frontends SPA & Services Python (`spec-polyglot-web-python`)

Complète l'analyse des monorepos et architectures polyglottes côté interfaces utilisateur Web et microservices/workers Python.

## Points de vigilance spécifiques
1. **SPA React / TypeScript / Vite** :
   - Identifier le routeur (`App.tsx`, `<Route path=...>`, menus de navigation) pour relier chaque **écran fonctionnel** aux **endpoints backend** réellement consommés (`axios`, `fetch`, SSE/WebSocket).
   - Repérer les mécanismes de contrat/types (`api/types.ts`, scripts de vérification type `check-api-types.py`), gestion d'erreurs UI, stockage navigateur (`sessionStorage` vs `localStorage`) et build/tests (`tsc`, `eslint`, `vitest`).
2. **Services Python (FastAPI / Flask / IA / workers)** :
   - Lire `pyproject.toml`, `uv.lock`/`requirements.txt` et `Dockerfile` (utilisateur non-root, mode offline, SHA256 modèles).
   - Analyser le cycle de vie (`lifespan`), l'authentification par middleware (`hmac.compare_digest`), le bornage mémoire/temps du body (`MAX_BODY_BYTES`, timeouts async), les schémas Pydantic (`BaseModel`) et les probes `/health/live` vs `/health/ready`.
3. **Couplage inter-services** :
   - Vérifier la symétrie exacte entre le client appelant (ex. `TimesFmClient.java`) et l'API appelée (`kex_timesfm/app.py` + `contract.py`), y compris codes d'erreur HTTP et versions/révisions attendues.
