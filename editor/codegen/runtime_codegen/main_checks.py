"""runtime_codegen/main_checks.py : les contrôles bloquants de `generate_main`, avant d'écrire une ligne de C.

Ce qui ne se verrait qu'à l'exécution, chez le joueur, fait échouer le build ici : tuiles OBJ, SRAM, parenté."""
from __future__ import annotations

from core.diagnostic import build_error, build_warning
from codegen.runtime_codegen.gen_save import save_fatal
from codegen.runtime_codegen.gen_scene_query import parent_depths
from core.models.components import PhysicsBodyComponent, CollisionShapeComponent


def child_physics_warnings(p, all_scene_data: list[dict]) -> list[str]:
    """Un enfant suit son parent : une passe physique qui le déplace serait écrasée par la composition. Ni corps mobile
    ni résolution contre la carte (`solid`) ne sont compilés sur lui ; Block et Sensor, eux, fonctionnent toujours."""
    warnings = []

    def inspect(components, who: str):
        if any(isinstance(c, PhysicsBodyComponent) and c.active for c in components):
            warnings.append(f'PhysicsBody on {who} is not built because the child follows its parent. '
                            "Block and Sensor collision shapes still work.")
        if any(isinstance(c, CollisionShapeComponent) and c.active and getattr(c, "solid", True)
               for c in components):
            warnings.append(f'Map collision on {who} is not built because the child follows its parent. '
                            "Block and Sensor collision shapes still work.")

    for data in all_scene_data:
        for actor, _sprite in data["scene_actors"]:
            if getattr(actor, "parent", None):
                inspect(getattr(actor, "components", []), f'child actor "{actor.name}"')
    for prefab in getattr(p, "prefabs", []) or []:
        for part in getattr(prefab, "children", []) or []:
            inspect(getattr(part, "components", []), f'prefab part "{part.name}" of "{prefab.name}"')
    return warnings


def check_main(p, all_scene_data: list[dict], obj_alloc: dict, obj_text_tile: int, any_obj_ui: bool, emit) -> bool:
    """False si une faute bloque le build (déjà rapportée par `emit`)."""
    # Débordement : BLOQUANT, et calculé même sans `emit` — sinon la ROM se
    # construit avec des slots hors des 128 du matériel, rien à l'écran et
    # aucune erreur (le fond de conteneur en sprites rend le cas trivial : un
    # conteneur 224×48 pavé d'une frame 8×8 réclame 168 slots à lui seul).
    _fatal: list[str] = []
    # Le débordement OAM par scène (acteurs + UI + pools > 128) est la faute du
    # BUDGET, gardée en un SEUL endroit : le validateur (`_check_actor_budget`,
    # ERREUR bloquante, même source `scene_oam_layout`). `generate_main` n'est
    # atteint qu'après une validation sans erreur (cf. rom_build) — le
    # re-contrôler ici dédoublait la règle. Reste la faute des TUILES (VRAM),
    # qui n'est pas dans le budget OAM.
    # Tuiles OBJ (VRAM) : union projet, cap selon le mode bitmap le plus
    # contraint (la VRAM BG y empiète sur l'espace sprite : 512 au lieu de 1024).
    # Vérifié TOUJOURS, pas seulement quand il y a du texte OBJ : les sprites des
    # acteurs seuls (obj_text_tile = 1re tuile libre après eux) peuvent déjà
    # déborder le plafond, et sans ce contrôle leur index boucle sur 10 bits
    # (`attr2 = ti & 0x3FF`) et va lire le début de la VRAM OBJ, à l'écran et sans
    # une erreur. Les zones de texte en sprites ajoutent leur bande par-dessus.
    _tiles_need = max((pl["tile_rel"] + pl["tiles"] for pl in obj_alloc.values()),
                      default=0) if any_obj_ui else 0
    _cap = 512 if any(getattr(sc, "render_mode", 0) in (3, 4, 5)
                      for sc in p.scenes) else 1024
    if obj_text_tile + _tiles_need > _cap:
        _fatal.append(
            (f"the text zones as sprites need {_tiles_need} OBJ tiles after "
             f"{obj_text_tile} of sprites, which is more than the {_cap} available.")
            if _tiles_need else
            (f"the sprites need {obj_text_tile} OBJ tiles, which is more than the "
             f"{_cap} available."))
    # Débordement de la SRAM, ou deux variables persistantes indiscernables :
    # même règle que ci-dessus, ça bloque. Une sauvegarde qui déborde ne se
    # verrait qu'à l'exécution, chez le joueur.
    _fatal += save_fatal(p)
    # Parenté : un parent inconnu ou un cycle empêchent de
    # calculer une profondeur, donc d'ordonner la frame. Bloquant comme le
    # budget de tuiles, et pour la même raison — ça ne se verrait qu'en jouant.
    for _d in all_scene_data:
        _fatal += parent_depths(_d["scene_actors"])[1]
    for _message in child_physics_warnings(p, all_scene_data):
        if emit:
            emit("diagnostic", build_warning(_message, "build"))
    if _fatal:
        for _m in _fatal:
            if emit:
                emit("diagnostic", build_error(_m, "build"))
        return False
    return True
