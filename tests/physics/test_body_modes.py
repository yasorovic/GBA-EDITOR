"""Contrat d'intégration des modes physiques dans le C émis."""

from types import SimpleNamespace

from core.models.components import CollisionShapeComponent, PhysicMaterialComponent, PhysicsBodyComponent
from core.models.scene import Actor


def _actor(name: str, solid: bool = True, mode: str | None = None) -> Actor:
    actor = Actor(name=name, components=[CollisionShapeComponent(solid=solid)])
    if mode is not None:
        actor.components.append(PhysicsBodyComponent(mode=mode))
    return actor


def test_les_scenes_heritent_du_character_et_les_modes_explicites_l_emportent():
    from codegen.runtime_codegen.physics.body import physics_body_mode, uses_character_solver

    assert physics_body_mode(_actor("Legacy")) == "CharacterBody"
    assert physics_body_mode(_actor("Hero", mode="CharacterBody")) == "CharacterBody"
    assert physics_body_mode(_actor("Wall", mode="StaticBody")) == "StaticBody"
    assert physics_body_mode(_actor("Sensor", solid=False)) is None
    assert uses_character_solver(_actor("Lift", mode="KinematicBody"))
    assert uses_character_solver(_actor("Crate", mode="RigidBody"))


def test_un_enfant_ne_peut_pas_porter_un_corps_mobile_au_build(tmp_path):
    from codegen.runtime_codegen.main_checks import child_physics_warnings
    from core.project import Project
    from core.models.scene import Prefab

    project = Project(tmp_path)
    parent = _actor("Parent", solid=False)
    child = _actor("Child", mode="CharacterBody")
    child.parent = "Parent"
    # Un enfant « solide » sans corps : sa résolution contre la carte ne serait pas compilée non plus.
    solid_child = _actor("Pillar", solid=True)
    solid_child.parent = "Parent"
    # Un enfant purement capteur ne touche ni carte ni corps mobile : rien à signaler.
    sensor_child = _actor("Probe", solid=False)
    sensor_child.parent = "Parent"
    prefab = Prefab(name="Ship")
    prefab.children = [_actor("Engine", mode="KinematicBody")]
    project.prefabs.items = [prefab]

    errors = child_physics_warnings(project, [{"scene_actors": [
        (parent, None), (child, None), (solid_child, None), (sensor_child, None)]}])

    assert any('PhysicsBody on child actor "Child"' in error for error in errors)
    assert any('Map collision on child actor "Pillar"' in error for error in errors)
    assert any('PhysicsBody on prefab part "Engine"' in error for error in errors)
    assert not any('"Probe"' in error for error in errors)


def test_le_tick_recompose_les_enfants_aux_trois_instants_necessaires(tmp_path):
    """Le C émis pour une vraie scène compose avant le script enfant, les contacts et le rendu."""
    from codegen.c_names import scene_actor_sym, sym as c_sym
    from codegen.runtime_codegen.gen_scene_tick import gen_scene_tick
    from core.project import Project

    project = Project.create(tmp_path / "Tick", "Tick")
    scene = project.active_scene
    parent = _actor("Parent", solid=False)
    child = _actor("Child", solid=False)
    child.parent = "Parent"
    scene.actors = [parent, child]
    actors = [(actor, None) for actor in scene.actors]
    parent_sym = scene_actor_sym(scene.name, parent.name)
    child_sym = scene_actor_sym(scene.name, child.name)
    code = "\n".join(gen_scene_tick(
        project, scene, 0, [], actors, {0, 1}, [], {}, {},
        actor_defined_events={parent_sym: {"on_update", "on_late_update"}, child_sym: {"on_update"}},
    ))

    scene_sym = c_sym(scene.name)
    hooks = code[code.index(f"scene_tick_{scene_sym}_hooks"):code.index(f"scene_tick_{scene_sym}_physics")]
    physics = code[code.index(f"scene_tick_{scene_sym}_physics"):code.index(f"scene_tick_{scene_sym}_late")]
    late = code[code.index(f"scene_tick_{scene_sym}_late"):code.index(f"scene_tick_{scene_sym}_render")]
    assert hooks.index("g_slot_link[_k].depth==0") < hooks.index("slot_compose_depth(1);") < hooks.index("g_slot_link[_k].depth==1")
    assert physics.count("slot_compose_all();") == 2
    assert late.index("slot_compose_all();") < late.index("camera_shake_undo();")


