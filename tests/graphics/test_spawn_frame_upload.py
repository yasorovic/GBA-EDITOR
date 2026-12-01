"""Streaming OBJ : le spawn d'une instance marque sa fenêtre VRAM périmée.

La fenêtre ne garde qu'une frame et peut contenir les tuiles d'un occupant précédent. Depuis
la tranche « hors écran », l'upload n'a plus lieu au spawn mais au premier rendu À L'ÉCRAN
(garde `g_last_frame`, cf. le modèle unifié dans `_oam_body_lines`). Le spawn se contente donc
de marquer la fenêtre périmée (`g_last_frame[_e] = -1`). Deux correctness de la famille « la
fenêtre garde les tuiles du précédent occupant », sur le C émis par `section_spawn` :

- un sprite FIXE (sans états) marque bien sa fenêtre périmée — il ne tick jamais, mais le rendu
  à l'écran la rafraîchira ;
- deux modèles différents marquent chacun leur fenêtre, donc un emplacement réutilisé par un
  autre modèle sera rafraîchi (le rendu recopie alors la planche de CE modèle, cf.
  test_obj_frame_streaming_native).
"""
from __future__ import annotations

from codegen.runtime_codegen.gen_pool import scene_pi, section_spawn
from core.models.components import SpriteComponent
from core.models.scene import Prefab, Scene
from core.models.sprite import SpriteAsset
from core.project import Project
from oam_fixtures import faire_naitre


def _stale_lines(lignes: list[str]) -> list[str]:
    return [l.strip() for l in lignes if "g_last_frame" in l]


def _projet_deux_modeles(tmp_path):
    """Un projet dont la scène fait naître deux prefabs à SPRITE FIXE distinct (aucun état
    d'animation), tous deux dans le pool partagé."""
    p = Project(tmp_path)
    # Alpha : sprite FIXE (aucun état d'animation, il ne tickera jamais). Beta : animé (état par défaut).
    sprites = {"Alpha": SpriteAsset(name="SpriteAlpha", asset="alpha.png", states=[]),
               "Beta": SpriteAsset(name="SpriteBeta", asset="beta.png")}
    for nom, sprite in sprites.items():
        p.sprites.append(sprite)
        pf = Prefab(name=nom)
        pf.actor.components = [SpriteComponent(sprite_name=f"Sprite{nom}")]
        p.prefabs.items.append(pf)
    scene = Scene(name="S")
    p.scenes.items = [scene]
    faire_naitre(tmp_path, scene, "Alpha", "Beta")
    return p, scene


def test_un_sprite_fixe_marque_sa_fenetre_perimee_au_spawn(tmp_path):
    """Un sprite sans états ne tick jamais ; sans marquage, sa fenêtre garderait les tuiles de
    l'occupant précédent. Le spawn pose donc g_last_frame = -1."""
    p, scene = _projet_deux_modeles(tmp_path)
    assert p.get_sprite("SpriteAlpha").states in (None, [])      # bien un sprite fixe
    stale = _stale_lines(section_spawn(scene_pi(p, scene), p, None))
    assert any("= -1" in l for l in stale)


def test_chaque_modele_marque_sa_fenetre_au_spawn(tmp_path):
    """Un emplacement de pool réutilisé par un AUTRE modèle sera rafraîchi : chaque fonction de
    spawn marque sa fenêtre périmée (le rendu recopie ensuite la planche du bon modèle)."""
    p, scene = _projet_deux_modeles(tmp_path)
    stale = _stale_lines(section_spawn(scene_pi(p, scene), p, None))
    assert len([l for l in stale if "= -1" in l]) >= 2           # une par modèle spawné
