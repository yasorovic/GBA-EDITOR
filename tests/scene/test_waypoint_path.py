"""Le Path de waypoints est une donnée de scène, stable au JSON."""
from core.command_dispatcher import CommandDispatcher
from core.history import get_history
from core.models.scene import Scene
from core.models.waypoint_path import (
    PATH_LOOP, PATH_ONCE, PATH_PING_PONG, WaypointPath,
)
from core.project import Project
from codegen.runtime_codegen.waypoint_paths import path_data_lines, path_init_lines


def test_le_path_garde_son_origine_ses_points_et_son_mode():
    path = WaypointPath(name="Patrouille", x=48, y=64,
                        points=[[-8, 0], [12, 4]], mode=PATH_PING_PONG)
    copy = WaypointPath.from_dict(path.to_dict())

    assert copy.name == "Patrouille"
    assert (copy.x, copy.y) == (48, 64)
    assert copy.points == [(-8, 0), (12, 4)]
    assert copy.mode == PATH_PING_PONG


def test_un_path_sans_mode_garde_le_bouclage_comme_defaut():
    assert WaypointPath.from_dict({"name": "Ronde", "points": []}).mode == PATH_LOOP


def test_la_scene_serialize_ses_paths_comme_des_membres():
    scene = Scene(name="Quai", paths=[WaypointPath(name="Bateau", mode=PATH_ONCE)])
    loaded = Scene.from_dict(scene.to_dict())

    assert len(loaded.paths) == 1
    assert "parent" not in loaded.paths[0].to_dict()
    assert loaded.paths[0].mode == PATH_ONCE
    assert loaded.paths[0].id


def test_un_ancien_parent_est_ignore_et_le_chemin_reste_en_monde():
    path = WaypointPath.from_dict({"name": "Route", "parent": "Navire",
                                   "x": 48, "y": 64, "points": [[-8, 0]]})
    scene = Scene(name="Quai", paths=[path])

    assert "parent" not in path.to_dict()
    assert "{12288, 16384, g_path_points_Quai_0, 1, 1}" in "\n".join(
        path_init_lines(scene, [], 0))
    assert "{-8, 0}" in "\n".join(path_data_lines(scene))


def _dispatcher(tmp_path):
    project = Project.create(tmp_path / "Jeu", "Jeu")
    project = Project.open(project.root)
    project.load_all_resources()
    disp = CommandDispatcher()
    disp._project = project
    return disp, project.active_scene


def test_coller_un_path_renomme_et_decale_meme_venu_d_une_autre_scene(tmp_path):
    get_history().clear()
    disp, scene = _dispatcher(tmp_path)
    # Source copiée AILLEURS : elle n'appartient pas à la scène active.
    source = WaypointPath(name="Ronde", x=40, y=20, points=[(-8, 0), (8, 0)])

    pasted = disp.paste_paths([source], 8, 8)

    assert len(pasted) == 1
    assert scene.paths[-1] is pasted[0]
    assert pasted[0].name == "Ronde"       # nom libre dans la scène d'arrivée
    assert (pasted[0].x, pasted[0].y) == (48, 28)
    assert pasted[0].points == [(-8, 0), (8, 0)]
    assert pasted[0].id and pasted[0].id != source.id


def test_coller_dans_la_scene_source_garde_les_noms_uniques(tmp_path):
    get_history().clear()
    disp, scene = _dispatcher(tmp_path)
    original = WaypointPath(name="Ronde", x=40, y=20, points=[(0, 0)])
    scene.paths.append(original)

    pasted = disp.paste_paths([original], 8, 8)[0]

    assert pasted.name == "Ronde_2"        # collision de nom résolue
    assert (pasted.x, pasted.y) == (48, 28)