def test_static_body_n_emet_ni_mouvement_ni_sommeil():
    from types import SimpleNamespace
    from codegen.runtime_codegen.physics.motion import physics_motion_lines, physics_sleep_lines
    from core.models.scene import Scene

    static = _actor("Wall", mode="StaticBody")
    scene = Scene(name="Static")
    settings = SimpleNamespace(physics_gravity_x=0.0, physics_gravity_y=0.5)
    actors = [(static, None)]

    assert physics_motion_lines(scene, settings, actors, []) == []
    assert physics_sleep_lines(scene, settings, actors, []) == []


def test_le_descripteur_ne_donne_un_masque_de_carte_qu_aux_corps_mobiles():
    """`ModelDesc.tile_mask` : la passe de carte unique lit ce masque, pour un posé comme pour un né."""
    from codegen.runtime_codegen.model_desc import tile_mask

    assert tile_mask(_actor("Legacy")) == 1                       # sans corps : Character par repli
    assert tile_mask(_actor("Hero", mode="CharacterBody")) == 1
    assert tile_mask(_actor("Wall", mode="StaticBody")) == 0
    assert tile_mask(_actor("Sensor", solid=False)) == 0


def test_une_valeur_inconnue_est_refusee_au_lieu_d_etre_remplacee():
    import pytest
    from core.models.components import components_from_list

    with pytest.raises(ValueError, match="physics body mode"):
        PhysicsBodyComponent(mode="orbital")
    with pytest.raises(ValueError, match="collision response"):
        CollisionShapeComponent(response="trigger")
    with pytest.raises(ValueError, match="collision response"):
        components_from_list([{"component_type": "collision_shape", "response": "trigger"}])
    with pytest.raises(ValueError, match="mass"):
        PhysicsBodyComponent(mode="RigidBody", mass=0)
    with pytest.raises(ValueError, match="gravity scale"):
        PhysicsBodyComponent(mode="RigidBody", gravity_scale=9)
    with pytest.raises(ValueError, match="restitution"):
        PhysicMaterialComponent(restitution=1.1)
    with pytest.raises(ValueError, match="friction"):
        PhysicMaterialComponent(friction=-0.1)


def test_le_materiau_physique_est_un_composant_designe_par_la_forme():
    from core.models.components import components_from_list, components_to_list, shape_material

    owner = SimpleNamespace(components=[
        CollisionShapeComponent(id="body", material_id="rubber"),
        PhysicMaterialComponent(id="rubber", restitution=0.75, friction=0.25)])
    shape, material = components_from_list(components_to_list(owner.components))

    assert shape.material_id == "rubber"
    assert (material.restitution, material.friction) == (0.75, 0.25)
    assert shape_material(owner, shape) is owner.components[1]
    assert shape_material(owner, CollisionShapeComponent()).restitution == 0.0
    owner.components[1].active = False
    assert shape_material(owner, shape).friction == 0.0


def test_une_ancienne_boite_avec_materiau_est_scindee_a_la_lecture():
    from core.models.components import components_from_list

    material, shape = components_from_list([
        {"component_type": "collision_box", "id": "body", "restitution": 0.5, "friction": 0.25}])

    assert isinstance(shape, CollisionShapeComponent) and shape.material_id == material.id
    assert (material.restitution, material.friction) == (0.5, 0.25)
    (plain,) = components_from_list([{"component_type": "collision_box", "id": "body"}])
    assert isinstance(plain, CollisionShapeComponent) and plain.material_id == ""


def test_les_anciens_champs_layer_et_mask_sont_perdus_a_la_lecture():
    from core.models.components import components_from_list, components_to_list

    (relu,) = components_from_list([{"component_type": "collision_shape", "id": "b", "layer": 2, "mask": 4}])
    assert not hasattr(relu, "layer") and not hasattr(relu, "mask")
    assert "layer" not in components_to_list([relu])[0]


