# Rapport d'optimisation de l'inférence (#19)

**En bref** : `/predict` passe de **15,6 ms à 2,0 ms** (p50, −87 %) et `/predict/explain` de
**17,0 ms à 3,5 ms** (−79 %), avec des scores **strictement identiques** (écart max = 0) sur
les 1 000 clients de référence de P6. Le goulot n'était pas le modèle mais la préparation des
données : un DataFrame pandas d'une ligne converti colonne par colonne. Le modèle, le seuil et
le contrat de l'API sont inchangés.

## 1. Méthode

Protocole de l'**ADR-006** (option 3, choix de William) : décider sur un banc local
reproductible, puis confirmer sur le Space avec `latency_ms` et `inference_ms` avant/après
le déploiement (§ 8).

- **Données de monitoring d'abord** : en production, `inference_ms` (journalisé dans
  `prediction_logs`, voir `docs/monitoring.md`) représentait ~77 % de `latency_ms`
  (p95 local ≈ 14 ms, banc du 22/11 dans `docs/api.md`). La cible était donc l'inférence, pas
  le réseau ni la base (l'écriture en base se fait en tâche de fond, hors du temps de réponse).
- **Profiling reproductible** : `scripts/profile_inference.py` chronomètre chaque étape du
  chemin `/predict` et `/predict/explain` séparément (1 000 appels après 20 de chauffe, clients
  du jeu de test rejoués en boucle), puis la requête HTTP complète via `TestClient`
  (validation, middleware de journalisation, sérialisation), et un profil cProfile sur
  300 requêtes. `scripts/bench_latency.py` donne la latence de bout en bout (p50/p95/p99).

  ```bash
  MODEL_DIR=artifacts uv run python scripts/profile_inference.py --n 1000 --out profil.json
  MODEL_DIR=artifacts uv run python scripts/bench_latency.py
  ```

- **Machine** : AMD Ryzen 7 5700G (16 threads), Linux 6.8, Python 3.12.3, LightGBM 4.7.0,
  modèle `home-credit-serving` v2 (2 983 arbres, 122 features). Seules des mesures faites sur
  la même machine sont comparées.

## 2. Profil initial (v0.4.1)

| Étape (1 client) | p50 | p95 | Part de `/predict` (p50) |
|---|---|---|---|
| Validation Pydantic (122 champs + règles métier) | 0,011 ms | 0,017 ms | < 0,1 % |
| Construction du DataFrame d'une ligne | 0,94 ms | 1,04 ms | 6 % |
| **`encode` (pandas, 122 colonnes une par une)** | **11,56 ms** | **12,17 ms** | **74 %** |
| `booster.predict` (LightGBM, threads par défaut) | 0,13 ms | 0,15 ms ¹ | 0,8 % |
| `booster.predict(pred_contrib=True)` (SHAP) | 1,64 ms | 4,11 ms | — |
| Réponse (bornes + modèle Pydantic) | 0,021 ms | 0,030 ms | 0,1 % |
| Sérialisation JSON | 0,023 ms | 0,025 ms | 0,1 % |
| **`/predict` complet (HTTP en processus)** | **15,62 ms** | **16,77 ms** | 100 % |
| **`/predict/explain` complet** | **16,97 ms** | **18,49 ms** | — |

¹ Mesuré isolément ; dans d'autres séries, la queue p95 montait à **6 ms** (pool OpenMP de
16 threads réveillé pour une seule ligne).

**Lecture** : le modèle lui-même (0,13 ms) ne pèse pas 1 % de la requête. Les trois quarts du
temps partent dans `encode` : pour chaque colonne, `pd.to_numeric(frame[col])` ou
`frame[col].map(...)` crée une `Series` pandas, soit 122 allers-retours dans pandas pour une
seule valeur chacun. Le profil cProfile le confirme (fonctions internes de pandas en tête).

## 3. Hypothèses (chiffrées avant les essais)

