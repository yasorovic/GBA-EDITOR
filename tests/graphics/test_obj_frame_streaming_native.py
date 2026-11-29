"""Streaming des frames OBJ : le tick émis recopie la frame courante dans la fenêtre VRAM.

Le vrai bloc de `anim_tick_lines` est exécuté en C, avec un `obj_frame_upload` qui ENREGISTRE
ses appels (base de fenêtre, frame, tuiles par frame) au lieu d'écrire en VRAM. On prouve deux
choses du modèle : un DMA part quand, et seulement quand, la frame change, et il vise la base de
la fenêtre de l'entrée (`g_vram_base[e]`) avec la frame courante. Le `obj_frame_upload` lui-même
n'est qu'une copie (relue dans `gba_engine.h`).
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from native_toolchain import compilateur_hote, environnement

DEMO = Path(__file__).resolve().parents[2] / "Project Demo" / "Platformer"
MOVING = 1          # l'état Moving du Player : 6 frames, boucle, vitesse 8

SONDE = """
#include <stdio.h>
typedef signed char s8; typedef unsigned char u8; typedef short s16;
typedef struct { int vx, vy; s8 dir_x, dir_y, facing_x, facing_y; } A;
typedef struct { u8 facing_auto, anim_state, anim_loop, anim_finished, anim_length;
                 s16 anim_speed; s8 face_x; int frame, timer; } O;
A g_actors[1]; O g_oam_entries[1];
/* La fenêtre VRAM de l'entrée 0 commence à la tuile 40. */
s16 g_vram_base_tbl[1] = {40}; const s16* g_vram_base = g_vram_base_tbl;
/* obj_frame_upload enregistré : chaque appel laisse (tuile, frame, tpf) dans un journal. */
int up_tile[256], up_frame[256], up_tpf[256], up_n = 0;
static void obj_frame_upload(int tile, const void* sheet, int frame, int tpf){
    (void)sheet; up_tile[up_n]=tile; up_frame[up_n]=frame; up_tpf[up_n]=tpf; up_n++;
}
const unsigned int sprite_PlayerTiles[1] = {0};
%(tables)s
int main(void){
    O z = {0}; g_oam_entries[0] = z;
    g_oam_entries[0].facing_auto = 1; g_oam_entries[0].anim_state = %(moving)d;
    g_oam_entries[0].frame = 0; g_oam_entries[0].anim_speed = -1;  /* vitesse de l'état */
    g_actors[0].facing_x = 1;                                      /* regarde à droite, avance */
    for(int t = 0; t < 40; t++){
        int avant = up_n;
        {
%(tick)s
        }
        /* une ligne par tick : frame après le tick, et le dernier DMA s'il y en a eu un */
        if(up_n > avant) printf("%%d %%d 1 %%d %%d\\n", t, g_oam_entries[0].frame,
                                 up_tile[up_n-1], up_frame[up_n-1]);
        else             printf("%%d %%d 0 -1 -1\\n", t, g_oam_entries[0].frame);
    }
    return 0;
}
"""


@pytest.fixture(scope="module")
def ticks(tmp_path_factory):
    compilateur = compilateur_hote()
    if compilateur is None:
        pytest.skip("aucun compilateur C hôte ; le streaming est vérifié en CI")
    if not DEMO.is_dir():
        pytest.skip("projet de démo absent")
    from core.project import Project
    from codegen.runtime_codegen.gen_sprite import anim_tables_for, anim_tick_lines
    dossier = tmp_path_factory.mktemp("obj_stream")
    copie = dossier / "Platformer"
    shutil.copytree(DEMO, copie, ignore=shutil.ignore_patterns("build"))
    p = Project.open(copie)
    sprite = p.get_sprite("Player")
    source = SONDE % {
        "tables": "\n".join(anim_tables_for(p, sprite)),
        "tick": "\n".join(anim_tick_lines(0, "sprite_Player", tiles_per_frame=sprite.tiles_per_frame)),
        "moving": MOVING,
    }
    (dossier / "probe.c").write_text(source, encoding="utf-8")
    binaire = dossier / "probe"
    r = subprocess.run([compilateur, "-std=gnu11", "-O0", "-w", "-o", str(binaire), str(dossier / "probe.c")],
                       capture_output=True, text=True, env=environnement(compilateur))
    assert r.returncode == 0, r.stderr
    run = subprocess.run([str(binaire)], capture_output=True, text=True, env=environnement(compilateur))
    assert run.returncode == 0, run.stderr
    out = []
    for ligne in run.stdout.strip().splitlines():
        t, frame, dma, tile, upframe = (int(v) for v in ligne.split())
        out.append({"t": t, "frame": frame, "dma": dma, "tile": tile, "upframe": upframe})
    return out, sprite.tiles_per_frame


def test_un_dma_part_exactement_quand_la_frame_change(ticks):
    rows, _ = ticks
    for r in rows:
        changed = r["t"] > 0 and r["frame"] != rows[r["t"] - 1]["frame"]
        # le 1er tick recale la frame sur le début de l'état (resync) : un DMA est permis aussi là
        if r["t"] == 0:
            continue
        assert r["dma"] == (1 if changed else 0), r


def test_le_dma_vise_la_fenetre_de_l_entree_avec_la_frame_courante(ticks):
    rows, _ = ticks
    for r in rows:
        if r["dma"]:
            assert r["tile"] == 40            # g_vram_base[0], la base de la fenêtre
            assert r["upframe"] == r["frame"]  # la frame qui vient d'être posée


def test_l_animation_avance_donc_des_dma_partent(ticks):
    rows, _ = ticks
    assert sum(r["dma"] for r in rows) >= 3          # l'état Moving boucle sur plusieurs frames
    assert len({r["frame"] for r in rows}) > 1
