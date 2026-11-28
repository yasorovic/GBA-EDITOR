"""Le contrat Lua et C de la première tranche du bus de signaux."""
from __future__ import annotations

import os
import subprocess

import pytest

from native_toolchain import compilateur_hote, environnement


def _lua(source: str, *, owner_kind: str = "actor", signal_ids=None):
    from scripting.parser import parse
    from scripting.checker import BuildContext, check
    from scripting.codegen import CodegenContext, generate

    script = parse(source)
    errors = check(script, BuildContext(
        actor_name="Door", anim_names=["idle"], owner_kind=owner_kind,
    ))
    code, _, _ = generate(script, CodegenContext(
        actor_name="Door", actor_sym="Door", anim_names=["idle"],
        sfx_names=[], music_names=[], global_names=set(), const_names=set(),
        all_actor_syms=["Door"], signal_ids=signal_ids or {"lever_pulled": 0}, owner_kind=owner_kind,
    ))
    return [error.message for error in errors if error.level == "error"], code


def test_emit_and_handler_compile_to_a_static_dispatcher():
    errors, code = _lua(
        'function on_update()\n'
        '  signal:emit("lever_pulled", self, 2)\n'
        'end\n'
        'function on_signal_lever_pulled(emitter, value)\n'
        '  if emitter and value == 2 then self:hide() end\n'
        'end\n')

    assert errors == []
    assert "signal_emit(0, self, 2);" in code
    assert "static void Door_on_signal_lever_pulled(Actor* self, Actor* emitter, int value)" in code
    assert "void Door_on_signal(Actor* self, int signal, Actor* emitter, int value)" in code
    assert "case 0: Door_on_signal_lever_pulled(self, emitter, value); break;" in code


def test_emit_accepts_its_minimal_and_optional_forms():
    errors, code = _lua(
        'function on_update()\n'
        '  signal:emit("lever_pulled")\n'
        '  signal:emit("lever_pulled", self)\n'
        'end\n')

    assert errors == []
    assert "signal_emit(0, 0, 0);" in code
    assert "signal_emit(0, self, 0);" in code


def test_signal_handler_rejects_out_of_order_parameters():
    errors, _code = _lua("function on_signal_lever_pulled(value, emitter)\nend\n")

    assert any("emitter, value" in error for error in errors)


def test_sequence_waits_for_a_delivered_named_signal():
    errors, code = _lua(
        'function on_start()\n  sequence:start("open")\nend\n'
        'function on_sequence_open()\n'
        '  wait_signal("lever_pulled")\n'
        '  self:hide()\nend\n')
    assert errors == []
    assert 'if (!signal_delivered(0)) break;' in code
    assert 'seq_open_step = 2;' in code


def test_sequence_finishes_with_a_signal_only_when_listened_to():
    source = 'function on_sequence_open()\n wait(1)\nend\n'
    errors, code = _lua(source, signal_ids={"sequence_open_finished": 4})
    assert errors == []
    assert 'seq_open_step = signal_emit(4, self, 0) ? 0 : -1;' in code
    assert 'case -1: if (signal_emit(4, self, 0)) Door_seq_open_step = 0; break;' in code
    _, code_without_listener = _lua(source)
    assert 'signal_emit(4, self, 0)' not in code_without_listener


def test_sequence_captures_signal_value_and_safe_emitter():
    errors, code = _lua(
        'function on_sequence_open()\n'
        '  local value = 0\n  local source = nil\n'
        '  wait_signal("lever_pulled", value, source)\n'
        '  if source and value == 2 then source:hide() end\nend\n')
    assert errors == []
    assert 'signal_payload(0, &_signal_value, &_signal_emitter)' in code
    assert 'seq_open_value = _signal_value;' in code
    assert 'seq_open_source = actor_ref_make(_signal_emitter);' in code
    assert 'actor_ref_get(Door_seq_open_source)' in code


def test_sequence_rejects_invalid_payload_targets():
    errors, _ = _lua('function on_sequence_open()\n wait_signal("lever_pulled", 2)\nend\n')
    assert any('outputs must be local variables' in error for error in errors)
    errors, _ = _lua('function on_sequence_open()\n local value = vec2(0, 0)\n'
                     ' wait_signal("lever_pulled", value)\nend\n')
    assert any('integer local' in error for error in errors)
    errors, _ = _lua('function on_sequence_open()\n local value = 0\n'
                     ' local source = vec2(0, 0)\n'
                     ' wait_signal("lever_pulled", value, source)\nend\n')
    assert any('initialized to nil' in error for error in errors)
    errors, _ = _lua('function on_sequence_open()\n for i = 1, 2 do\n'
                     '  wait_signal("lever_pulled", value)\n end\n local value = 0\nend\n')
    assert any('declared earlier' in error for error in errors)