| # | Hypothèse | Gain attendu |
|---|---|---|
| H1 | Encoder directement le dict validé en numpy, sans DataFrame | jusqu'à ~12,5 ms (DataFrame + `encode`) |
| H2 | Un seul thread LightGBM par client (`num_threads=1`) | supprimer la queue p95 (jusqu'à 6 ms), rien sur la médiane |
| H3 | ONNX Runtime à la place de LightGBM | au mieux une fraction des 0,13 ms du modèle |
| H4 | GPU (le Space est en ZeroGPU) | négatif : transfert et allocation ≫ 0,13 ms de calcul |

## 4. Essais et gains mesurés

| Essai | Avant (p50 / p95) | Après (p50 / p95) | Gain p50 | Retenu |
|---|---|---|---|---|
| H1 — `encode_record` numpy (et plus de DataFrame) | 12,50 / 13,21 ms ² | **0,017 / 0,024 ms** | −99,9 % | ✅ |
| H2 — `predict` à `num_threads=1` | 0,133 / 6,00 ms ³ | **0,118 / 0,141 ms** | −11 % (p95 −98 %) | ✅ |
| H2 — `pred_contrib` à `num_threads=1` | 1,65 / 4,93 ms | **1,19 / 1,27 ms** | −28 % (p95 −74 %) | ✅ |
| H3 — ONNX Runtime (onnxmltools, float32, 1 thread) | 0,116 / 0,136 ms | 0,078 / 0,090 ms | −0,04 ms | ❌ |
| H4 — GPU | — | non essayé (voir § 6) | — | ❌ |

² DataFrame (0,94 ms) + `encode` (11,56 ms). ³ Série où la queue OpenMP est apparue.

**Bout en bout** (`scripts/profile_inference.py`, même machine, 1 000 appels) :

| Route | Avant p50 / p95 | Après p50 / p95 | Gain |
|---|---|---|---|
| `/predict` | 15,62 / 16,77 ms | **1,99 / 2,42 ms** | **−87 % / −86 %** |
| `/predict/explain` | 16,97 / 18,49 ms | **3,52 / 4,03 ms** | **−79 % / −78 %** |
| inférence seule (`inference_ms` du `/predict`) | 12,13 / 13,06 ms | **0,10 / 0,13 ms** | −99 % |

`scripts/bench_latency.py` (client d'exemple, 1 000 requêtes) confirme : latence totale
p50 = 1,96 ms, p95 = 2,33 ms, p99 = 2,64 ms (contre 13,2 / 14,4 / 15,6 ms le 22/11).

**Pourquoi ONNX est écarté** : il gagne 0,04 ms par appel, soit 2 % de la nouvelle latence,
mais il calcule en float32 (écart de score jusqu'à **2,6·10⁻³**, contre 0 aujourd'hui ; aucune
décision changée sur les 1 000 clients, mais la non-régression stricte à 10⁻⁹ ne tient plus),
il n'offre pas les contributions SHAP natives (`/predict/explain` garderait LightGBM : deux
moteurs à maintenir), il ajoute ~26 Mo de dépendances à l'image et une étape de conversion à
versionner. Coût et risque supérieurs au gain.

**Ce qui reste** (≈ 1,9 ms sur `/predict`) : la pile ASGI et le transport de `TestClient`
(boucle asyncio, passage par un thread de travail pour une route synchrone, décodage JSON),
visible en tête du cProfile après optimisation. C'est un coût du framework, du même ordre que
le réseau réel du Space ; le réduire demanderait de changer de serveur ou de passer les
routes en `async`, pour un gain sans effet visible pour l'utilisateur.

## 5. Non-régression

- **Scores** : `tests/test_non_regression.py::test_chemin_rapide_de_l_api_identique_a_p6`
  (marqué `integration`, lancé par la gate de release sur les vrais artefacts) compare
  `score_record` aux scores de P6 sur les 1 000 clients figés : **écart max = 0** (tolérance
  10⁻⁹), **décisions identiques**. Le test historique du chemin par lot reste vert.
- **Encodage** : `encode_record` donne exactement la même matrice qu'`encode` (testé sur
  les cas limites : catégorie inconnue ou absente → −1, numérique absent → NaN, entier,
  booléen, colonne absente ou valeur illisible → erreur) ; sur les 1 000 clients réels, les
  deux matrices sont identiques.
