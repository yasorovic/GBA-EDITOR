"""editor/codegen/obj_vram_alloc.py : allocation de la VRAM OBJ par scène, en
FENÊTRES par entrée d'état d'affichage (streaming des frames).

**Le modèle.** La VRAM OBJ de la GBA tient 1024 tuiles 4bpp (512 en mode bitmap).
L'ancien modèle « tout résident » y chargeait TOUTES les frames de TOUS les sprites
du projet d'un coup : une planche de 64 frames en 32×32 (= 1024 tuiles) remplissait
la VRAM à elle seule. Ici, chaque entrée d'état (`g_oam_entries[e]`, un acteur à
sprite) reçoit une FENÊTRE d'exactement `tiles_per_frame` tuiles, qui ne contient
jamais qu'UNE frame à la fois : le `scene_init` y charge la frame de départ, et le
tick y recopie (DMA) la frame courante quand elle change. L'`attr2` de l'acteur
pointe la base CONSTANTE de sa fenêtre ; le terme `frame*tiles_per_frame` ne vit
plus dans l'index de tuile, il vit dans l'offset de LECTURE de la planche en ROM.

**Le coût.** Budget = somme des `tiles_per_frame` des entrées de la scène, et non
plus la somme de toutes les frames de tous les sprites. Une seule scène étant
vivante à la fois (comme pour `oam_alloc`/`palette_alloc`), le plafond se vérifie
PAR SCÈNE.

**Le grain.** Une fenêtre par entrée d'état (pas par sprite) : deux acteurs du même
sprite ont deux fenêtres, car ils peuvent afficher deux frames différentes. Une
entrée du pool partagé peut héberger n'importe quel modèle, donc sa fenêtre est
dimensionnée sur le plus grand membre spawné de la scène. La taille d'une entrée est
le max de `tiles_per_frame` sur ses apparences (un porteur multi-apparences garde sa
fenêtre entre deux apparences : une seule est active à la fois).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from codegen.actor_appearance import owner_appearances
from codegen.layout_cache import layout_memo
from codegen.oam_alloc import scene_oam_layout
from core.models.scene import Scene


def _owner_window_tiles(project, owner) -> int:
    """Tuiles qu'une fenêtre doit réserver pour ce porteur : le max de
    `tiles_per_frame` sur ses apparences (une seule active à la fois, mais la
    fenêtre doit contenir la plus grande)."""
    return max((sp.tiles_per_frame for _c, sp in owner_appearances(project, owner)),
               default=0)


@dataclass
class ObjVramLayout:
    """Résultat par scène. `window_base[e]` = 1re tuile OBJ de la fenêtre de
    l'entrée d'état `e` (index dans `g_oam_entries[]` de la scène) ; `window_tiles[e]`
    sa taille. `total` = tuiles OBJ occupées par la scène (la 1re tuile libre)."""
    window_base: list[int] = field(default_factory=list)
    window_tiles: list[int] = field(default_factory=list)
    total: int = 0


def scene_obj_vram_layout(project, scene: Scene, tile_base: int = 0) -> ObjVramLayout:
    """Fenêtres VRAM OBJ d'une scène, indexées par entrée d'état.

    `tile_base` : 1re tuile OBJ libre sous les sprites RÉSIDENTS (images d'UI, texte
    en sprites) qui gardent leur place basse ; les fenêtres d'acteurs se posent
    au-dessus. 0 quand la scène n'a que des acteurs.

    Mémoïsée à portée de contexte (cf. `layout_cache`) : résultat partagé, à lire
    sans le modifier. Déterministe : mêmes (project, scene, tile_base) -> même layout,
    pour que l'upload (`gen_scene_init`), l'écriture OAM (`gen_sprite`) et le budget
    (`oam_budget`) restent cohérents sans se coordonner."""
    return layout_memo("objvram", (project, scene, tile_base),
                       lambda: _compute_obj_vram_layout(project, scene, tile_base))


def _compute_obj_vram_layout(project, scene: Scene, tile_base: int = 0) -> ObjVramLayout:
    lay = scene_oam_layout(project, scene)
    n = lay.table_size
    sizes = [0] * n

    # Entrées des acteurs posés : la fenêtre de chacun est dimensionnée sur SON porteur.
    posed = [a for a in scene.actors if getattr(a, "active", True)]
    for actor, e in zip(posed, lay.placed_entry):
        if e >= 0:
            sizes[e] = _owner_window_tiles(project, actor)

    # Entrées du pool partagé : une entrée peut héberger n'importe quel membre d'un
    # modèle spawné, donc toutes les fenêtres du pool prennent la taille du plus grand.
    shared = lay.shared
    if shared and shared.entries:
        pool_tiles = max(
            (_owner_window_tiles(project, owner)
             for m in shared.models
             for owner in [m.prefab, *(getattr(m.prefab, "children", []) or [])]),
            default=0)
        for e in range(shared.entry_start, shared.entry_start + shared.entries):
            if e < n:
                sizes[e] = pool_tiles

    bases = [0] * n
    cursor = tile_base
    for e in range(n):
        bases[e] = cursor
        cursor += sizes[e]
    return ObjVramLayout(window_base=bases, window_tiles=sizes, total=cursor)
