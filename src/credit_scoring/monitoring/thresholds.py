"""Seuils d'alerte du monitoring (#17, #18), affichés dans l'onglet Monitoring.

Valeurs justifiées dans le notebook `analyse_drift.ipynb` (section 6) à partir des mesures
de production, avec l'action associée à chacun (surveiller, ajuster, réentraîner). À valider
par William (part 👤 de #17).
"""

from __future__ import annotations

THRESHOLDS: dict[str, float] = {
    # Part des 122 features en dérive au-delà de laquelle on alerte (Evidently : 0,5 par défaut).
    # Niveau de base mesuré (population de test vs train) : 13 à 14 % ; alerte au double.
    "drift_share_alert": 0.3,
    # Distance de Wasserstein normalisée du score prob_default (seuil Evidently : 0,1).
    "score_drift_alert": 0.1,
    # Part d'appels en erreur (4xx/5xx) sur la fenêtre.
    "error_rate_alert": 0.05,
    # Latence p95 des appels réussis, en millisecondes : p95 mesuré sur le Space ≈ 17 ms
    # (3 000 appels) ; alerte à environ 3 fois ce niveau.
    "latency_p95_ms_alert": 50.0,
}
