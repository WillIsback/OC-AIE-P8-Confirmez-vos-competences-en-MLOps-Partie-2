# Notebooks

## `analyse_drift.ipynb` — analyse du data drift (#17)

Compare les appels de production (`prediction_logs`, `source = 'api'`, statut 200) à
l'échantillon de référence du train de P6, avec le module partagé
`credit_scoring.monitoring.drift` (Evidently), le même que le job planifié, dont l'onglet
Monitoring du Space affiche le dernier résultat. Sous 1 000 appels réussis, l'analyse
répond « échantillon insuffisant ».

```bash
# Sous-projet analysis/ : Evidently 0.7.23 exige pandas < 3
DATABASE_URL=… HF_TOKEN=… uv run --project analysis jupyter nbconvert --execute \
    --to notebook --inplace notebooks/analyse_drift.ipynb
```

Variables facultatives : `DRIFT_REFERENCE` (Parquet local au lieu du dataset HF privé),
`DRIFT_WINDOW_DAYS` (7 par défaut), `MODEL_DIR` (`artifacts/` par défaut). Le rapport
Evidently interactif est écrit dans `reports/drift-report.html` (non versionné).

La version versionnée a été exécutée sur une base locale alimentée par
`scripts/simulate_traffic.py` : 3 000 appels, dont 2 803 réussis, envoyés par 3 000
clients du jeu de test à l'application locale. La référence est le même échantillon
stratifié de 20 000 lignes. Le notebook ne contient que des agrégats.
- La section 5 donne l'interprétation, la section 6 les seuils et le plan d'action.
- Une seconde simulation indépendante (1 374 appels) donne le même diagnostic.
- Sur Neon (3 000 appels du Space), relancer la commande ci-dessus avec la `DATABASE_URL`
  de production.
