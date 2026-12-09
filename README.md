# Confirmez vos compétences en MLOps (Partie 2/2)

Mise en production et monitoring du modèle de scoring crédit Home Credit, pour le
département Crédit Express de « Prêt à Dépenser » (OC AI Engineer P8).

Le modèle `home-credit-serving` v2 du projet 6 (encodeur ordinal + LightGBM sur 122
features, seuil métier 0,5348) est servi par une API FastAPI. Il est conteneurisé, testé
et déployé par GitHub Actions sur un Space Hugging Face. Chaque appel est journalisé dans
Postgres (Neon, UE), puis analysé : dérive des données avec Evidently, dashboard de
monitoring.

- **Démo en ligne** : https://willisback-credit-scoring-api.hf.space/
  - onglet **Scoring** : un client, son score et l'explication locale ;
  - onglet **Monitoring** : indicateurs de production et dérive.
- **API** : https://willisback-credit-scoring-api.hf.space/docs (Swagger)
- **Décisions** : [docs/spec.md](docs/spec.md) (ADR) · **Architecture** :
  [docs/architecture.md](docs/architecture.md)

```mermaid
flowchart LR
  dev[push sur main] --> ci[GitHub Actions<br/>tests · build · release]
  ci --> ghcr[image GHCR signée]
  ci --> space[Space Hugging Face<br/>API + interface Gradio]
  space -- journaux JSON --> neon[(Neon Postgres<br/>prediction_logs)]
  job[drift-analysis<br/>quotidien] -- Evidently --> neon
  neon --> mon[onglet Monitoring]
```

## Lancer l'API

