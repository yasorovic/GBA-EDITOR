"""La sémantique de `self.anim_speed`, exécutée en C (le vrai bloc émis par `anim_tick_lines`).

Surcharge de la vitesse d'animation portée par l'emplacement OAM : -1 suit la vitesse authored de
l'état (la source de vérité, Sprite Editor), 0 FIGE l'animation sur la frame courante, une valeur
positive impose un nombre explicite de ticks entre deux frames. Le champ naît à -1 ; seul un script y
pose 0. On le prouve sur le Player du platformer, dont l'état Moving boucle sur 6 frames à la vitesse 8."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from native_toolchain import compilateur_hote, environnement

DEMO = Path(__file__).resolve().parents[2] / "Project Demo" / "Platformer"

# Player : Idle (0), Moving (1) = 6 frames/direction, boucle, vitesse 8, Jumping (2).
MOVING = 1

SONDE = """
#include <stdio.h>
typedef signed char s8; typedef unsigned char u8; typedef short s16;
typedef struct { int vx, vy; s8 dir_x, dir_y, facing_x, facing_y; } A;
typedef struct { u8 facing_auto, anim_state, anim_loop, anim_finished, anim_length;
                 s16 anim_speed; s8 face_x; int frame, timer; } O;
A g_actors[1]; O g_oam_entries[1];
/* Streaming des frames OBJ : base de fenêtre + stub du DMA (la sonde vérifie la
   vitesse d'animation, pas le contenu VRAM). */
const unsigned int sprite_PlayerTiles[1] = {0};
s16 g_vram_base_tbl[1]; const s16* g_vram_base = g_vram_base_tbl;
static int obj_frame_upload(int t, const void* s, int f, int tpf){ (void)t;(void)s;(void)f;(void)tpf; return 1; }
%(tables)s
int main(void) {
    int state, dx, face, speed, nticks;
    while (scanf("%%d %%d %%d %%d %%d", &state, &dx, &face, &speed, &nticks) == 5) {
        O z = {0}; g_oam_entries[0] = z;
        g_actors[0].facing_x = dx;
        g_oam_entries[0].facing_auto = 1; g_oam_entries[0].anim_state = state;
        g_oam_entries[0].frame = 0;  g_oam_entries[0].face_x = face;
        g_oam_entries[0].anim_speed = speed;
        int fs0 = -1, moved = 0;
        for (int t = 0; t < nticks; t++) {
            {
%(tick)s
            }
            if (t == 0) fs0 = g_oam_entries[0].frame;           /* frame de départ, après recalage */
            else if (g_oam_entries[0].frame != fs0) moved = 1;   /* l'animation a avancé au moins une fois */
        }
        printf("%%d %%d\\n", moved, g_oam_entries[0].frame);
    }
    return 0;
}
"""


@pytest.fixture(scope="module")
def sonde(tmp_path_factory):
    compilateur = compilateur_hote()
    if compilateur is None:
        pytest.skip("aucun compilateur C hôte ; la vitesse d'animation est vérifiée en CI")
    if not DEMO.is_dir():
        pytest.skip("projet de démo absent")
    from core.project import Project
    from codegen.runtime_codegen.gen_sprite import anim_tables_for, anim_tick_lines
    dossier = tmp_path_factory.mktemp("anim_speed")
    copie = dossier / "Platformer"
    shutil.copytree(DEMO, copie, ignore=shutil.ignore_patterns("build"))
    p = Project.open(copie)
    source = SONDE % {"tables": "\n".join(anim_tables_for(p, p.get_sprite("Player"))),
                      "tick": "\n".join(anim_tick_lines(0, "sprite_Player"))}
    (dossier / "probe.c").write_text(source, encoding="utf-8")
    binaire = dossier / "probe"
    resultat = subprocess.run([compilateur, "-std=gnu11", "-O0", "-w", "-o", str(binaire),
                               str(dossier / "probe.c")],
                              capture_output=True, text=True, env=environnement(compilateur))
    assert resultat.returncode == 0, resultat.stderr

    def lancer(speed, nticks, *, state=MOVING, dx=1, face=1):
        sortie = subprocess.run([str(binaire)], input=f"{state} {dx} {face} {speed} {nticks}",
                                capture_output=True, text=True,
                                env=environnement(compilateur)).stdout.split()
        return int(sortie[0]), int(sortie[1])      # (a avancé ?, frame finale)

    return lancer


def test_zero_fige_l_animation(sonde):
    """100 ticks, anim_speed = 0 : la frame ne bouge jamais."""
    moved, _ = sonde(0, 100)
    assert moved == 0


def test_moins_un_suit_la_vitesse_authored_de_l_etat(sonde):
    """-1 = la vitesse de l'état (8 ticks) : rien après 2 ticks, avancé après 40."""
    assert sonde(-1, 2)[0] == 0
    assert sonde(-1, 40)[0] == 1


def test_valeur_positive_surcharge_la_vitesse(sonde):
    """anim_speed = 2 avance plus vite que les 8 ticks de l'état : avancé dès 2 ticks."""
    assert sonde(2, 2)[0] == 1