def test_les_anciens_noms_sont_relus_puis_serialises_avec_les_noms_canoniques():
    from core.models.components import components_from_list, components_to_list

    for ancien, canonique in (("static", "StaticBody"), ("character", "CharacterBody"),
                              ("kinematic", "KinematicBody"), ("rigid", "RigidBody")):
        (body,) = components_from_list([{"component_type": "physics_body", "mode": ancien}])
        assert body.mode == canonique
        assert components_to_list([body])[0]["mode"] == canonique


def test_les_proprietes_rigid_ont_des_defauts_neutres_et_sont_serialisees():
    from core.models.components import components_from_list, components_to_list

    body = PhysicsBodyComponent(mode="RigidBody", mass=2.5, gravity_scale=0.5, can_sleep=False)
    data = components_to_list([body])[0]
    (reloaded,) = components_from_list([data])

    assert PhysicsBodyComponent(mode="RigidBody").mass == 1.0
    assert PhysicsBodyComponent(mode="RigidBody").gravity_scale == 1.0
    assert PhysicsBodyComponent(mode="RigidBody").can_sleep is True
    assert (reloaded.mass, reloaded.gravity_scale, reloaded.can_sleep) == (2.5, 0.5, False)


def test_le_body_serialise_sa_relation_de_collider_et_n_utilise_qu_elle():
    from codegen.runtime_codegen.physics.body import physics_collider_mask
    from core.models.components import components_from_list, components_to_list

    actor = Actor(name="Hero", components=[
        CollisionShapeComponent(id="hurt", solid=True),
        CollisionShapeComponent(id="feet", solid=True),
        PhysicsBodyComponent(mode="CharacterBody", collider_id="feet"),
    ])
    body = actor.components[-1]
    data = components_to_list([body])[0]
    (reloaded,) = components_from_list([data])

    assert reloaded.collider_id == "feet"
    assert physics_collider_mask(actor) == 2
    assert physics_collider_mask(actor, map_only=True) == 2


def test_une_relation_de_collider_absente_est_refusee_par_la_validation():
    from types import SimpleNamespace
    from core.validator import _check_physics_body

    actor = Actor(name="Hero", components=[
        CollisionShapeComponent(id="body"),
        PhysicsBodyComponent(collider_id="missing"),
    ])
    errors = []
    _check_physics_body(SimpleNamespace(error=lambda owner, message: errors.append(message)),
                        actor, actor.components[-1])

    assert len(errors) == 1
    assert "missing" in errors[0] and "unique CollisionShape" in errors[0]


def test_kinematic_et_rigid_emettent_un_mouvement_automatique_et_la_gravite():
    from types import SimpleNamespace
    from codegen.runtime_codegen.model_desc import body_desc
    from codegen.runtime_codegen.physics.motion import physics_motion_lines
    from core.models.scene import Scene

    character = _actor("Hero", mode="CharacterBody")
    kinematic = _actor("Lift", mode="KinematicBody")
    rigid = _actor("Crate", mode="RigidBody")
    scene = Scene(name="Platform")
    settings = SimpleNamespace(physics_gravity_x=0.25, physics_gravity_y=0.5)
    lines = "\n".join(physics_motion_lines(
        scene, settings, [(character, None), (kinematic, None), (rigid, None)], []))

    # Un seul pas pour tous les emplacements posés, avec la gravité de la scène en Q8 ; le mode vient du descripteur.
    assert "SLOT_EACH(_k){" in lines                             # un seul parcours, posés et nés
    assert "body_motion_step(_a,&g_model_desc_Platform[_a->type_id],64,128," in lines
    assert "POOL_EACH" not in lines                               # aucun modèle ne naît dans cette scène
    assert body_desc(character) == (1, 1, 256)                    # Character : gravité seule, son script l'applique
    assert body_desc(kinematic) == (2, 1, 256)
    assert body_desc(rigid) == (3, 1, 256)


