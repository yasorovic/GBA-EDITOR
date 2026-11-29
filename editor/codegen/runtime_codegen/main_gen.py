"""
runtime_codegen/main_gen.py — Génération de main.c.

Entrées  : Project, Scene, bg_pairs, scene_actors, sound_assets, prefab_sprites
Sortie   : p.src_dir/main.c

`generate_main` n'orchestre que l'ordre des sections : chacune est émise par le module de son métier
(`gen_declarations`, `gen_camera`, `gen_scene_data`, `gen_globals`, `gen_scene_init`, `gen_scene_tick`,
`gen_scene_switch`, `gen_main_loop`…).
"""
from __future__ import annotations

from core.models.field_value import var_names_from_project as _var_names
from core.project import Project
from codegen.palette_alloc import scene_bank_layout
from codegen.oam_budget import project_actor_count, project_oam_entry_count
from codegen.ui_obj_budget import scene_obj_ui_slots
from codegen.runtime_codegen.physics.blocks import block_helper_lines, project_has_blockers
from codegen.runtime_codegen.physics.body import project_has_one_way, project_one_way_tile_dirs
from codegen.runtime_codegen.physics.budget import physics_budget_line
from codegen.runtime_codegen.physics.impulses import impulse_helper_lines
from codegen.runtime_codegen.physics.contacts import contact_helper_lines
from codegen.runtime_codegen.physics.kinematic import kinematic_helper_lines, project_has_kinematic
from codegen.runtime_codegen.physics.motion import motion_helper_lines
from codegen.runtime_codegen.physics.floor import project_has_floors, floor_helper_lines
from codegen.runtime_codegen.gen_affine import compute_affine_info
from codegen.runtime_codegen.gen_camera import camera_table_lines
from codegen.runtime_codegen.gen_declarations import extern_lines, include_lines
from codegen.runtime_codegen.gen_globals import globals_lines
from codegen.runtime_codegen.gen_main_loop import main_lines, sound_memory_lines
from codegen.runtime_codegen.gen_pool import scene_pi, section_spawn
from codegen.runtime_codegen.gen_save import save_lines
from codegen.runtime_codegen.gen_scene_data import scene_data_lines
from codegen.runtime_codegen.gen_scene_display import scene_dispcnt
from codegen.obj_vram_alloc import scene_obj_vram_layout
from codegen.runtime_codegen.gen_scene_init import gen_scene_init
from codegen.runtime_codegen.gen_scene_query import (
    bg_info, lua_actor_indices, obj_tiles_used, sprite_offsets_for, ui_image_sprites,
)
from codegen.runtime_codegen.gen_scene_switch import (
    actor_lookup_lines, scene_enter_lines, scene_transitions, vtable_lines,
)
from codegen.runtime_codegen.gen_scene_tick import gen_scene_tick
from codegen.runtime_codegen.gen_sprite import anim_tables_for
from codegen.runtime_codegen.gen_text import fonts_and_texts_lines, obj_text_alloc, scene_text_reservation
from codegen.runtime_codegen.physics.character import character_solver_lines
from codegen.runtime_codegen.gen_ui import emit_ui_elements_c, emit_ui_lists_c
from codegen.runtime_codegen.gen_ui_scene import obj_text_band, text_actor_accessor_lines, ui_images_lines
from codegen.runtime_codegen.gen_vram_layout import apply_vram_layout, log_vram_layout
from codegen.runtime_codegen.input_layout import compute_input_layout
from codegen.runtime_codegen.interact_gen import interact_helper_lines, project_has_interactive
from codegen.runtime_codegen.lua_compiler import read_state_stride, state_cost_line
from codegen.runtime_codegen.main_checks import check_main
from codegen.runtime_codegen.signals import signal_runtime_lines
from codegen.runtime_codegen.sound_emit import (
    music_runtime_lines, music_runtime_stub_lines, music_transition_tick_lines, sound_box_lines,
)
from core.app_paths import RUNTIME_DIR
import codegen.build_output as build_output


# ─── point d'entrée ───────────────────────────────────────────────────────────