**Localement** (Python 3.12, [uv](https://docs.astral.sh/uv/)) :

```bash
cp .env.example .env          # API_KEY, HF_TOKEN (lecture du modèle privé), DATABASE_URL facultatif
uv sync --extra ui            # sans --extra ui : API seule
uv run uvicorn credit_scoring.api.app:app --reload   # → http://127.0.0.1:8000/docs
```

Au démarrage, les artefacts du modèle sont téléchargés depuis le dépôt Hugging Face privé
et vérifiés par leurs empreintes SHA-256. Ils sont chargés **une seule fois**. Sans
`DATABASE_URL`, les journaux ne vont que sur stdout.

**Avec Docker** :

```bash
docker build -t credit-scoring .
docker run --rm -p 8000:8000 --env-file .env credit-scoring
```

L'image est multi-étapes et tourne sans root. Elle ne contient ni données ni modèle :
voir [docs/docker.md](docs/docker.md).

**En production** : à chaque merge sur `main`, la release publie l'image, puis déploie le
Space ([docs/cicd.md](docs/cicd.md)).

## Appeler l'API

```bash
# Client de démonstration (1 000 clients du jeu de test embarqués)
curl -X POST https://willisback-credit-scoring-api.hf.space/predict/100038 \
     -H "X-API-Key: $API_KEY"
# Client complet : les 122 features en JSON (exemple dans /docs)
curl -X POST https://willisback-credit-scoring-api.hf.space/predict \
     -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" -d @client.json
```

Réponse : `prob_default`, `decision` (`accordé` / `refusé`), `threshold`, `model_version`,
et des `warnings` pour les valeurs inhabituelles. Les erreurs ont chacune leur code :
- **401** : clé absente ou fausse ;
- **404** : client inconnu ;
- **422** : champ manquant, mauvais type, valeur hors plage ou règle métier, avec le
  détail par champ.

`POST /predict/explain` ajoute les 10 contributions SHAP du score. Contrat complet :
[docs/api.md](docs/api.md).

## Lire le monitoring

**Dashboard** : onglet **Monitoring** du Space. Il lit Neon en lecture seule et
n'affiche que des agrégats.

| Indicateur | Lecture | Seuil d'alerte |
|---|---|---|
| appels, taux d'acceptation | volume et part de crédits accordés (≈ 76 % en production simulée) | — |
| taux d'erreur | part des 4xx et 5xx : 4xx = appelant, 5xx = service | 5 % |
| latence p50 / p95 | temps total de réponse du serveur (p95 ≈ 17 ms sur le Space en v0.4.1, avant optimisation) | 50 ms (p95) |
| inférence p50 / p95 | temps du modèle seul, encodage compris | — |
| distribution des scores | forme de `prob_default` autour du seuil 0,535 | — |
| dérive des données | part des 122 features en dérive, et dérive du score (dernier job quotidien) | 30 % · 0,1 |

Une tuile passe en rouge au-delà de son seuil. Les seuils sont définis dans
`src/credit_scoring/monitoring/thresholds.py`, avec leur justification et l'action
associée à chacun.

**Rapport de dérive** : [notebooks/analyse_drift.ipynb](notebooks/analyse_drift.ipynb).
- Il compare la production à un échantillon de 20 000 lignes du train de P6, avec Evidently
  (distances de Wasserstein et de Jensen-Shannon, seuil 0,1).
- **Résultat** : 13 % des features dérivent, surtout le montant et la durée des crédits
  (`AMT_CREDIT`, ratios annuité / crédit). Le score reste stable (0,074) : aucune action
  n'est requise, on surveille.
- La section 5 détaille l'interprétation, la section 6 les seuils et le plan d'action.

```bash
uv sync --project analysis    # sous-projet séparé : Evidently 0.7.23 exige pandas < 3
DATABASE_URL=… HF_TOKEN=… uv run --project analysis python scripts/drift_job.py --window 7d
DATABASE_URL=… HF_TOKEN=… uv run --project analysis jupyter nbconvert --execute \
    --to notebook --inplace notebooks/analyse_drift.ipynb
```

**Stockage** : ce qui est journalisé et pourquoi, la rétention (30 jours, puis
archivage), le RGPD (pseudonymisation, minimisation) et les requêtes SQL sont décrits
dans [docs/monitoring.md](docs/monitoring.md).

## Optimisation

Le profiling (`scripts/profile_inference.py`) a montré que LightGBM pèse moins de 1 % de
la requête : les trois quarts du temps partaient dans la conversion du client par pandas.
- **Retenu** : conversion en numpy direct, et un seul thread LightGBM par requête.
  `/predict` passe de 15,6 à 2,0 ms en médiane (−87 %), avec des scores identiques à P6
  (écart maximal de 0 sur 1 000 clients).
- **Écarté** : ONNX Runtime (gain de 0,04 ms, écart en float32, pas de SHAP) et le GPU
  (sur une seule ligne, le transfert coûte plus que le calcul).

Le rapport complet est dans [docs/optimisation.md](docs/optimisation.md).

## Tests et qualité

```bash
uv run pytest -m "not integration"     # tests unitaires, couverture lignes et branches 100 %
uv run ruff check . && uv run mypy     # lint et typage strict
```

Le choix des cas critiques est expliqué dans [docs/tests.md](docs/tests.md). La CI de PR
lance la qualité, les tests, la sécurité (Gitleaks, Trivy, CodeQL, zizmor) et la
traçabilité. La release ajoute la non-régression sur les vrais artefacts, puis le
déploiement.

## Livrables

| # | Livrable | Emplacement |
|---|---|---|
| 1 | Historique des versions | [commits](https://github.com/WillIsback/OC-AIE-P8-Confirmez-vos-competences-en-MLOps-Partie-2/commits/main) · [releases](https://github.com/WillIsback/OC-AIE-P8-Confirmez-vos-competences-en-MLOps-Partie-2/releases) · un lot par PR ([CONTRIBUTING.md](CONTRIBUTING.md)) |
| 2 | Scripts de l'API | `src/credit_scoring/api/`, `src/credit_scoring/model.py` |
| 3 | Dockerfile | [`Dockerfile`](Dockerfile), `.dockerignore` |
| 4 | Tests automatisés | `tests/` (unitaires, intégration, non-régression), `tests/drift/` |
| 5 | Pipeline CI/CD | `.github/workflows/` (`ci-*.yml` en PR, `release.yml` au push sur `main`) |
| 6 | Analyse du data drift + dashboard | [`notebooks/analyse_drift.ipynb`](notebooks/analyse_drift.ipynb), onglet Monitoring (`src/credit_scoring/ui/`), `scripts/drift_job.py` |
| 7 | Captures du stockage | [`docs/monitoring/`](docs/monitoring/) |
| — | Rapport d'optimisation | [`docs/optimisation.md`](docs/optimisation.md) |

## Structure

```
src/credit_scoring/   api/ (FastAPI), model.py (chargement unique), monitoring/ (journaux, métriques, dérive), ui/ (Gradio)
scripts/              export des artefacts, simulation de trafic, job de dérive, archivage, déploiement du Space
analysis/             sous-projet uv d'analyse de dérive (Evidently, pandas 2.3)
notebooks/            analyse du data drift
tests/                tests unitaires et d'intégration
docs/                 API, CI/CD, Docker, monitoring, optimisation, ADR
```

## Contribuer

Voir [CONTRIBUTING.md](CONTRIBUTING.md) : workflow par lots de version, gates de CI,
release, et le [board](https://github.com/users/WillIsback/projects/4).

## Licence

MIT — William Derue.
