"""Streaming OBJ : le spawn d'une instance recopie la frame 0 de SA planche dans sa fenêtre.

La fenêtre VRAM ne garde qu'une frame et le tick ne ré-uploade qu'au CHANGEMENT de numéro
de frame. Deux correctness de la famille « la fenêtre garde les tuiles du précédent occupant »,
vérifiées sur le C réellement émis par `section_spawn` (le spawn du pool partagé) :

- un sprite FIXE (sans états d'animation) uploade quand même au spawn — il ne tick jamais,
  seul l'upload du spawn remplit sa fenêtre ;
- deux modèles différents uploadent chacun LEUR planche, donc un emplacement de pool réutilisé
  par un autre modèle reçoit ses tuiles, pas celles de l'ancien occupant.
"""
from __future__ import annotations

from codegen.c_names import sym as c_sym
from codegen.runtime_codegen.gen_pool import scene_pi, section_spawn
from core.models.components import SpriteComponent
from core.models.scene import Prefab, Scene
from core.models.sprite import SpriteAsset
from core.project import Project
from oam_fixtures import faire_naitre


def _upload_lines(lignes: list[str]) -> list[str]:
    return [l.strip() for l in lignes if "obj_frame_upload(" in l]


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


def test_un_sprite_fixe_uploade_sa_frame_au_spawn(tmp_path):
    """Un sprite sans états ne tick jamais : s'il n'uploadait pas au spawn, sa fenêtre
    garderait les tuiles de l'occupant précédent."""
    p, scene = _projet_deux_modeles(tmp_path)
    assert p.get_sprite("SpriteAlpha").states in (None, [])      # bien un sprite fixe
    uploads = _upload_lines(section_spawn(scene_pi(p, scene), p, None))
    sym = f"sprite_{c_sym('SpriteAlpha')}Tiles"
    ligne = next(l for l in uploads if sym in l)
    assert "g_vram_base[" in ligne and ", 0," in ligne           # la frame 0, dans la fenêtre de l'entrée


def test_deux_modeles_uploadent_chacun_leur_planche(tmp_path):
    """Un emplacement de pool réutilisé par un AUTRE modèle reçoit la planche de ce modèle :
    chaque fonction de spawn émet l'upload de SA propre planche."""
    p, scene = _projet_deux_modeles(tmp_path)
    uploads = _upload_lines(section_spawn(scene_pi(p, scene), p, None))
    sym_a = f"sprite_{c_sym('SpriteAlpha')}Tiles"
    sym_b = f"sprite_{c_sym('SpriteBeta')}Tiles"
    assert any(sym_a in l for l in uploads)
    assert any(sym_b in l for l in uploads)
    # jamais la planche de l'autre modèle dans le même upload : deux planches distinctes
    assert not any(sym_a in l and sym_b in l for l in uploads)