- **Threads** : `num_threads=1` ne change rien au calcul (écart = 0 sur les scores et les
  contributions SHAP) ; un test vérifie que chaque prédiction d'un client passe à 1 thread.
- **Biais** : aucun score ne change, donc aucun indicateur d'équité (taux de refus par
  `CODE_GENDER`, ADR-007) ne peut bouger. Rien à recalculer.
- Suite unitaire : 303 tests, couverture lignes et branches 100 %.

## 6. Configuration finale justifiée

**Logiciel**
- Chemin d'un client : `encode_record` (numpy) → `booster.predict(num_threads=1)`. Le chemin
  par lot (`encode` pandas + `predict`, multithread) reste pour les traitements de masse
  (non-régression, job de dérive), où pandas vectorise et où plusieurs threads servent.
- Modèle LightGBM natif conservé : exact, SHAP natif, une seule dépendance.

**Matériel**
- **CPU suffit, et le GPU n'apporte rien** : sur une ligne, le calcul du modèle prend
  0,1 ms. Sur GPU, il faudrait une version de LightGBM compilée pour CUDA, copier la ligne
  vers la carte et le résultat en retour (≈ dizaines de µs à plusieurs ms) ; avec ZeroGPU,
  chaque appel `@spaces.GPU` attend en plus l'allocation d'une carte partagée (de l'ordre de
  la seconde). Le GPU est rentable pour des milliers de lignes ou des réseaux de neurones,
  pas pour 2 983 petits arbres sur un client.
- **Un seul thread par requête** : le Space dispose de peu de vCPU partagés ; laisser
  LightGBM réveiller tous les cœurs pour une ligne crée de la contention entre requêtes
  concurrentes (queue p95). Un thread par requête laisse les autres cœurs aux requêtes
  simultanées : c'est le bon réglage pour la **montée en charge** (plusieurs workers uvicorn
  plutôt que plusieurs threads par prédiction).
- Le Space reste sur la configuration choisie par William (ZeroGPU, l'API tournant sur le
  CPU du conteneur) : l'optimisation ne demande aucun changement matériel.

**Déploiement** : l'optimisation part avec la release du lot v0.5.0 (CI de PR, puis
release → image GHCR → Space), sans étape nouvelle. L'effet se lira directement dans l'onglet
Monitoring : la tuile « inférence p50/p95 » doit chuter d'environ 12 ms à environ 0,1 ms.

## 7. Limites

- Mesures locales (en processus, sans réseau) : en production, la latence perçue ajoute le
  réseau et le proxy du Space ; le gain absolu (~13 ms par appel) reste, la part relative
  diminue.
- Une seule machine de mesure, en processus et non dans `docker run --cpus=2` comme le
  prévoyait l'ADR-006 ; pas de test de charge concurrent. La confirmation sur le Space (§ 8)
  compense : ce sont ses percentiles qui font foi.
- Le reste du temps est dans le framework (ASGI, JSON) : optimisable, mais sans effet métier.

## 8. Hypothèses et choix à valider par William (👤)

- [ ] **Hypothèses** : relire H1-H4 face au profil (§ 2) — sont-elles celles que tu aurais
      formulées ? Savoir expliquer pourquoi `encode` coûtait 11 ms pour 122 valeurs.
- [ ] **Choix de la configuration finale** : garder LightGBM natif (et non ONNX) et un thread
      par requête — valider l'arbitrage gain / risque / maintenance du § 4.
- [ ] **Non-régression** : vérifier toi-même `MODEL_DIR=artifacts uv run pytest -m integration
      tests/test_non_regression.py` (3 tests verts, écart 0).
- [ ] Après la release : comparer `inference_ms` avant/après dans Neon (requête p95 de
      `docs/monitoring.md`) et faire la capture pour la soutenance.