def test_character_et_kinematic_peuvent_ignorer_la_gravite_de_scene():
    from codegen.runtime_codegen.model_desc import body_desc
    from core.models.components import components_from_list, components_to_list

    assert PhysicsBodyComponent(mode="CharacterBody").use_scene_gravity is True
    assert PhysicsBodyComponent(mode="KinematicBody").use_scene_gravity is True
    off = PhysicsBodyComponent(mode="KinematicBody", use_scene_gravity=False)
    assert components_from_list(components_to_list([off]))[0].use_scene_gravity is False

    character = _actor("Hero", mode="CharacterBody")
    character.components[-1].use_scene_gravity = False
    kinematic = _actor("Lift", mode="KinematicBody")
    kinematic.components[-1].use_scene_gravity = False
    assert body_desc(character) == (1, 1, 0)                      # aucune part de gravité
    assert body_desc(kinematic) == (2, 1, 0)                      # la vitesse s'intègre, sans gravité


def test_un_rigid_applique_damping_vitesse_maximale_et_sommeil_de_scene():
    from types import SimpleNamespace
    from codegen.runtime_codegen.physics.motion import motion_helper_lines, physics_motion_lines, physics_sleep_lines
    from core.models.scene import Scene

    rigid = _actor("Crate", mode="RigidBody")
    scene = Scene(name="Inherited")
    settings = SimpleNamespace(
        physics_gravity_x=0.0, physics_gravity_y=0.5,
        physics_linear_damping=0.25, physics_max_fall_speed=3.0,
        physics_sleep_enabled=True, physics_sleep_threshold=0.05,
        physics_sleep_frames=20, physics_solver_iterations=4,
    )
    motion = "\n".join(physics_motion_lines(scene, settings, [(rigid, None)], []))
    sleep = "\n".join(physics_sleep_lines(scene, settings, [(rigid, None)], []))

    # gravité (0, 128), part de vitesse gardée 192 / 256, chute max 768, sommeil après 20 images.
    assert "body_motion_step(_a,&g_model_desc_Inherited[_a->type_id],0,128,192,768,20);" in motion
    # Le repos se lit sur la position : rayon = seuil (13 en Q8) x délai (20 frames), autour d'une ancre par emplacement.
    assert "SLOT_EACH(_k){" in sleep
    assert "body_sleep_step(_a,&g_model_desc_Inherited[_a->type_id],260,20);" in sleep
    helpers = "\n".join(motion_helper_lines())
    assert "int* r=g_rigid_rest[a->slot_index];" in helpers and "a->physics_sleep=0;" in helpers


def test_un_rigid_module_sa_gravite_et_peut_refuser_le_sommeil():
    from types import SimpleNamespace
    from codegen.runtime_codegen.model_desc import body_desc
    from codegen.runtime_codegen.physics.motion import physics_motion_lines, physics_sleep_lines
    from core.models.scene import Scene

    rigid = _actor("Balloon", mode="RigidBody")
    body = next(c for c in rigid.components if isinstance(c, PhysicsBodyComponent))
    body.gravity_scale = -0.5
    body.can_sleep = False
    scene = Scene(name="Air")
    settings = SimpleNamespace(
        physics_gravity_x=0.25, physics_gravity_y=0.5,
        physics_linear_damping=0.0, physics_max_fall_speed=8.0,
        physics_sleep_enabled=True, physics_sleep_threshold=0.05,
        physics_sleep_frames=30, physics_solver_iterations=4,
    )

    motion = "\n".join(physics_motion_lines(scene, settings, [(rigid, None)], []))
    sleep = physics_sleep_lines(scene, settings, [(rigid, None)], [])

    assert "body_motion_step(_a,&g_model_desc_Air[_a->type_id],64,128,256,2048,30);" in motion
    assert body_desc(rigid) == (3, 0, -128)                       # gravité x -0,5, ne dort pas
    assert sleep == []


def _kinematic_parts(tmp_path, actors):
    """(avant, après, écrasement) émis pour une vraie scène de ces acteurs posés (types 1, 2, ... dans l'ordre)."""
    from codegen.runtime_codegen.physics.kinematic import kinematic_tick_parts
    from core.models.scene import Scene
    from core.project import Project
    scene = Scene(name="S", actors=list(actors), physics_enabled=True)
    project = Project(tmp_path)
    project.scenes.items = [scene]
    return kinematic_tick_parts(project, [(a, None) for a in actors], scene)


