"""Profiling du chemin d'inférence (#19) : étapes chronométrées et cProfile.

    MODEL_DIR=artifacts uv run python scripts/profile_inference.py [--n 1000] [--out profil.json]

Clients : `sample_clients.csv` (1 000 clients du jeu de test), rejoués en boucle. Chaque étape
du chemin `/predict` et `/predict/explain` est mesurée séparément (p50/p95 en ms), puis la
requête HTTP complète via `TestClient` (middleware de journalisation inclus, sans base : la
ligne JSON sur stdout est redirigée). Un profil cProfile des fonctions les plus coûteuses
complète le tableau. Agrégats seulement : aucune donnée client n'est écrite.
"""

from __future__ import annotations

import argparse
import contextlib
import cProfile
import io
import json
import os
import pstats
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402

from credit_scoring.api.features_schema import FEATURE_ORDER  # noqa: E402
from credit_scoring.api.schemas import ClientFeatures  # noqa: E402
from credit_scoring.api.scoring import _response, load_demo_clients  # noqa: E402
from credit_scoring.model import load_model, model_dir  # noqa: E402


def quantiles(samples: list[float]) -> dict[str, float]:
    """p50, p95 et moyenne en millisecondes."""
    ordered = sorted(samples)
    p95 = ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]
    return {
        "p50_ms": round(statistics.median(ordered), 4),
        "p95_ms": round(p95, 4),
        "mean_ms": round(statistics.fmean(ordered), 4),
    }


def timed(fn: Callable[[Any], Any], inputs: list[Any], warmup: int = 20) -> dict[str, float]:
    """Durée de `fn(x)` pour chaque entrée, après un échauffement."""
    for x in inputs[:warmup]:
        fn(x)
    samples = []
    for x in inputs:
        start = time.perf_counter()
        fn(x)
        samples.append((time.perf_counter() - start) * 1000)
    return quantiles(samples)


def valid_clients(directory: Path, n: int) -> list[dict[str, Any]]:
    """`n` clients valides (ceux qui passent le contrat), rejoués en boucle si besoin."""
    raw = list(load_demo_clients(directory).values())
    ok = []
    for values in raw:
        with contextlib.suppress(ValueError):
            ClientFeatures.model_validate(values)
            ok.append(values)
    return [ok[i % len(ok)] for i in range(n)]


def profile_steps(n: int) -> dict[str, Any]:
    directory = model_dir()
    model = load_model(directory)
    raws = valid_clients(directory, n)
    clients = [ClientFeatures.model_validate(r) for r in raws]
    dumps = [c.model_dump() for c in clients]
    frames = [pd.DataFrame([d], columns=list(FEATURE_ORDER)) for d in dumps]
    matrices = [model.encode(f) for f in frames]

    steps = {
        "validation Pydantic": timed(ClientFeatures.model_validate, raws),
        "model_dump": timed(lambda c: c.model_dump(), clients),
        "DataFrame (1 ligne)": timed(
            lambda d: pd.DataFrame([d], columns=list(FEATURE_ORDER)), dumps
        ),
        "encode (pandas)": timed(model.encode, frames),
        "booster.predict": timed(model.booster.predict, matrices),
        "booster.predict pred_contrib": timed(
            lambda m: model.booster.predict(m, pred_contrib=True), matrices
        ),
        "réponse (bornes + Pydantic)": timed(lambda d: _response(model, d, 0.1, None), dumps),
        "sérialisation JSON": timed(
            lambda d: _response(model, d, 0.1, None).model_dump_json(), dumps
        ),
        "model.predict (encode + predict + DataFrame)": timed(model.predict, frames),
        # Chemin optimisé (#19) : numpy client par client, un seul thread.
        "encode_record (numpy)": timed(model.encode_record, dumps),
        "booster.predict num_threads=1": timed(
            lambda m: model.booster.predict(m, num_threads=1), matrices
        ),
        "booster.predict pred_contrib num_threads=1": timed(
            lambda m: model.booster.predict(m, pred_contrib=True, num_threads=1), matrices
        ),
        "score_record (encode + predict)": timed(model.score_record, dumps),
        "explain_record (encode + predict + SHAP)": timed(model.explain_record, dumps),
    }
    return {"model": model, "raws": raws, "steps": steps}


def profile_http(raws: list[dict[str, Any]]) -> dict[str, Any]:
    """Requête complète via TestClient (middleware inclus, sans base de données)."""
    from fastapi.testclient import TestClient

    from credit_scoring.api.app import app
    from credit_scoring.monitoring import writer

    # La ligne JSON du middleware est formatée comme en production, mais écrite en mémoire.
    writer._stdout.setStream(io.StringIO())
    os.environ.pop("DATABASE_URL", None)
    key = os.environ.setdefault("API_KEY", "profiling")
    headers = {"X-API-Key": key}
    out: dict[str, Any] = {}
    with TestClient(app) as client:
        for path in ("/predict", "/predict/explain"):

            def call(body: dict[str, Any], path: str = path) -> None:
                response = client.post(path, json=body, headers=headers)
                response.raise_for_status()

            out[path] = timed(call, raws)
        profiler = cProfile.Profile()
        profiler.enable()
        for body in raws[:300]:
            client.post("/predict", json=body, headers=headers)
        profiler.disable()
    stream = io.StringIO()
    pstats.Stats(profiler, stream=stream).strip_dirs().sort_stats("tottime").print_stats(25)
    out["cprofile_predict_top25"] = stream.getvalue()
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=1000)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    result = profile_steps(args.n)
    http = profile_http(result["raws"])
    report = {"n": args.n, "steps": result["steps"], "http": http}
    print(f"{'étape':<46} {'p50 ms':>9} {'p95 ms':>9}")
    for name, q in {**result["steps"], **{k: v for k, v in http.items() if k[0] == "/"}}.items():
        print(f"{name:<46} {q['p50_ms']:>9.3f} {q['p95_ms']:>9.3f}")
    print(http["cprofile_predict_top25"])
    if args.out:
        args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
