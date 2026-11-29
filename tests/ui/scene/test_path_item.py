"""Le chemin reste sélectionnable, même sans point, dans le canvas."""
from PyQt6.QtCore import QPointF

from core.models.waypoint_path import WaypointPath
from ui.scene_manager.canvas.canvas_controllers import CanvasClipboard
from ui.scene_manager.canvas.canvas_scene import GBAScene
from ui.scene_manager.canvas.path_item import PathItem


def test_path_vide_reste_selectionnable(qapp):
    path = WaypointPath(name="Route", x=40, y=30, points=[])
    scene = GBAScene()
    try:
        scene.set_paths([path])
        item = scene._path_items[0]
        assert item.shape().contains(QPointF(0, 0))
        assert item in scene.items(QPointF(40, 30))
        item.setSelected(True)
        assert item in scene.selectable_items()
    finally:
        scene.clear()


def test_le_presse_papier_emporte_les_chemins_en_copie_profonde():
    source = WaypointPath(name="Ronde", x=40, y=20, points=[(-8, 0), (8, 0)])
    clip = CanvasClipboard()

    clip.take([], [], [], "Scene 1", [source])
    assert not clip.empty
    # Toucher la source APRÈS la copie ne change rien à ce qui sera collé.
    source.points.append((16, 0))
    source.name = "Autre"
    assert clip.paths[0].name == "Ronde"
    assert clip.paths[0].points == [(-8, 0), (8, 0)]


def test_une_poignee_aimante_sa_position_monde_a_la_grille(qapp):
    # Origine hors grille : l'aimantation porte sur le MONDE, pas sur le local.
    path = WaypointPath(name="Route", x=3, y=5, points=[(0, 0)])
    item = PathItem(path, snap=True)
    # local (10, 14) -> monde (13, 19) -> grille (16, 16) -> local (13, 11)
    assert item._snap_local(10, 14) == (13, 11)
    item.set_snap(False)
    assert item._snap_local(10.4, 14.6) == (10, 15)   # simple arrondi au pixel