def test_le_transport_kinematic_est_prepare_sans_etat_runtime(tmp_path):
    platform = _actor("Platform", mode="KinematicBody")
    platform.components[0].response = "block"
    rider = _actor("Rider", mode="CharacterBody")

    before, after, crush = _kinematic_parts(tmp_path, [platform, rider])
    code = "\n".join(before + after)

    # Types 1 (Platform) et 2 (Rider) : la plateforme est relevée avant le mouvement, le passager porté après.
    assert "_kin_pi[3]" in code and "={255,0,255};" in code
    assert "int _kin_n=kinematic_platforms(_kin_pi,_kin_list);" in code
    assert "kinematic_carry_all(_kin_list,_kin_n,&_kin_run[0][0],1,_kin_riders,_kin_nr,_kin_pair,_kin_d,1);" in code
    assert "int _kin_nr=kinematic_riders(_kin_ri,_kin_riders);" in code
    assert "SLOT_EACH(_kz) _kin_d[_kz][0]=" in code      # le déplacement porté, remis à zéro à chaque image
    assert crush == []                                   # aucun StaticBody : rien à écraser


def test_un_character_transporte_ne_declenche_l_ecrasement_que_sur_un_static(tmp_path):
    platform = _actor("Platform", mode="KinematicBody")
    platform.components[0].response = "block"
    rider = _actor("Rider", mode="CharacterBody")
    wall = _actor("Wall", mode="StaticBody")
    wall.components[0].response = "block"

    _before, _after, crush = _kinematic_parts(tmp_path, [platform, rider, wall])
    code = "\n".join(crush)

    # Types 1 (Platform), 2 (Rider), 3 (Wall) : seul le Character est écrasé, seulement contre le Static.
    assert "_kc_ci[4]" in code and "={255,255,0,255};" in code
    assert "_kc_wi[4]" in code and "={255,255,255,0};" in code
    assert "_kc_pair[1]" in code and "={{0,0}};" in code


def test_le_tick_emet_on_crushed_pour_un_obstacle_static(tmp_path):
    from codegen.c_names import scene_actor_sym
    from codegen.runtime_codegen.gen_scene_tick import gen_scene_tick
    from core.project import Project

    project = Project.create(tmp_path / "Crush", "Crush")
    scene = project.active_scene
    platform = _actor("Platform", mode="KinematicBody")
    platform.components[0].response = "block"
    rider = _actor("Rider", mode="CharacterBody")
    wall = _actor("Wall", mode="StaticBody")
    wall.components[0].response = "block"
    scene.actors = [platform, rider, wall]
    actors = [(actor, None) for actor in scene.actors]
    symbol = scene_actor_sym(scene.name, rider.name)

    code = "\n".join(gen_scene_tick(
        project, scene, 0, [], actors, {1}, [], {}, {},
        actor_defined_events={symbol: {"on_crushed"}},
    ))

    # Le crochet est lu au descripteur, posé ou né : la ligne du Rider le cite, la passe d'écrasement le lit.
    assert f".on_crushed={symbol}_on_crushed}},   /* " in code
    assert "kinematic_crush(_a,&g_model_desc_Scene_01[_a->type_id],_kc_mask[_ci],_kc_run[_ci],_kc_wi,_kc_pair," in code


def test_le_tick_emet_on_crushed_pour_la_carte_sans_static(tmp_path):
    from codegen.c_names import scene_actor_sym
    from codegen.runtime_codegen.gen_scene_tick import gen_scene_tick
    from core.project import Project

    project = Project.create(tmp_path / "CrushMap", "CrushMap")
    scene = project.active_scene
    scene.collision_map = [[1]]
    platform = _actor("Platform", mode="KinematicBody")
    platform.components[0].response = "block"
    rider = _actor("Rider", mode="CharacterBody")
    scene.actors = [platform, rider]
    actors = [(actor, None) for actor in scene.actors]
    symbol = scene_actor_sym(scene.name, rider.name)

    code = "\n".join(gen_scene_tick(
        project, scene, 0, [], actors, {1}, [], {}, {},
        actor_defined_events={symbol: {"on_crushed"}},
    ))

    # L'écrasement par la carte passe par le descripteur (`body_tile_step`), la ligne du posé cite le crochet.
    assert f".on_crushed={symbol}_on_crushed}},   /* " in code and "posé : Rider" in code
    assert "body_tile_step(_a,&g_model_desc_Scene_01[_a->type_id],0,_kin_d[_a->slot_index]);" in code


