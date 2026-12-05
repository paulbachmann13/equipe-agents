import shutil

import pytest

from orchestrateur import execution as ex


@pytest.fixture(autouse=True)
def nettoyer_dossiers_temp_mac(monkeypatch):
    """Les projets de test sont jetables : leurs sous-dossiers temporaires du Mac aussi."""
    crees = set()
    vraie = ex.dossiers_temp_mac

    def suivie(code):
        dossiers = vraie(code)
        crees.update(dossiers)
        return dossiers

    monkeypatch.setattr(ex, "dossiers_temp_mac", suivie)
    yield
    for d in crees:
        shutil.rmtree(d, ignore_errors=True)
