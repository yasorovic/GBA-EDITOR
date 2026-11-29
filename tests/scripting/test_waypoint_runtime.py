"""Contrat Lua et comportement natif du chemin de scène émis."""
import subprocess

from native_toolchain import compilateur_hote, environnement


def test_checker_resout_le_chemin_de_la_scene():
    from scripting.parser import parse
    from scripting.checker import BuildContext, check
    from scripting.codegen import CodegenContext, generate

    script = parse('function on_update()\n'
                   ' local route = path:get("Ronde")\n'
                   ' local depart = route:point(1)\n'
                   ' self:follow_path(route, 8)\nend\n')
    context = BuildContext(actor_name="Guard", owner_kind="actor", path_names=["Ronde"])
    assert [e.message for e in check(script, context) if e.level == "error"] == []
    code, _, _ = generate(script, CodegenContext(
        actor_name="Guard", actor_sym="Guard", anim_names=[], sfx_names=[], music_names=[],
        global_names=set(), const_names=set(), all_actor_syms=["Guard"], scene_sym="Harbor",
        owner_kind="actor"))
    assert "path_point(" in code
    assert "actor_follow_path(" in code
    assert "PATH_HARBOR_RONDE" in code

    invalid = BuildContext(actor_name="Guard", owner_kind="actor", path_names=["Autre"])
    assert any("no Path named 'Ronde'" in e.message for e in check(script, invalid))


def test_c_emis_suit_chaque_acteur_et_les_modes(tmp_path):
    from core.app_paths import RUNTIME_DIR
    from core.models.scene import Scene
    from core.models.waypoint_path import WaypointPath
    from codegen.runtime_codegen.waypoint_paths import path_data_lines, path_init_lines

    compiler = compilateur_hote()
    assert compiler is not None, "La sonde native exige le compilateur hôte configuré par CC"
    scene = Scene(name="Harbor", paths=[WaypointPath(
        name="Ronde", x=40, y=20, points=[(-8, 0), (8, 0)])])
    header = (RUNTIME_DIR / "include" / "runtime_api_inline.h").read_text(encoding="utf-8")
    types = header[header.index("typedef struct {\n    int x, y;\n    const Vec2* points;"):
                   header.index("extern Path g_paths[];")]
    functions = header[header.index("static inline Path* _path_of("):
                       header.index("/* Grille de valeurs d'une scène")]
    probe = "\n".join([
        "#include <assert.h>", "#include <stdint.h>",
        "typedef uint8_t u8; typedef uint16_t u16; typedef int8_t s8;",
        "typedef struct { int x, y; } Vec2;",
        "typedef struct { int x, y, active, slot_index, gen; } Actor;",
        types, "Path g_paths[1]; PathFollow g_path_follow[2];",
        "static int blocked;",
        "static int isqrt(int n) { int i=0; while((i+1)*(i+1)<=n) i++; return i; }",
        "static int actor_move_and_collide(Actor* a, Vec2 d) {",
        "  if(blocked) return 1;",
        "  a->x += d.x; a->y += d.y; return 0; }",   # d est déjà en Q8 (256 = un pixel)
        *path_data_lines(scene), functions,
        "static void init_path(void) {", *path_init_lines(scene, [], 0), "}",
        "int main(void) {",
        "  Actor a={32*256,20*256,1,0,1}, b={48*256,20*256,1,1,1};",
        "  init_path(); assert(path_count(1)==2);",
        "  assert(path_point(1,1).x==32 && path_point(1,2).x==48);",
        "  assert(actor_follow_path(&a,1,8)==1);",
        "  assert(actor_follow_path(&a,1,8)==0 && a.x==40*256);",
        "  blocked=1; assert(actor_follow_path(&a,1,8)==0 && a.x==40*256);",
        "  blocked=0; assert(actor_follow_path(&a,1,8)==1 && a.x==48*256);",
        "  assert(actor_follow_path(&b,1,8)==0 && b.x==40*256);",
        "  g_paths[0].mode=0; init_path(); g_paths[0].mode=0;",
        "  a.x=32*256; assert(actor_follow_path(&a,1,8)==1);",
        "  assert(actor_follow_path(&a,1,16)==1 && a.x==48*256);",
        "  assert(actor_follow_path(&a,1,8)==0 && a.x==48*256);",
        "  init_path(); g_paths[0].mode=2; a.x=32*256;",
        "  assert(actor_follow_path(&a,1,8)==1);",
        "  assert(actor_follow_path(&a,1,16)==1);",
        "  assert(actor_follow_path(&a,1,16)==1 && a.x==32*256);",
        "  return 0; }",
    ])
    source = tmp_path / "waypoint_probe.c"
    binary = tmp_path / "waypoint_probe.exe"
    source.write_text(probe, encoding="utf-8")
    env = environnement(compiler)
    for key in ("TMP", "TEMP", "TMPDIR"):
        env[key] = str(tmp_path)
    build = subprocess.run([compiler, "-std=c11", "-Wall", "-Werror", "-O0", "-o", str(binary), str(source)],
                           capture_output=True, text=True, env=env)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(binary)], capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stderr
