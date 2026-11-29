"""La bascule de `fill_speed` : -1 = vitesse de l'état (défaut), 0 = fond figé.

Un projet d'avant la v2 stockait 0 pour « vitesse de l'état » ; `_migrate_fill_speed` le relit en -1,
mais seulement tant que le format chargé est antérieur à 2 (sinon un 0 est un gel VOULU)."""
from __future__ import annotations

from core.models.ui_region import UIContainer, UILayout
from core.project import Project


def test_le_defaut_est_moins_un():
    assert UIContainer().fill_speed == -1


class _FauxProjet:
    """Juste ce que `_migrate_fill_speed` touche : les layouts et la version lue."""
    def __init__(self, layouts, version):
        self.ui_layouts = layouts
        self._loaded_format_version = version


def _layout():
    return UILayout(name="hud", elements=[
        UIContainer(name="depart", fill_speed=0),    # 0 hérité = vitesse de l'état
        UIContainer(name="rapide", fill_speed=5),    # surcharge explicite
        UIContainer(name="neuf", fill_speed=-1),     # déjà au nouveau défaut
    ])


def test_un_projet_ancien_convertit_le_zero_en_moins_un():
    lay = _layout()
    Project._migrate_fill_speed(_FauxProjet([lay], version=1))
    assert [e.fill_speed for e in lay.elements] == [-1, 5, -1]


def test_un_projet_deja_en_v2_garde_le_zero_qui_est_un_gel_voulu():
    lay = _layout()
    Project._migrate_fill_speed(_FauxProjet([lay], version=2))
    assert [e.fill_speed for e in lay.elements] == [0, 5, -1]
