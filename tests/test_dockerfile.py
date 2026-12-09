"""Image Docker : la couche des correctifs Debian ne doit pas venir d'un cache périmé (#66)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_couche_apt_invalidee_par_un_argument() -> None:
    # Le cache type=gha resservait une couche « apt-get upgrade » ancienne : Trivy bloquait
    # la release v0.5.0 sur des CVE déjà corrigées. L'ARG doit précéder la couche apt.
    runtime = (ROOT / "Dockerfile").read_text().split("\nFROM python:3.12-slim\n")[-1]
    assert "ARG APT_REFRESH" in runtime
    assert runtime.index("ARG APT_REFRESH") < runtime.index("apt-get upgrade")


def test_release_passe_la_date_du_jour() -> None:
    release = (ROOT / ".github/workflows/release.yml").read_text()
    assert "APT_REFRESH=${{ steps.name.outputs.today }}" in release
    assert "today=$(date -u +%F)" in release
