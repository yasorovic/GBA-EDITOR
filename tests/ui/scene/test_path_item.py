"""Le chemin reste sélectionnable, même sans point, dans le canvas."""
from PyQt6.QtCore import QPointF

from core.models.waypoint_path import WaypointPath
from ui.scene_manager.canvas.canvas_scene import GBAScene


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