def test_emitted_sequence_keeps_signal_payload_across_frames(tmp_path):
    compiler = compilateur_hote()
    if compiler is None:
        pytest.skip("no host C compiler")
    from scripting.parser import parse
    from scripting.codegen import generate, CodegenContext
    from codegen.runtime_codegen.signals import signal_runtime_lines

    script = parse('function on_start()\n sequence:start("open")\nend\n'
                   'function on_sequence_open()\n local value = 0\n local source = nil\n'
                   ' wait_signal("lever_pulled", value, source)\n'
                   ' if source then result = value end\nend\n')
    code, _, _ = generate(script, CodegenContext(
        actor_name="Door", actor_sym="Door", anim_names=["idle"],
        sfx_names=[], music_names=[], global_names={"result"}, const_names=set(),
        all_actor_syms=["Door"], signal_ids={"lever_pulled": 0, "sequence_open_finished": 1}))
    start = code.index("/* Sequence state")
    end = code.index("}", code.index("void Door_on_update(Actor* self) {")) + 1
    probe = "\n".join([
        "#include <assert.h>",
        "typedef struct Actor { int alive; int gen; } Actor;",
        "static Actor actor = {1, 1}; static int result;",
        "static int actor_ref_make(Actor* a) { return a ? a->gen : 0; }",
        "static Actor* actor_ref_get(int ref) { return ref == actor.gen ? &actor : 0; }",
        *signal_runtime_lines(), code[start:end],
        "int main(void) {",
        "  signal_reset(); Door_on_start(&actor); Door_on_update(&actor);",
        "  assert(signal_emit(0, &actor, 23));",
        "  signal_begin_frame(); Door_on_update(&actor);",
        "  assert(result == 0);",
        "  signal_begin_frame();",
        "  for(int i=0;i<SIGNAL_CAPACITY;i++) assert(signal_emit(77, 0, 0));",
        "  Door_on_update(&actor);",
        "  assert(result == 23);",
        "  assert(Door_seq_open_step == -1);",
        "  signal_begin_frame(); Door_on_update(&actor);",
        "  assert(Door_seq_open_step == 0);",
        "  assert(!signal_delivered(1));",
        "  signal_begin_frame();",
        "  int signal_id, signal_value;",
        "  assert(signal_next(&signal_id, &signal_value));",
        "  assert(signal_id == 1 && signal_current_emitter() == &actor && signal_value == 0);",
        "  return 0;",
        "}",
    ])
    source = tmp_path / "payload_sequence.c"
    binary = tmp_path / "payload_sequence"
    source.write_text(probe, encoding="utf-8")
    env = environnement(compiler)
    for key in ("TMP", "TEMP", "TMPDIR"):
        env[key] = str(tmp_path)
    build = subprocess.run([compiler, "-std=gnu11", "-O0", "-o", str(binary), str(source)],
                           capture_output=True, text=True, env=env)
    assert build.returncode == 0, build.stderr + probe
    run = subprocess.run([str(binary)], capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stderr + probe


def test_sequence_signal_wait_requires_a_literal_name():
    errors, _ = _lua('function on_sequence_open()\n wait_signal(name)\nend\n')
    assert any('literal signal name' in error for error in errors)


@pytest.mark.parametrize("owner_kind", ["area", "camera"])
def test_area_and_camera_scripts_receive_signals(owner_kind):
    errors, code = _lua(
        "function on_signal_lever_pulled(emitter, value)\n"
        "  if emitter and value == 2 then signal:emit(\"lever_pulled\") end\n"
        "end\n", owner_kind=owner_kind)
    assert errors == []
    assert f"void Door_{owner_kind}_on_signal(int signal, Actor* emitter, int value)" in code
    assert f"Door_{owner_kind}_on_signal_lever_pulled(emitter, value);" in code


def test_scene_routes_signals_to_active_area_and_camera(tmp_path):
    from core.project import Project
    from core.models.scene import Area
    from core.models.camera import Camera
    from core.models.components import ScriptComponent
    from codegen.runtime_codegen.gen_scene_tick import gen_scene_tick
    from codegen.runtime_codegen.gen_declarations import extern_lines
    from codegen.runtime_codegen.physics.areas import area_hook_prefix
    from codegen.runtime_codegen.gen_camera import camera_sym, scene_cameras_indexed

    project = Project.create(tmp_path / "Game", "Game")
    scene = project.active_scene
    path = project.user_library_dir / "scripts" / "Receiver.lua"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('function on_signal_lever_pulled(emitter, value)\nend\n', encoding="utf-8")
    area = Area(name="Zone")
    area.components.append(ScriptComponent(script="assets/scripts/Receiver.lua"))
    scene.areas.append(area)
    scene.cameras.append(Camera(name="View", script="assets/scripts/Receiver.lua"))
    area_sym = area_hook_prefix(scene, area)
    camera_prefix = camera_sym(scene.name, "View") + "_camera"
    events = {area_sym: {"on_signal_lever_pulled"}, camera_prefix: {"on_signal_lever_pulled"}}
    tick = "\n".join(gen_scene_tick(
        project, scene, 0, [], [], set(), [], {}, {},
        actor_defined_events=events, signal_names=["lever_pulled"],
    ))
    camera_index = next(i for i, s, c in scene_cameras_indexed(project) if s is scene and c.name == "View")
    assert f"if(g_areas[0].active && !g_areas[0].held) {area_sym}_on_signal(" in tick
    assert f"if(g_cam_active == {camera_index}) {camera_prefix}_on_signal(" in tick
    assert tick.count("signal_current_emitter()") == 2
    declarations = "\n".join(extern_lines(
        project, [{"scene": scene, "scene_actors": []}], [[]], events))
    assert f"extern void {area_sym}_on_signal(int,Actor*,int);" in declarations
    assert f"extern void {camera_prefix}_on_signal(int,Actor*,int);" in declarations


def test_runtime_has_two_bounded_queues_and_a_safe_emitter():
    from codegen.runtime_codegen.signals import signal_runtime_lines

    code = "\n".join(signal_runtime_lines())
    assert "#define SIGNAL_CAPACITY 16" in code
    assert "g_signal_queue[2][SIGNAL_CAPACITY]" in code
    assert "int write = g_signal_read ^ 1;" in code
    assert "s->emitter && s->emitter->alive && s->emitter->gen == s->emitter_gen" in code


def test_validator_warns_when_a_signal_has_only_one_end(tmp_path):
    from core import validator
    from core.models.components import ScriptComponent
    from core.models.scene import Actor
    from core.project import Project

    project = Project.create(tmp_path / "Game", "Game")
    scripts = project.user_library_dir / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    scene = project.scenes[0]
    actor = Actor(name="Door", components=[ScriptComponent(script="assets/scripts/Door.lua")])
    scene.actors.append(actor)
    script_path = scripts / "Door.lua"

    def messages():
        ctx = validator.ValidationContext(project)
        validator._check_signal_handlers(ctx, scene)
        return [message.message for message in ctx._msgs]

    script_path.write_text('function on_update()\n  signal:emit("open")\nend\n', encoding="utf-8")
    assert any('signal:emit("open") has no receiver' in message for message in messages())

    script_path.write_text('function on_signal_open(emitter, value)\nend\n', encoding="utf-8")
    assert any("on_signal_open will never be called" in message for message in messages())

    script_path.write_text(
        'function on_update()\n  signal:emit("open")\nend\n'
        'function on_signal_open(emitter, value)\nend\n', encoding="utf-8")
    assert messages() == []

    script_path.write_text(
        'function on_sequence_open()\n wait(1)\nend\n'
        'function on_signal_sequence_open_finished(emitter, value)\nend\n', encoding="utf-8")
    assert messages() == []

    script_path.write_text('function on_sequence_open()\n wait(1)\nend\n', encoding="utf-8")
    assert messages() == []


def test_runtime_delivers_the_next_frame_and_bounds_its_queue(tmp_path):
    """La file C réelle garde son délai, sa saturation et les handles sûrs."""
    compiler = compilateur_hote()
    if compiler is None:
        message = "no host C compiler: signal runtime behavior was not verified"
        if os.environ.get("GBA_TESTS_REQUIRE_NATIVE"):
            pytest.fail(message)
        pytest.skip(message)

    from codegen.runtime_codegen.signals import signal_runtime_lines

    probe = "\n".join([
        "#include <assert.h>",
        "typedef struct Actor { int alive; int gen; } Actor;",
        *signal_runtime_lines(),
        "int main(void) {",
        "    Actor live = {1, 1}; Actor dead = {0, 1};",
        "    int id, value; Actor* emitter;",
        "    signal_reset();",
        "    assert(signal_emit(3, &live, 7));",
        "    assert(signal_emit(3, &dead, 11));",
        "    assert(!signal_next(&id, &value));",
        "    signal_begin_frame();",
        "    assert(signal_delivered(3));",
        "    int payload = 0; Actor* source = 0;",
        "    assert(signal_payload(3, &payload, &source));",
        "    assert(payload == 7 && source == &live);",
        "    assert(signal_next(&id, &value)); emitter = signal_current_emitter();",
        "    assert(signal_delivered(3));",
        "    assert(id == 3 && emitter == &live && value == 7);",
        "    assert(signal_next(&id, &value)); emitter = signal_current_emitter();",
        "    assert(id == 3 && emitter == 0 && value == 11);",
        "    assert(signal_payload(3, &payload, &source));",
        "    assert(payload == 7 && source == &live);",
        "    assert(!signal_next(&id, &value));",
        "    assert(signal_emit(4, &dead, 9));",
        "    signal_begin_frame();",
        "    assert(!signal_delivered(3) && signal_delivered(4));",
        "    assert(signal_payload(4, &payload, &source));",
        "    assert(payload == 9 && source == 0);",
        "    assert(signal_next(&id, &value)); emitter = signal_current_emitter();",
        "    assert(id == 4 && emitter == 0 && value == 9);",
        "    assert(signal_emit(5, &live, 12));",
        "    live.gen++;",
        "    signal_begin_frame();",
        "    assert(signal_payload(5, &payload, &source) && payload == 12 && source == 0);",
        "    assert(signal_next(&id, &value) && signal_current_emitter() == 0);",
        "    signal_reset();",
        "    for(int n = 0; n < SIGNAL_CAPACITY; n++) assert(signal_emit(n, 0, n));",
        "    assert(!signal_emit(99, 0, 0));",
        "    signal_reset();",
        "    signal_begin_frame();",
        "    assert(!signal_next(&id, &value));",
        "    return 0;",
        "}",
    ])
    source = tmp_path / "signals_probe.c"
    binary = tmp_path / "signals_probe"
    source.write_text(probe, encoding="utf-8")
    env = environnement(compiler)
    # GCC reçoit les variables modifiées par conftest. Sa compilation doit
    # pourtant écrire ses temporaires près de cette sonde, pas dans un ancien
    # cache pytest éventuellement verrouillé.
    for variable in ("TMP", "TEMP", "TMPDIR"):
        env[variable] = str(tmp_path)
    build = subprocess.run(
        [compiler, "-std=c11", "-Wall", "-Werror", "-O0", "-o", str(binary), str(source)],
        capture_output=True, text=True, env=env)
    assert build.returncode == 0, build.stderr + probe
    run = subprocess.run([str(binary)], capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stderr


def test_signal_dispatch_reaches_each_instance_of_a_prefab(tmp_path):
    """La passe de scène appelle le routeur de chaque emplacement actif."""
    compiler = compilateur_hote()
    if compiler is None:
        pytest.skip("no host C compiler: prefab signal dispatch was not verified")

    from codegen.runtime_codegen.signals import signal_runtime_lines

    probe = "\n".join([
        "#include <assert.h>",
        "typedef struct Actor { int alive; int type_id; int gen; } Actor;",
        "typedef struct { void (*on_signal)(Actor*, int, Actor*, int); } ModelDesc;",
        *signal_runtime_lines(),
        "static Actor g_actors[2] = {{1, 1}, {1, 1}};",
        "static int received[2]; static int second_saw_nil;",
        "static void prefab_on_signal(Actor* self, int id, Actor* emitter, int value) {",
        "    (void)id; (void)value; received[self - g_actors]++;",
        "    if(self == &g_actors[0]) { self->alive = 0; self->gen++; self->alive = 1; }",
        "    else second_saw_nil = (emitter == 0);",
        "}",
        "static const ModelDesc g_model_desc[2] = {{0}, {prefab_on_signal}};",
        "#define SLOT_EACH(k) for(int k = 0; k < 2; k++) if(g_actors[k].alive)",
        "static void scene_deliver_signals(void) {",
        "    int _sig_id, _sig_value;",
        "    signal_begin_frame();",
        "    while(signal_next(&_sig_id, &_sig_value)) {",
        "        SLOT_EACH(_k){",
        "            Actor* _a=&g_actors[_k];",
        "            const ModelDesc* _d=&g_model_desc[_a->type_id];",
        "            if(_d->on_signal) _d->on_signal(_a, _sig_id, signal_current_emitter(), _sig_value);",
        "        }",
        "    }",
        "}",
        "int main(void) {",
        "    signal_reset();",
        "    assert(signal_emit(3, &g_actors[0], 7));",
        "    scene_deliver_signals();",
        "    assert(received[0] == 1 && received[1] == 1);",
        "    assert(second_saw_nil);",
        "    return 0;",
        "}",
    ])
    source = tmp_path / "signal_prefab_probe.c"
    binary = tmp_path / "signal_prefab_probe"
    source.write_text(probe, encoding="utf-8")
    env = environnement(compiler)
    for variable in ("TMP", "TEMP", "TMPDIR"):
        env[variable] = str(tmp_path)
    build = subprocess.run(
        [compiler, "-std=c11", "-Wall", "-Werror", "-O0", "-o", str(binary), str(source)],
        capture_output=True, text=True, env=env)
    assert build.returncode == 0, build.stderr + probe
    run = subprocess.run([str(binary)], capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stderr