def generate_main(
    p: Project,
    all_scene_data: list[dict],   # list of {scene, bg_pairs, scene_actors, prefab_sprites}
    sound_assets: dict | None,
    prefab_actor_sprites: list,
    prefabs,
    emit,
    actor_defined_events: dict[str, set[str]] | None = None,
    scene_signal_names: dict[str, list[str]] | None = None,
) -> bool:
    """Génère main.c multi-scène et le copie dans p.src_dir/."""
    prefab_actor_sprites = prefab_actor_sprites or []
    has_sound   = bool(sound_assets and (sound_assets.get("sfx") or sound_assets.get("music")))
    soundbank_h = p.build_dir / "soundbank.h"
    has_soundbank = has_sound and soundbank_h.exists()
    all_scenes  = [d["scene"] for d in all_scene_data]
    scene_names = [s.name for s in all_scenes]
    start_scene = (getattr(p.settings, "start_scene", None) or
                   (scene_names[0] if scene_names else ""))
    start_idx   = next((i for i, n in enumerate(scene_names) if n == start_scene), 0)

    # Copier gba_engine.h
    _src = RUNTIME_DIR / "include" / "gba_engine.h"
    if _src.exists():
        build_output.copy(_src, p.src_dir / "gba_engine.h")

    # ── Calcul des offsets globaux des actors ─────────────────────
    # Chaque scène repart de la base OAM 0 : une seule est
    # vivante à la fois, le scene_init efface `g_actors` et repose ses acteurs
    # depuis 0. Les offsets sont donc tous nuls, et `g_actors` est dimensionné
    # sur la scène la plus gourmande (max, pas somme).
    n_actors = project_actor_count(p)
    # La taille d'un bloc d'état de script : le plus gros état des modèles compilés (lua_compiler les a notés
    # scène par scène). Un en-tête, parce que chaque script doit le connaître pour y ranger sa structure.
    build_output.write(p.src_dir / "obj_state.h", "\n".join([
        "/* obj_state.h — generated by Backstage (do not edit) */",
        "#ifndef OBJ_STATE_H",
        "#define OBJ_STATE_H",
        "/* Bytes of the script state block each actor slot carries (the biggest model state, word aligned). */",
        f"#define OBJ_STATE_STRIDE {read_state_stride(p)}",
        "#endif",
        ""]))
    _state_cost = state_cost_line(p, n_actors)
    if _state_cost:
        emit("log_line", _state_cost)
    n_oam_entries = project_oam_entry_count(p)
    scene_offsets = [0] * len(all_scene_data)
    # `pi` par scène : plages de pool per-scène (symboles `<Scène>_<Prefab>`),
    # lues de `scene_oam_layout`. Chaque scène ne porte que les pools qu'elle
    # déclare, à leur place dans SA fenêtre.
    scene_pis = [scene_pi(p, d["scene"]) for d in all_scene_data]
    for scene in all_scenes:
        emit("log_line", physics_budget_line(p, scene))

    # ── Sprites ───────────────────────────────────────────────────
    # Les sprites d'ACTEURS (posés et prefabs) ne sont plus résidents : chaque entrée
    # d'état a une FENÊTRE VRAM OBJ (`obj_vram_alloc`) où `scene_init` pose la frame de
    # départ et le tick recopie la frame courante. Seuls les sprites RÉSIDENTS — images
    # d'UI (et texte en sprites, via sa bande) — gardent une base fixe, packée en BAS de
    # la VRAM OBJ ; les fenêtres d'acteurs se posent AU-DESSUS, scène par scène.
    resident_pairs = ui_image_sprites(p)
    sprite_offsets, sprite_nframes = sprite_offsets_for(p, resident_pairs)
    obj_resident_tiles = obj_tiles_used(p, resident_pairs)

    # Les fenêtres d'acteurs occupent, par scène, [obj_resident_tiles .. total). Une
    # seule scène vit à la fois : le plus haut empilement de fenêtres borne la VRAM, et
    # la bande de texte OBJ (projet-wide) se pose au-dessus de lui.
    _max_windows = max((scene_obj_vram_layout(p, d["scene"], obj_resident_tiles).total
                        for d in all_scene_data), default=obj_resident_tiles)
    _obj_alloc = obj_text_alloc(p)
    obj_text_tile = _max_windows
    _any_obj_ui = any(scene_obj_ui_slots(p, d["scene"]) > 0 for d in all_scene_data)
    # L'OBJ est activé dès que le projet affiche un sprite : résident (UI), fenêtre
    # d'acteur, ou texte en sprites. `sprite_offsets` seul (résident) ne suffit plus
    # comme drapeau depuis que les acteurs n'y sont plus.
    _has_obj = bool(sprite_offsets) or _max_windows > obj_resident_tiles or _any_obj_ui

    # Débordement : BLOQUANT, et calculé même sans `emit`.
    if not check_main(p, all_scene_data, _obj_alloc, obj_text_tile, _any_obj_ui, emit):
        return False

    # Une seule fois par scène : `scene_init` et `scene_tick` relisent ce placement
    # (posé sur la scène par `apply_vram_layout`), ils ne le recalculent pas.
    scene_bgi: list[list[dict]] = []
    for d in all_scene_data:
        bgi_d = bg_info(p, d["scene"])
        apply_vram_layout(p, d["scene"], bgi_d, scene_text_reservation(p, d["scene"]))
        log_vram_layout(d["scene"], emit)
        scene_bgi.append(bgi_d)

    L: list[str] = include_lines(p, all_scene_data, scene_bgi, prefab_actor_sprites, has_sound, soundbank_h)
    L += extern_lines(p, all_scene_data, scene_pis, actor_defined_events)
    L += signal_runtime_lines()
    L += camera_table_lines(p)

    # ── Polices + table des textes ───────────────────────────────
    L += fonts_and_texts_lines(p, emit)

    # ── Tables d'animation par SpriteAsset (dédupliquées) ────────
    # Les sprites des IMAGES d'interface en font partie : `g_ui_images` pointe
    # ces tables-là, donc elles doivent exister — et être émises AVANT.
    _all_sprites_flat = [
        pair
        for d in all_scene_data
        for pair in d["scene_actors"]
    ] + (prefab_actor_sprites or []) + ui_image_sprites(p)
    done_anim: set[str] = set()
    for _, sprite in _all_sprites_flat:
        if sprite and sprite.asset and sprite.name not in done_anim:
            done_anim.add(sprite.name)
            L += anim_tables_for(p, sprite)
            L.append("")

    # ── Images d'interface ────────────────────────────────────────
    L += ui_images_lines(p, sprite_offsets, emit)

    # ── Visibilité des éléments d'interface ──────────────────────
    # APRÈS g_ui_regions/g_ui_images : les deux référencent un index de
    # CETTE table (`elem`), mais la lecture est par nom aux deux endroits
    # (`ui_element_index`), l'ordre d'émission n'a donc pas à être contraint
    # — placée ici pour rester avec le reste de l'UI.
    L += emit_ui_elements_c(p)
    L += emit_ui_lists_c(p, emit)

    # ── Sauvegarde ────────────────────────────────────────────────
    # Après globals.h (inclus plus haut) : les tables citent les index
    # GLOBAL_*, et le pilote appelle global_read/global_write.
    L += save_lines(p, emit)

    # ── Character solver (dispatch via pointeur) ──────────────────
    L += character_solver_lines(project_one_way_tile_dirs(p))
    # Le pas du mouvement automatique, lu par le descripteur de modèle (cf. physics/motion.py).
    L += motion_helper_lines()
    if project_has_kinematic(p):
        L += kinematic_helper_lines()
    if project_has_floors(p):
        L += floor_helper_lines()
    if project_has_interactive(p):
        L += interact_helper_lines()
    if project_has_blockers(p):
        L += block_helper_lines(project_has_one_way(p))
        L += impulse_helper_lines()
    # Les contacts entre acteurs (`on_collision_*`), lus au descripteur de modèle (cf. physics/contacts.py).
    L += contact_helper_lines()

    # ── Cartes de collision et palettes, par scène ────────────────
    L += scene_data_lines(p, all_scene_data)

    # ── Globals ───────────────────────────────────────────────────
    # Anneau + compteurs d'input : profondeur et bitset `buffered` calculés depuis les actions RÉELLEMENT
    # déclarées et interrogées par le projet (`compute_input_layout`, seule source, la même que
    # `lua_compiler.py` pour le catalogue de chaque script).
    _input_layout = compute_input_layout(p)
    L += globals_lines(p, all_scene_data, scene_pis, n_actors, n_oam_entries, _input_layout)

    # Spawn helpers — un jeu par scène (`spawn_<Scène>_<Prefab>`), chacun contre
    # SA plage OAM et SA banque de palette OBJ.
    for d, spi in zip(all_scene_data, scene_pis):
        _obj_layout = scene_bank_layout(p, d["scene"], "obj")
        L += section_spawn(spi, p, _obj_layout,
                            actor_defined_events=actor_defined_events)

    # Émis dès qu'UNE scène a de l'UI OBJ (le pointeur est projet-global, posé par scene_init).
    if _any_obj_ui:
        L += text_actor_accessor_lines()

    if has_soundbank:
        L += sound_box_lines(p, sound_assets)

    # Indices (GLOBAUX) des acteurs de chaque scène dont le script est du Lua.
    scene_lua_idx: list[set[int]] = [
        lua_actor_indices(p, d["scene_actors"], off) for off, d in zip(scene_offsets, all_scene_data)]

    # ── scene_init_X() par scène ──────────────────────────────────
    for i, d in enumerate(all_scene_data):
        sc         = d["scene"]
        act_off    = scene_offsets[i]
        bgi_d      = scene_bgi[i]
        sa         = d["scene_actors"]

        L += gen_scene_init(
            p, sc, act_off, bgi_d, sa, scene_lua_idx[i], scene_pis[i],
            sprite_offsets, scene_dispcnt(p, sc, bgi_d, _has_obj), has_sound, sound_assets,
            actor_defined_events=actor_defined_events,
            obj_text_oam=obj_text_band(p, sc, obj_text_tile, emit), obj_text_tile=obj_text_tile,
            emit=emit,
            affine_info=compute_affine_info(act_off, sa, _var_names(p)),
            obj_resident_tiles=obj_resident_tiles,
        )

    # ── scene_tick_X() par scène ──────────────────────────────────
    for i, d in enumerate(all_scene_data):
        sc      = d["scene"]
        act_off = scene_offsets[i]
        sa      = d["scene_actors"]

        L += gen_scene_tick(
            p, sc, act_off, scene_bgi[i], sa, scene_lua_idx[i], scene_pis[i],
            sprite_offsets, sprite_nframes,
            actor_defined_events=actor_defined_events,
            affine_info=compute_affine_info(act_off, sa, _var_names(p)),
            input_layout=_input_layout,
            signal_names=(scene_signal_names or {}).get(sc.name, []),
        )

    # ── Table des scènes, acteur par nom, fondu ───────────────────
    n_scenes = len(all_scene_data)
    trans = scene_transitions(p, all_scene_data)
    # Aucune scène n'a de transition → rien de tout ceci n'est émis : un projet
    # qui n'en veut pas garde la bascule sèche d'avant, au bit près.
    has_transitions = any(m for m, _, _ in trans)
    L += vtable_lines(all_scene_data, trans, has_transitions)
    L += actor_lookup_lines(p, all_scene_data)
    if has_transitions:
        L += scene_enter_lines(n_scenes)

    # ── Transitions musicales ────────────────────
    # Un seul point d'écriture du volume de module et de la bascule, comme la caméra n'a qu'un seul
    # point d'écriture de sa position : deux mécanismes qui écrivent le même registre sans se
    # coordonner, c'est le défaut qu'on a déjà corrigé une fois.
    if has_soundbank:
        L += music_runtime_lines(p, sound_assets)
        L += music_transition_tick_lines()
    elif has_sound:
        L += music_runtime_stub_lines()

    # ── main() ────────────────────────────────────────────────────
    L += sound_memory_lines(p, has_soundbank)
    L += main_lines(p, sprite_offsets, start_idx, start_scene, n_scenes, has_sound, soundbank_h, has_transitions)

    out = p.src_dir / "main.c"
    build_output.write(out, "\n".join(L) + "\n")
    if emit:
        emit("log_line", f"[gen] {out.relative_to(p.root)}")
    return True
