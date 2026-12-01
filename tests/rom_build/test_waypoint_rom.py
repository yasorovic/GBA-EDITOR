"""Compilation ROM d'un ScenePath utilisé par un acteur."""
import pytest

from codegen import BuildWorker
from core.models.components import ScriptComponent
from core.models.scene import Actor
from core.models.waypoint_path import WaypointPath
from core.project import Project
from core.toolchain import DEVKITPRO_OK, Toolchain


@pytest.mark.slow
@pytest.mark.skipif(Toolchain().devkitpro_state != DEVKITPRO_OK, reason="devkitPro indisponible")
def test_waypoint_compile_en_rom(tmp_path):
    project = Project.create(tmp_path / "Game", "Game")
    scripts = project.user_library_dir / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "Guard.lua").write_text(
        'function on_update()\n'
        '  local route = path:get("Ronde")\n'
        '  local point = route:point(1)\n'
        '  self:follow_path(route, 8)\n'
        'end\n', encoding="utf-8")
    actor = Actor(name="Guard", x=32, y=20, is_player=True)
    actor.components = [ScriptComponent(script="assets/scripts/Guard.lua")]
    project.scenes[0].actors.append(actor)
    project.scenes[0].paths.append(WaypointPath(
        name="Ronde", x=40, y=20, points=[(-8, 0), (8, 0)]))
    project.save()

    worker = BuildWorker(Project.open(project.root), Toolchain())
    worker._step_launch_mgba = lambda _path: True
    diagnostics, verdict = [], []
    worker.on("diagnostic", diagnostics.append)
    worker.on("finished", verdict.append)
    worker.run()
    assert verdict == [True], [d.message for d in diagnostics if d.level == "error"]
    main = next((project.root / "build").rglob("main.c")).read_text(encoding="utf-8")
    # Le Path Ronde (rang 0 de la scene) a son tableau de points en ROM. Le nom
    # "Ronde" est resolu en rang a la compilation Lua : le symbole C porte le rang.
    assert "g_path_points_Scene_01_0" in main
