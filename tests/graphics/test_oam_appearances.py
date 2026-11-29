"""Marche 3a de « La struct Actor allégée » : l'apparence est une donnée du build.

Un acteur affiche UN sprite (une entrée OAM) mais peut en porter plusieurs ;
`OamEntry.appearance` dit lequel. Le C reste déroulé par entrée, et l'est désormais
par apparence. Un acteur à UNE apparence émet le C d'avant, sans `switch` —
vérifié aussi octet pour octet sur les projets démo au moment de la refonte."""
from codegen.runtime_codegen.gen_sprite import (
    Appearance, anim_tick_lines, anim_tick_variants, direction_lines, oam_write_lines,
)
from core.models.sprite import SpriteAsset


def _sprite(nom="Hero", **kw):
    return SpriteAsset(name=nom, asset=f"{nom}.png", **kw)


def _deux():
    return [Appearance(_sprite("Hero"), 0), Appearance(_sprite("Hurt"), 16, origin_x=2)]


# ── Écriture OAM ──────────────────────────────────────────────────────

def test_une_apparence_n_emet_ni_switch_ni_lecture_du_champ():
    code = "\n".join(oam_write_lines(3, 1, [Appearance(_sprite(), 8)]))
    assert "switch" not in code and "appearance" not in code
    # Streaming : l'index de tuile est la base de FENÊTRE de l'entrée (`g_vram_base[e]`),
    # constante — plus de `base + frame*tiles_per_frame`, la fenêtre ne tient qu'une frame.
    assert "u16 ti=(u16)g_vram_base[1];" in code
    # Un acteur qui n'écrit rien ne laisse rien : `oam_hide_from` éteint en fin de frame.
    assert "attr0=0x0200" not in code


def test_deux_apparences_se_choisissent_par_le_champ_de_l_entree():
    code = "\n".join(oam_write_lines(3, 1, _deux()))
    assert "switch(g_oam_entries[1].appearance)" in code
    assert code.index("case 0:") < code.index("case 1:")
    # Les deux apparences lisent la MÊME fenêtre de l'entrée (une seule active à la fois) ;
    # chaque cas garde en revanche son origine propre.
    assert "u16 ti=(u16)g_vram_base[1];" in code
    assert "-cam_x-2" in code                                # origin_x de la 2e apparence
    # une apparence inconnue ne dessine rien
    assert "default: break;" in code


def test_l_acteur_et_l_entree_restent_deux_indices_distincts():
    code = "\n".join(oam_write_lines(7, 2, _deux()))
    assert "g_actors[7].x" in code and "g_oam_entries[2]" in code
    assert "g_actors[2]" not in code and "g_oam_entries[7]" not in code
    # L'emplacement OAM n'est PAS l'entrée : il vient du compteur de la frame.
    assert "shadow_oam[_o]" in code and "shadow_oam[2]" not in code


def test_un_sprite_n_est_ecrit_que_s_il_touche_l_ecran_et_s_il_reste_une_place():
    """Test exact, sans marge : l'OAM boucle sur 256 en Y, une marge ferait revenir un grand
    sprite posé hors écran de l'autre côté. Les sprites sans place sont comptés, pas écrits."""
    code = "\n".join(oam_write_lines(0, 0, [Appearance(_sprite(frame_w=16, frame_h=24), 0)]))
    assert "if(sx+16>0&&sx<240&&sy+24>0&&sy<160){" in code
    assert "if(_oamn>=128){ g_oam_dropped++; } else {" in code
    assert "int _o=_oamn++;" in code


def test_l_ecran_ne_suit_pas_la_camera():
    code = "\n".join(oam_write_lines(0, 0, [Appearance(_sprite(), 0)], screen_space=True))
    assert "cam_x" not in code and "cam_y" not in code


# ── Tick d'animation ──────────────────────────────────────────────────

_KW = dict(sym="sprite_Hero", has_frame_sfx=False, has_frame_direct_sfx=False,
           event_lines=None, has_frame_events=False, actor_sym="a")


def test_le_tick_d_une_apparence_est_le_bloc_d_avant():
    assert anim_tick_variants(4, 1, [_KW]) == anim_tick_lines(4, entry=1, **_KW)


def test_les_premieres_lignes_du_tick_sont_le_recalcul_de_direction():
    """`anim_tick_variants` les partage entre apparences en les découpant : si le
    bloc bouge, ce test l'annonce au lieu de laisser émettre un tick tronqué."""
    direction = direction_lines(4, 1)
    tete = anim_tick_lines(4, entry=1, **_KW)[:len(direction)]
    assert tete == direction
    assert "dir_x=" in tete[0] and "dir_y=" in tete[1]                        # la trajectoire
    assert "facing_auto" in tete[2] and "facing_x=" in tete[3] and "facing_y=" in tete[4]
    assert tete[5].strip() == "}"
    assert "static const s8 _dlut" not in "\n".join(tete)


def test_deux_apparences_partagent_la_direction_et_ont_chacune_leurs_tables():
    code = "\n".join(anim_tick_variants(4, 1, [_KW, {**_KW, "sym": "sprite_Hurt"}]))
    assert code.count("if(g_oam_entries[1].facing_auto") == 1          # commun, une seule fois
    assert "switch(g_oam_entries[1].appearance)" in code
    assert "sprite_Hero_state_start" in code and "sprite_Hurt_state_start" in code
    # Chaque apparence choisit sa direction dans SES tables (plus d'étiquette `goto` : le
    # repli est un `if` imbriqué) ; le côté regardé, lui, est mis à jour une seule fois.
    assert "goto" not in code
    assert code.count("int _hd=") == 2
    assert code.count(".face_x=g_actors[4].facing_x;") == 1
