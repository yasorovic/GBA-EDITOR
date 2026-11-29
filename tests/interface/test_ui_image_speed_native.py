"""La grammaire de `UIImageInfo.speed`, jouée par le VRAI `ui_image_update` (sonde native).

Alignée sur `actor.anim_speed` : -1 suit la vitesse authored de l'état (source de vérité), 0 FIGE
l'animation, une valeur positive impose les ticks entre deux frames. On compile la sonde contre
`gba_engine.h` (comme `tests/native/ui_image_probe.c`) et on lit la frame vivante de trois images aux
surcharges -1 / 0 / 2 partageant un état qui boucle sur 2 frames à la vitesse 8.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from native_toolchain import compilateur_hote, environnement

REPO_DIR = Path(__file__).resolve().parents[2]
NATIVE_DIR = REPO_DIR / "tests" / "native"


@pytest.fixture(scope="module")
def frames(tmp_path_factory) -> dict:
    compilateur = compilateur_hote()
    if compilateur is None:
        message = "aucun compilateur C hôte : la vitesse des images d'UI n'est PAS vérifiée"
        if os.environ.get("GBA_TESTS_REQUIRE_NATIVE"):
            pytest.fail(message)
        pytest.skip(message + " ; elle l'est en CI")
    env = environnement(compilateur)
    binaire = tmp_path_factory.mktemp("native") / "ui_image_speed_probe"
    resultat = subprocess.run(
        [compilateur, "-std=c11", "-O0", "-o", str(binaire), str(NATIVE_DIR / "ui_image_speed_probe.c"),
         "-I", str(NATIVE_DIR / "libgba_shim"), "-I", str(REPO_DIR / "runtime" / "include")],
        capture_output=True, text=True, env=env)
    if resultat.returncode != 0:
        pytest.fail(f"la sonde ne compile plus contre gba_engine.h :\n{resultat.stderr[-2000:]}")
    sortie = subprocess.run([str(binaire)], capture_output=True, text=True, env=env).stdout
    out: dict = {}
    for ligne in sortie.split("\n"):
        if not ligne.strip():
            continue
        ticks, img, frame = ligne.split()
        out[(int(ticks), int(img))] = int(frame)
    return out


# img 0 = speed -1 (suit l'état, 8 ticks) ; img 1 = speed 0 (figé) ; img 2 = speed 2 (explicite).

def test_moins_un_suit_la_vitesse_de_l_etat(frames):
    assert frames[(1, 0)] == 0 and frames[(2, 0)] == 0      # 8 > 2 : rien encore
    assert frames[(40, 0)] != 0                              # avancé après 40 ticks


def test_zero_fige_l_image(frames):
    assert frames[(1, 1)] == 0 and frames[(2, 1)] == 0 and frames[(40, 1)] == 0


def test_valeur_positive_surcharge_la_vitesse(frames):
    assert frames[(1, 2)] == 0 and frames[(2, 2)] != 0       # avance dès 2 ticks, plus vite que l'état
