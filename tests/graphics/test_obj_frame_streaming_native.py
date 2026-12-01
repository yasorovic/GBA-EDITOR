"""Streaming des frames OBJ : l'upload se fait au rendu OAM, à l'écran, gardé par g_last_frame.

Le vrai C émis par `oam_write_lines` est exécuté, avec un `obj_frame_upload` qui ENREGISTRE ses
appels au lieu d'écrire en VRAM. On prouve le modèle unifié de la tranche « hors écran » :
- un upload ne part QUE si l'acteur est à l'écran ET si la fenêtre ne tient pas déjà sa frame
  (`g_last_frame[e] != frame`) ;
- un acteur qui change de frame HORS écran ne recopie rien ;
- quand il revient à l'écran avec une frame absente de sa fenêtre, l'upload part alors ;
- une frame déjà présente ne se recopie pas (pas de DMA inutile tant qu'elle ne change pas).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from native_toolchain import compilateur_hote, environnement

SONDE = r"""
#include <stdio.h>
typedef signed char s8; typedef unsigned char u8; typedef short s16; typedef unsigned short u16;
typedef struct { int x, y; u8 active; } A;
typedef struct { int frame; u8 visible, flip_h, flip_v, obj_mode, priority, pal_bank, appearance; } O;
typedef struct { u16 attr0, attr1, attr2; } OAM;
A g_actors[1]; O g_oam_entries[1]; OAM shadow_oam[128];
int cam_x = 0, cam_y = 0;
int g_oam_dropped = 0;
/* La fenêtre VRAM de l'entrée 0 commence à la tuile 40 ; elle part périmée (-1). */
s16 g_vram_base_tbl[1] = {40}; const s16* g_vram_base = g_vram_base_tbl;
s16 g_last_frame[1] = {-1};
/* obj_frame_upload enregistré : renvoie 1 et journalise (tuile, frame) ; si up_full, simule
   une file pleine -> renvoie 0 sans journaliser (l'appelant garde g_last_frame périmé). */
int up_tile[256], up_frame[256], up_n = 0, up_full = 0;
int obj_frame_upload(int tile, const void* sheet, int frame, int tpf){
    (void)sheet; (void)tpf;
    if (up_full) return 0;
    up_tile[up_n]=tile; up_frame[up_n]=frame; up_n++; return 1;
}
const unsigned int sprite_ProbeTiles[1] = {0};

/* Un pas : x (Q8 ; hors écran si grand), frame courante, file pleine (1) ou libre (0). */
static const int steps[][3] = {
    {  10<<8, 0, 0 },   /* à l'écran, frame 0, fenêtre périmée -> upload 0 */
    {  10<<8, 0, 0 },   /* à l'écran, même frame -> pas d'upload */
    {  10<<8, 1, 0 },   /* à l'écran, frame change -> upload 1 */
    { 300<<8, 2, 0 },   /* HORS écran, frame change -> pas d'upload */
    {  10<<8, 2, 0 },   /* revient à l'écran, frame 2 absente -> upload 2 */
    { 300<<8, 2, 0 },   /* hors écran -> pas d'upload */
    {  10<<8, 2, 0 },   /* revient, frame 2 déjà en fenêtre -> pas d'upload */
    {  10<<8, 3, 1 },   /* à l'écran, frame 3 absente, FILE PLEINE -> drop, g_last_frame non posé */
    {  10<<8, 3, 0 },   /* même frame 3, file libre -> upload part (réessai) */
};

int main(void){
    g_actors[0].active = 1; g_oam_entries[0].visible = 1;
    for (int t = 0; t < (int)(sizeof(steps)/sizeof(steps[0])); t++){
        g_actors[0].x = steps[t][0]; g_actors[0].y = 20<<8;
        g_oam_entries[0].frame = steps[t][1];
        up_full = steps[t][2];
        int avant = up_n;
        int _oamn = 0; int _affn = 0; (void)_affn;
        {
@WRITE@
        }
        if (up_n > avant) printf("%d 1 %d %d\n", t, up_tile[up_n-1], up_frame[up_n-1]);
        else              printf("%d 0 -1 -1\n", t);
    }
    return 0;
}
"""


def test_le_c_emis_ne_marque_la_fenetre_a_jour_que_si_l_upload_a_ete_empile():
    # Contrat codegen (pas besoin de compilateur) : g_last_frame n'est posé que si
    # obj_frame_upload renvoie vrai (file non pleine), sinon réessai à l'image suivante.
    from codegen.runtime_codegen.gen_sprite import Appearance, oam_write_lines
    from core.models.sprite import SpriteAsset
    sprite = SpriteAsset(name="Probe", asset="probe.png", frame_w=16, frame_h=16)
    code = "\n".join(oam_write_lines(0, 0, [Appearance(sprite)]))
    assert "&& obj_frame_upload(g_vram_base[0]" in code
    assert ")) g_last_frame[0]=g_oam_entries[0].frame;" in code


@pytest.fixture(scope="module")
def steps(tmp_path_factory):
    cc = compilateur_hote()
    if cc is None:
        pytest.skip("aucun compilateur C hôte ; le streaming est vérifié en CI")
    from codegen.runtime_codegen.gen_sprite import Appearance, oam_write_lines
    from core.models.sprite import SpriteAsset
    sprite = SpriteAsset(name="Probe", asset="probe.png", frame_w=16, frame_h=16)
    write = "\n".join(oam_write_lines(0, 0, [Appearance(sprite)]))
    dossier = tmp_path_factory.mktemp("obj_stream")
    (dossier / "probe.c").write_text(SONDE.replace("@WRITE@", write), encoding="utf-8")
    binaire = dossier / "probe"
    r = subprocess.run([cc, "-std=gnu11", "-O0", "-w", "-o", str(binaire), str(dossier / "probe.c")],
                       capture_output=True, text=True, env=environnement(cc))
    assert r.returncode == 0, r.stderr
    run = subprocess.run([str(binaire)], capture_output=True, text=True, env=environnement(cc))
    assert run.returncode == 0, run.stderr
    out = []
    for ligne in run.stdout.strip().splitlines():
        t, dma, tile, frame = (int(v) for v in ligne.split())
        out.append({"t": t, "dma": dma, "tile": tile, "frame": frame})
    return out


def test_un_upload_part_seulement_a_l_ecran_et_quand_la_fenetre_ne_tient_pas_la_frame(steps):
    attendu = [1, 0, 1, 0, 1, 0, 0, 0, 1]    # cf. commentaires du scénario (7-8 = file pleine puis réessai)
    assert [r["dma"] for r in steps] == attendu


def test_un_acteur_hors_ecran_ne_recopie_rien(steps):
    assert steps[3]["dma"] == 0 and steps[5]["dma"] == 0


def test_un_upload_laisse_tomber_file_pleine_est_reessaye_a_l_image_suivante(steps):
    # Étape 7 : à l'écran, frame 3 absente, mais file pleine -> aucun upload journalisé,
    # et g_last_frame NON posé. Étape 8 : même frame, file libre -> l'upload part enfin
    # (preuve que la fenêtre n'a pas été crue fraîche à l'étape 7).
    assert steps[7]["dma"] == 0
    assert steps[8]["dma"] == 1 and steps[8]["frame"] == 3 and steps[8]["tile"] == 40


def test_le_dma_vise_la_fenetre_de_l_entree_avec_la_frame_courante(steps):
    for r in steps:
        if r["dma"]:
            assert r["tile"] == 40              # g_vram_base[0]
            assert r["frame"] == {0: 0, 2: 1, 4: 2, 8: 3}[r["t"]]