def _floor_supports(tmp_path, actors) -> dict[int, dict[int, list[tuple[int, int]]]]:
    """Par type de corps : {type d'appui : couples (boîte de corps, boîte d'appui)}, lus dans les tables de la passe
    de contact au sol émise pour une vraie scène de ces acteurs posés (types 1, 2, ... dans l'ordre)."""
    import re
    from codegen.runtime_codegen.physics.floor import floor_tick_lines
    from core.models.scene import Scene
    from core.project import Project
    scene = Scene(name="S", actors=list(actors), physics_enabled=True)
    project = Project(tmp_path)
    project.scenes.items = [scene]
    code = "\n".join(floor_tick_lines(project, [(a, None) for a in actors], scene))
    table = lambda nom: [int(v) for v in re.findall(r"\d+", re.search(rf"{nom}(?:\[\d+\])+[^=]*=\{{(.*)\}};", code)[1])]
    bodies, supports, runs, pairs = table("_fl_bi"), table("_fl_si"), table("_fl_run"), table("_fl_pair")
    ns = sum(1 for j in supports if j != 255)
    out = {}
    for kind, i in enumerate(bodies):
        if i == 255:
            continue
        row = runs[2 * ns * i: 2 * ns * (i + 1)]
        out[kind] = {s: [(pairs[4 * k], pairs[4 * k + 1]) for k in range(row[2 * j], row[2 * j] + row[2 * j + 1])]
                     for s, j in enumerate(supports) if j != 255 and row[2 * j + 1]}
    return out


def test_le_floor_final_relit_static_et_kinematic(tmp_path):
    character = _actor("Hero", mode="CharacterBody")
    static = _actor("Floor", mode="StaticBody")
    static.components[0].response = "block"
    platform = _actor("Platform", mode="KinematicBody")
    platform.components[0].response = "block"

    # Types 1 (Hero), 2 (Floor), 3 (Platform) : seul le Character est un corps, il repose sur les deux.
    assert _floor_supports(tmp_path, [character, static, platform]) == {1: {2: [(0, 0)], 3: [(0, 0)]}}


def test_le_floor_final_d_un_rigid_relit_static_character_et_rigid(tmp_path):
    crate = _actor("Crate", mode="RigidBody")
    static = _actor("Floor", mode="StaticBody")
    static.components[0].response = "block"
    hero = _actor("Hero", mode="CharacterBody")
    hero.components[0].response = "block"
    other = _actor("Other", mode="RigidBody")
    other.components[0].response = "block"

    supports = _floor_supports(tmp_path, [crate, static, hero, other])

    # Types 1 (Crate), 2 (Floor), 3 (Hero), 4 (Other). Le Rigid repose sur le Static, le Character et l'autre Rigid.
    # Le Character repose sur le Static et sur un Rigid, mais entre deux corps qui pourraient se porter l'un l'autre
    # un seul sens est émis (index bas -> index haut), sans support circulaire : Crate (1) porte Hero (3), donc Hero
    # ne se pose que sur le Static (2) et sur l'autre Rigid d'index plus haut (4), pas sur Crate.
    assert supports[1] == {2: [(0, 0)], 3: [(0, 0)], 4: [(0, 0)]}
    assert supports[3] == {2: [(0, 0)], 4: [(0, 0)]}


def test_l_etat_de_floor_est_en_ewram_sans_grossir_actor(tmp_path):
    from types import SimpleNamespace
    from core.project import Project
    from codegen.runtime_codegen.gen_globals import globals_lines

    project = Project.create(tmp_path / "Floor", "Floor")
    character = _actor("Hero", mode="CharacterBody")
    static = _actor("Floor", mode="StaticBody")
    project.active_scene.actors = [character, static]
    lines = globals_lines(project, [], [], 6, 1, SimpleNamespace(
        buffered_bits={}, seq_table_defs={}, ring_depth=1))
    code = "\n".join(lines)

    assert "u16 g_actor_floor_store[6] EWRAM_BSS;" in code
    assert "u16 *g_actor_floor=g_actor_floor_store;" in code
