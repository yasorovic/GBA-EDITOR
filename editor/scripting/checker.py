"""
editor/scripting/checker.py : Vérification sémantique d'un LuaScript.

Reçoit le LuaScript produit par parser.py et une description du contexte
de build (nom de l'actor, sprites disponibles, sfx disponibles…).
Retourne une liste de CheckError ; si vide, le script peut être compilé.

Vérifications en v1 :
  - Toutes les fonctions top-level sont des handlers connus (KNOWN_EVENTS)
  - Les appels self:method correspondent à l'API (RUNTIME_API)
  - Les appels module.func correspondent à l'API
  - Les noms d'animation passés à play_anim existent dans le SpriteAsset
  - Les noms de sfx existent dans le projet
  - Les noms de music existent dans le projet
  - Les boutons passés à input.held / input.pressed sont valides
"""

from __future__ import annotations
import re
from dataclasses import dataclass, fields, is_dataclass
from typing import Optional

from .parser import (
    LuaScript, LuaFunction,
    StmtCall, StmtAssign, StmtLocalAssign, StmtIf, StmtWhile, StmtForNum, StmtReturn,
    StmtBreak, StmtUnsupported, ExprUnsupported,
    ExprInvoke, ExprCall, ExprIndex, ExprIndexAt, ExprTable, ExprName, ExprString,
    ExprNumber, ExprUnop, ExprBool, ExprBinop, ExprNil,
    ARRAY_CTOR, array_dims, GRID_CTOR, GRID_STEPS, grid_dims,
    DATA_NS, DATA_TABLE_NS, data_grid_ref, data_kind_alone,
    data_legacy_ref, data_table_ref, REQUIRE_FN, require_target, local_names,
    assigned_names, sequence_name, signal_name, wait_call, WAIT_FN, WAIT_UNTIL_FN, WAIT_SIGNAL_FN, WAIT_FNS,
    SEQUENCE_PREFIX,
)
from . import lua_subset
from .exports_parser import KNOWN_TYPES as KNOWN_EXPORT_TYPES
# Boutons GBA : liste unique définie dans `core.models`.
from core.models.settings import BUTTON_NAMES
from codegen.c_names import c_ident
from .api import (RUNTIME_API, RUNTIME_PROPS, REMOVED_API, REMOVED_ACTOR_PROPS, REMOVED_EVENTS, KNOWN_EVENTS, KNOWN_EVENTS_BY_KIND, Param,
                  ALL_KNOWN_EVENTS, OWNER_KINDS_WITH_SELF, DOMAIN_ANIM, DOMAIN_SPRITE_ID, DOMAIN_SFX,
                  DOMAIN_SOUND_BOX_STATE, DOMAIN_JINGLE_BOX_STATE,
                  DOMAIN_MUSIC_BOX_TRIGGER, DOMAIN_MUSIC_SECTION,
                  DOMAIN_MUSIC, DOMAIN_JINGLE, DOMAIN_KEY, DOMAIN_AXIS, DOMAIN_INPUT_SEQUENCE,
                  DOMAIN_SCENE, DOMAIN_CAMERA, DOMAIN_TEXT, DOMAIN_FONT,
                  DOMAIN_LANG,
                  DOMAIN_PALETTE,
                  DOMAIN_IMAGE_STATE, DOMAIN_UI_ELEMENT,
                  DOMAIN_ACTOR_NAME, DOMAIN_BOX_ID, DOMAIN_BOX_TAG, box_tag_constant, DOMAIN_PREFAB, DOMAIN_ACTOR, DOMAIN_GLOBAL,
                  DOMAIN_SEQUENCE,
                  DOMAIN_OBJ_MODE, DOMAIN_DIRECTION, DOMAIN_WIN_REGION,
                  DOMAIN_BLEND_MODE, DOMAIN_BLEND_SIDE, DOMAIN_EASE, HARDWARE_ENUMS,
                  API_MODULES, module_members, REF_TYPES, REF_TYPE_TABLE,
                  ref_member, ref_lineage, REF_ACTOR, STATELESS_MODULES, module_call_form, LAYER_NUMBERS,
                  modernize_message, REF_COLLISION_SHAPE, COLLISION_EVENTS, BOX_PARAMS, EVENT_REGISTRY,
                  REF_AREA, AREA_EVENTS, AREA_PARAM, DOMAIN_AREA_NAME, DOMAIN_PATH_NAME, REF_PATH)

from .expr_types import (VEC_FIELDS, VEC_CONSTRUCTORS, VEC_FUNCTIONS, ARITH_TYPES,
                         infer_vec_type, infer_ref_type, resolve_prop,
                         is_actor_call, chain_label, element_of, literal_actor_library,
                         literal_actor_target, EXPORT_SCALARS, EXPORT_COMPOSITES, EXPORT_NAMED,
                         EXPORT_ACCESSIBLE, held_actor_refs, child_of_ref, RefEnv)


# Forme d'une clé de texte : minuscules, chiffres et au moins un souligné.
_KEY_SHAPED = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)+$")


# Champs d'acteur absents du module `actor`.
_ACTOR_FIELD_NAMES = frozenset(k.split(".", 1)[1] for k in RUNTIME_PROPS if k.startswith("actor."))


# Résultat


# Libellé du type de propriétaire du script.
_OWNER_LABELS = {"actor": "actor", "prefab": "prefab",
                 "scene": "scene", "camera": "camera", "area": "Area", "behavior": "behavior"}


@dataclass
class CheckError:
    level:   str   # "error" | "warning"
    message: str
    line:    int = 0   # ligne du script, ou 0 si la faute n'en a pas (le build la rend en `fichier:ligne`)
    code:    str = ""  # non vide pour une faute de STRUCTURE (cf. STRUCTURE_CODES) : elle se juge sans connaître le projet


class _LineStampedErrors(list):
    """The errors of a check. An error built without a line takes the line of the
    statement being checked (`Checker._stmt_line`): the author is always told WHERE."""

    def __init__(self, checker):
        super().__init__()
        self._checker = checker

    def append(self, err):
        if not err.line:
            err.line = self._checker._stmt_line
        super().append(err)


# Les fautes de structure : le build les refuse, et le diagnostic en direct les montre aussi, car elles ne demandent rien du projet.
MISPLACED_WAIT = "misplaced_wait"
STRUCTURE_CODES = frozenset({MISPLACED_WAIT})


def structure_errors(script) -> list:
    """Les fautes de structure d'un script (cf. STRUCTURE_CODES), jugées par le MÊME vérificateur que le build, sur un contexte
    vide : sans nom de projet à comparer, aucune autre règle ne se prononce, et celle-ci n'en a pas besoin."""
    return [e for e in check(script, BuildContext(actor_name="")) if e.code in STRUCTURE_CODES]


@dataclass
class BuildContext:
    """
    Informations fournies par build.py pour la validation contextuelle.
    Tous les champs sont optionnels ; si absent, la vérification est relâchée.
    """
    actor_name:   str        = ""
    # Type du propriétaire. Une chaîne vide relâche les vérifications liées au contexte.
    owner_kind:   str        = ""
    anim_names:   list[str]  = None    # noms d'anim définis dans le SpriteAsset lié
    # Identifiants des composants sprite, dans l'ordre des apparences. `None` relâche le contrôle.
    sprite_ids:   list[str]  = None
    # Identifiants des CollisionShapeComponent, dans leur ordre runtime.
    box_ids: list[str] = None
    # Événements d'animation autorisés comme fonctions de premier niveau.
    frame_event_names: list[str] = None
    sfx_names:    list[str]  = None    # noms de Sfx dans le projet
    music_names:  list[str]  = None    # noms des modules du projet (musiques ET jingles)
    jingle_names: list[str]  = None    # parmi eux, ceux qui vivent dans assets/jingles/
    scene_names:  list[str]  = None    # noms de scènes du projet
    # Codes des langues déclarées. Une liste vide interdit `lang.set` et `lang.get`.
    lang_codes:   list[str]  = None
    camera_names: list[str]  = None    # noms des caméras de la scène compilée (pour camera.switch)
    box_tag_names: list[str] = None    # groupes de collision du projet (collision_shape_by_tag, hb.tag)
    # Le propriétaire porte-t-il un PhysicsBody ? `None` relâche le contrôle de `self:physics_body()`.
    has_physics_body: bool = None
    window_names: list[str]  = None    # noms de WindowSlot du projet (pour window.*)
    sound_box_state_names: list[str]  = None  # états des SoundBox du projet
    jingle_box_state_names: list[str] = None  # états des JingleBox du projet
    music_box_trigger_names: list[str] = None  # déclencheurs des MusicBox
    music_section_names: list[str] = None  # noms de section des musiques (music.set_section)
    actor_names:  list[str]  = None    # noms des actors de la scène (pour actor.get)
    area_names:   list[str]  = None    # noms des Areas de la scène (pour area:get et area.name)
    path_names:   list[str]  = None    # noms des Paths de la scène (pour path:get)
    prefab_names: list[str]  = None    # noms de Prefab du projet (pour actor.spawn)
    pooled_prefab_names: list[str] = None  # prefabs poolés dans CETTE scène (ils seuls ont un ACTOR_*)
    # Exports par prefab, utilisés pour valider `actor:spawn`.
    spawn_exports: dict      = None
    global_names: list[str]  = None    # noms de GlobalVar déclarées dans le projet
    global_types: dict[str, str] = None  # nom -> type ("int"/"bool"/"u8"/"u16"/"s8"/"s16")
    # Nombre de cases par variable globale. Une seule case désigne un scalaire.
    global_counts: dict[str, int] = None
    # Indique les variables globales enregistrées par `save.read`.
    global_persist: dict[str, bool] = None
    # Enfants du propriétaire, pour valider les accès `self.<enfant>`.
    child_names: list = None
    # Bibliothèque de sprites de chaque enfant (`SpriteLibrary`) : `self.Canon:play_anim("tir")`
    # nomme un état du sprite de l'ENFANT, pas de celui qui exécute le script.
    child_sprites: dict = None
    # Les sprites de chaque acteur que `actor:get("X")` (acteurs de la scène) ou
    # `actor:spawn("X")` (prefabs) désigne par un littéral : nom -> `SpriteLibrary`.
    actor_sprites: dict = None
    prefab_sprites: dict = None
    # Les parties de chaque prefab segmenté : prefab -> { partie -> rang }, et leurs sprites (cf. CodegenContext).
    prefab_children: dict = None
    prefab_child_sprites: dict = None
    actor_children: dict = None
    actor_child_sprites: dict = None
    # Les exports de chaque acteur posé de la scène : nom -> { export -> {"type", "values"} }.
    # Ceux des prefabs sont dans `spawn_exports`.
    actor_exports: dict = None
    const_names:  list[str]  = None    # noms de Constant déclarées dans le projet
    sfx_component_name: Optional[str] = None  # Sfx lié au SoundFxComponent de cet actor (si présent)
    text_keys:    list[str]  = None    # clés de la table de textes du projet
    font_names:   list[str]  = None    # noms des polices encodables
    palette_names: list[str] = None    # palettes du catalogue de couleurs
    # Tous les éléments d'interface, pour `interface.get`.
    element_names: list[str] = None
    # Type de référence renvoyé par `interface:get`. Absent hors build.
    ref_kinds: dict = None
    # Numéros de fonds de la scène. Par défaut : ceux du mode 0.
    layer_numbers: tuple = None

    # États disponibles par image d'interface.
    image_states: dict = None
    save_slots:   Optional[int] = None # emplacements de sauvegarde déclarés au projet
    # Tables de données : colonnes et nombre de lignes, pour valider leurs accès.
    data_tables:  dict = None
    # Grilles de valeurs LISIBLES de la scène où ce script tourne : nom -> `GridAccess`
    # (cf. codegen/runtime_codegen/grids.py). None hors build : les accès ne sont alors
    # pas jugés, comme pour les tables.
    scene_grids:  dict = None
    # Le nom de cette scène, pour que les messages la nomment. Vide hors build.
    scene_label:  str = ""
    # Indique si le projet contient au moins une variable persistante.
    has_persistent: Optional[bool] = None
    # Une transformation affine est nécessaire pour afficher rotation et échelle.
    affine_transform: bool = False
    # Actions déclarées dans le projet. Elles n'incluent pas les séquences.
    input_names: list[str] = None
    # Séquences lues uniquement par `input:get_sequence()`.
    input_sequence_names: frozenset = frozenset()
    # Axes valides pour `input:get_axis()`.
    axis_names: list[str] = None

    VALID_KEYS = frozenset(BUTTON_NAMES)   # dérivé du socle, jamais redéclaré


# Plages valides des types C générés. `int` reste un entier ARM 32 bits.
_TYPE_RANGES = {
    "bool": (0, 1),
    "u8":   (0, 255),
    "s8":   (-128, 127),
    "u16":  (0, 65535),
    "s16":  (-32768, 32767),
}


# Vérificateur

class Checker:

    def __init__(self, ctx: BuildContext):
        self.ctx    = ctx
        self._stmt_line = 0
        self.errors: list[CheckError] = _LineStampedErrors(self)
        # Noeuds `data.grid.<Nom>` déjà consommés par un accès COMPLET (`:at(...)`,
        # `[x][y]`, une écriture refusée). La marche des expressions redescend dans
        # le récepteur après l'avoir jugé : sans cette marque, une grille lue
        # correctement serait signalée une seconde fois comme citée nue.
        self._grids_lues: set[int] = set()
        # Noeuds d'une grille RAM passée comme RÉFÉRENCE à une opération (le terrain
        # ou le bloque de `flood`) : là, une grille n'est pas une valeur fautive, elle
        # EST l'argument. Sans cette marque, la marche des expressions la refuserait.
        self._grid_ref_ok: set[int] = set()
        # Dimensions des tableaux du script. `None` indique des déclarations incompatibles.
        self._arrays: dict[str, Optional[tuple[int, ...]]] = {}
        # Grilles RAM du script : nom → (cols, rows, step), `None` si déclarations
        # incompatibles. Sert aux accès (`g[x][y]`, `g:at`, `g.cols`/`.rows`) et à
        # refuser une grille citée comme une valeur. Complète `data.grid` (peinte,
        # en ROM) : la grille RAM se lit ET s'écrit.
        self._grids: dict[str, Optional[tuple[int, int, int]]] = {}
        # Types des variables vectorielles. `None` indique des types incompatibles.
        self._vec_types: dict[str, Optional[str]] = {}
        # Étiquettes des exports `enum`, dans l'ordre déclaré : l'index est la valeur.
        self._enum_exports: dict[str, list[str]] = {}
        # Exports `actor_ref` du script : une référence d'acteur réglée par instance, que le script ne réécrit pas.
        self._export_actors: set[str] = set()
        # Types de référence des variables locales, pour valider leurs méthodes.
        self._ref_types: dict[str, str] = RefEnv()
        self._ref_types.child_of = lambda expr: self._child_of(expr) is not None
        # Le script d'une Area : `self` est l'Area elle-même, une référence `area` (jamais un acteur).
        if self.ctx.owner_kind == "area":
            self._ref_types["self"] = REF_AREA
        # Sprites de l'acteur que tient une variable locale (`local b = actor:get("X")`).
        # `None` : plusieurs acteurs possibles, ou on ne sait pas lequel.
        self._ref_libs: dict[str, object] = {}
        # Idem pour l'IDENTITÉ de cet acteur : ("get" | "spawn", nom), qui donne ses exports.
        self._ref_targets: dict[str, object] = {}
        # Noms des variables de tête, et de celles déclarées DANS un handler : seules les
        # premières sont partagées d'une image à l'autre (cf. `_check_actor_stored`).
        self._top_level_names: set[str] = set()
        self._handler_locals: set[str] = set()
        # Éléments d'interface référencés par les variables locales.
        self._ref_elements: dict[str, Optional[str]] = {}
        # Alias de behaviors importés et fonctions de module autorisés.
        self._require_aliases: set[str] = set()
        self._module_functions: dict[str, list[str]] = {}
        # Fonctions privées du script, appelées avec `self` en premier argument C.
        self._helpers: dict[str, LuaFunction] = {}
        self._current_function: str = ""
        # Noms locaux autorisés : variables, paramètres et compteurs de boucle.
        self._local_names: set[str] = set()
        # Noms inconnus déjà signalés, pour éviter les diagnostics répétés.
        self._bare_said: set[str] = set()
        # Données calculées par `check()`.
        self._sequences: list[str] = []
        self._assigned:  set[str]  = set()
        # Appels `actor:spawn` dont la table d'exports peut être générée.
        self._spawn_stmt_ok: set = set()

    def check(self, script: LuaScript, check_event_names: bool = True) -> list[CheckError]:
        if check_event_names:
            helper_list = [
                fn for fn in script.functions
                if ("." not in fn.name
                    and sequence_name(fn.name) is None
                    and signal_name(fn.name) is None
                    and fn.name not in ALL_KNOWN_EVENTS
                    and fn.name not in (self.ctx.frame_event_names or ()))
            ]
            self._helpers = {fn.name: fn for fn in helper_list}
            self._check_helpers(helper_list)
        self._collect_arrays(script)
        self._collect_grids(script)
        self._collect_local_types(script)
        self._collect_namespaces(script)
        self._collect_local_names(script)
        # Séquences de ce script et noms jamais assignés, pour `wait_until`.
        self._sequences = [s for s in (sequence_name(fn.name) for fn in script.functions)
                           if s is not None]
        self._assigned = assigned_names(script)
        for loc in script.locals:
            self._check_static_require(loc.value)
            self._check_array_decl(loc.name, loc.value)
            self._check_grid_decl(loc.name, loc.value)
            self._check_literals_in(loc.value)
            # Les exports composites sont typés dès leur déclaration.
            if loc.export_type in ("vec2", "vec3", "rect"):
                self._vec_types[loc.name] = loc.export_type
            if loc.export_type == "enum" and loc.export_values:
                self._enum_exports[loc.name] = list(loc.export_values)
        self._check_export_names(script)
        self._check_export_values(script)
        self._check_duplicate_functions(script)
        if check_event_names:
            self._check_event_names(script)
        self._check_stray_statements(script)
        self._check_self_owner(script)
        self._collect_top_level_kinds(script)
        for fn in script.functions:
            self._check_function(fn, check_event_names)
        return self.errors

    def _admitted_events(self) -> list[str]:
        """Les événements que ce propriétaire peut recevoir (cf. `KNOWN_EVENTS_BY_KIND`)."""
        return KNOWN_EVENTS_BY_KIND.get(self.ctx.owner_kind, KNOWN_EVENTS)

    def _check_stray_statements(self, script: LuaScript) -> None:
        """A statement written outside any function is never run: the compiler
        only reads `local` declarations, `exports = {...}` and function
        definitions at the top of a script. Dropping it silently let
        `local speed = 2; ADFZ = 5` build without a word."""
        for node, line in script.stray_statements:
            self.errors.append(CheckError(
                "error",
                "this statement is outside any function, so it would never "
                "run. At the top of a script only `local` declarations, "
                "`exports = {...}` and function definitions are allowed: move "
                "it inside a function.",
                line))

    def _check_self_owner(self, script: LuaScript) -> None:
        """`self` désigne l'instance à laquelle le script est attaché : il n'existe
        que pour un acteur, un prefab ou une Area. Une scène et une caméra n'ont pas
        d'instance, donc `self` y serait sans référent : erreur au build, une
        seule fois par script, plutôt qu'un C qui ne compile pas."""
        kind = self.ctx.owner_kind
        if not kind or kind in OWNER_KINDS_WITH_SELF or kind == "area":
            return          # une Area a un `self` : sa propre référence (cf. `_ref_types`)
        if not uses_self(script):
            return
        if kind == "behavior":
            conseil = ("A behavior is attached to nothing: the actor it receives is "
                       "its first parameter, to be named something else: `function "
                       "M.update(actor)`.")
        else:
            conseil = "To act on an actor, refer to it by name: actor:get(\"Name\")."
        self.errors.append(CheckError(
            "error",
            f"`self` does not exist in a {_OWNER_LABELS.get(kind, kind)} script: it designates the instance the "
            f"script is attached to, and only an actor, a prefab or an Area has one. {conseil}"))

    def _check_export_names(self, script: LuaScript) -> None:
        """Un export est émis comme variable C à NOM NU (chantier « Les exports de
        script, câblés au jeu »). Son nom ne doit donc rien masquer : ni un champ
        FIXE de la struct Actor (`self.position`…), ni un global du projet, ni un
        namespace/fonction de l'API : sinon le C émis casse ou trompe l'auteur.
        C'est la contrepartie du choix du nom nu (pas de préfixe `export.`).
        """
        from .expr_types import _ACTOR_PROP_FIELDS
        globals_ = set(self.ctx.global_names or [])
        reserved = self._NAMESPACES | frozenset(RUNTIME_API) | frozenset(VEC_CONSTRUCTORS) | VEC_FUNCTIONS
        for loc in script.locals:
            if not loc.export_type:
                continue
            name = loc.name
            if name in _ACTOR_PROP_FIELDS:
                why = f"a field of the Actor struct (self.{name})"
            elif name in globals_:
                why = "a project global variable"
            elif name in reserved:
                why = "a reserved word of the language or of the API"
            else:
                why = None
            if why:
                self.errors.append(CheckError(
                    "error",
                    f"export \"{name}\": this name is already {why} : pick another one."))
            if loc.export_type not in KNOWN_EXPORT_TYPES:
                import difflib
                close = difflib.get_close_matches(loc.export_type, sorted(KNOWN_EXPORT_TYPES), n=1)
                hint = f" Did you mean '{close[0]}'?" if close else ""
                self.errors.append(CheckError(
                    "error",
                    f"export \"{name}\": unknown type '{loc.export_type}'.{hint} The types are: "
                    f"{', '.join(sorted(KNOWN_EXPORT_TYPES))}."))

    def _check_export_values(self, script: LuaScript) -> None:
        """Ce qu'un export déclare doit tenir debout : un `enum` a des étiquettes
        distinctes et son défaut en fait partie ; un `int` n'a pas un texte pour
        défaut ; une unité existe et porte sur un entier. Avant, tout passait, et le
        C comparait un index arbitraire : ou une chaîne, pour un `enum` sans
        `values`."""
        for loc in script.locals:
            if loc.export_unit:
                self._check_export_unit(loc)
            if loc.export_type == "enum":
                labels = list(loc.export_values or [])
                if not labels:
                    self.errors.append(CheckError(
                        "error",
                        f"export \"{loc.name}\": an enum needs its labels : "
                        f"values = {{\"A\", \"B\"}}."))
                    continue
                dups = sorted({x for x in labels if labels.count(x) > 1})
                if dups:
                    self.errors.append(CheckError(
                        "error",
                        f"export \"{loc.name}\": the label {', '.join(dups)} appears twice in "
                        f"values : the second one could never be reached."))
                default = loc.value
                if isinstance(default, ExprString) and default.value not in labels:
                    self.errors.append(CheckError(
                        "error",
                        f"export \"{loc.name}\": the default \"{default.value}\" is not one of "
                        f"its labels ({', '.join(labels)})."))
            elif loc.export_type in ("int", "float", "bool") and isinstance(loc.value, ExprString):
                self.errors.append(CheckError(
                    "error",
                    f"export \"{loc.name}\": a '{loc.export_type}' takes a number as default, "
                    f"not the text \"{loc.value.value}\"."))

    def _check_export_unit(self, loc) -> None:
        """`unit` dit ce que l'entier MESURE : elle doit exister, et porter sur un
        entier. Une unité inconnue était ignorée en silence, et l'auteur ne voyait
        ni le champ promis dans l'inspecteur, ni la conversion au build."""
        from .exports_parser import EXPORT_UNITS, UNIT_TYPES, normalize_unit
        if not normalize_unit(loc.export_unit):
            import difflib
            close = difflib.get_close_matches(loc.export_unit, sorted(EXPORT_UNITS), n=1)
            hint = f" Did you mean '{close[0]}'?" if close else ""
            self.errors.append(CheckError(
                "error",
                f"export \"{loc.name}\": unknown unit '{loc.export_unit}'.{hint} The units are: "
                f"{', '.join(sorted(EXPORT_UNITS))}."))
        elif loc.export_type not in UNIT_TYPES:
            self.errors.append(CheckError(
                "error",
                f"export \"{loc.name}\": a unit only applies to an "
                f"{' or '.join(sorted(UNIT_TYPES))} export, not to a '{loc.export_type}'."))

    def _check_duplicate_functions(self, script: LuaScript) -> None:
        """Deux `function on_update()` : le C n'en émettait qu'un, et le second
        corps disparaissait sans un mot. Même chose pour deux fonctions privées."""
        seen: set[str] = set()
        for fn in script.functions:
            if fn.name in seen:
                self.errors.append(CheckError(
                    "error",
                    f"`{fn.name}` is defined twice: only one definition can exist. "
                    f"Merge the two bodies into one function."))
            seen.add(fn.name)

    def _check_event_names(self, script: LuaScript) -> None:
        """Un nom qui RESSEMBLE à un événement sans en être un. Il devenait une
        fonction privée que personne n'appelle : `on_updat` ne se déclenchait
        jamais et rien ne le disait. Les noms en `on_…` sont donc réservés aux
        événements, et `onUpdate` / `OnUpdate` se corrigent en `on_update`."""
        import difflib
        known = sorted(ALL_KNOWN_EVENTS)
        flat = {k.replace("_", ""): k for k in known}
        frame_events = set(self.ctx.frame_event_names or ())
        for fn in script.functions:
            name = fn.name
            # Un événement RETIRÉ a déjà son diagnostic, qui dit quoi écrire à la place (`_check_function`) : un second
            # message, générique, le noierait.
            if ("." in name or name in ALL_KNOWN_EVENTS or name in frame_events or name in REMOVED_EVENTS
                    or sequence_name(name) is not None or signal_name(name) is not None):
                continue
            camel = len(name) > 2 and name[:2].lower() == "on" and name[2].isupper()
            if not (name.startswith("on_") or camel):
                continue
            guess = flat.get(name.lower().replace("_", ""))
            if guess is None:
                close = difflib.get_close_matches(name, known, n=1, cutoff=0.7)
                guess = close[0] if close else None
            hint = (f" Did you mean `{guess}`?" if guess
                    else f" The events are: {', '.join(known)}.")
            self.errors.append(CheckError(
                "error",
                f"`{name}` is not an event, and a function starting with `on_` would never "
                f"be called.{hint}"))

    def _check_helpers(self, helpers: list[LuaFunction]):
        """Contrat volontairement petit des fonctions privées.

        Le runtime ne porte pas de type dynamique : un helper reçoit et rend
        des entiers (un booléen est aussi un entier). `self` est ajouté par le
        compilateur, il ne doit donc pas apparaître dans ses paramètres Lua.
        """
        counts: dict[str, int] = {}
        for fn in helpers:
            counts[fn.name] = counts.get(fn.name, 0) + 1
            if fn.name in RUNTIME_API or fn.name in VEC_CONSTRUCTORS or fn.name in VEC_FUNCTIONS:
                self.errors.append(CheckError(
                    "error", f"Private function '{fn.name}': this name already belongs to "
                             "the API."))
            if "self" in fn.params:
                self.errors.append(CheckError(
                    "error", f"Private function '{fn.name}': `self` is implicit; do not list"
                             " it as a parameter."))
        for name, n in counts.items():
            if n > 1:
                self.errors.append(CheckError("error", f"Private function '{name}' "
                                                       f"declared {n} times."))

        # Les cycles de helpers provoqueraient un débordement de pile sur GBA.
        graph = {name: self._helper_calls(fn.body) for name, fn in self._helpers.items()}
        done: set[str] = set()
        def visit(name, path):
            if name in path:
                cycle = path[path.index(name):] + [name]
                # Un helper qui s'appelle lui-même est dit sur SA ligne, à l'appel
                # (cf. `_check_call`) : le redire ici ferait deux messages pour une faute.
                if len(cycle) > 2:
                    self.errors.append(CheckError(
                        "error",
                        "Recursion is not allowed: " + " → ".join(cycle)
                        + ": a private function cannot call itself, even through another."))
                return
            if name in done:
                return
            for called in graph[name]:
                visit(called, path + [name])
            done.add(name)
        for name in graph:
            visit(name, [])

    def _helper_calls(self, stmts) -> set[str]:
        found: set[str] = set()
        def expr(e):
            if isinstance(e, ExprCall):
                if isinstance(e.func, ExprName) and e.func.name in self._helpers:
                    found.add(e.func.name)
                expr(e.func)
                for arg in e.args: expr(arg)
            elif isinstance(e, ExprInvoke):
                expr(e.obj)
                for arg in e.args: expr(arg)
            elif isinstance(e, ExprIndex): expr(e.obj)
            elif isinstance(e, ExprIndexAt): expr(e.obj); expr(e.index)
            elif isinstance(e, ExprBinop): expr(e.left); expr(e.right)
            elif isinstance(e, ExprUnop): expr(e.operand)
            elif isinstance(e, ExprTable):
                for item in e.items: expr(item)
        for s in stmts:
            if isinstance(s, StmtCall): expr(s.call)
            elif isinstance(s, (StmtAssign, StmtLocalAssign)): expr(s.value)
            elif isinstance(s, StmtIf):
                expr(s.cond); found.update(self._helper_calls(s.then))
                for cond, body in s.elseifs: expr(cond); found.update(self._helper_calls(body))
                found.update(self._helper_calls(s.else_))
            elif isinstance(s, (StmtWhile, StmtForNum)):
                found.update(self._helper_calls(s.body))
            elif isinstance(s, StmtReturn):
                for value in s.values: expr(value)
        return found

    # Tableaux

    def _collect_arrays(self, script: LuaScript):
        """Relève toutes les déclarations de tableau du script, où qu'elles
        soient : les locals de tête comme celles d'un corps de handler."""
        def note(name: str, value):
            dims = array_dims(value)
            if dims is None:
                return
            if name in self._arrays and self._arrays[name] != dims:
                self._arrays[name] = None      # deux tailles : on ne conclut rien
            else:
                self._arrays[name] = dims

        def walk(stmts):
            for s in stmts:
                if isinstance(s, StmtLocalAssign):
                    note(s.name, s.value)
                elif isinstance(s, StmtIf):
                    walk(s.then)
                    for _, b in s.elseifs:
                        walk(b)
                    walk(s.else_)
                elif isinstance(s, (StmtWhile, StmtForNum)):
                    walk(s.body)

        for loc in script.locals:
            if loc.export_type in ("vec2", "vec3", "rect"):
                continue      # sa valeur par défaut est une table `{0, 0}`, mais l'export EST un vecteur : pas un tableau
            note(loc.name, loc.value)
        for fn in script.functions:
            walk(fn.body)

    def _collect_grids(self, script: LuaScript):
        """Relève toutes les déclarations de grille RAM du script, de tête comme
        de corps de handler. Même parcours à plat que `_collect_arrays`."""
        def note(name: str, value):
            dims = grid_dims(value)
            if dims is None:
                return
            if name in self._grids and self._grids[name] != dims:
                self._grids[name] = None       # deux géométries : on ne conclut rien
            else:
                self._grids[name] = dims

        def walk(stmts):
            for s in stmts:
                if isinstance(s, StmtLocalAssign):
                    note(s.name, s.value)
                elif isinstance(s, StmtIf):
                    walk(s.then)
                    for _, b in s.elseifs:
                        walk(b)
                    walk(s.else_)
                elif isinstance(s, (StmtWhile, StmtForNum)):
                    walk(s.body)

        for loc in script.locals:
            if loc.export_type in ("vec2", "vec3", "rect"):
                continue
            note(loc.name, loc.value)
        for fn in script.functions:
            walk(fn.body)

    def _collect_local_types(self, script: LuaScript):
        """Relève le type de chaque `local` du script, où qu'il soit déclaré :
        même parcours à plat que `_collect_arrays`, dans le même ordre que le
        script : au moment de noter `n = pos + vel`, `pos` et `vel` ont déjà
        été vus si le script les déclare avant.

        Deux tables remplies par le MÊME parcours : les valeurs composées
        (vec2/vec3/rect) et les références rendues par un appel (`sfx.play`).
        Deux natures, mais une seule question, « quel type porte ce nom ? »,
        et deux traversées auraient fini par répondre à des endroits différents.
        """
        def note(name: str, value):
            rt = infer_ref_type(value, self._kinds, self._ref_types)
            if rt is not None:
                self._ref_types[name] = rt
                element = element_of(value)
                if name in self._ref_elements and self._ref_elements[name] != element:
                    self._ref_elements[name] = None   # deux éléments : on ne conclut rien
                else:
                    self._ref_elements[name] = element
            if rt is not None:
                self._note_ref_library(name, self._literal_library(value))
                self._note_ref_target(name, self._target_of(value))
            vt = infer_vec_type(value, self._vec_types, self._ref_types, self._kinds)
            if vt is None:
                return
            if name in self._vec_types and self._vec_types[name] != vt:
                self._vec_types[name] = None   # deux types : on ne conclut rien
            else:
                self._vec_types[name] = vt

        def walk(stmts):
            for s in stmts:
                if isinstance(s, StmtLocalAssign):
                    self._handler_locals.add(s.name)
                    note(s.name, s.value)
                elif isinstance(s, StmtAssign) and isinstance(s.target, ExprName):
                    # `b = actor:get("Y")` apres `local b = actor:get("X")` : plus de
                    # bibliotheque sure. Une valeur d'une autre nature n'en porte aucune.
                    if s.target.name in self._ref_libs and not isinstance(s.value, ExprNil):
                        self._note_ref_library(s.target.name, self._literal_library(s.value))
                        self._note_ref_target(s.target.name, literal_actor_target(s.value))
                elif isinstance(s, StmtIf):
                    walk(s.then)
                    for _, b in s.elseifs:
                        walk(b)
                    walk(s.else_)
                elif isinstance(s, (StmtWhile, StmtForNum)):
                    walk(s.body)

        for loc in script.locals:
            self._top_level_names.add(loc.name)
            note(loc.name, loc.value)
        # Une variable de tête qui reçoit un acteur dans un handler en tient une RÉFÉRENCE
        # (qui survit à l'image) : typée comme un `local` qui en tient un.
        for name, values in held_actor_refs(script).items():
            self._ref_types[name] = REF_ACTOR
            for value in values:
                self._note_ref_library(name, self._literal_library(value))
                self._note_ref_target(name, literal_actor_target(value))
        # Un export `actor_ref` désigne un acteur posé de la scène, réglé par instance : une référence d'acteur dont on ne
        # sait pas, à la compilation du script, de quel acteur il s'agit (ses sprites et ses exports restent inconnus).
        for loc in script.locals:
            if loc.export_type == "actor_ref":
                self._export_actors.add(loc.name)
                self._ref_types[loc.name] = REF_ACTOR
                self._ref_libs[loc.name] = None
                self._ref_targets[loc.name] = None
        for fn in script.functions:
            walk(fn.body)

    def _literal_library(self, expr):
        """Les sprites de l'acteur que `expr` désigne par un littéral (`actor:get("X")`,
        `actor:spawn("X")`), sinon None."""
        child = self._child_of(expr)
        if child is not None:
            libs = self.ctx.prefab_child_sprites if child.kind == "spawn" else self.ctx.actor_child_sprites
            return ((libs or {}).get(child.owner) or {}).get(child.name)
        return literal_actor_library(expr, self.ctx.actor_sprites, self.ctx.prefab_sprites)

    def _note_ref_library(self, name: str, library) -> None:
        if name in self._ref_libs and self._ref_libs[name] is not library:
            self._ref_libs[name] = None      # deux acteurs : on ne conclut rien
        else:
            self._ref_libs[name] = library

    def _note_ref_target(self, name: str, target) -> None:
        if name in self._ref_targets and self._ref_targets[name] != target:
            self._ref_targets[name] = None
        else:
            self._ref_targets[name] = target

    def _target_of(self, expr):
        """("get" | "spawn", nom) de l'acteur que `expr` désigne par un littéral, directement ou
        par une variable locale qui en tient un ; sinon None."""
        if isinstance(expr, ExprName):
            return self._ref_targets.get(expr.name)
        child = self._child_of(expr)
        if child is not None and child.kind == "get":
            return ("get", child.name)          # `chef.Bras` est l'acteur posé « Bras » : on connaît son identité
        return literal_actor_target(expr)

    def _child_of(self, expr):
        """(prefab, partie, rang) quand `expr` est `boss.Canon` sur une instance de prefab connue, sinon None."""
        return child_of_ref(expr, self._target_of, self.ctx.prefab_children, self.ctx.actor_children)

    def _exports_of(self, expr):
        """Les exports lisibles et écrivables de l'acteur que `expr` désigne : { nom -> méta },
        {} s'il n'en déclare aucun, None si le Build ne sait pas de quel acteur il s'agit."""
        target = self._target_of(expr)
        if target is None:
            return None
        kind, name = target
        known = (self.ctx.actor_names if kind == "get" else self.ctx.prefab_names)
        metas = self.ctx.actor_exports if kind == "get" else self.ctx.spawn_exports
        if metas is None or known is None or name not in known:
            return None
        return dict(metas.get(name) or {})

    def _export_of(self, expr):
        """(forme écrite, nom, méta) quand `expr` lit un export scalaire d'un acteur connu
        (`boss.hp`), sinon None."""
        if not isinstance(expr, ExprIndex):
            return None
        exports = self._exports_of(expr.obj)
        meta = (exports or {}).get(expr.field)
        if meta is None or meta.get("type") not in EXPORT_ACCESSIBLE:
            return None
        shown = expr.obj.name if isinstance(expr.obj, ExprName) else chain_label(expr.obj)
        return shown, expr.field, meta

    def _check_export_field(self, e) -> bool:
        """`boss.hp` sur un acteur connu : l'export doit exister et être un scalaire. Rend True
        quand le champ est jugé ici ; False quand l'acteur n'est pas connu du Build, et que
        le contrôle ordinaire des champs d'acteur s'applique."""
        exports = self._exports_of(e.obj)
        if exports is None:
            return False
        shown = e.obj.name if isinstance(e.obj, ExprName) else chain_label(e.obj)
        meta = exports.get(e.field)
        if meta is None:
            offer = ", ".join(k for k, m in exports.items() if m.get("type") in EXPORT_ACCESSIBLE)
            self.errors.append(CheckError(
                "error",
                f"{shown}.{e.field}: no such export on this actor"
                + (f" (its exports: {offer})." if offer else
                   " (it declares no export a script can read).")))
        elif meta.get("type") not in EXPORT_ACCESSIBLE:
            self.errors.append(CheckError(
                "error",
                f"{shown}.{e.field}: an export of type {meta.get('type')} cannot be read or written "
                "from another script."))
        return True

    def _check_export_write(self, target, value) -> None:
        """`boss.state = "RAGE"` : l'étiquette doit exister ; un nombre ne reçoit pas de texte."""
        found = self._export_of(target)
        if found is None:
            return
        shown, key, meta = found
        typ = meta.get("type")
        if typ == "enum":
            if isinstance(value, ExprString):
                self._check_label(f"{shown}.{key}", meta.get("values") or [], value.value)
        elif typ in EXPORT_COMPOSITES:
            if infer_vec_type(value, self._vec_types, self._ref_types, self._kinds) != typ:
                self.errors.append(CheckError(
                    "error", f"{shown}.{key} is a {typ}: assign it a {typ}(...) or a variable of "
                             f"this type."))
        elif typ in EXPORT_NAMED:
            if not isinstance(value, ExprString):
                self.errors.append(CheckError(
                    "error", f"{shown}.{key} is a {typ}: assign it a quoted name, resolved at build."))
            else:
                self._check_spawn_ref_name(typ, value.value)
        elif isinstance(value, ExprString):
            self.errors.append(CheckError(
                "error", f"{shown}.{key} is a {typ}: assign it a number, not text."))

    def _library_of(self, expr):
        """Les sprites que le Build connaît pour le récepteur `expr` : un enfant
        (`self.Canon`), un littéral (`actor:get("Boss"):play_anim(...)`) ou une variable
        qui en tient un. None si le récepteur est `self` ou si on ne sait pas lequel."""
        if isinstance(expr, ExprName):
            return self._ref_libs.get(expr.name)
        if (isinstance(expr, ExprIndex) and isinstance(expr.obj, ExprName)
                and expr.obj.name == "self"):
            return (self.ctx.child_sprites or {}).get(expr.field)
        return self._literal_library(expr)

    def _collect_local_names(self, script: LuaScript):
        """Les noms qu'un nom NU a le droit de porter : locals (où qu'ils soient
        déclarés), table de module, paramètres de handler, variables de boucle.

        La lecture vit dans `parser.local_names` : à plat, sans portée, cette
        liste sert à REFUSER, donc trop large ne fait que taire un refus, jamais
        en inventer un. L'autocomplétion la PROPOSE depuis la même source : d'où l'extraction, pour qu'un seul parcours nourrisse
        les deux."""
        self._local_names |= local_names(script)

    # Espaces de noms appelables

    def _collect_namespaces(self, script: LuaScript):
        """Les alias de behavior et la table de module de ce script.

        Même parcours à plat que `_collect_arrays` : un `require` s'écrit en
        tête par convention, mais rien ne l'y oblige."""
        def note(name: str, value):
            if require_target(value) is not None:
                self._require_aliases.add(name)

        def walk(stmts):
            for s in stmts:
                if isinstance(s, StmtLocalAssign):
                    note(s.name, s.value)
                elif isinstance(s, StmtIf):
                    walk(s.then)
                    for _, b in s.elseifs:
                        walk(b)
                    walk(s.else_)
                elif isinstance(s, (StmtWhile, StmtForNum)):
                    walk(s.body)

        for loc in script.locals:
            note(loc.name, loc.value)
        for fn in script.functions:
            walk(fn.body)

        for module in script.module_names:
            prefix = f"{module}."
            self._module_functions[module] = [
                fn.name[len(prefix):] for fn in script.functions
                if fn.name.startswith(prefix)]

    @staticmethod
    def _is_require_call(value) -> bool:
        return (isinstance(value, ExprCall)
                and isinstance(value.func, ExprName)
                and value.func.name == REQUIRE_FN)

    def _check_static_require(self, value):
        """`require` n'est pas un appel Lua embarqué : son nom est résolu au build."""
        if not self._is_require_call(value):
            return
        target = require_target(value)
        if target is None:
            self.errors.append(CheckError(
                "error", "require() expects one quoted library name, for example "
                '`require("PlayerMovement")`.'))
            return
        from core.lua_scripts import require_name
        if not require_name(target):
            self.errors.append(CheckError(
                "error", f'require("{target}"): use the library name only, without a folder or extension.'))

    def _check_array_decl(self, name: str, value):
        """Ce qui rend une déclaration de tableau invalide, et le dit sur la
        ligne fautive plutôt que sur le C généré."""
        dims = array_dims(value)

        if isinstance(value, ExprCall) and isinstance(value.func, ExprName) \
                and value.func.name == ARRAY_CTOR and dims is None:
            self.errors.append(CheckError(
                "error",
                f"{ARRAY_CTOR}() for '{name}': one or two sizes expected, written as plain numbers"
                f" and strictly positive : {ARRAY_CTOR}(8) or {ARRAY_CTOR}(20, 12). The size is part of "
                "the type and must be known at build."))
            return

        if isinstance(value, ExprTable):
            if dims is None:
                if value.has_keys:
                    raison = "a named entry: that is a record, not an array"
                elif not value.items:
                    raison = (("no element: an empty array has no size, write "
                               f"{ARRAY_CTOR}(n)"))
                else:
                    raison = "rows of different lengths"
                self.errors.append(CheckError("error", f"'{name}' : {raison}."))
                return
            if len(dims) == 2:
                elements = [v for row in value.items for v in row.items]
            else:
                elements = list(value.items)
            if any(isinstance(v, ExprString) for v in elements):
                self.errors.append(CheckError(
                    "error",
                    f"'{name}': an array only holds integers : the engine has no string "
                    "it can manipulate. For displayable text, use a 'text' column in "
                    "a data table."))
                return

    def _check_grid_decl(self, name: str, value):
        """Ce qui rend une déclaration de grille RAM invalide, dit sur la ligne
        fautive. `grid(cols, rows)` ou `grid(cols, rows, step)` : des nombres en
        clair, strictement positifs, et un pas parmi 8, 16, 32."""
        if (isinstance(value, ExprCall) and isinstance(value.func, ExprName)
                and value.func.name == GRID_CTOR and grid_dims(value) is None):
            steps = ", ".join(str(s) for s in GRID_STEPS)
            self.errors.append(CheckError(
                "error",
                f"{GRID_CTOR}() for '{name}': two or three sizes expected, written as plain"
                f" numbers and strictly positive : {GRID_CTOR}(30, 20) or {GRID_CTOR}(30, 20, 16)."
                f" The columns, the rows, then an optional cell step in pixels ({steps}, 16 by"
                " default). The geometry is part of the type and must be known at build."))

    def _array_chain(self, e: ExprIndexAt):
        """Vérifie `t[i]` et `t[i][j]` : le nom indexé, le nombre de dimensions
        employées, et les bornes quand l'index est écrit en clair."""
        indices = []
        cur = e
        while isinstance(cur, ExprIndexAt):
            indices.append(cur.index)
            cur = cur.obj
        indices.reverse()
        # Une table de données est dimensionnée par son nombre de lignes.
        table = data_table_ref(cur)
        if table is not None:
            self._check_data_rows(table, indices)
            return
        # Une grille a deux dimensions, la colonne puis la rangée.
        grid = data_grid_ref(cur)
        if grid is not None:
            self._grids_lues.add(id(cur))
            self._check_grid_cells(grid, indices)
            return
        if not isinstance(cur, ExprName):
            return
        name = cur.name
        if name in self._grids:
            self._check_ram_grid_cells(name, indices)
            return
        if name not in self._arrays:
            self.errors.append(CheckError(
                "warning",
                f"'{name}[…]': '{name}' is not an array declared in this script."))
            return
        dims = self._arrays[name]
        if dims is None:
            return
        if len(indices) > len(dims):
            self.errors.append(CheckError(
                "error",
                f"'{name}' has {len(dims)} dimension(s), {len(indices)} index(es) used."))
            return
        for level, idx in enumerate(indices):
            k = self._literal_int(idx)
            if k is None:
                continue          # index calculé : borné par personne, assumé
            if not (1 <= k <= dims[level]):
                self.errors.append(CheckError(
                    "error",
                    f"'{name}[{k}]': out of bounds : this array runs from 1 to "
                    f"{dims[level]} (arrays are indexed from 1, as everywhere in Lua)."))

    # Grilles RAM du script

    def _check_ram_grid_cells(self, name: str, indices: list) -> None:
        """`g[x][y]` : deux dimensions, la colonne puis la rangée, et les bornes
        quand elles sont écrites en clair. Indices à partir de 1, comme tout
        tableau du sous-ensemble."""
        dims = self._grids[name]
        if dims is None:
            return
        cols, rows, _step = dims
        if len(indices) != 2:
            self.errors.append(CheckError(
                "error",
                f"'{name}' is a grid of two dimensions: write {name}[x][y], the column"
                f" then the row, or read one cell by pixel with {name}:value_at(x, y)."))
            return
        for index, size, axe in zip(indices, (cols, rows), "xy"):
            k = self._literal_int(index)
            if k is None:
                continue
            if not (1 <= k <= size):
                self.errors.append(CheckError(
                    "error",
                    f"'{name}[{k}]': out of bounds on {axe} : this grid runs from 1 to "
                    f"{size} (grids are indexed from 1, as everywhere in Lua)."))

    # Méthodes récepteur d'une grille : lire, écrire, découper une grille de
    # valeurs. L'ANALYSE (coût, chemin, flux, vue) n'est plus une méthode de
    # grille : elle passe par le module `navigation` (`_check_navigation_call`),
    # qui prend la grille en argument. nom → arités acceptées et forme montrée.
    _RAM_GRID_METHODS = {
        "value_at": ((2,), "value_at(x, y)"),
        "contains": ((2,), "contains(x, y)"),
        "fill": ((1,), "fill(value)"),
        "fill_rect": ((5,), "fill_rect(x, y, w, h, value)"),
        "copy_from": ((1,), "copy_from(source)"),
        "regions": ((1,), "regions(out)"),
    }
    # Les fonctions du module `navigation` : nom → arités acceptées et forme
    # montrée. La grille est toujours un argument explicite.
    _NAVIGATION_FNS = {
        "sample_collision": ((1,), "sample_collision(out)"),
        "line_of_sight": ((5,), "line_of_sight(blockers, x0, y0, x1, y1)"),
        "spread_from": ((4, 6, 7), "spread_from(out, x, y, budget[, terrain, costs[, blockers]])"),
        "path_to": ((4,), "path_to(cost_map, x, y, out)"),
        "make_flow": ((2,), "make_flow(cost_map, out)"),
        "flow_to": ((2, 3), "flow_to(out, position[, budget])"),
        "direction_at": ((2,), "direction_at(flow, position)"),
        "reachable": ((2,), "reachable(cost_map, position)"),
        "cost_at": ((2,), "cost_at(cost_map, position)"),
        "arrived": ((2,), "arrived(flow, position)"),
        "approach": ((5,), "approach(position, target, stop_radius, slow_radius, max_speed)"),
        "keep_distance": ((5,), "keep_distance(position, target, min_distance, max_distance, speed)"),
    }
    # Plafond du scratch interne de `flow_to` (cf. GRID_TARGET_MAX dans
    # runtime_api_inline.h) : une grille plus grande déborderait les tampons.
    _GRID_TARGET_MAX = 1024

    def _is_grid_expr(self, e) -> bool:
        """`e` désigne-t-il une grille : une grille RAM (nom) ou une grille peinte
        (`data.grid.X`) ?"""
        return ((isinstance(e, ExprName) and e.name in self._grids)
                or data_grid_ref(e) is not None)

    def _is_array_expr(self, e) -> bool:
        """`e` désigne-t-il un array à une dimension déclaré dans ce script ?"""
        if not isinstance(e, ExprName):
            return False
        dims = self._arrays.get(e.name)
        return dims is not None and len(dims) == 1

    def _scene_ram_grid(self, name: str):
        """La fiche d'accès d'une grille RAM de la scène (`data.grid.<Nom>`), ou
        None : une grille peinte en ROM (lecture seule) n'en est pas une, et hors
        build (`scene_grids` absent) rien n'est jugé."""
        g = (self.ctx.scene_grids or {}).get(name)
        return g if (g is not None and getattr(g, "ram", False)) else None

    def _ram_grid_dims(self, name: str):
        """La géométrie `(cols, rows, step)` d'une grille INSCRIPTIBLE nommée :
        une grille RAM du script, ou une grille RAM de la scène. None sinon."""
        if name in self._grids:
            return self._grids[name]
        g = self._scene_ram_grid(name)
        return (g.cols, g.rows, g.step) if g is not None else None

    def _is_writable_grid_expr(self, e) -> bool:
        """`e` désigne-t-il une grille où l'on peut ÉCRIRE : une grille RAM du
        script (nom) ou une grille RAM de la scène (`data.grid.<Nom>`) ? Une grille
        peinte en ROM est en lecture seule, donc non."""
        if isinstance(e, ExprName) and e.name in self._grids:
            return True
        name = data_grid_ref(e)
        return name is not None and self._scene_ram_grid(name) is not None

    def _check_ram_grid_method(self, name: str, method: str, args: list) -> None:
        """Les méthodes RÉCEPTEUR d'une grille : `:value_at(x, y)` (la valeur de la
        case d'un point, en pixels), `:fill(v)` (toute la grille), `:fill_rect(x, y,
        w, h, v)` (un rectangle de cases, l'origine à partir de 1) et `:regions(out)`
        (les zones de valeur égale, un id par case). L'ANALYSE de passage (coût,
        chemin, flux, vue) n'est plus une méthode de grille : c'est le module
        `navigation`. Une grille peinte reste en lecture seule (jugée ailleurs)."""
        entry = self._RAM_GRID_METHODS.get(method)
        if entry is None:
            noms = ", ".join(f":{m}" for m in self._RAM_GRID_METHODS)
            self.errors.append(CheckError(
                "error",
                f"{name}:{method}(): a grid's methods are {noms} (analyse a grid with the"
                f" navigation module); read a cell by index with {name}[x][y]."))
            return
        arites, forme = entry
        # La grille passée à `regions` (sortie) ou `copy_from` (source) EST une
        # référence, jamais une valeur : on la marque avant tout, même si l'arité est
        # fautive, pour que la marche des expressions ne la refuse pas et ne double
        # pas le message.
        if method in ("regions", "copy_from"):
            for arg in args:
                self._mark_grid_ref(arg)
        if len(args) not in arites:
            attendu = " or ".join(str(a) for a in arites)
            self.errors.append(CheckError(
                "error",
                f"{name}:{method}() takes {attendu} argument(s): {name}:{forme}."))
            return
        if method == "regions":
            self._check_regions_args(name, args)
        elif method == "copy_from":
            self._check_copy_from_args(name, args)

    def _check_copy_from_args(self, name: str, args: list) -> None:
        """`copy_from(source)` copie une grille dans le récepteur : `source` est une
        grille (RAM du script, ou peinte/RAM de la scène), et sa géométrie doit être
        IDENTIQUE à celle du récepteur (colonnes, rangées, pas) quand les deux sont
        connues au build, sinon la copie déborderait ou tronquerait."""
        if not self._is_grid_expr(args[0]):
            self.errors.append(CheckError(
                "error",
                f"{name}:copy_from(): the argument is the source, a grid (a `grid(...)` of"
                " this script or a data.grid.<Name>) of the same size and step."))
            return
        dst = self._ram_grid_dims(name)
        src = self._grid_dims_of_expr(args[0])
        if dst and src and dst != src:
            self.errors.append(CheckError(
                "error",
                f"{name}:copy_from(): the source is {src[0]}x{src[1]} at step {src[2]},"
                f" but {name} is {dst[0]}x{dst[1]} at step {dst[2]}; copy_from needs the"
                " same geometry."))

    def _check_regions_args(self, name: str, args: list) -> None:
        """`regions` découpe le récepteur en zones de valeur égale et écrit un id par
        case dans la grille de sortie : l'argument est une grille où l'on peut écrire
        (une `grid(...)` de ce script ou une grille RAM de la scène), jamais une grille
        peinte en lecture seule."""
        if not self._is_writable_grid_expr(args[0]):
            self.errors.append(CheckError(
                "error",
                f"{name}:regions(): the argument is the output, a writable grid (a"
                " `grid(...)` of this script or a RAM data.grid.<Name>) of the same size;"
                " each cell gets its region id 1..N."))

    def _mark_grid_ref(self, e) -> None:
        """Une grille passée comme RÉFÉRENCE à une opération : on la soustrait au
        refus « une grille n'est pas une valeur », qu'elle soit RAM ou peinte."""
        if isinstance(e, ExprName) and e.name in self._grids:
            self._grid_ref_ok.add(id(e))
        elif data_grid_ref(e) is not None:
            self._grids_lues.add(id(e))

    # ── Le module navigation : analyser une ou plusieurs grilles ─────

    def _grid_dims_of_expr(self, e):
        """La géométrie `(cols, rows, step)` de la grille que `e` désigne, ou None :
        une grille RAM du script (nom) ou une grille de la scène (peinte ou RAM)."""
        if isinstance(e, ExprName) and e.name in self._grids:
            return self._grids[e.name]
        name = data_grid_ref(e)
        if name is None:
            return None
        g = (self.ctx.scene_grids or {}).get(name)
        return (g.cols, g.rows, g.step) if g is not None else None

    def _check_navigation_call(self, func: str, args: list) -> None:
        """Les fonctions du module `navigation` : échantillonner la collision, tracer
        une ligne de vue, propager un coût, en tirer un chemin ou un champ de flux. La
        ou les grilles sont des ARGUMENTS explicites : on les marque comme références
        avant tout (une grille n'est pas une valeur), puis chaque argument est vérifié
        selon son rôle (grille en lecture, grille inscriptible, array de sortie,
        position monde)."""
        entry = self._NAVIGATION_FNS.get(func)
        if entry is None:
            noms = ", ".join(f":{m}" for m in self._NAVIGATION_FNS)
            self.errors.append(CheckError(
                "error", f"navigation:{func}(): the navigation functions are {noms}."))
            return
        for arg in args:
            self._mark_grid_ref(arg)
        arites, forme = entry
        if len(args) not in arites:
            attendu = " or ".join(str(a) for a in arites)
            self.errors.append(CheckError(
                "error",
                f"navigation:{func}() takes {attendu} argument(s): navigation:{forme}."))
            return
        getattr(self, f"_check_nav_{func}")(args)

    def _nav_bad_writable(self, func: str, pos: str) -> None:
        self.errors.append(CheckError(
            "error",
            f"navigation:{func}(): {pos} is the output, a writable grid (a `grid(...)`"
            " of this script or a RAM data.grid.<Name>)."))

    def _nav_bad_grid(self, func: str, pos: str) -> None:
        self.errors.append(CheckError(
            "error",
            f"navigation:{func}(): {pos} is a grid (a `grid(...)` of this script or a"
            " data.grid.<Name>)."))

    def _nav_bad_vec2(self, func: str, pos: str) -> None:
        self.errors.append(CheckError(
            "error",
            f"navigation:{func}(): {pos} is a world position, a vec2 (self.position, or"
            " a vec2 of this script)."))

    def _is_vec2(self, e) -> bool:
        return infer_vec_type(e, self._vec_types, self._ref_types, self._kinds) == "vec2"

    def _check_nav_sample_collision(self, args: list) -> None:
        """`sample_collision(out)` : remplit `out` depuis la collision vivante (1 où
        une tuile de 8 px bloque). `out` est une grille inscriptible."""
        if not self._is_writable_grid_expr(args[0]):
            self._nav_bad_writable("sample_collision", "the argument")

    def _check_nav_line_of_sight(self, args: list) -> None:
        """`line_of_sight(blockers, x0, y0, x1, y1)` : la ligne entre deux cases est-elle
        libre sur la grille de blocage `blockers` (une case non nulle bloque la vue) ?"""
        if not self._is_grid_expr(args[0]):
            self._nav_bad_grid("line_of_sight", "the first argument, the blocking map,")

    def _check_nav_spread_from(self, args: list) -> None:
        """`spread_from(out, x, y, budget[, terrain, costs[, blockers]])` : propage un
        coût depuis une case dans `out`. `terrain` (grille) et `costs` (array) vont
        ensemble ; sans eux, coût uniforme de 1 par pas. `blockers` (grille
        d'occupation) est facultative par-dessus."""
        if not self._is_writable_grid_expr(args[0]):
            self._nav_bad_writable("spread_from", "the first argument")
        if len(args) >= 6:
            if not self._is_grid_expr(args[4]):
                self._nav_bad_grid("spread_from", "the 5th argument, the terrain,")
            if not self._is_array_expr(args[5]):
                self.errors.append(CheckError(
                    "error",
                    "navigation:spread_from(): the 6th argument is the costs, an array"
                    " indexed by terrain value (a `array(...)` of this script)."))
        if len(args) == 7 and not self._is_grid_expr(args[6]):
            self._nav_bad_grid("spread_from", "the 7th argument, the blockers,")

    def _check_nav_path_to(self, args: list) -> None:
        """`path_to(cost_map, x, y, out)` : sur une carte de coûts (écrite par
        spread_from), redescend de la case visée vers la source. `out` est un array à
        une dimension de ce script (l'appelant le dimensionne)."""
        if not self._is_grid_expr(args[0]):
            self._nav_bad_grid("path_to", "the first argument, the cost map,")
        if not self._is_array_expr(args[3]):
            self.errors.append(CheckError(
                "error",
                "navigation:path_to(): the 4th argument is the output, an array this"
                " script declares (a `array(...)`); each step is a direction 0..3."))

    def _check_nav_make_flow(self, args: list) -> None:
        """`make_flow(cost_map, out)` : sur une carte de coûts (écrite par spread_from),
        écrit dans `out` une direction par case vers la source. `out` est une grille
        inscriptible."""
        if not self._is_grid_expr(args[0]):
            self._nav_bad_grid("make_flow", "the first argument, the cost map,")
        if not self._is_writable_grid_expr(args[1]):
            self._nav_bad_writable("make_flow", "the second argument")

    def _check_nav_flow_to(self, args: list) -> None:
        """`flow_to(out, position[, budget])` : remplit `out` d'un champ de flux vers une
        POSITION monde (vec2), en contournant la collision vivante. Le scratch interne
        borne la taille de la grille (`_GRID_TARGET_MAX`)."""
        if not self._is_writable_grid_expr(args[0]):
            self._nav_bad_writable("flow_to", "the first argument")
        if not self._is_vec2(args[1]):
            self._nav_bad_vec2("flow_to", "the second argument")
        dims = self._grid_dims_of_expr(args[0])
        if dims and dims[0] * dims[1] > self._GRID_TARGET_MAX:
            self.errors.append(CheckError(
                "error",
                f"navigation:flow_to(): the grid is too large ({dims[0]}x{dims[1]} ="
                f" {dims[0] * dims[1]} cells); flow_to()'s internal scratch is capped at"
                f" {self._GRID_TARGET_MAX} cells. Use spread_from and make_flow by hand"
                " for a bigger grid."))

    def _check_nav_direction_at(self, args: list) -> None:
        """`direction_at(flow, position)` : lit la grille de flux à une POSITION monde
        (vec2) et rend le pas unitaire (vec2) vers la source."""
        if not self._is_grid_expr(args[0]):
            self._nav_bad_grid("direction_at", "the first argument, the flow grid,")
        if not self._is_vec2(args[1]):
            self._nav_bad_vec2("direction_at", "the second argument")

    def _check_nav_reachable(self, args: list) -> None:
        """`reachable(cost_map, position)` → bool : la case de la position monde est-elle
        atteignable sur la carte de coûts (cache la sentinelle 255) ?"""
        if not self._is_grid_expr(args[0]):
            self._nav_bad_grid("reachable", "the first argument, the cost map,")
        if not self._is_vec2(args[1]):
            self._nav_bad_vec2("reachable", "the second argument")

    def _check_nav_cost_at(self, args: list) -> None:
        """`cost_at(cost_map, position)` → coût (ou -1) : le coût cumulé de la case de la
        position monde sur la carte de coûts."""
        if not self._is_grid_expr(args[0]):
            self._nav_bad_grid("cost_at", "the first argument, the cost map,")
        if not self._is_vec2(args[1]):
            self._nav_bad_vec2("cost_at", "the second argument")

    def _check_nav_arrived(self, args: list) -> None:
        """`arrived(flow, position)` → bool : la position monde est-elle la source du
        champ de flux (arrivé) ?"""
        if not self._is_grid_expr(args[0]):
            self._nav_bad_grid("arrived", "the first argument, the flow grid,")
        if not self._is_vec2(args[1]):
            self._nav_bad_vec2("arrived", "the second argument")

    def _check_nav_approach(self, args: list) -> None:
        """`approach(position, target, stop_radius, slow_radius, max_speed)` → vec2 : le
        déplacement vers `target`, sans grille. Les deux premiers sont des positions
        monde (vec2) ; le reste, des entiers (rayons et vitesse)."""
        if not self._is_vec2(args[0]):
            self._nav_bad_vec2("approach", "the first argument, the position,")
        if not self._is_vec2(args[1]):
            self._nav_bad_vec2("approach", "the second argument, the target,")

    def _check_nav_keep_distance(self, args: list) -> None:
        """`keep_distance(position, target, min_distance, max_distance, speed)` → vec2 :
        le déplacement qui tient une distance. Les deux premiers sont des positions
        monde (vec2) ; le reste, des entiers."""
        if not self._is_vec2(args[0]):
            self._nav_bad_vec2("keep_distance", "the first argument, the position,")
        if not self._is_vec2(args[1]):
            self._nav_bad_vec2("keep_distance", "the second argument, the target,")

    def _check_ram_grid_field(self, name: str, field: str) -> None:
        """`g.cols` / `g.rows` : les deux seules propriétés d'une grille RAM, en
        lecture seule (littéraux connus au build). Tout autre champ est refusé."""
        if field not in ("cols", "rows"):
            self.errors.append(CheckError(
                "error",
                f"{name}.{field}: a grid exposes only .cols and .rows; read a cell with"
                f" {name}[x][y] in cells or {name}:value_at(x, y) in pixels."))

    # Tables de données

    def _check_data_table(self, name: str) -> bool:
        """La table existe-t-elle ? Une table inconnue est une ERREUR : le
        `g_data_*` émis n'existerait pas, et gcc échouerait sur la ligne générée
        : même sévérité et même raison qu'une scène ou une palette inconnue."""
        if self.ctx.data_tables is None:
            return True
        if name in self.ctx.data_tables:
            return True
        near = ", ".join(sorted(self.ctx.data_tables)[:5]) or ("no table in the "
                                                               "project")
        self.errors.append(CheckError(
            "error", f"data.table.{name}: data table not found ({near})."))
        return False

    def _check_data_legacy(self, name: str) -> None:
        """`data.Objets` sans sa nature : refusé, avec la forme à écrire.

        Pas de tolérance en double : `data.table` et `data.grid` disent la NATURE de la
        donnée, et un script qui lirait les deux orthographes rendrait la grammaire
        ambiguë pour rien."""
        self.errors.append(CheckError(
            "error",
            f"data.{name}: a data table is now read as data.{DATA_TABLE_NS}.{name}"
            f" (and a painted grid of the scene as data.grid.<Name>)."))

    def _grid(self, name: str):
        """La grille de ce nom dans la scène du script, ou None (une erreur est posée).

        Hors build (`scene_grids` absent), l'accès n'est pas jugé : même règle que pour
        les tables de données."""
        if self.ctx.scene_grids is None:
            return None
        found = self.ctx.scene_grids.get(name)
        if found is None:
            near = ", ".join(sorted(self.ctx.scene_grids)) or "no grid in this scene"
            where = f" of scene {self.ctx.scene_label}" if self.ctx.scene_label else ""
            self.errors.append(CheckError(
                "error",
                f"data.grid.{name}: no painted grid{where} by that name ({near})."))
        return found

    def _check_data_grid(self, name: str) -> None:
        """`data.grid.<Nom>` cité SEUL : la grille existe, mais ce n'est pas une valeur.

        Une grille se lit case par case : par pixel (`:value_at(x, y)`) ou par case
        (`[x][y]`). Sans ce refus, le C émis serait `int v = g_grid_…;`, que gcc
        refuserait bien plus loin, sur une ligne que l'auteur n'a pas écrite."""
        if self._grid(name) is None:
            return
        self.errors.append(CheckError(
            "error",
            f"data.grid.{name} is a grid, not a value: read one cell, with"
            f" data.grid.{name}:value_at(x, y) in pixels or data.grid.{name}[x][y] in cells."))

    def _check_grid_method(self, name: str, method: str, args: list) -> None:
        """`data.grid.<Nom>:value_at(x, y)` : la seule méthode, et ses deux arguments.

        `value_at` prend des PIXELS monde, comme `collision.tile_at` : c'est la même
        question posée à la même échelle, et la grille rend la case qui contient ce point."""
        grid = self._grid(name)
        if grid is None:
            return
        if method != "value_at":
            self.errors.append(CheckError(
                "error",
                f"data.grid.{name}:{method}(): a painted grid is read-only, and its only"
                f" method is :value_at(x, y), in world pixels. One cell is also read as"
                f" data.grid.{name}[x][y]."))
            return
        if len(args) != 2:
            self.errors.append(CheckError(
                "error",
                f"data.grid.{name}:value_at() takes two arguments, x and y in world pixels"
                f" ({len(args)} given)."))

    def _check_grid_cells(self, name: str, indices: list) -> None:
        """`data.grid.<Nom>[x][y]` : deux dimensions, et des bornes quand elles sont
        écrites en clair.

        L'ordre est celui de la déclaration, la colonne puis la rangée, et les index
        partent de 1 comme tout tableau du sous-ensemble."""
        grid = self._grid(name)
        if grid is None:
            return
        if len(indices) != 2:
            self.errors.append(CheckError(
                "error",
                f"data.grid.{name} has two dimensions: write data.grid.{name}[x][y]"
                f" (column then row), or :value_at(x, y) in pixels."))
            return
        for k, (index, size, axe) in enumerate(zip(indices, (grid.cols, grid.rows), "xy")):
            value = self._literal_int(index)
            if value is not None and not (1 <= value <= size):
                self.errors.append(CheckError(
                    "error",
                    f"data.grid.{name}[{value}]: out of bounds on {axe} : this grid runs"
                    f" from 1 to {size} (cells are numbered from 1)."))

    def _check_grid_write(self, name: str) -> None:
        """Une grille peinte est `const` en ROM : l'écriture ne compilerait pas."""
        self.errors.append(CheckError(
            "error",
            f"data.grid.{name} cannot be written: a painted grid is constant, baked into"
            " the ROM. For a value that changes during the game, use a global variable"
            " or a working array."))

    def _check_data_kind_alone(self, kind: str) -> None:
        """`data.table` ou `data.grid` sans le nom qui suit : rien à lire."""
        self.errors.append(CheckError(
            "error",
            f"data.{kind}: name the one you mean, as in data.{kind}.<Name>."))

    def _check_global_scalar(self, name: str) -> None:
        """`global.nom` cité SEUL : comme valeur lue, ou comme cible d'une
        assignation (chantier global/const, remplace global.get/set). Un tableau ne
        s'y prête pas : il n'existe qu'indexé, cf. `_check_global_indexed`."""
        counts = self.ctx.global_counts
        if counts is None:
            return
        n = counts.get(name)
        if n is None:
            near = ", ".join(sorted(counts)[:5])
            self.errors.append(CheckError(
                "error",
                f"global.{name}: global variable not found"
                + (f" (declared in the project: {near})." if near
                   else ": no global variable is declared in this project.")))
            return
        if n > 1:
            self.errors.append(CheckError(
                "error",
                f"global.{name} is an ARRAY ({n} cells): it is read and written indexed, "
                f"never bare : global.{name}[i]."))

    def _check_const_scalar(self, name: str) -> None:
        """`const.nom` cité seul : la seule forme qui existe, une constante ne
        s'indexe jamais (chantier global/const, remplace const.get)."""
        names = self.ctx.const_names
        if names is None:
            return
        if name not in names:
            near = ", ".join(sorted(names)[:5])
            self.errors.append(CheckError(
                "error",
                f"const.{name}: constant not found"
                + (f" (declared in the project: {near})." if near
                   else ": no constant is declared in this project.")))

    # Noms valides hors variable : modules, récepteurs, données et acteurs du projet.
    _NAMESPACES: frozenset = frozenset(API_MODULES) | frozenset({
        "global", "const", "data", "screen", "self", "other",
    })

    def _known_bare_name(self, name: str) -> bool:
        if name in self._local_names or name in self._NAMESPACES:
            return True
        if name in self._require_aliases or name in self._module_functions:
            return True
        for liste in (self.ctx.actor_names, self.ctx.prefab_names):
            if liste and name in liste:
                return True
        return False

    def _check_bare_name(self, name: str, ecrit: bool) -> None:
        """Un nom nu qui ne désigne rien (2026-09-02).

        Ce langage n'a pas de variable de script implicite : une valeur qui
        traverse les frames est un `local` de tête, une valeur partagée est
        `global.nom`. Un nom hors des deux ne désignait RIEN et traversait le
        checker sans un mot : le codegen émettait `curpos = (curpos + 1);`,
        et gcc parlait d'un identifiant inexistant dans un fichier que l'auteur
        n'a jamais écrit. C'est le piège le plus coûteux de cette chaîne.

        AVERTISSEMENT et non erreur, pour l'instant : le contrôle s'applique à
        tous les scripts de tous les projets, et un cas légitime oublié
        bloquerait un build qui marche. À durcir en erreur une fois éprouvé."""
        if self._known_bare_name(name) or name in self._bare_said:
            return
        self._bare_said.add(name)
        owner = next((n for n, labels in self._enum_exports.items() if name in labels), None)
        if owner is not None:
            # Ce n'est pas une variable oubliée : c'est une étiquette d'enum sans guillemets.
            self.errors.append(CheckError(
                "error",
                f"\"{name}\" is a label of the enum export \"{owner}\": a label is written "
                f"as text : {owner} == \"{name}\"."))
            return
        geste = ("is declared as" if ecrit else "is declared as")
        self.errors.append(CheckError(
            "warning",
            f"\"{name}\" refers to nothing: this name is neither a `local` of this script "
            f"nor a parameter. A value that persists across frames {geste} `local {name} = 0`"
            " at the top of the file; a value shared between scripts is written "
            f"`global.{name}` (declare it in the Variables screen)."))

    # Références typées : une méthode ou un champ inconnu empêche la compilation C.

    @property
    def _kinds(self):
        """Nom d'élément d'interface → type de référence, lu dans la mise en page
        (`BuildContext.ref_kinds`). None hors build : `interface.get` rend alors le
        type de base."""
        return self.ctx.ref_kinds

    @staticmethod
    def _module_offer(module: str) -> str:
        """Ce qu'un module offre, dans la forme ÉCRITE : ses actions avec « : », son état avec
        « . » (`camera:switch`, `camera.bound`)."""
        actions = [module_call_form(f"{module}.{m}") for m in module_members(module)
                   if f"{module}.{m}" in RUNTIME_API]
        state = [f"{module}.{m}" for m in module_members(module)
                 if f"{module}.{m}" in RUNTIME_PROPS]
        return ", ".join(actions + state)

    def _unknown_element(self, expr) -> bool:
        """`expr` désigne-t-il un élément d'interface que le projet ne connaît pas ?
        `interface:get("Nawak")` est déjà refusé sur SON nom : lui reprocher aussi de
        n'avoir ni `.state` ni `:draw()` ferait deux erreurs pour une seule faute."""
        name = element_of(expr, self._ref_elements)
        return name is not None and self._kinds is not None and name not in self._kinds

    @staticmethod
    def _method_of(ref, method: str):
        """(clé du catalogue, entrée) d'une méthode : celle du type de la référence
        ou de l'un de ses ancêtres (`menu:hide()` est une méthode de `ui_element`), et
        `self:` pour un acteur. L'entrée est None si personne ne la porte."""
        if not ref:
            key = f"{REF_ACTOR}:{method}"
            return key, RUNTIME_API.get(key)
        found = ref_member(ref, method, ":")
        if found is None:
            return f"{ref}:{method}", None
        return f"{found[0]}:{method}", found[1]

    @staticmethod
    def _ref_hint(ref: str) -> str:
        """L'indice du type, ou celui de son plus proche ancêtre qui en a un : une liste
        n'a pas à répéter ce que `ui_element` dit de la géométrie authorée."""
        hint = next((REF_TYPE_TABLE[t].hint for t in ref_lineage(ref)
                     if t in REF_TYPE_TABLE and REF_TYPE_TABLE[t].hint), "")
        return f" {hint}" if hint else ""

    def _unknown_ref_method(self, shown: str, ref: str, holder: str) -> None:
        """`shown` est ce que l'auteur a écrit (`pas:bouge`), `holder` ce qui tient
        la référence (« `pas` tient »). Les méthodes viennent du catalogue, pas
        d'une phrase écrite ici : une méthode ajoutée ne rend pas ce message faux."""
        connues = ", ".join(f":{k.split(':')[1]}()" for owner in ref_lineage(ref)
                            for k in RUNTIME_API if k.startswith(f"{owner}:"))
        self.errors.append(CheckError(
            "error",
            f"Unknown method on a {ref} reference: {shown}() : {holder} a {ref} reference, and its "
            f"methods are {connues}.{self._ref_hint(ref)}"))

    def _unknown_ref_field(self, shown: str, ref: str, field: str) -> None:
        champs = ", ".join(k.split(".", 1)[1] for owner in ref_lineage(ref)
                           for k in RUNTIME_PROPS if k.startswith(f"{owner}.")) or "none"
        self.errors.append(CheckError(
            "error",
            f"{shown}.{field}: a {ref} reference has no field \"{field}\" : its fields are: "
            f"{champs}.{self._ref_hint(ref)}"))

    def _check_const_write(self, target) -> None:
        """`const.nom = …` : une constante ne s'écrit jamais, c'est ce qui la
        distingue d'une variable globale. `_check_expr(target)` valide déjà le
        NOM (via `_check_const_scalar`) ; ne reste que l'écriture elle-même."""
        if (isinstance(target, ExprIndex) and isinstance(target.obj, ExprName)
                and target.obj.name == "const"):
            self.errors.append(CheckError(
                "error",
                f"const.{target.field} = …: a constant is never written : declare a global "
                "variable if it must change."))

    def _check_global_indexed(self, name: str, index) -> None:
        """`global.nom[i]` : la base d'un tableau. Trois
        fautes à dire ici plutôt que sur la ligne C générée : un nom qui
        n'existe pas, un SCALAIRE indexé (`g_score[0]` ne compile pas), et un
        rang hors bornes quand il est écrit en clair. Un index calculé ne se
        vérifie pas au build : il n'est pas plus contrôlé ici qu'ailleurs dans
        le langage."""
        counts = self.ctx.global_counts
        if counts is None:
            return
        n = counts.get(name)
        if n is None:
            near = ", ".join(sorted(k for k, v in counts.items() if v > 1)[:5])
            self.errors.append(CheckError(
                "error",
                f"global.{name}: global variable not found"
                + (f" (arrays in the project: {near})." if near
                   else ": no array is declared in this project.")))
            return
        if n <= 1:
            self.errors.append(CheckError(
                "error",
                f"global.{name} is a SIMPLE variable, not an array: it is read and "
                f"written without brackets : global.{name} / global.{name} = …. The indexed "
                "form is reserved for variables declared with several cells."))
            return
        k = self._literal_int(index)
        if k is None:
            return
        if not (1 <= k <= n):
            self.errors.append(CheckError(
                "error",
                f"global.{name}[{k}]: out of bounds : this array runs from 1 to {n} "
                "(cells are numbered from 1)."))

    def _check_data_rows(self, table: str, indices: list):
        """Une table s'indexe sur UNE dimension, ses lignes, et le rang est
        borné comme celui d'un tableau, quand il est écrit en clair."""
        if not self._check_data_table(table) or self.ctx.data_tables is None:
            return
        _columns, rows = self.ctx.data_tables[table]
        if len(indices) > 1:
            self.errors.append(CheckError(
                "error",
                f"data.table.{table} is indexed by its ROW and nothing else: "
                f"data.table.{table}[i].column."))
            return
        k = self._literal_int(indices[0]) if indices else None
        if k is None:
            return
        if not (1 <= k <= rows):
            borne = (f"from 1 to {rows}" if rows else "empty: no rows")
            self.errors.append(CheckError(
                "error",
                f"data.table.{table}[{k}]: out of bounds : this table goes {borne} (rows are "
                "numbered from 1)."))

    def _check_data_column(self, table: str, column: str):
        if self.ctx.data_tables is None or table not in self.ctx.data_tables:
            return
        columns, _rows = self.ctx.data_tables[table]
        if column not in columns:
            self.errors.append(CheckError(
                "error",
                f"data.table.{table}[…].{column}: this table has no column '{column}' "
                f"({', '.join(columns) or 'no columns'})."))

    def _check_data_write(self, target):
        """Une table authorée est `const` en ROM : l'écriture ne compilerait
        pas. Autant le dire sur la ligne Lua fautive que sur la ligne générée.

        Une propriété d'un élément TENU par une cellule (`data.table.T[i].icone.offset = …`) s'écrit sur
        l'élément, pas sur la table : la cellule n'est là que pour désigner l'image ou la zone."""
        if (isinstance(target, ExprIndex)
                and infer_ref_type(target.obj, self._kinds, self._ref_types) is not None):
            return
        node = target
        while isinstance(node, (ExprIndex, ExprIndexAt)):
            grid = data_grid_ref(node)
            if grid is not None:
                self._grids_lues.add(id(node))
                self._check_grid_write(grid)
                return
            name = data_table_ref(node)
            if name is not None:
                self.errors.append(CheckError(
                    "error",
                    f"data.table.{name} cannot be written: a data table is constant, baked into"
                    " the ROM. For a value that changes during the game, use a global"
                    " variable or a working array."))
                return
            node = node.obj

    def _check_prop_write(self, target, value):
        """Une propriété s'ÉCRIT par assignation de la valeur entière :
        `self.position = vec2(x, y)`. Un CHAMP d'une valeur composée ne
        s'écrit pas (`self.position.x = 5`) : la valeur est immuable, on
        réassigne l'objet entier. Et une propriété en lecture seule
        (`scene.size`) n'admet aucune écriture."""
        prop = resolve_prop(target, self._ref_types, self._kinds)
        if prop is not None:
            receiver, p = prop
            nom = _prop_label(receiver, p)
            if p.read_only or p.c_setter is None:
                self.errors.append(CheckError(
                    "error",
                    f"{nom} is read-only : it cannot be assigned."))
                return
            named = p.domain is not None
            if named and isinstance(value, ExprString):
                # Les propriétés à domaine scalaire s'écrivent avec une valeur nommée.
                self._check_prop_domain_value(receiver, p, value, "=", target)
            elif p.ptype in VEC_CONSTRUCTORS:
                vt = infer_vec_type(value, self._vec_types, self._ref_types, self._kinds)
                if vt != p.ptype:
                    fields = ", ".join(VEC_FIELDS[p.ptype])
                    what = "a scalar" if vt is None else f"a {vt}"
                    formes = f"{nom} = {p.ptype}({fields})"
                    exemple = _domain_example(p.domain)
                    if exemple:
                        formes += f" or {nom} = \"{exemple}\""
                    self.errors.append(CheckError(
                        "error",
                        f"{nom} expects a {p.ptype}, {formes}, and received {what}."))
            elif named:
                self._check_prop_domain_value(receiver, p, value, "=", target)
            return
        # Un CHAMP d'une propriété composée : `self.position.x = 5`. Le codegen
        # lit la valeur, change la composante et la réécrit : la propriété doit
        # donc être écrivable. Le champ inconnu est déjà refusé par la lecture
        # de l'expression (`_check_expr`).
        if not isinstance(target, ExprIndex):
            return
        base = resolve_prop(target.obj, self._ref_types, self._kinds)
        if base is None:
            # `self.position.x.y = 3` : un champ de composante n'a pas de champ.
            inner = target.obj
            if isinstance(inner, ExprIndex):
                owner = resolve_prop(inner.obj, self._ref_types, self._kinds)
                if owner is not None and owner[1].ptype in VEC_CONSTRUCTORS:
                    nom = f"{_prop_label(owner[0], owner[1])}.{inner.field}"
                    self.errors.append(CheckError(
                        "error",
                        f"{nom} is a number: it has no field '{target.field}'."))
            return
        receiver, p = base
        nom = _prop_label(receiver, p)
        if p.read_only or p.c_setter is None:
            self.errors.append(CheckError(
                "error",
                f"{nom} is read-only : {nom}.{target.field} cannot be assigned."))
        elif p.ptype not in VEC_CONSTRUCTORS:
            self.errors.append(CheckError(
                "error",
                f"{nom} is not a composite value : it has no field '{target.field}' "
                f"to assign."))
        elif (isinstance(value, ExprString)
              or infer_vec_type(value, self._vec_types, self._ref_types, self._kinds) is not None):
            self.errors.append(CheckError(
                "error",
                f"{nom}.{target.field} is a number: assign it an integer, not a "
                f"{'string' if isinstance(value, ExprString) else 'vector'}."))

    def _check_prop_domain_value(self, receiver: str, p, value, op: str, access=None):
        """La valeur d'une propriété À DOMAINE s'écrit par son NOM
        (`self.obj_mode = "window"`, `other.name == "Ball"`), jamais par le
        nombre correspondant.

        Le NOM est jugé par la table de domaine, exactement comme un ARGUMENT du
        même domaine (`_check_args`) : le domaine décide, pas la position ni la
        nature de ce qui le porte. C'est ce qui fait qu'une énumération
        matérielle et un espace de noms du projet : `ACTOR_*`, les acteurs et les
        prefabs : se valident du même geste.

        Une expression qui n'est ni un nombre ni une chaîne littérale (une
        variable) passe sans un mot : mêmes limites qu'ailleurs, on ne valide
        que ce qui est écrit en clair."""
        nom = _prop_label(receiver, p)
        library = self._library_of(access.obj) if access is not None else None
        if p.domain in _RECEIVER_DOMAINS and isinstance(value, ExprString) and library is not None:
            # `self.Canon.anim == "tir"`, `boss.anim == "rage"` : l'état se juge dans les
            # sprites de l'acteur désigné, pas dans ceux de celui qui exécute le script.
            self._check_library_name(f"{nom} {op} '{value.value}'", p.domain, value.value,
                                     library, receiver.split('.', 1)[-1])
            return
        if p.domain in _RECEIVER_DOMAINS and receiver != "self":
            # Le générateur résout ces noms dans le sprite de l'acteur courant.
            self.errors.append(CheckError(
                "error",
                f"{nom} {op} ...: \"{p.lua_name.split('.', 1)[1]}\" names an element of the sprite of \"{receiver}\", and it "
                "is resolved against the sprite of the actor running this script. "
                f"{_OTHER_ACTOR_HINT}"))
            return
        if isinstance(value, ExprNumber):
            valides = HARDWARE_ENUMS.get(p.domain)
            fin = (f" Valid values: {', '.join(sorted(valides))}."
                   if valides else "")
            self.errors.append(CheckError(
                "error",
                f"{nom} {op} {value.value}: this value is written by its name, not by a "
                f"number.{fin}"))
            return
        if not isinstance(value, ExprString):
            return
        check = _DOMAIN_CHECKS.get(p.domain)
        if check:
            # La validation d'une propriété utilise son expression réceptrice.
            check(self, nom, value.value, p, [access.obj] if access is not None else [])

    def _check_prop_enum_compare(self, e: ExprBinop) -> bool:
        """`blend.mode == "alpha"`, `other.name == "Ball"` : une propriété qui
        s'ÉCRIT par un nom se COMPARE par un nom, et une propriété en lecture
        seule qui en porte un ne se lit utilement que comme ça.

        Sans ça, la moitié LECTURE retomberait sur l'entier que l'écriture vient
        justement de supprimer : c'est l'asymétrie qu'avaient `self:set_dir
        ("north")` et `self:get_dir()` rendant un 0-8 nu.

        Rend True quand ce nœud est JUGÉ ici, pour que le contrôle vec ne rejoue
        pas dessus : `self.direction` est un vec2, et comparer un vec2 n'a
        effectivement pas de sens : sauf justement sous cette forme-là."""
        if e.op not in ("==", "!="):
            return False
        for side, other in ((e.left, e.right), (e.right, e.left)):
            prop = resolve_prop(side, self._ref_types, self._kinds)
            if prop is None:
                continue
            receiver, p = prop
            if p.domain is not None and isinstance(other, (ExprString, ExprNumber)):
                self._check_prop_domain_value(receiver, p, other, e.op, side)
                return True
            return False
        return False

    # Les opérateurs tels que l'auteur les ÉCRIT (l'AST porte déjà le C).
    _LUA_OPS = {"&&": "and", "||": "or", "!=": "~=", "^": "~"}

    def _check_string_operand(self, e: ExprBinop) -> None:
        """Une chaîne n'est pas une valeur calculable : c'est un NOM résolu au
        build. Seuls les comparaisons jugées plus haut (propriété à nom, étiquette
        d'`enum`) en acceptent une. Partout ailleurs le C comparait ou additionnait
        un POINTEUR : toujours faux, ou une adresse décalée, sans erreur."""
        if isinstance(e.left, ExprString) or isinstance(e.right, ExprString):
            op = self._LUA_OPS.get(e.op, e.op)
            self.errors.append(CheckError(
                "error",
                f"a string cannot be an operand of '{op}': the engine has no string it can "
                f"manipulate. A name is only accepted where a name is expected : an argument "
                f"of the API, a property compared by name (`self.direction == \"west\"`), or "
                f"the label of an enum export."))

    _INT_MIN, _INT_MAX = -2**31, 2**31 - 1

    def _check_literals_in(self, value) -> None:
        """Les littéraux d'une valeur de TÊTE de script (`local t = {1.5, 2}`,
        `local big = 99999999999`) : elle ne passe pas par `_check_expr`, qui juge
        les corps de fonction. Seuls les nombres sont regardés ici."""
        if isinstance(value, ExprNumber):
            self._check_number_literal(value)
        elif isinstance(value, ExprUnop) and value.op == "-" and isinstance(value.operand, ExprNumber):
            self._check_number_literal(value.operand, negated=True)
        elif isinstance(value, ExprTable):
            for item in value.items:
                self._check_literals_in(item)
        elif isinstance(value, ExprBinop):
            self._check_literals_in(value.left)
            self._check_literals_in(value.right)

    def _check_number_literal(self, e: ExprNumber, negated: bool = False) -> None:
        """Un entier est un registre de 32 bits : un littéral hors de
        -2147483648..2147483647 ne tient pas, et gcc le tronquait sans erreur.
        Un littéral à virgule est tronqué vers zéro : documenté, mais un `1.5`
        qui devient `1` sans un mot surprend, d'où l'avertissement."""
        value = -e.value if negated else e.value
        if not self._INT_MIN <= value <= self._INT_MAX:
            self.errors.append(CheckError(
                "error",
                f"the number {value} does not fit in an integer: the engine's integers have "
                f"32 bits, from -2147483648 to 2147483647."))
        if e.written is not None:
            shown = -e.written if negated else e.written
            self.errors.append(CheckError(
                "warning",
                f"{shown:g} is truncated to {int(shown)}: the engine is integer-only, there is "
                f"no decimal part. For a fraction, scale up (a speed in sub-pixels: 256 = 1 "
                f"pixel per frame) or divide at the end."))

    def _check_zero_divisor(self, e: ExprBinop) -> None:
        """`x / 0` et `x % 0` écrits en clair. Sur GBA la division n'a pas
        d'instruction : c'est une fonction de la bibliothèque du compilateur, qui
        ne s'arrête pas sur un diviseur nul mais rend une valeur sans sens : le
        plus grand entier pour un dividende positif, le plus petit pour un
        négatif. Le jeu continue donc avec un nombre faux, sans le dire. Un
        diviseur CALCULÉ ne peut pas être jugé ici."""
        if e.op not in ("/", "%"):
            return
        divisor = e.right
        if isinstance(divisor, ExprNumber) and divisor.value == 0:
            op = "division" if e.op == "/" else "modulo"
            self.errors.append(CheckError(
                "error",
                f"{op} by zero: the result has no meaning (the console does not stop, it "
                f"returns the largest or smallest integer). Check the divisor before dividing."))

    def _check_shift_count(self, e: ExprBinop) -> None:
        """Un entier est un registre de 32 bits : un compte de décalage littéral
        hors de 0..31 ne décale rien d'utile (le runtime rend 0)."""
        if e.op not in ("<<", ">>"):
            return
        count = e.right
        if isinstance(count, ExprUnop) and count.op == "-" and isinstance(count.operand, ExprNumber):
            value = -count.operand.value
        elif isinstance(count, ExprNumber):
            value = count.value
        else:
            return
        if not 0 <= value <= 31:
            self.errors.append(CheckError(
                "error",
                f"a shift by {int(value)} bits: an integer has 32 bits, so the count must "
                f"be between 0 and 31 (anything else gives 0)."))

    def _check_enum_label(self, name: str, label: str) -> None:
        """L'étiquette d'un export `enum` doit être l'une de ses `values`."""
        self._check_label(name, self._enum_exports[name], label)

    def _check_label(self, shown: str, valides: list, label: str) -> None:
        if label not in valides:
            self.errors.append(CheckError(
                "error",
                f"`{shown}` has no label \"{label}\". Its labels are: {', '.join(valides)}."))

    def _check_export_enum_compare(self, e: ExprBinop) -> bool:
        """`team == "RED"` : un export `enum` se compare par son ÉTIQUETTE, que
        le codegen remplace par son index. Rend True quand le nœud est jugé ici."""
        if e.op not in ("==", "!="):
            return False
        for side, other in ((e.left, e.right), (e.right, e.left)):
            if (isinstance(side, ExprName) and side.name in self._enum_exports
                    and isinstance(other, ExprString)):
                self._check_enum_label(side.name, other.value)
                return True
            found = self._export_of(side)
            if found is not None and isinstance(other, ExprString):
                if found[2].get("type") == "enum":
                    self._check_label(f"{found[0]}.{found[1]}", found[2].get("values") or [],
                                      other.value)
                    return True
                if found[2].get("type") in EXPORT_NAMED:
                    self._check_spawn_ref_name(found[2]["type"], other.value)
                    return True
        return False

    def _check_prop_read(self, prop):
        """Contrôles portant sur la LECTURE d'une propriété. Le CHAMP qui suit
        (`self.position.x`) est validé par l'accès vec de `_check_expr`."""
        _, p = prop
        if (p.lua_name.startswith(f"{REF_ACTOR}.")
                and p.lua_name.split(".")[1] in
                ("sprite_rotation", "sprite_scale", "sprite_offset",
                 "sprite_pivot")
                and not self.ctx.affine_transform):
            self.errors.append(CheckError(
                "warning",
                f"{p.lua_name}: this actor's sprite does not have \"Affine transform\" ticked : "
                "no affine matrix slot is reserved at build. The value can be written"
                " and read back, but nothing shows it on screen."))

    # Fonctions

    def _check_function(self, fn: LuaFunction, check_event_names: bool = True):
        # Les fonctions de behavior ne sont pas des gestionnaires d'événements.
        seq = sequence_name(fn.name)
        signal = signal_name(fn.name)
        is_frame_event = fn.name in (self.ctx.frame_event_names or ())
        is_helper = fn.name in self._helpers
        admitted = self._admitted_events()
        if check_event_names and fn.name in REMOVED_EVENTS:
            # Les anciens événements de bouton reçoivent un diagnostic de migration.
            self.errors.append(CheckError("error", REMOVED_EVENTS[fn.name]))
        elif (check_event_names and fn.name in ALL_KNOWN_EVENTS and fn.name not in admitted
                and self.ctx.owner_kind):
            # Un événement non pris en charge par ce propriétaire ne serait jamais appelé.
            self.errors.append(CheckError(
                "error",
                f"Event '{fn.name}' is not available for a "
                f"{_OWNER_LABELS.get(self.ctx.owner_kind, self.ctx.owner_kind)} script: the events allowed here are {', '.join(admitted)}."))
        elif check_event_names and not is_helper and seq is None and signal is None and fn.name not in admitted and not is_frame_event:
            # Un nom inconnu produit du code mort ou une erreur C. Les événements d'animation sont admis.
            self.errors.append(CheckError(
                "error",
                f"Unknown function '{fn.name}': a top-level function is an event handler "
                f"({', '.join(admitted[:5])}…), a sequence ({SEQUENCE_PREFIX}<name>), or an EventCall named by a frame of "
                "this actor's sprite. For shared code, use a static library: a script whose first line is "
                "`-- @module` or `-- @behavior`, imported with require(\"Name\").",
            ))
        if seq is not None:
            self._check_sequence_waits(fn, seq)
        if is_helper:
            self._check_helper_returns(fn)
        is_event = fn.name in ALL_KNOWN_EVENTS or seq is not None or signal is not None or is_frame_event
        self._check_control_flow(fn.body, in_loop=False, returns_nothing=is_event and not is_helper)
        if check_event_names and fn.name in EVENT_REGISTRY:
            self._check_event_params(fn)
        if signal is not None:
            if not re.fullmatch(r"[a-z][a-z0-9_]*", signal):
                self.errors.append(CheckError(
                    "error", f"`{fn.name}`: a signal name uses lowercase letters, digits and underscores."))
            extra = fn.params[2:]
            if extra:
                self.errors.append(CheckError(
                    "error", f"{fn.name}(): a signal provides at most `emitter` and `value`, not {', '.join(extra)}."))
            if fn.params[:2] not in ([], ["emitter"], ["emitter", "value"]):
                self.errors.append(CheckError(
                    "error", f"{fn.name}(): signal parameters are `emitter, value` in that order."))
            for name, typ in (("emitter", REF_ACTOR),):
                if name in fn.params:
                    self._ref_types[name] = typ
        # Les attentes sont autorisées uniquement au premier niveau d'une séquence.
        previous, self._current_function = self._current_function, fn.name
        # Les paramètres d'événement de contact sont des références de boîte.
        box_params = ([n for n, _ in BOX_PARAMS if n in fn.params]
                      if fn.name in COLLISION_EVENTS else [])
        for name in box_params:
            self._ref_types[name] = REF_COLLISION_SHAPE
        # Le paramètre `area` d'un événement d'Area est une référence d'Area.
        if fn.name in AREA_EVENTS and AREA_PARAM in fn.params:
            box_params.append(AREA_PARAM)
            self._ref_types[AREA_PARAM] = REF_AREA
        self._check_block(fn.body, seq_top=seq is not None)
        for name in box_params:
            self._ref_types.pop(name, None)
        if signal is not None and "emitter" in fn.params:
            self._ref_types.pop("emitter", None)
        self._current_function = previous

    def _check_control_flow(self, stmts: list, in_loop: bool, returns_nothing: bool) -> None:
        """`break` et `return v` ne valent que là où le C les accepte. Hors d'une
        boucle, `break` n'est pas du C ; et un handler est une fonction `void` :
        `return 5` y échoue au `make`, sur la ligne générée."""
        for st in stmts:
            if isinstance(st, StmtBreak) and not in_loop:
                self.errors.append(CheckError(
                    "error",
                    "`break` is only valid inside a loop (`while` or `for`). To leave the "
                    "handler, write `return`.", st.line))
            elif isinstance(st, StmtReturn) and st.values and returns_nothing:
                self.errors.append(CheckError(
                    "error",
                    "an event handler returns nothing to the engine: `return` alone leaves it. "
                    "A value is returned by a private function (`function f() … end`).", st.line))
            elif isinstance(st, StmtIf):
                self._check_control_flow(st.then, in_loop, returns_nothing)
                for _, body in st.elseifs:
                    self._check_control_flow(body, in_loop, returns_nothing)
                self._check_control_flow(st.else_, in_loop, returns_nothing)
            elif isinstance(st, (StmtWhile, StmtForNum)):
                self._check_control_flow(st.body, True, returns_nothing)

    def _check_event_params(self, fn: LuaFunction) -> None:
        """Les paramètres d'un handler sont ceux que le moteur lui passe, sous
        leur nom : `on_update(dt)` ne recevrait rien, et `dt` n'existerait pas
        dans le C. On peut en déclarer MOINS que le moteur n'en offre."""
        offered = [p["name"] for p in EVENT_REGISTRY[fn.name]["params"]]
        extra = [p for p in fn.params if p not in offered and p != "self"]
        if extra:
            have = ", ".join(offered) if offered else "none"
            self.errors.append(CheckError(
                "error",
                f"{fn.name}({', '.join(fn.params)}): the engine does not pass "
                f"{', '.join('`' + e + '`' for e in extra)}. This event provides: {have}."))

    def _check_condition(self, cond) -> None:
        """Un vecteur ou un rectangle n'est pas une condition : en C c'est une
        struct, que `if` refuse. On teste une composante (`v.x ~= 0`)."""
        kind = infer_vec_type(cond, self._vec_types, self._ref_types, self._kinds)
        if kind is not None:
            self.errors.append(CheckError(
                "error",
                f"a {kind} is not a condition. Test one of its fields "
                f"({', '.join(VEC_FIELDS[kind])}), for example `v.x ~= 0`."))

    def _check_unary_operand(self, e: ExprUnop) -> None:
        kind = infer_vec_type(e.operand, self._vec_types, self._ref_types, self._kinds)
        if kind is None:
            return
        if e.op == "not":
            self._check_condition(e.operand)
        elif e.op == "-":
            self.errors.append(CheckError(
                "error",
                f"a {kind} cannot be negated with `-`. Multiply it by -1: `v * -1`."))
        else:
            self.errors.append(CheckError(
                "error", f"'~' is not defined on a {kind} : it only works on integers."))

    def _collect_top_level_kinds(self, script: LuaScript) -> None:
        """Le type (entier / composite) des variables du script déclarées au
        premier niveau. Seules celles-ci sont jugées à l'affectation : un nom de
        `local` de handler peut être réutilisé d'un handler à l'autre avec un autre
        type, et on ne conclurait rien de sûr."""
        self._top_scalars: set[str] = set()
        self._top_composites: dict[str, str] = {}
        for loc in script.locals:
            if is_actor_call(loc.value):
                self.errors.append(CheckError("error", _ACTOR_TOP_INIT.format(name=loc.name)))
            if array_dims(loc.value):
                continue
            if loc.export_type in VEC_CONSTRUCTORS:
                kind = loc.export_type
            elif loc.value is not None:
                kind = infer_vec_type(loc.value, {}, self._ref_types, self._kinds)
            else:
                kind = None
            if kind is not None:
                self._top_composites[loc.name] = kind
            elif infer_ref_type(loc.value, self._kinds, self._ref_types) is None:
                self._top_scalars.add(loc.name)

    def _check_actor_stored(self, target, value) -> None:
        """`list[i] = actor:get(...)` : un élément de tableau est un entier sans type d'acteur.
        Une variable de tête (`last = actor:spawn(...)`) en tient une, elle, par une référence
        (cf. `held_actor_refs`) ; un tableau n'en a pas encore la forme."""
        if not (is_actor_call(value) and isinstance(target, ExprIndexAt)):
            return
        name = chain_label(target.obj) if not isinstance(target.obj, ExprName) else target.obj.name
        self.errors.append(CheckError("error", _ACTOR_STORED.format(name=name)))

    def _check_assign_kinds(self, target, value) -> None:
        """Un composite dans un entier (`count = v`), un entier dans un composite
        (`v = 5`), un tableau comme valeur (`n = t`) ou comme cible (`t = 5`) :
        le C refuse chacun, mais sur la ligne générée. Seules les variables de
        premier niveau et les tableaux sont jugés (cf. `_collect_top_level_kinds`)."""
        if (isinstance(value, ExprName) and value.name in self._arrays
                and self._arrays.get(value.name) is not None):
            self.errors.append(CheckError(
                "error",
                f"`{value.name}` is an array: an array is not a value. Read or write an "
                f"element : {value.name}[i]."))
            return
        # Une grille nue, comme valeur ou comme cible, est refusée par la branche
        # `ExprName` de `_check_expr`, un seul endroit pour un seul message.
        # `g.cols = …` : les dimensions d'une grille sont connues au build, en
        # lecture seule ; la cible émise serait un littéral, pas une case.
        if (isinstance(target, ExprIndex) and isinstance(target.obj, ExprName)
                and target.obj.name in self._grids):
            self.errors.append(CheckError(
                "error",
                f"`{target.obj.name}.{target.field}` is read-only: a grid's size is fixed at"
                f" build. To change a cell, write {target.obj.name}[x][y] = value."))
            return
        if not isinstance(target, ExprName):
            return
        name = target.name
        if self._arrays.get(name) is not None:
            self.errors.append(CheckError(
                "error",
                f"`{name}` is an array: assign its elements : {name}[i] = value."))
            return
        got = infer_vec_type(value, self._vec_types, self._ref_types, self._kinds)
        if name in self._top_composites:
            # Un membre droit que l'inférence ne sait pas typer n'est pas jugé :
            # seul un littéral est sûrement un entier.
            sure_scalar = isinstance(value, (ExprNumber, ExprBool, ExprNil))
            if (got is not None and got != self._top_composites[name]) or (got is None and sure_scalar):
                what = "an integer" if got is None else f"a {got}"
                self.errors.append(CheckError(
                    "error",
                    f"`{name}` holds a {self._top_composites[name]}: it cannot receive {what}."))
        elif name in self._top_scalars and got is not None:
            self.errors.append(CheckError(
                "error",
                f"`{name}` holds an integer: it cannot receive a {got}. Assign one of its "
                f"fields ({', '.join(VEC_FIELDS[got])}), or declare a variable for the {got}."))

    def _check_helper_returns(self, fn: LuaFunction):
        """Les helpers ont un ABI C volontairement réduit : retour scalaire.

        Sans ce garde-fou, `return vec2(...)` deviendrait un `return Vec2` dans
        une fonction C qui rend un int, et gcc nommerait une ligne générée.
        """
        def walk(stmts):
            for stmt in stmts:
                if isinstance(stmt, StmtReturn):
                    if len(stmt.values) > 1:
                        self.errors.append(CheckError(
                            "error", f"{fn.name}(): a private function returns at most one "
                                     "integer value."))
                    elif stmt.values:
                        value = stmt.values[0]
                        vector = infer_vec_type(value, self._vec_types, self._ref_types, self._kinds)
                        ref = infer_ref_type(value, self._kinds, self._ref_types)
                        array = isinstance(value, ExprName) and value.name in self._arrays
                        if vector or ref or array or isinstance(value, (ExprString, ExprTable)):
                            self.errors.append(CheckError(
                                "error", f"{fn.name}(): a private function only returns an "
                                         "integer or a boolean."))
                elif isinstance(stmt, StmtIf):
                    walk(stmt.then)
                    for _cond, body in stmt.elseifs: walk(body)
                    walk(stmt.else_)
                elif isinstance(stmt, (StmtWhile, StmtForNum)):
                    walk(stmt.body)
        walk(fn.body)

    # Séquences

    def _check_sequence_waits(self, fn: LuaFunction, seq: str):
        """Ce qui rend une attente invalide, dit sur sa ligne.

        Deux contrôles, et ils ne portent pas sur la même chose : la FORME de
        l'appel (un argument, du bon genre), et la question de fond : cette
        condition peut-elle seulement devenir vraie un jour ?"""
        # Les attentes des boucles bornées sont validées comme celles du premier niveau.
        def _waits(stmts, declared=None):
            declared = dict(declared or {})
            for st in stmts:
                if isinstance(st, StmtLocalAssign):
                    declared[st.name] = st.value
                if wait_call(st) is not None:
                    yield st, declared.copy()
                elif isinstance(st, StmtForNum):
                    yield from _waits(st.body, declared)

        for stmt, declared in _waits(fn.body):
            w = wait_call(stmt)
            if w is None:
                continue
            kind, arg = w
            n_args = len(stmt.call.args)
            if kind != WAIT_SIGNAL_FN and n_args != 1:
                self.errors.append(CheckError(
                    "error",
                    f"{kind}() expects exactly one argument, {n_args} given : a duration in "
                    f"frames for {WAIT_FN}, a condition for {WAIT_UNTIL_FN}."))
                continue
            if kind == WAIT_FN:
                if not isinstance(arg, ExprNumber) or arg.value < 0:
                    self.errors.append(CheckError(
                        "error",
                        f"{WAIT_FN}(): a duration in frames, written as a plain positive "
                        f"number : {WAIT_FN}(30). To wait on something other than a "
                        f"duration, use {WAIT_UNTIL_FN}(condition)."))
            elif kind == WAIT_SIGNAL_FN:
                if not 1 <= n_args <= 3:
                    self.errors.append(CheckError("error", "wait_signal() expects a name, then optional value and emitter variables."))
                if not isinstance(arg, ExprString) or not re.fullmatch(r"[a-z][a-z0-9_]*", arg.value):
                    self.errors.append(CheckError("error", "wait_signal() expects a literal signal name in snake_case."))
                for index, target in enumerate(stmt.call.args[1:]):
                    if not isinstance(target, ExprName) or target.name not in declared:
                        self.errors.append(CheckError("error", "wait_signal() outputs must be local variables declared earlier in this sequence."))
                    elif (index == 0 and declared[target.name] is not None
                          and not isinstance(declared[target.name], ExprNumber)):
                        self.errors.append(CheckError("error", "wait_signal() value output must be an integer local (for example `local value = 0`)."))
                    elif index == 1 and declared[target.name] is not None and not isinstance(declared[target.name], ExprNil):
                        self.errors.append(CheckError("error", "wait_signal() emitter output must be an actor local initialized to nil."))
                if (n_args == 3 and isinstance(stmt.call.args[1], ExprName)
                        and isinstance(stmt.call.args[2], ExprName)
                        and stmt.call.args[1].name == stmt.call.args[2].name):
                    self.errors.append(CheckError("error", "wait_signal() value and emitter need distinct variables."))
            elif self._condition_is_frozen(arg):
                self.errors.append(CheckError(
                    "error",
                    f"{WAIT_UNTIL_FN}() in '{fn.name}': this condition cannot change : it only reads "
                    "values that no line of the script assigns. The sequence would "
                    "stop there for good, without any sign in game."))

    def _condition_is_frozen(self, e) -> bool:
        """La valeur de cette expression est-elle gravée pour toute la partie ?

        Vrai seulement quand on en est SÛR : littéraux, et noms de variables
        qu'aucune ligne du script n'assigne. Tout le reste : un appel d'API, un
        global, une propriété, une indexation : rend faux, parce qu'on ne sait
        pas ce que ça vaudra à la frame suivante. Le contrôle ferme la faute
        bête sans jamais accuser à tort."""
        if isinstance(e, (ExprNumber, ExprBool, ExprNil, ExprString)):
            return True
        if isinstance(e, ExprName):
            return e.name not in self._assigned
        if isinstance(e, ExprUnop):
            return self._condition_is_frozen(e.operand)
        if isinstance(e, ExprBinop):
            return (self._condition_is_frozen(e.left)
                    and self._condition_is_frozen(e.right))
        return False

    # Instructions

    def _check_block(self, stmts: list, seq_top: bool = False):
        self._check_duplicate_locals(stmts)
        for s in stmts:
            self._check_stmt(s, seq_top)

    def _check_duplicate_locals(self, stmts: list) -> None:
        """Deux `local` de même nom dans le MÊME bloc.

        En Lua le second masque le premier, et les deux coexistent. Le C émis
        n'a qu'une portée par bloc : il redéclarait le nom, et gcc répondait
        « redefinition of 'x' » sur la ligne générée. Un bloc imbriqué, lui,
        ouvre bien une portée et reste permis."""
        seen: dict[str, int] = {}
        for s in stmts:
            if not isinstance(s, StmtLocalAssign):
                continue
            first = seen.get(s.name)
            if first is not None:
                self.errors.append(CheckError(
                    "error",
                    f"'{s.name}' is already declared in this block (line {first}): the generated "
                    "C has one scope per block and cannot declare the name twice. Drop this "
                    f"`local` to assign the existing variable ({s.name} = ...), or give it another "
                    "name. A nested block opens a scope of its own, and may declare it again.",
                    line=getattr(s, "line", 0) or 0))
            else:
                seen[s.name] = getattr(s, "line", 0) or 0

    def _check_stmt(self, s, seq_top: bool = False):
        enclosing = self._stmt_line
        self._stmt_line = getattr(s, "line", 0) or enclosing
        try:
            self._check_stmt_line_known(s, seq_top)
        finally:
            self._stmt_line = enclosing

    def _check_stmt_line_known(self, s, seq_top: bool = False):
        if isinstance(s, StmtCall):
            # Une attente interrompt la séquence et n'est valide qu'au premier niveau.
            if wait_call(s) is not None:
                if not seq_top:
                    self._refuse_misplaced_wait(s)
                    return
                # L'attente elle-même n'est pas un appel (elle coupe la séquence,
                # elle n'appelle rien), mais son ARGUMENT est une expression
                # ordinaire. Sans ce passage, une faute écrite dans la condition
                # d'un `wait_until` (`self.frame(1)` : une propriété appelée comme
                # une fonction) traversait le checker, le codegen la recopiait, et
                # seul gcc la refusait, en parlant du C au lieu du script.
                for arg in s.call.args:
                    self._check_expr(arg)
                    self._check_condition(arg)
                if wait_call(s)[0] == WAIT_SIGNAL_FN and len(s.call.args) > 2 and isinstance(s.call.args[2], ExprName):
                    self._ref_types[s.call.args[2].name] = REF_ACTOR
                return
            # Un appel isolé valide aussi ses arguments et son récepteur.
            self._mark_spawn_stmt(s.call)
            self._check_expr(s.call)
        elif isinstance(s, StmtLocalAssign):
            if self._is_require_call(s.value) and self._current_function:
                self.errors.append(CheckError(
                    "error", "require() is resolved at build: declare its alias at the top level of the script, not inside a function."))
                return
            self._check_static_require(s.value)
            self._check_array_decl(s.name, s.value)
            self._check_grid_decl(s.name, s.value)
            self._mark_spawn_stmt(s.value)
            self._check_expr(s.value)
        elif isinstance(s, StmtAssign):
            self._check_data_write(s.target)
            self._check_prop_write(s.target, s.value)
            self._check_assign_kinds(s.target, s.value)
            self._check_actor_stored(s.target, s.value)
            self._check_export_write(s.target, s.value)
            self._check_const_write(s.target)
            self._check_global_write_value(s.target, s.value)
            if isinstance(s.target, ExprName):
                self._check_bare_name(s.target.name, ecrit=True)
                if s.target.name in self._export_actors:
                    self.errors.append(CheckError(
                        "error", f"{s.target.name} is an actor_ref export: it designates an actor placed in the "
                                 "scene, chosen in the inspector of each instance. The script reads it but does "
                                 "not reassign it; a local holds another actor."))
                if s.target.name in self._enum_exports and isinstance(s.value, ExprString):
                    self._check_enum_label(s.target.name, s.value.value)
            self._check_expr(s.target)     # `t[i] = v` : la CIBLE aussi s'indexe
            self._check_expr(s.value)
        elif isinstance(s, StmtIf):
            self._check_expr(s.cond)
            self._check_condition(s.cond)
            self._check_block(s.then)
            for cond, b in s.elseifs:
                self._check_condition(cond)
                self._check_block(b)
            self._check_block(s.else_)
        elif isinstance(s, StmtWhile):
            self._check_expr(s.cond)
            self._check_condition(s.cond)
            self._check_block(s.body)
        elif isinstance(s, StmtForNum):
            self._check_for_step(s)
            self._check_expr(s.start)
            self._check_expr(s.stop)
            # Les attentes sont permises dans une boucle bornée, mais pas dans `if` ou `while`.
            self._check_block(s.body, seq_top)
        elif isinstance(s, StmtUnsupported):
            # Une fonction atteint cette branche uniquement si elle est imbriquée.
            refusal = (lua_subset.NESTED_FUNCTION if s.node == "Function"
                       else lua_subset.MULTI_ASSIGN if s.node == "MultiAssign"
                       else lua_subset.refusal_for_node(s.node))
            self._refuse(refusal, s.node, s.line)

    def _refuse_misplaced_wait(self, s):
        """Une attente ailleurs qu'au premier niveau d'une séquence.

        Un seul message pour les deux fautes, parce que la réponse est la même
        des deux côtés : hors d'une séquence il n'y a rien à découper ; dans un
        `if` ou une boucle, il y aurait quelque chose à découper mais le
        `switch` émis ne saurait pas où reprendre. C'est la limite assumée du
        découpage en ligne droite, et le message nomme les deux issues."""
        kind, _arg = wait_call(s)
        self.errors.append(CheckError(
            "error",
            f"{kind}() is written in a sequence ({SEQUENCE_PREFIX}<name>), at the top level or in a "
            "BOUNDED loop (`for i = 1, n`): not in an `if`, not in a `while`, not in"
            " another handler. A bounded loop can be split because the number of "
            "turns is known in advance; an `if` would require remembering where to "
            "resume. To wait on a condition, put the condition INSIDE the wait "
            f"({WAIT_UNTIL_FN}), or declare a second sequence and start it from the `if`.",
            code=MISPLACED_WAIT))

    def _check_for_step(self, s: StmtForNum):
        """Le SENS de la comparaison est décidé au build (`i <= stop` ou
        `i >= stop`), donc le pas doit être écrit en clair. Un pas calculé
        obligerait à tester son signe à chaque tour de boucle, dans un moteur
        qui ne teste rien ailleurs."""
        if s.step is not None and self._literal_int(s.step) is None:
            self.errors.append(CheckError(
                "error",
                "for … do: the step must be a plain number: it says whether the loop"
                " goes up or down, and that is decided at compile time."))
        elif s.step is not None and self._literal_int(s.step) == 0:
            self.errors.append(CheckError(
                "error",
                "for … do: a step of 0 never moves the counter: the loop would never end "
                "and the game would freeze."))

    def _refuse(self, refusal, node: str, line: int):
        """Dit un refus du sous-ensemble, situé sur sa ligne.

        `refusal` vaut None quand `lua_subset` ne classe pas ce nœud : ce que
        `validator._check_lua_subset` rend impossible au build. Le message de
        secours nomme quand même le nœud : mieux vaut un mot brut que le silence
        d'avant, qui faisait disparaître le code."""
        if refusal is None:
            message = ((f"\"{node}\" is not translated by this compiler (node not classified"
                        " in lua_subset.py)."))
        else:
            message = refusal.message
        self.errors.append(CheckError("error", message, line))

    def _check_expr(self, e):
        """Descend dans TOUTE l'expression. Le parcours s'arrêtait aux appels
        posés seuls : ni les opérandes d'un calcul, ni les arguments d'un appel
        n'étaient visités, si bien qu'un appel imbriqué échappait à la
        validation. Une erreur de bornes ne peut pas se permettre le même
        angle mort : `t[9] + 1` doit se voir."""
        if e is None:
            return
        if isinstance(e, ExprUnsupported):
            self._refuse(lua_subset.refusal_for_node(e.node), e.node, e.line)
        elif isinstance(e, ExprNumber):
            self._check_number_literal(e)
        elif isinstance(e, ExprIndexAt):
            self._array_chain(e)
            cur = e
            while isinstance(cur, ExprIndexAt):
                self._check_expr(cur.index)
                cur = cur.obj
            # Les accès indexés aux globales sont validés en une seule fois.
            is_global_index = (isinstance(e.obj, ExprIndex)
                               and isinstance(e.obj.obj, ExprName)
                               and e.obj.obj.name == "global")
            if is_global_index:
                self._check_global_indexed(e.obj.field, e.index)
            # La base est déjà validée pour éviter les diagnostics dupliqués.
            if (not is_global_index and not isinstance(cur, ExprName)
                    and data_table_ref(cur) is None):
                self._check_expr(cur)
        elif isinstance(e, (ExprInvoke, ExprCall)):
            self._check_call_expr(e)
            for a in e.args:
                self._check_expr(a)
            # Un récepteur composé doit aussi être validé.
            if isinstance(e, ExprInvoke) and not isinstance(e.obj, ExprName):
                self._check_expr(e.obj)
        elif isinstance(e, ExprBinop):
            self._check_expr(e.left)
            self._check_expr(e.right)
            if not (self._check_prop_enum_compare(e) or self._check_export_enum_compare(e)):
                self._check_vec_binop(e)
                self._check_string_operand(e)
            self._check_shift_count(e)
            self._check_zero_divisor(e)
        elif isinstance(e, ExprUnop):
            if e.op == "#":
                self._check_length(e.operand)
            elif e.op in ("not", "-", "~"):
                self._check_unary_operand(e)
            if e.op == "-" and isinstance(e.operand, ExprNumber):
                self._check_number_literal(e.operand, negated=True)
            else:
                self._check_expr(e.operand)
        elif isinstance(e, ExprTable):
            for v in e.items:
                self._check_expr(v)
        elif isinstance(e, ExprName):
            if self._is_bare_constructor(e):
                self.errors.append(CheckError(
                    "error",
                    f"`{e.name}` is a constructor, not a value : write "
                    f"{e.name}({', '.join(VEC_FIELDS[e.name])})."
                    if e.name in VEC_CONSTRUCTORS else
                    f"`{e.name}` is a function, not a value : write {e.name}(a, b)."))
            elif e.name in self._grids and id(e) not in self._grid_ref_ok:
                # Une grille isolée n'arrive ici qu'en position de VALEUR : le
                # récepteur d'un accès (`g[x][y]`, `g:at`, `g.cols`) ne redescend
                # pas sur son nom nu, et une grille passée en RÉFÉRENCE à `flood`
                # est marquée. Partout ailleurs, une grille n'est pas une valeur.
                self.errors.append(CheckError(
                    "error",
                    f"`{e.name}` is a grid: a grid is not a value. Read a cell with "
                    f"{e.name}[x][y] or {e.name}:value_at(x, y)."))
            else:
                # Un nom nu doit être une variable connue ou un espace de noms.
                self._check_bare_name(e.name, ecrit=False)
        elif isinstance(e, ExprIndex):
            # `g.cols` / `g.rows` d'une grille RAM : jugé ici, avant les
            # propriétés d'acteur, qui ne connaissent pas ce récepteur.
            if isinstance(e.obj, ExprName) and e.obj.name in self._grids:
                self._check_ram_grid_field(e.obj.name, e.field)
                return
            # Les accès aux tables et à leurs colonnes sont résolus ici.
            # Un accès aux données est dit une fois, sur le nœud complet : on ne
            # redescend pas dans `data.table` ou `data.grid`, qui n'ont rien à
            # ajouter et dont la nature seule serait rapportée comme une faute.
            table = data_table_ref(e)
            if table is not None:
                self._check_data_table(table)
                return
            if data_legacy_ref(e) is not None:
                self._check_data_legacy(data_legacy_ref(e))
                return
            if data_grid_ref(e) is not None:
                if id(e) not in self._grids_lues:
                    self._check_data_grid(data_grid_ref(e))
                return
            if data_kind_alone(e) is not None:
                self._check_data_kind_alone(data_kind_alone(e))
                return
            if isinstance(e.obj, ExprName) and e.obj.name == "global":
                self._check_global_scalar(e.field)
            elif isinstance(e.obj, ExprName) and e.obj.name == "const":
                self._check_const_scalar(e.field)
            elif (isinstance(e.obj, ExprName) and e.obj.name == "self"
                  and self.ctx.child_names is not None
                  and resolve_prop(e, self._ref_types, self._kinds) is None
                  and e.field in self.ctx.child_names):
                pass          # `self.bras` : un enfant de cet acteur (v0.23)
            elif isinstance(e.obj, ExprIndexAt):
                owner = data_table_ref(e.obj.obj)
                if owner is not None:
                    self._check_data_column(owner, e.field)
            elif resolve_prop(e, self._ref_types, self._kinds) is None and self._child_of(e) is not None:
                pass          # `boss.Canon` : une partie de l'instance que `boss` tient (le prefab est connu au build)
            else:
                prop = resolve_prop(e, self._ref_types, self._kinds)
                if prop is not None:
                    # Un accès de propriété ; le champ suivant est validé plus haut.
                    self._check_prop_read(prop)
                elif (isinstance(e.obj, ExprIndex) and e.obj.field == "collision_shape"
                      and isinstance(e.obj.obj, ExprName)):
                    # Un acteur peut avoir plusieurs boîtes de collision.
                    self.errors.append(CheckError(
                        "error",
                        f"{e.obj.obj.name}.collision_shape is not a field. Use the box the contact "
                        "handler gives you (`other_box.tag`), or `self:collision_shape(\"tag\")`."))
                elif (e.field == "tag" and isinstance(e.obj, ExprName)
                      and e.obj.name not in self._ref_types and e.obj.name not in API_MODULES):
                    # `tag` est désormais une propriété des boîtes de collision.
                    self.errors.append(CheckError(
                        "error",
                        f"{e.obj.name}.tag: the identity of an actor is now `{e.obj.name}.name`. "
                        "`tag` is reserved for collision shapes (`other_box.tag`)."))
                elif (e.field in REMOVED_ACTOR_PROPS
                      and (self._ref_types.get(e.obj.name) or
                           (REF_ACTOR if e.obj.name in ("self", "other", "who") else None)
                           if isinstance(e.obj, ExprName)
                           else infer_ref_type(e.obj, self._kinds, self._ref_types)) == REF_ACTOR):
                    self.errors.append(CheckError(
                        "error", f"{chain_label(e)}: {REMOVED_ACTOR_PROPS[e.field]}"))
                elif ((isinstance(e.obj, ExprName)
                       and e.obj.name in self._ref_types)
                      or (isinstance(e.obj, (ExprCall, ExprInvoke, ExprIndex))
                          and infer_ref_type(e.obj, self._kinds, self._ref_types) is not None)):

                    # Une référence nommée ou composée peut avoir un champ inconnu.
                    if isinstance(e.obj, ExprName):
                        ref, shown = self._ref_types[e.obj.name], e.obj.name
                    else:
                        ref, shown = infer_ref_type(e.obj, self._kinds, self._ref_types), chain_label(e.obj)
                    if self._check_export_field(e):
                        pass
                    elif not self._unknown_element(e.obj):
                        self._unknown_ref_field(shown, ref, e.field)
                elif (isinstance(e.obj, ExprName) and e.obj.name not in self._local_names
                      and e.obj.name in API_MODULES and e.field not in module_members(e.obj.name)
                      and module_members(e.obj.name)):
                    # Un champ de module inconnu produirait un accès C invalide.
                    mod = e.obj.name
                    hint = ((" An actor's position is read on the actor: "
                             f"`self.{e.field}`, or on a variable that holds it (`local a = "
                             "actor:get(\"Name\")`).")
                            if mod == REF_ACTOR and e.field in _ACTOR_FIELD_NAMES else "")
                    self.errors.append(CheckError(
                        "error",
                        f"{mod}.{e.field}: the module `{mod}` has no member \"{e.field}\" (it offers: "
                        f"{self._module_offer(mod)}).{hint}"))
                elif (isinstance(e.obj, ExprName) and e.obj.name == "self"
                      and self.ctx.child_names is not None):
                    # Signale un enfant inconnu avant la génération C.
                    offre = ", ".join(self.ctx.child_names) or "none"
                    self.errors.append(CheckError(
                        "error",
                        f"self.{e.field}: neither an actor property nor a child of it. "
                        f"Available children: {offre}."))
                else:
                    vt = infer_vec_type(e.obj, self._vec_types, self._ref_types, self._kinds)
                    if vt is not None and e.field not in VEC_FIELDS[vt]:
                        label = e.obj.name if isinstance(e.obj, ExprName) else f"({vt})"
                        self.errors.append(CheckError(
                            "error",
                            f"{label}.{e.field}: {vt} has no field '{e.field}' (only "
                            f"{', '.join(VEC_FIELDS[vt])})."))
            self._check_expr(e.obj)

    def _check_vec_binop(self, e: ExprBinop):
        """Deux vecteurs se combinent composante par composante, s'ils sont du MÊME
        type vec2/vec3 ; un vecteur et un entier aussi, l'entier valant alors le
        vecteur dont toutes les composantes sont cet entier. `dot(a, b)` est la
        fonction qui rend un entier. Tout le reste (comparer, mélanger vec2 et vec3…)
        n'a pas de sens ici : vec2/vec3 ne portent que + - * /. Un rect, lui,
        n'est jamais un opérande de calcul."""
        lt = infer_vec_type(e.left, self._vec_types, self._ref_types, self._kinds)
        rt = infer_vec_type(e.right, self._vec_types, self._ref_types, self._kinds)
        if lt is None and rt is None:
            return
        # `None` désigne un scalaire. Seuls les composites non arithmétiques sont refusés ici.
        bad = next((t for t in (lt, rt) if t is not None and t not in ARITH_TYPES), None)
        if bad is not None:
            self.errors.append(CheckError(
                "error",
                f"a {bad} is not a number: '{e.op}' is not defined on it (only vec2/vec3 "
                "and integers can be used in arithmetic)."))
            return
        if e.op not in ("+", "-", "*", "/"):
            self.errors.append(CheckError(
                "error",
                f"'{e.op}' is not defined on a vec2/vec3 : only +, -, * and / (with "
                "an integer; + and - also with another vector) are."))
            return
        if lt and rt:
            if lt != rt:
                self.errors.append(CheckError(
                    "error", f"{lt} {e.op} {rt}: both sides must be of the same type."))

    def _check_vec_function(self, key: str, args: list):
        """`dot(a, b)` : deux vecteurs du MÊME type, vec2 ou vec3."""
        if len(args) != 2:
            self.errors.append(CheckError(
                "error", f"{key}() expects 2 vectors, {len(args)} given."))
            return
        types = [infer_vec_type(a, self._vec_types, self._ref_types, self._kinds) for a in args]
        if any(t not in ARITH_TYPES for t in types):
            self.errors.append(CheckError(
                "error", f"{key}() takes two vec2 or two vec3: an argument is not a vector."))
        elif types[0] != types[1]:
            self.errors.append(CheckError(
                "error", f"{key}({types[0]}, {types[1]}): both vectors must be of the same type."))

    def _check_length(self, operand):
        """`#x` est une constante de compilation : elle n'a de valeur que sur un
        tableau dont ce script connaît la taille, ou sur une table du projet."""
        base = operand
        while isinstance(base, ExprIndexAt):
            base = base.obj
        if isinstance(base, ExprName) and base.name in self._arrays:
            return
        if data_table_ref(base) is not None:
            return          # `#data.Objets` : validée par ailleurs
        self.errors.append(CheckError(
            "error",
            "'#' only applies to an array declared in this script or to a data table "
            ": its value is computed at build, not stored in memory."))

    # Appels

    def _check_call_expr(self, e):
        if isinstance(e, ExprInvoke):
            # Les méthodes d'acteur sont valides sur tout acteur nommé.
            if isinstance(e.obj, ExprName):
                receiver = e.obj.name
                # Une grille RAM n'a qu'`at` : on la juge ici, avant le catalogue
                # d'acteur, qui rejetterait `g:at` comme une méthode inconnue.
                if receiver in self._grids:
                    self._check_ram_grid_method(receiver, e.method, e.args)
                    return
                # Une variable de référence utilise le catalogue de son propre type.
                ref = self._ref_types.get(receiver)
                key, api = self._method_of(ref, e.method)
                shown = f"{receiver}:{e.method}"
                if api is None and ref:
                    if not self._unknown_element(e.obj):
                        self._unknown_ref_method(shown, ref, f"`{receiver}` holds")
                elif api is None:
                    # Une méthode retirée ou inconnue est une erreur, pas un avertissement.
                    removed = REMOVED_API.get(key)
                    if removed:
                        # Adapte le message du catalogue au récepteur courant.
                        if receiver != "self":
                            removed = ((f"{shown}(): {removed} The same property is accessed on "
                                        f"any named actor ({receiver}.<field>)."))
                        self.errors.append(CheckError("error", removed))
                    elif receiver in STATELESS_MODULES:
                        self.errors.append(CheckError(
                            "error",
                            f"{shown}(): `{receiver}` is a stateless library, it is called with a"
                            f" dot : {receiver}.{e.method}(…)."))
                    else:
                        self.errors.append(CheckError(
                            "error",
                            f"Unknown method: {shown}() : a \":\" can only designate an "
                            "actor method from the catalogue. Check the spelling, or "
                            "see the API: STATE is written as a property "
                            f"({receiver}.field), only an ACTION is a method.",
                        ))
                else:
                    self._check_args(key, api, e.args, receiver=receiver,
                                     library=self._library_of(e.obj))
                    if (key == f"{REF_ACTOR}:physics_body" and receiver == "self"
                            and self.ctx.has_physics_body is False):
                        self.errors.append(CheckError(
                            "error",
                            "self:physics_body(): this actor has no PhysicsBody component, so "
                            "there is no body to return (it never returns nil). Add a "
                            "PhysicsBody component to the actor."))
                    if (key == f"{REF_ACTOR}:play_sfx" and receiver == "self"
                            and not self.ctx.sfx_component_name):
                        self.errors.append(CheckError(
                            "warning",
                            "self:play_sfx(): this actor has no SoundFX component (or"
                            " its Sfx field is empty): the call will play nothing.",
                        ))
            else:
                # Le générateur ne gère que les récepteurs composés reconnus.
                ref = infer_ref_type(e.obj, self._kinds, self._ref_types)
                # Un enfant de prefab est un récepteur d'acteur valide.
                is_child = (isinstance(e.obj, ExprIndex)
                            and isinstance(e.obj.obj, ExprName)
                            and e.obj.obj.name == "self")
                if is_child:
                    _key, api = self._method_of(None, e.method)
                    if api is not None:
                        self._check_args(_key, api, e.args, receiver=f"self.{e.obj.field}",
                                         library=(self.ctx.child_sprites or {}).get(e.obj.field))
                elif data_grid_ref(e.obj) is not None:
                    gname = data_grid_ref(e.obj)
                    self._grids_lues.add(id(e.obj))
                    # Une grille RAM de la scène accepte les mêmes méthodes d'écriture
                    # qu'une grille RAM de script (fill, target, flood…), partagées par
                    # tous les scripts de la scène ; une grille peinte en ROM n'a que
                    # :at (lecture seule).
                    if self._scene_ram_grid(gname) is not None:
                        self._check_ram_grid_method(gname, e.method, e.args)
                    else:
                        self._check_grid_method(gname, e.method, e.args)
                elif ref is None and not is_actor_call(e.obj):
                    self.errors.append(CheckError(
                        "error",
                        f"{e.method}() cannot be called on this result: only a name, "
                        "`actor.get`/`actor.spawn`, a reference (`sfx.play`, "
                        "`self:collision_shape`) or `interface.get` can precede \":\". "
                        "Store it in a `local` first."))
                elif ref in (None, REF_ACTOR) and self._method_of(ref, e.method)[1] is not None:
                    # `actor:get("X"):play_anim(…)` : l'acteur visé est connu à l'exécution
                    # seulement ; ses noms d'état/d'apparence ne se jugent pas ici.
                    _key, api = self._method_of(ref, e.method)
                    self._check_args(_key, api, e.args, receiver=chain_label(e.obj),
                                     library=self._library_of(e.obj))
                elif ref and self._method_of(ref, e.method)[1] is not None:
                    # Une autre référence enchaînée (`palette:bg_bank(0):replace("Nuit")`) : ses
                    # arguments se jugent comme sur un `local` qui la tiendrait, sinon un nom
                    # inconnu n'échouerait qu'au `make`.
                    _key, api = self._method_of(ref, e.method)
                    self._check_args(_key, api, e.args, receiver=chain_label(e.obj))
                elif ref and self._method_of(ref, e.method)[1] is None:
                    shown = f"{chain_label(e.obj)}:{e.method}"
                    if not self._unknown_element(e.obj):
                        self._unknown_ref_method(shown, ref, "it returns")

        elif isinstance(e, ExprCall):
            # module:func(args), math.func(args) ou func(args)
            key = self._call_key(e.func)
            if key is None:
                return
            if e.dotted:
                self.errors.append(CheckError(
                    "error",
                    f"{key}(…): an engine module is called with \":\" : write "
                    f"{module_call_form(key)}(…). The dot remains for a STATE (`camera.bound`, "
                    "`scene.frame`) and for the `math` library."))
            if key in WAIT_FNS:
                # Une attente utilisée comme expression est invalide : elle ne renvoie rien.
                self.errors.append(CheckError(
                    "error",
                    f"{key}() returns no value: it is a wait, and is written alone on "
                    "its line, at the top level of a sequence "
                    f"({SEQUENCE_PREFIX}<name>)."))
                return
            if key in VEC_FUNCTIONS:
                self._check_vec_function(key, e.args)
                return
            if key in VEC_CONSTRUCTORS:
                # Les constructeurs vectoriels ne vérifient ici que leur nombre d'arguments.
                dims = VEC_CONSTRUCTORS[key]
                if len(e.args) != dims:
                    self.errors.append(CheckError(
                        "error",
                        f"{key}() expects {dims} numbers ({', '.join(VEC_FIELDS[key])}), "
                        f"{len(e.args)} given."))
                return
            # Les noms d'arguments sont validés dans `_check_args`.
            if key.startswith("save."):
                self._check_save(key, e.args)
                # Le nombre d'arguments est vérifié ci-dessous.
            if key.startswith("input.") and key != "input.pressed":
                self._check_input_call(key, e.args)
                # Le nombre d'arguments est vérifié par `_check_args`.
            if key.startswith("navigation."):
                # Une fonction du module navigation prend une ou plusieurs grilles en
                # argument (références, pas valeurs) : le contrôle générique
                # `_check_args` les refuserait. On la juge à part, ici.
                self._check_navigation_call(key.split(".", 1)[1], e.args)
                return
            api = RUNTIME_API.get(key)
            if api is None:
                self._check_unknown_call(key, e.args)
            else:
                self._check_args(key, api, e.args)
            if key == "actor.spawn":
                self._check_spawn_table(e)
            if key == "layer.get":
                self._check_layer_number(e.args)
            if key in ("palette.bg_bank", "palette.obj_bank", "palette.rgb"):
                self._check_palette_numbers(key, e.args)

    def _check_palette_numbers(self, key: str, args: list):
        """Les nombres écrits en clair d'une banque (0-15) et d'une couleur (0-31 par canal, la
        précision du GBA). Hors bornes, le moteur borne en silence : une banque visée n'existe
        pas, et `palette:rgb(255, 0, 0)` écrit pour du 0-255 sortirait du blanc saturé au lieu
        d'un rouge. Un nombre calculé n'est pas jugé, comme un index de tableau."""
        high = 31 if key == "palette.rgb" else 15
        for arg in args:
            if isinstance(arg, ExprNumber) and not 0 <= arg.value <= high:
                what = "a colour channel" if key == "palette.rgb" else "a palette bank"
                self.errors.append(CheckError(
                    "error",
                    f"{module_call_form(key)}(…): {arg.value} is outside 0-{high}, the range of "
                    f"{what} on the GBA."))

    def _check_palette_amount(self, key: str, api, args: list):
        """L'intensité d'un effet de palette écrite en clair : 0-16, l'échelle du fondu matériel.
        Le moteur borne en silence ; un `fade(c, 255)` écrit pour du 0-255 donnerait l'effet
        complet sans le dire. Un nombre calculé n'est pas jugé."""
        for param, arg in zip(api.params, args):
            if param.name == "amount" and isinstance(arg, ExprNumber) and not 0 <= arg.value <= 16:
                self.errors.append(CheckError(
                    "error",
                    f"{key}(…): {arg.value} is outside 0-16, the strength of a palette effect "
                    "(0 = none, 16 = full)."))

    def _check_rotation_range(self, key: str, args: list):
        """La plage d'une rotation écrite en clair : elle commence dans 1-15 et finit au plus à 15.
        L'index 0 est transparent (ou le backdrop) ; le moteur arrête en silence une rotation qui
        le toucherait. Un nombre calculé n'est pas jugé."""
        first, count = args[0], args[1]
        if isinstance(first, ExprNumber) and not 1 <= first.value <= 15:
            self.errors.append(CheckError(
                "error",
                f"{key}(…): the range starts at {first.value}, outside 1-15: index 0 is transparent "
                "and never rotates."))
        elif (isinstance(first, ExprNumber) and isinstance(count, ExprNumber)
              and first.value + count.value > 16):
            self.errors.append(CheckError(
                "error",
                f"{key}(…): {count.value} colours from index {first.value} go past index 15, the "
                "last colour of a bank."))

    def _check_layer_number(self, args: list):
        """`layer:get(n)` : cette scène a-t-elle le fond `n` ? Un numéro écrit en clair est jugé au
        build (`BuildContext.layer_numbers`, dérivé de `api.LAYERS_BY_MODE` et du mode de la scène) ;
        un numéro calculé ne l'est pas, comme un index de tableau. Erreur, pas avertissement : le
        registre visé n'aurait pas le sens que le script lui prête.

        Le MESSAGE ne parle pas de mode vidéo : l'auteur n'en choisit pas encore, et ce qu'il lit
        ne doit citer que ce qu'il peut utiliser."""
        if not args or not isinstance(args[0], ExprNumber):
            return
        valid = LAYER_NUMBERS if self.ctx.layer_numbers is None else self.ctx.layer_numbers
        n = args[0].value
        if n not in valid:
            offre = ", ".join(str(v) for v in valid) or "none"
            self.errors.append(CheckError(
                "error",
                f"layer:get({n}): this scene has no background {n}. Available "
                f"backgrounds: {offre}."))

    def _check_unknown_call(self, key: str, args: list | None = None):
        """Un appel qui n'est pas dans le catalogue.

        Il était TOLÉRÉ, au motif que ce pouvait être un helper écrit par
        l'utilisateur. Le motif ne tenait pas : un script ne déclare pas de
        fonction (cf. lua_subset), et le codegen émettait l'appel tel quel : donc
        `math.floor(x)` partait en C avec son point, et la faute ne remontait
        qu'au `make`, sur la ligne générée. Le pendant, côté `.`, de ce que la
        v0.7.4 a fait pour le `:`."""
        helper = self._helpers.get(key)
        if helper is not None:
            expected = len(helper.params)
            # Le générateur C passe `self` automatiquement aux helpers.
            if self._current_function == key:
                # Le graphe complet est aussi vérifié dans `_check_helpers` ;
                # ce diagnostic local rend le cas le plus courant immédiat.
                self.errors.append(CheckError(
                    "error", f"Recursion is not allowed: '{key}' cannot call itself."))
            got = len(args or [])
            if got != expected:
                self.errors.append(CheckError(
                    "error", f"{key}(): {expected} argument(s) expected, {got} given."))
            return

        removed = REMOVED_API.get(key)
        if removed:
            self.errors.append(CheckError("error", removed))
            return
        if key == REQUIRE_FN:
            return                       # l'import d'un behavior, résolu au build
        # Les propriétés d'acteur s'écrivent avec `self` dans les scripts.
        if (f"{REF_ACTOR}.{key.split('.', 1)[1]}" in RUNTIME_PROPS
                if key.startswith("self.") else key in RUNTIME_PROPS):
            self.errors.append(CheckError(
                "error",
                f"{key} is a PROPERTY, not a function: it is read and written like a "
                f"field ({key} = …), without parentheses."))
            return

        module = key.split(".", 1)[0] if "." in key else ""
        if module == "self":
            self.errors.append(CheckError(
                "error",
                f"{key}(): an actor method is called with a COLON : "
                f"self:{key.split('.', 1)[1]}(…). A dot designates a property, which cannot be called."))
            return
        if module in self._require_aliases:
            return                       # méthode d'un behavior importé
        if module in self._module_functions:
            offered = self._module_functions[module]
            if key.split(".", 1)[1] not in offered:
                self.errors.append(CheckError(
                    "error",
                    f"{key}(): this module does not define this function "
                    f"({', '.join(offered) or 'none'})."))
            return

        refusal = lua_subset.refusal_for_call(key)
        if refusal is not None:
            self.errors.append(CheckError("error", refusal.message))
            return
        if module in API_MODULES:
            self.errors.append(CheckError(
                "error",
                lua_subset.unknown_member_message(
                    module, key.split(".", 1)[1], module_members(module))))
            return
        self.errors.append(CheckError("error", lua_subset.unknown_call_message(key)))

    def _call_key(self, func_expr) -> Optional[str]:
        """Reconstruit la clé API depuis l'expression de la fonction appelée."""
        if isinstance(func_expr, ExprName):
            return func_expr.name                    # ex: "array", ou une fonction helper user
        if isinstance(func_expr, ExprIndex):
            if isinstance(func_expr.obj, ExprName):
                return f"{func_expr.obj.name}.{func_expr.field}"   # ex: "sfx.play"
        return None

    def _is_bare_constructor(self, e) -> bool:
        """`vec2`, `rect`, `dot` écrits SANS parenthèses : ce sont des constructeurs et des
        fonctions de langage, jamais des valeurs. Un `local` qui porterait ce nom les masque."""
        return (isinstance(e, ExprName) and e.name not in self._local_names
                and (e.name in VEC_CONSTRUCTORS or e.name in VEC_FUNCTIONS))

    def _arg_kind(self, arg):
        """Ce que `arg` EST, quand on peut l'affirmer : `(clé, libellé)`, ou None pour une
        expression dont la valeur ne se lit pas dans le source (variable, appel, calcul).
        Même règle que partout : on n'accuse que ce qui est écrit en clair."""
        if isinstance(arg, ExprNumber):
            return "number", "a number"
        if isinstance(arg, ExprBool):
            return "bool", "a boolean"
        if isinstance(arg, ExprNil):
            return "nil", "nil"
        if isinstance(arg, ExprString):
            return "string", "a string"
        if isinstance(arg, ExprTable):
            return "table", "a table"
        if (isinstance(arg, ExprUnop) and arg.op == "not") or (
                isinstance(arg, ExprBinop) and arg.op in _COMPARISON_OPS):
            return "bool", "a boolean"
        vec = infer_vec_type(arg, self._vec_types, self._ref_types, self._kinds)
        if vec:
            return vec, f"a {vec}"
        if is_actor_call(arg):
            return "actor", "an actor"
        ref = infer_ref_type(arg, self._kinds, self._ref_types)
        if ref:
            return ref, f"a {ref} reference"
        return None

    def _check_model_instances(self, key: str, args: list) -> bool:
        """`actor:get("Bullet", i)`, `actor:count("Bullet")` et `actor:clear("Bullet")` : les instances d'un MODÈLE, un
        prefab que la scène spawne ou déclare. Rend True quand l'appel est de cette forme (jugé
        ici) ; False pour les formes ordinaires (`actor:get("Porte")`, `actor:get(i)`,
        `actor:count()`), que `_check_args` juge."""
        model_form = len(args) >= 2 if key == "actor.get" else (len(args) >= 1 or key == "actor.clear")
        if not model_form:
            return False
        limit = 2 if key == "actor.get" else 1
        shape = {"actor.get": 'actor:get("Prefab", i)', "actor.count": 'actor:count("Prefab")',
                 "actor.clear": 'actor:clear("Prefab")'}[key]
        if not args:
            self.errors.append(CheckError("error", f"{shape}: the prefab name is missing."))
            return True
        if len(args) > limit:
            self.errors.append(CheckError(
                "error", f"{key}(): the instance form is {shape}, {len(args)} arguments given."))
            return True
        if self.ctx.owner_kind == "camera":
            self.errors.append(CheckError(
                "error", f"{shape}: a camera script has no scene, so no instances to count."))
            return True
        if not isinstance(args[0], ExprString):
            self.errors.append(CheckError(
                "error", f"{shape}: the first argument is a prefab name written as a string."))
            return True
        name = args[0].value
        pooled = self.ctx.pooled_prefab_names
        if pooled is not None and name not in pooled:
            self.errors.append(CheckError(
                "error",
                f"{shape}: this scene has no instances of '{name}'. Prefabs with instances here: "
                f"{', '.join(pooled) or 'none'} (a prefab the scene spawns or declares a pool for)."))
        return True

    def _check_arg_type(self, key: str, param, arg) -> bool:
        """Le type de `arg` est celui que `param` attend. Rend True quand une erreur est posée.

        Les valeurs composées (`vec2`…) sont jugées plus haut. Ici les autres types du
        catalogue : l'argument est un nombre, un booléen, une chaîne ou un acteur, et le
        message dit lequel, pour que la faute se lise sans ouvrir la doc."""
        spec = _PARAM_TYPE_RULES.get(param.ptype)
        kind = self._arg_kind(arg)
        if spec is None or kind is None:
            return False
        expected, accepted = spec
        if kind[0] in accepted:
            return False
        # actor:get(i) : nom littéral OU index 1-based dynamique (codegen::_emit_get_actor).
        if key == "actor.get" and kind[0] == "number":
            return False
        if param.ptype == "str" and param.domain is not None:
            exemple = _domain_example(param.domain)
            expected = f'a name written as a string ("{exemple}")' if exemple else expected
        self.errors.append(CheckError(
            "error",
            f"{key}(): argument \"{param.name}\" expects {expected}, received {kind[1]}."))
        return True

    def _check_args(self, key: str, api, args: list, receiver: str = "self", library=None):
        """Vérifie le nombre d'arguments et les valeurs string si possible.

        `receiver` ne sert qu'aux domaines dont le nom appartient à l'objet
        APPELÉ et non au script courant (`_RECEIVER_DOMAINS`) : le contexte de
        build décrit l'acteur qui EXÉCUTE, il ne sait rien du sprite d'un
        `other`. `library` est celle d'un ENFANT (`self.Canon`) : ses sprites sont
        connus au build, le nom se juge contre eux."""
        if key in ("actor.get", "actor.count", "actor.clear") and self._check_model_instances(key, args):
            return
        if key == "signal.emit":
            if not 1 <= len(args) <= 3:
                self.errors.append(CheckError(
                    "error", f"signal:emit(): 1 to 3 argument(s) expected, {len(args)} given."))
                return
            if not isinstance(args[0], ExprString):
                self.errors.append(CheckError("error", "signal:emit(): `name` is a string literal."))
            if len(args) >= 2:
                self._check_arg_type(key, Param("emitter", REF_ACTOR), args[1])
            if len(args) >= 3:
                self._check_arg_type(key, Param("value", "int"), args[2])
            return
        expected = len(api.params)
        got      = len(args)
        if api.variadic:
            if got < expected:
                self.errors.append(CheckError(
                    "error",
                    f"{key}(): at least {expected} argument(s) expected, {got} given.",
                ))
                return
        elif got != expected:
            self.errors.append(CheckError(
                "error",
                f"{key}(): {expected} argument(s) expected, {got} given.",
            ))
            return
        if api.c_func.startswith(("palette_bank_", "palette_pool_")):
            self._check_palette_amount(key, api, args)
        if api.c_func == "palette_bank_rotate":
            self._check_rotation_range(key, args)

        for i, (param, arg) in enumerate(zip(api.params, args)):
            if self._is_bare_constructor(arg):
                continue   # déjà refusé par `_check_expr` (« vec2 is a constructor… »)
            # Une énumération matérielle doit être écrite avec son nom, pas son ancien numéro.
            if param.ptype in VEC_CONSTRUCTORS:
                vt = infer_vec_type(arg, self._vec_types, self._ref_types, self._kinds)
                if vt != param.ptype:
                    kind = self._arg_kind(arg)
                    self.errors.append(CheckError(
                        "error",
                        f"{key}(): argument \"{param.name}\" expects a {param.ptype}"
                        + (f", received {kind[1]}." if kind else (" (a literal"
                                                               f" {param.ptype}(…) or a variable"
                                                               " of this type)."))))
                continue

            if isinstance(arg, ExprNumber) and param.domain in HARDWARE_ENUMS:
                valid = HARDWARE_ENUMS[param.domain]
                self.errors.append(CheckError(
                    "error",
                    f"{key}(): argument \"{param.name}\" is written by its name, not by a number "
                    f"({arg.value}). Valid values: {', '.join(sorted(valid))}.",
                ))
                continue

            if param.domain in _RECEIVER_DOMAINS and library is not None:
                if isinstance(arg, ExprString):
                    self._check_library_name(f"{receiver}:{key.split(':')[1]}('{arg.value}')",
                                             param.domain, arg.value, library,
                                             receiver.split('.', 1)[-1])
                continue

            if param.domain in _RECEIVER_DOMAINS and receiver != "self":
                if param.domain == DOMAIN_BOX_ID:
                    self.errors.append(CheckError(
                        "error",
                        f"{receiver}:{key.split(':')[1]}(): a collision shape id is local to its actor, "
                        "and the build cannot know which actor this dynamic reference will hold. Reach "
                        "the actor by a literal name, or use collision_shape_by_tag(tag)."))
                    continue
                # Ces noms sont résolus dans le sprite de l'acteur courant.
                self.errors.append(CheckError(
                    "error",
                    f"{receiver}:{key.split(':')[1]}(): \"{param.name}\" names an element of the sprite of \"{receiver}\", and it"
                    " is resolved against the sprite of the actor running this script"
                    f" : the emitted C would cite the wrong resource. {_OTHER_ACTOR_HINT}"))
                continue

            if self._check_arg_type(key, param, arg):
                continue

            if not isinstance(arg, ExprString):
                continue   # on ne valide les strings que si elles sont littérales

            check = _DOMAIN_CHECKS.get(param.domain)
            if check:
                check(self, key, arg.value, param, args)
            if key in ("text.draw", "textBox:draw") and param.domain == DOMAIN_TEXT:
                self._check_text_literal_locals(arg.value)

    def _check_text_literal_locals(self, text: str):
        """Valide les `$locale` d'un littéral `text.draw`.

        Une clé de table reste une donnée traduisible et ne peut pas dépendre
        d'une locale. Seul un littéral anonyme porte ce raccourci de HUD.
        """
        if self.ctx.text_keys is not None and text in self.ctx.text_keys:
            return
        from core.text_markup import parse, KIND_VALUE
        globals_ = set(self.ctx.global_names or [])
        constants = set(self.ctx.const_names or [])
        names = []
        for marker in parse(text).markers:
            if marker.kind != KIND_VALUE or marker.value in constants:
                continue
            if marker.value not in self._local_names and marker.value not in globals_:
                self.errors.append(CheckError(
                    "error", f"literal text: \"${marker.value}\" is neither a locale, nor a global,"
                             " nor a constant."))
            elif marker.value not in names:
                names.append(marker.value)
        if len(names) > 4:
            self.errors.append(CheckError(
                "error", "literal text: at most 4 interpolated values in a literal."))

    def _check_library_name(self, shown: str, domain: str, name: str, library, child: str):
        """Un nom local cité sur un acteur connu doit exister sur cet acteur."""
        if domain == DOMAIN_ANIM:
            known, what = library.anim_names, "state"
            found = c_ident(name) in {c_ident(n) for n in known}
        elif domain == DOMAIN_SPRITE_ID:
            known, what = library.sprite_ids, "sprite id"
            found = name in known
        else:
            known, what = library.box_ids, "collision shape id"
            found = name in known
        if not found:
            self.errors.append(CheckError(
                "error",
                f"{shown}: no {what} '{name}' in the sprites of \"{child}\" "
                f"(available: {', '.join(known) or 'none'})."))

    def _check_anim(self, call_key: str, name: str):
        # Les noms d'animation sont comparés sans tenir compte de la casse.
        if (self.ctx.anim_names is not None
                and c_ident(name) not in {c_ident(n) for n in self.ctx.anim_names}):
            linked = ", ".join(self.ctx.anim_names) or "none"
            self.errors.append(CheckError(
                "warning",
                f"{call_key}('{name}'): animation '{name}' not found in the linked sprite "
                f"({linked})." + ("" if self.ctx.anim_names else
                                  " This actor or prefab has no sprite with an image."),
            ))

    def _check_sprite_id(self, call_key: str, name: str):
        """Un id inconnu est une ERREUR : la constante SPRITE_* n'existerait pas, le
        C ne compilerait pas : autant le dire ici, avec les ids recevables."""
        if self.ctx.sprite_ids is not None and name not in self.ctx.sprite_ids:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): no sprite component with this id on the actor. Available"
                f" ids: {', '.join(self.ctx.sprite_ids) or 'none'}.",
            ))

    def _check_box_id(self, call_key: str, name: str):
        if self.ctx.box_ids is not None and name not in self.ctx.box_ids:
            if self.ctx.box_tag_names is not None and name in self.ctx.box_tag_names:
                message = (
                    f"{call_key}('{name}'): '{name}' is a collision tag, not a CollisionShape id. "
                    "Use the component id with collision_shape(id), or use "
                    "collision_shape_by_tag(tag) for a runtime tag lookup."
                )
            else:
                message = (
                    f"{call_key}('{name}'): no CollisionShape with this id on the actor. Available"
                    f" ids: {', '.join(self.ctx.box_ids) or 'none'}."
                )
            self.errors.append(CheckError(
                "error",
                message,
            ))

    def _check_sfx(self, call_key: str, name: str):
        if self.ctx.sfx_names is not None and name not in self.ctx.sfx_names:
            self.errors.append(CheckError(
                "warning",
                f"{call_key}('{name}'): sfx '{name}' not found in the project.",
            ))

    def _check_box_state(self, call_key: str, name: str, known):
        """Un état inconnu est une ERREUR : le codegen n'émettrait aucun appel,
        et la scène resterait muette sans que rien ne l'ait dit.

        La liste est celle de la boîte VISÉE par l'appel : un état de SoundBox
        ne répond pas à `jingle_box.set_state`, et le message le montre en
        n'énumérant que les états recevables."""
        if known is not None and name not in known:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): no state with this name in this box. Available states: "
                f"{', '.join(known) or 'none'}.",
            ))

    def _check_sound_trigger(self, call_key: str, name: str):
        """Un déclencheur qu'aucune arête n'écoute ne mène nulle part.

        AVERTISSEMENT et non erreur : écrire l'appel avant de dessiner l'arête
        est un ordre de travail légitime, et le jeu tourne : il ne change
        simplement pas de musique."""
        known = self.ctx.music_box_trigger_names
        if known is not None and name not in known:
            self.errors.append(CheckError(
                "warning",
                f"{call_key}('{name}'): no music transition listens to this trigger : the call "
                "will do nothing.",
            ))

    def _check_music_section(self, call_key: str, name: str):
        """Une section se nomme dans UNE musique : mais `music.set_section` n'en nomme pas :
        elle agit sur ce qui joue, que le script ne sait pas. On ne peut donc refuser que ce
        qu'AUCUNE musique du projet ne porte : c'est la faute de frappe, ou la section
        supprimée. Une section qui existe ailleurs mais pas dans la piste en cours ne fait
        rien à l'exécution : c'est dit dans la doc de l'appel, pas deviné ici.

        Erreur, comme pour un état de boîte : la constante `MSEC_*` n'existerait pas."""
        known = self.ctx.music_section_names
        if known is not None and name not in known:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): no music of the project has a section with this "
                f"name. Sections: {', '.join(known) or 'none'}.",
            ))

    def _check_music(self, call_key: str, name: str):
        """Une musique, pas un jingle : les deux sont des modules, mais maxmod les
        joue sur deux couches, et un jingle lancé comme musique coupe la musique
        en cours au lieu de passer par-dessus."""
        if self.ctx.music_names is None:
            return
        if name in (self.ctx.jingle_names or ()):
            self.errors.append(CheckError(
                "warning",
                f"{call_key}('{name}'): '{name}' is a jingle (assets/jingles/) : play it "
                "with music.jingle, or move the file to assets/music/.",
            ))
        elif name not in self.ctx.music_names:
            self.errors.append(CheckError(
                "warning",
                f"{call_key}('{name}'): music '{name}' not found in the project.",
            ))

    def _check_jingle(self, call_key: str, name: str):
        """Un jingle, pas une musique : seul le dossier assets/jingles/ lui donne
        le rôle, et c'est lui qui garantit les 4 canaux que maxmod lui accorde."""
        if self.ctx.music_names is None:
            return
        if name in (self.ctx.jingle_names or ()):
            return
        if name in self.ctx.music_names:
            self.errors.append(CheckError(
                "warning",
                f"{call_key}('{name}'): '{name}' is a music (assets/music/), not a jingle : "
                "move the file to assets/jingles/, or play it with music.play.",
            ))
        else:
            self.errors.append(CheckError(
                "warning",
                f"{call_key}('{name}'): jingle '{name}' not found in the project.",
            ))

    def _check_text(self, call_key: str, key: str, literal_ok: bool = False):
        """Une clé de texte inconnue est une ERREUR, pas un avertissement : le
        #define n'existerait pas et la compilation C échouerait de toute façon,
        avec un message bien moins clair.

        Sauf là où un littéral est permis (`text.draw`) : la chaîne résout vers
        une clé si elle en matche une, sinon elle EST le texte. Reste le piège
        de la faute de frappe : `villag_garde_01` s'afficherait tel quel au
        joueur. On ne le signale que si la chaîne a la FORME d'une clé : aucun
        vrai libellé ne ressemble à ça, donc la faute se voit sans faire de
        bruit sur les littéraux légitimes. Même compromis que le silence sur
        les crochets en prose, côté balisage."""
        if self.ctx.text_keys is None or key in self.ctx.text_keys:
            return
        if literal_ok:
            if _KEY_SHAPED.match(key):
                self.errors.append(CheckError(
                    "warning",
                    f"{call_key}('{key}'): no entry with this name in the table : the text "
                    f"\"{key}\" will be displayed as is. A typo in a key, or an "
                    "intentional literal?",
                ))
            return
        near = ", ".join(sorted(self.ctx.text_keys)[:5]) or "no text in the project"
        self.errors.append(CheckError(
            "error",
            f"{call_key}('{key}'): text '{key}' not found in the project table ({near}).",
        ))

    def _check_font(self, call_key: str, name: str):
        if self.ctx.font_names is not None and name not in self.ctx.font_names:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): font '{name}' not found or without glyphs "
                f"({', '.join(self.ctx.font_names) or 'no usable font'}).",
            ))

    def _check_palette(self, call_key: str, name: str):
        """Une palette inconnue est une ERREUR : le nom devient un `#define
        PAL_*`, et sans lui le C généré ne compile pas : autant le dire ici,
        avec la liste, plutôt qu'au `make` sur un identifiant indéfini."""
        if self.ctx.palette_names is not None and name not in self.ctx.palette_names:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): palette '{name}' not found in the colour catalogue "
                f"({', '.join(self.ctx.palette_names) or 'empty catalogue'}).",
            ))

    def _check_ui_element(self, call_key: str, name: str):
        """Un élément inconnu est une ERREUR, pas un avertissement : sans lui la
        constante (`UIELEM_*`, `UILIST_*`, `IMAGE_*` ou `REGION_*` selon sa nature)
        n'existerait pas, et la faute ne remonterait qu'en « implicit declaration »
        à la compilation C, qui ne dit pas quoi écrire. Le seul nom que cite le script :
        tout élément d'une mise en page, quelle que soit sa nature."""
        if self.ctx.element_names is not None and name not in self.ctx.element_names:
            near = (", ".join(sorted(self.ctx.element_names)[:5])
                    or ("no interface element in the project: draw one in the scene "
                        "canvas"))
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): interface element '{name}' not found ({near}).",
            ))

    def _check_image_state(self, call_key: str, state: str, args: list):
        """L'état d'une image se nomme dans SON sprite : le seul contrôle qui a besoin du
        RÉCEPTEUR de la propriété (`heart.state = "vide"`), pas seulement de son littéral.

        Un état n'existe pas dans l'absolu : il est nommé dans le SpriteAsset que porte
        cette image-là (`IMGST_{image}_{état}`, cf. api.image_state_constant). Deux images
        de sprites différents peuvent donc citer légitimement des états différents, et
        l'ensemble valide se lit sur l'image, jamais sur le projet entier. `args[0]` est
        l'expression du récepteur ; l'image se lit par `element_of` : le littéral de
        `interface:get("Cœur")`, ou le `local` qui l'a reçu.

        Erreur bloquante, comme partout dans cette famille : le `#define` n'existerait
        pas, et la faute ne remonterait qu'en « undeclared » sur la ligne générée. Une
        image qu'on ne sait pas nommer est refusée AUSSI : deviner la constante ferait
        écrire l'état d'une autre image."""
        if self.ctx.image_states is None:
            return
        image = element_of(args[0], self._ref_elements) if args else None
        if image is None:
            self.errors.append(CheckError(
                "error",
                f"{call_key} = '{state}': the state is named in the image's sprite, and this "
                "script does not know which image it is. Write "
                "interface:get(\"ImageName\").state = ..., or hold the image in a "
                "`local` that is assigned only once."))
            return
        etats = self.ctx.image_states.get(image)
        if etats is None:
            return                     # image inconnue : déjà dit par `interface.get`
        if state not in etats:
            self.errors.append(CheckError(
                "error",
                f"{call_key}: image '{image}' has no state '{state}'. States of its sprite: "
                f"{', '.join(etats) or 'none'}.",
            ))

    def _check_global(self, call_key: str, name: str):
        if self.ctx.global_names is not None and name not in self.ctx.global_names:
            self.errors.append(CheckError(
                "warning",
                f"{call_key}('{name}'): global variable '{name}' is not declared in the project. "
                "Add it in the editor's Globals container.",
            ))

    def _check_global_write_value(self, target, value) -> None:
        """La VALEUR d'un `global.nom = v` : ce que la cible seule ne dit pas
        (chantier global/const, remplace la valeur d'un `global.set`).

        Seule la forme SCALAIRE est bornée ici : une case de tableau
        (`global.nom[i] = v`) ne l'a jamais été : même geste que le reste du
        langage, où un index calculé n'est pas plus contrôlé qu'ailleurs. Le
        nom, lui, est vérifié par `_check_global_scalar` (appelé sur cette
        même cible via `_check_expr(s.target)`) ; un nom inconnu n'a pas de
        type déclaré, donc `_check_global_range` se tait de lui-même."""
        if not (isinstance(target, ExprIndex) and isinstance(target.obj, ExprName)
                and target.obj.name == "global"):
            return
        if self.ctx.global_types is None:
            return
        self._check_global_range(target.field, self.ctx.global_types.get(target.field), value)

    @staticmethod
    def _literal_int(expr) -> Optional[int]:
        """Valeur entière d'un littéral connu à la compilation, sinon None
        (variable, expression calculée, etc. : pas de vérif possible)."""
        if isinstance(expr, ExprNumber):
            return expr.value
        if isinstance(expr, ExprUnop) and expr.op == "-" and isinstance(expr.operand, ExprNumber):
            return -expr.operand.value
        if isinstance(expr, ExprBool):
            return 1 if expr.value else 0
        return None

    def _check_global_range(self, name: str, typ: Optional[str], value_expr):
        rng = _TYPE_RANGES.get(typ)
        if rng is None:
            return
        val = self._literal_int(value_expr)
        if val is None:
            return
        lo, hi = rng
        if not (lo <= val <= hi):
            self.errors.append(CheckError(
                "warning",
                f"global.{name} = {val}: value out of range for type '{typ}' ({lo} to {hi}) : "
                "it will be truncated/wrapped at build (native GBA/C behaviour); not "
                "an error, but probably not what was intended.",
            ))

    def _check_save(self, call_key: str, args: list):
        """Le numéro d'emplacement, quand il est écrit en clair.

        Un emplacement hors capacité ne casse rien au runtime : les fonctions
        rendent 0 : mais un `save:write(1)` dans un projet à un seul emplacement
        est une sauvegarde qui n'a jamais lieu et ne dit rien. Vérifié seulement
        sur un littéral : un slot calculé (un menu qui compte les emplacements)
        est un usage légitime que le moteur borne déjà."""
        if self.ctx.has_persistent is False:
            self.errors.append(CheckError(
                "warning",
                f"{call_key}(): no global variable is marked persistent in this project : the"
                " call will save nothing. Tick \"persist\" on the variables to keep."))
        slots = self.ctx.save_slots
        if args:
            val = self._literal_int(args[0])
            if val is not None and slots is not None and not (0 <= val < slots):
                self.errors.append(CheckError(
                    "error",
                    f"{call_key}({val}): the project declares {slots} save slot(s), numbered from 0"
                    f" to {slots - 1}."))
        # `save.read` ne peut lire qu'une variable globale persistante.
        if call_key == "save.read" and len(args) >= 2 and isinstance(args[1], ExprString):
            name = args[1].value
            persist = self.ctx.global_persist
            if persist is not None and name in persist and not persist[name]:
                self.errors.append(CheckError(
                    "warning",
                    f"save:read(..., '{name}'): '{name}' is not ticked \"persist\" : it will "
                    "never be in a save file, so the call will always return its "
                    "default value."))

    def _check_scene(self, call_key: str, name: str):
        """Une scène inconnue est une ERREUR, pas un avertissement : le
        #define SCENE_IDX_* n'existerait pas et gcc échouerait de toute façon,
        avec un message bien moins clair (même raison que _check_text).
        Rappel : on attend le nom de la SCÈNE, pas celui de son script."""
        if self.ctx.scene_names is not None and name not in self.ctx.scene_names:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): scene '{name}' not found in the project. Available scenes: "
                f"{', '.join(self.ctx.scene_names) or 'none'}.",
            ))

    def _check_lang(self, call_key: str, name: str):
        """Même raison que la scène : sans cette langue, le #define LANG_*
        n'existe pas et gcc échoue sur la ligne générée. Une liste VIDE (projet
        monolingue) refuse tout code : il n'y a rien à choisir."""
        if self.ctx.lang_codes is not None and name not in self.ctx.lang_codes:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): language '{name}' not found in the project. Available "
                f"languages: {', '.join(self.ctx.lang_codes) or 'none'}.",
            ))

    def _check_camera(self, call_key: str, name: str):
        """Même raison que la scène : sans caméra de ce nom, le #define CAM_*
        n'existe pas et gcc échoue sur la ligne générée. `(default)` n'est pas
        acceptée ici : la caméra par défaut n'a pas de nom, un script qui veut
        y revenir écrit camera.switch sur une caméra qu'il a nommée."""
        if self.ctx.camera_names is not None and name not in self.ctx.camera_names:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): camera '{name}' not found in this scene. Available "
                f"cameras: {', '.join(self.ctx.camera_names) or 'none'}.",
            ))

    def _check_window(self, call_key: str, name: str):
        """DOMAIN_WIN_REGION (réglé le 2026-08-25) : "object"/"outside" sont
        deux mots-clés fixes, jamais disputés (cf. api.WIN_REGIONS) ; tout
        autre nom doit être un `WindowSlot` du projet : même raison qu'une
        caméra inconnue, le #define WIN_* n'existerait pas et gcc échouerait
        sur la ligne générée plutôt que sur sa cause."""
        if name.lower() in ("object", "outside"):
            return
        if self.ctx.window_names is not None and name not in self.ctx.window_names:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): neither \"object\"/\"outside\", nor a window '{name}' of the "
                "project. Available windows: "
                f"{', '.join(self.ctx.window_names) or 'none'}.",
            ))

    def _check_sequence(self, call_key: str, name: str):
        """Une séquence est locale à SON script : la liste de référence est
        celle qu'on vient de collecter, pas une table du projet. Erreur et non
        avertissement, même raison que partout ailleurs : le codegen émettrait
        une écriture dans une variable d'état qui n'existe pas."""
        if name not in self._sequences:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): this script does not declare a sequence '{name}'. A "
                f"sequence is a top-level function `{SEQUENCE_PREFIX}{name}()`. Declared here: "
                f"{', '.join(self._sequences) or 'none'}.",
            ))

    def _check_prefab(self, call_key: str, name: str):
        """Un prefab inconnu est une ERREUR, même raison que la scène : le
        codegen émet `spawn_<Nom>(...)` sans rien vérifier, donc la faute ne se
        voyait qu'à la compilation C, sur un « implicit declaration of
        function » qui pointe la ligne générée."""
        if self.ctx.prefab_names is not None and name not in self.ctx.prefab_names:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): prefab '{name}' not found in the project. Available "
                f"prefabs: {', '.join(self.ctx.prefab_names) or 'none'}.",
            ))

    @staticmethod
    def _spawn_call_table(call):
        """La table d'exports d'un `actor:spawn(...)` (3ᵉ arg à clés), ou None."""
        args = getattr(call, "args", None) or []
        if (len(args) >= 3 and isinstance(args[2], ExprTable) and args[2].keys):
            return args[2]
        return None

    def _mark_spawn_stmt(self, call) -> None:
        """Note qu'un `actor:spawn(...)` occupe une position STATEMENT autorisée
        (début de ligne ou `local x = …`) : la table d'exports n'y est permise
        que là (tranche poolé D2)."""
        if (isinstance(call, ExprCall) and self._call_key(call.func) == "actor.spawn"
                and self._spawn_call_table(call) is not None):
            self._spawn_stmt_ok.add(id(call))

    def _check_spawn_table(self, e) -> None:
        """Valide la table facultative d'`actor:spawn("X", pos, { clé = valeur })` :
        position statement, entrées nommées, clés = exports réglables du prefab,
        valeurs littérales (tranche poolé D2)."""
        args = getattr(e, "args", None) or []
        if len(args) < 3:
            return                      # forme historique à deux arguments
        tbl = args[2]
        if not isinstance(tbl, ExprTable) or not tbl.keys:
            self.errors.append(CheckError(
                "error",
                "actor.spawn: the 3rd argument is a table of values \"{ speed = 8 }\", "
                "not an array."))
            return
        if id(e) not in self._spawn_stmt_ok:
            self.errors.append(CheckError(
                "error",
                "actor.spawn with values can only be written at the start of a line "
                "or as \"local x = actor:spawn(...)\", not in the middle of an "
                "expression."))
        if not isinstance(args[0], ExprString):
            return                      # prefab non littéral : signalé par ailleurs
        prefab = args[0].value
        meta = (self.ctx.spawn_exports or {}).get(prefab) \
            if self.ctx.spawn_exports is not None else None
        for key, val in zip(tbl.keys, tbl.items):
            if key is None:
                self.errors.append(CheckError(
                    "error",
                    "actor.spawn: the table of values only accepts named entries, \"{ "
                    "speed = 8 }\"."))
                continue
            if meta is None:
                continue                # contexte relâché : on ne juge pas les clés
            if key not in meta:
                near = ", ".join(sorted(meta)) or "none"
                self.errors.append(CheckError(
                    "error",
                    f"actor:spawn(\"{prefab}\", …): \"{key}\" is not a settable export of "
                    f"{prefab} ({near})."))
                continue
            self._check_spawn_value(prefab, key, meta[key].get("type"), val)

    # Exports dont la valeur de spawn est un nom résolu en index au build.
    _NAMED_EXPORT_TYPES = frozenset({"string", "actor_ref", "scene_ref", "sfx_ref"})
    _COMPOSITE_EXPORT_TYPES = frozenset({"vec2", "vec3", "rect"})

    def _check_spawn_value(self, prefab: str, key: str, typ, val) -> None:
        """La valeur d'une clé de table de spawn doit être de la FORME du type de
        l'export : un composite exige son constructeur `vec2(...)`, une réf ou une
        string exigent une chaîne (un nom résolu au build), un scalaire un littéral
        nombre/booléen. Un nom de réf inconnu est signalé, sans bloquer."""
        if typ in self._COMPOSITE_EXPORT_TYPES:
            ck = self._call_key(val.func) if isinstance(val, ExprCall) else None
            if ck != typ:
                self.errors.append(CheckError(
                    "error",
                    f"actor.spawn: the value of \"{key}\" must be a {typ}(...)."))
            return
        if typ in self._NAMED_EXPORT_TYPES:
            if not isinstance(val, ExprString):
                self.errors.append(CheckError(
                    "error",
                    f"actor.spawn: the value of \"{key}\" must be a quoted name."))
                return
            self._check_spawn_ref_name(typ, val.value)
            return
        if not isinstance(val, (ExprNumber, ExprBool, ExprString)):
            self.errors.append(CheckError(
                "error",
                f"actor.spawn: the value of \"{key}\" must be a literal (number, boolean, "
                "or quoted enum label)."))

    def _check_spawn_ref_name(self, typ: str, name: str) -> None:
        """Un nom de réf vide est neutre (→ 0). Sinon il doit exister dans la
        liste du domaine, quand le contexte la porte : un nom inconnu émettrait
        une macro C indéfinie (ACTOR_*/SFX_*/SCENE_IDX_*) au lien."""
        if not name or typ == "string":
            return                          # string : tout texte est admis
        table = {"actor_ref": self.ctx.actor_names,
                 "sfx_ref":   self.ctx.sfx_names,
                 "scene_ref": self.ctx.scene_names}.get(typ)
        if table is not None and name not in table:
            near = ", ".join(table) or "none"
            self.errors.append(CheckError(
                "warning",
                f"\"{name}\" is not a known {typ} ({near})."))

    def _check_actor(self, call_key: str, name: str):
        if self.ctx.actor_names is not None and name not in self.ctx.actor_names:
            self.errors.append(CheckError(
                "warning",
                f"{call_key}('{name}'): no actor named '{name}' in the scene "
                f"({', '.join(self.ctx.actor_names) or 'none'}).",
            ))

    def _check_actor_name(self, call_key: str, name: str):
        """L'IDENTITÉ d'un acteur : le nom d'un acteur de la scène ou d'un
        prefab poolé DANS CETTE SCÈNE, les deux seuls à recevoir un `#define ACTOR_*`
        (cf. codegen/runtime_codegen/headers.py).

        Erreur bloquante, comme la scène ou le prefab : sans ce `#define`, le C
        généré cite un identifiant qui n'existe pas. À ne pas confondre avec
        `BOXTAG_*`, qui vient du champ libre `CollisionShapeComponent.tag` et
        n'est, lui, contraint par aucune liste."""
        prefabs = self.ctx.pooled_prefab_names if self.ctx.pooled_prefab_names is not None             else self.ctx.prefab_names
        connus = list(self.ctx.actor_names or []) + list(prefabs or [])
        if self.ctx.actor_names is None and prefabs is None:
            return
        if name not in connus:
            self.errors.append(CheckError(
                "error",
                f"{call_key} == '{name}': no actor or prefab named '{name}'. Known identities: "
                f"{', '.join(connus) or 'none'}.",
            ))

    def _check_area_name(self, call_key: str, name: str):
        """Le nom d'une Area DE CETTE SCÈNE : seules elles reçoivent un `#define AREA_*` (cf. headers.py). Erreur bloquante :
        sans ce `#define`, le C généré cite un identifiant qui n'existe pas. Un script sans scène (`None`) relâche le contrôle."""
        if self.ctx.area_names is not None and name not in self.ctx.area_names:
            self.errors.append(CheckError(
                "error",
                f"{call_key} == '{name}': no Area named '{name}' in this scene. Areas of the scene: "
                f"{', '.join(self.ctx.area_names) or 'none'}.",
            ))

    def _check_path_name(self, call_key: str, name: str):
        """Le nom d'un Path de cette scène, résolu par une constante PATH_* au build."""
        if self.ctx.path_names is not None and name not in self.ctx.path_names:
            self.errors.append(CheckError(
                "error",
                f"{call_key} == '{name}': no Path named '{name}' in this scene. Paths of the scene: "
                f"{', '.join(self.ctx.path_names) or 'none'}.",
            ))

    def _check_box_tag(self, call_key: str, name: str):
        """Le tag d'une boîte de collision : `Project.collision_tags()`. Sans lui
        le `#define BOXTAG_*` n'existe pas et gcc échoue sur la ligne générée.
        Une faute de frappe échouerait aussi SILENCIEUSEMENT au runtime (une
        boîte absente se lit vide et s'écrit sans effet) : d'où l'erreur ici.
        Comparé par constante, comme `collision_tags()` dédoublonne : « player » nomme le tag « Player »."""
        known = {box_tag_constant(t) for t in self.ctx.box_tag_names or []}
        if self.ctx.box_tag_names is not None and box_tag_constant(name) not in known:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): no collision shape with tag '{name}' in the project. Known "
                f"tags: {', '.join(self.ctx.box_tag_names) or 'none'}.",
            ))

    def _check_key(self, call_key: str, name: str):
        actions = set(self.ctx.input_names or [])
        if name.lower() not in BuildContext.VALID_KEYS and name not in actions:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): unknown input. Buttons: "
                f"{', '.join(sorted(BuildContext.VALID_KEYS))}. Actions: "
                f"{', '.join(sorted(actions)) or 'none'}.",
            ))

    def _check_axis(self, call_key: str, name: str):
        """`horizontal`/`vertical` (la croix, toujours présents) plus les
        `InputAxis` déclarés : jamais un nom d'action ou de bouton seul :
        `get_axis` n'a pas la même grammaire que `held`/`pressed`."""
        valid = {"horizontal", "vertical"} | set(self.ctx.axis_names or [])
        if name not in valid:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): unknown axis. Axes: {', '.join(sorted(valid))}.",
            ))

    def _check_sequence_name(self, call_key: str, name: str):
        """`get_sequence` a son propre espace de noms (Project Settings →
        Input → Séquences) : jamais un bouton ni une action, décision de
        l'auteur du 2026-09-27 : les rôles ne se mélangent plus."""
        valid = set(self.ctx.input_sequence_names or [])
        if name not in valid:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): unknown sequence. Sequences: "
                f"{', '.join(sorted(valid)) or 'none'}.",
            ))

    def _check_frame_literal(self, call_key: str, arg, param_name: str):
        """Toutes les durées d'input tiennent dans un `u8` (1 à 255 frames) :
        seul un LITTÉRAL se vérifie ici, une variable reste du ressort de
        l'auteur."""
        if isinstance(arg, ExprNumber) and not (1 <= arg.value <= 255):
            self.errors.append(CheckError(
                "error",
                f"{call_key}(): \"{param_name}\" must fit in 1 to 255 frames (a `u8`), {arg.value} given.",
            ))

    def _check_input_call(self, key: str, args: list):
        """`held`/`buffered`/`get_axis` partagent `DOMAIN_KEY`/`DOMAIN_AXIS`
        pour leur premier argument (validé génériquement par `_check_args`
        via `_DOMAIN_CHECKS`) ; ce qui suit est propre à chacun et n'a pas sa
        place dans cette table à géométrie fixe. `get_sequence` et `released`
        n'ont besoin d'aucun contrôle ici (déjà couverts génériquement)."""
        # `_check_args` vérifie le minimum d'arguments ; cette méthode traite le reste.
        fname = key.rsplit(".", 1)[1]
        if fname == "get_axis":
            if len(args) > 2:
                self.errors.append(CheckError(
                    "error", f"{key}(): 1 or 2 argument(s) expected, {len(args)} given."))
                return
            if len(args) == 2 and isinstance(args[1], ExprString):
                self._check_axis(key, args[1].value)
            return

        if fname == "held":
            if len(args) > 2:
                self.errors.append(CheckError(
                    "error", f"{key}(): 1 or 2 argument(s) expected, {len(args)} given."))
                return
            if len(args) == 2:
                self._check_frame_literal(key, args[1], "frames")
        elif fname == "buffered" and len(args) == 2:
            # `frames` fixe une taille de buffer au build et doit être un littéral.
            if not isinstance(args[1], ExprNumber):
                self.errors.append(CheckError(
                    "error",
                    f"{key}(): \"frames\" must be a plain number : the ring depth is "
                    "computed at build, it cannot depend on a variable."))
            else:
                self._check_frame_literal(key, args[1], "frames")

    def _check_hw_enum(self, call_key: str, name: str, domain: str):
        """Valeur d'une énumération matérielle FIXE (mode OAM, direction, mode
        et côté de mélange, décroissance). DOMAIN_WIN_REGION n'en fait PAS
        partie depuis le 2026-08-25 : cf. `_check_window`.

        L'ensemble valide vient de `HARDWARE_ENUMS`, donc du catalogue : cette
        fonction n'énumère rien elle-même et ne périme pas quand une valeur
        s'ajoute. Erreur bloquante et non avertissement : une valeur inconnue
        produirait du C qui ne compile pas, et la panne apparaîtrait sur la
        ligne générée au lieu de sa cause."""
        valid = HARDWARE_ENUMS.get(domain, {})
        if name.lower() not in valid:
            self.errors.append(CheckError(
                "error",
                f"{call_key}('{name}'): unknown value '{name}'. "
                f"Valid values: {', '.join(sorted(valid))}.",
            ))


# ─── Validation par domaine ───────────────────────────────────────
# Un domaine → comment vérifier que le nom cité existe. Table et non chaîne
# d'`elif` : elle se compare à `ALL_DOMAINS` au build
# (`validator._check_api_domains`). Un domaine sans entrée ici n'était validé
# par RIEN, en silence : l'erreur n'apparaissait qu'à la compilation C.
#
# Signature uniforme (checker, clé d'appel, valeur, param) : seul `_check_text`
# lit le `param`, mais une signature à géométrie variable redonnerait une table
# qu'on ne peut pas parcourir.
#
# Signature : (checker, clé d'appel, littéral, Param, args de l'appel). Le
# dernier n'intéresse qu'`image_state`, dont la validité dépend d'un AUTRE
# argument : mais il est passé à tous plutôt que réservé à celui-là : un
# contrôle qui aurait besoin du contexte de son appel ne devrait pas avoir à
# changer le contrat de la table pour l'obtenir.
_DOMAIN_CHECKS: dict = {
    DOMAIN_ANIM:    lambda c, key, val, p, a: c._check_anim(key, val),
    DOMAIN_SPRITE_ID: lambda c, key, val, p, a: c._check_sprite_id(key, val),
    DOMAIN_BOX_ID: lambda c, key, val, p, a: c._check_box_id(key, val),
    DOMAIN_SFX:     lambda c, key, val, p, a: c._check_sfx(key, val),
    DOMAIN_MUSIC:   lambda c, key, val, p, a: c._check_music(key, val),
    DOMAIN_JINGLE:  lambda c, key, val, p, a: c._check_jingle(key, val),
    DOMAIN_KEY:     lambda c, key, val, p, a: c._check_key(key, val),
    DOMAIN_AXIS:    lambda c, key, val, p, a: c._check_axis(key, val),
    DOMAIN_INPUT_SEQUENCE: lambda c, key, val, p, a: c._check_sequence_name(key, val),
    DOMAIN_TEXT:    lambda c, key, val, p, a: c._check_text(key, val, p.literal_ok),
    DOMAIN_FONT:    lambda c, key, val, p, a: c._check_font(key, val),
    DOMAIN_PALETTE: lambda c, key, val, p, a: c._check_palette(key, val),
    DOMAIN_UI_ELEMENT: lambda c, key, val, p, a: c._check_ui_element(key, val),
    DOMAIN_IMAGE_STATE: lambda c, key, val, p, a: c._check_image_state(key, val, a),
    DOMAIN_SCENE:   lambda c, key, val, p, a: c._check_scene(key, val),
    DOMAIN_LANG:    lambda c, key, val, p, a: c._check_lang(key, val),
    DOMAIN_CAMERA:  lambda c, key, val, p, a: c._check_camera(key, val),
    DOMAIN_SOUND_BOX_STATE:  lambda c, key, val, p, a: c._check_box_state(
        key, val, c.ctx.sound_box_state_names),
    DOMAIN_JINGLE_BOX_STATE: lambda c, key, val, p, a: c._check_box_state(
        key, val, c.ctx.jingle_box_state_names),
    DOMAIN_MUSIC_BOX_TRIGGER: lambda c, key, val, p, a: c._check_sound_trigger(key, val),
    DOMAIN_MUSIC_SECTION: lambda c, key, val, p, a: c._check_music_section(key, val),
    DOMAIN_PREFAB:  lambda c, key, val, p, a: c._check_prefab(key, val),
    DOMAIN_ACTOR:   lambda c, key, val, p, a: c._check_actor(key, val),
    DOMAIN_ACTOR_NAME:     lambda c, key, val, p, a: c._check_actor_name(key, val),
    DOMAIN_BOX_TAG: lambda c, key, val, p, a: c._check_box_tag(key, val),
    DOMAIN_AREA_NAME: lambda c, key, val, p, a: c._check_area_name(key, val),
    DOMAIN_PATH_NAME: lambda c, key, val, p, a: c._check_path_name(key, val),
    DOMAIN_GLOBAL:  lambda c, key, val, p, a: c._check_global(key, val),
    DOMAIN_SEQUENCE: lambda c, key, val, p, a: c._check_sequence(key, val),
    # Énumérations matérielles : une seule vérification pour les six, puisque
    # `HARDWARE_ENUMS` porte déjà l'ensemble valide de chacune. Un domaine
    # d'énumération ajouté à `api.py` est donc contrôlé sans qu'on touche ici.
    DOMAIN_OBJ_MODE:   lambda c, key, val, p, a: c._check_hw_enum(key, val, DOMAIN_OBJ_MODE),
    DOMAIN_DIRECTION:  lambda c, key, val, p, a: c._check_hw_enum(key, val, DOMAIN_DIRECTION),
    DOMAIN_WIN_REGION: lambda c, key, val, p, a: c._check_window(key, val),
    DOMAIN_BLEND_MODE: lambda c, key, val, p, a: c._check_hw_enum(key, val, DOMAIN_BLEND_MODE),
    DOMAIN_BLEND_SIDE: lambda c, key, val, p, a: c._check_hw_enum(key, val, DOMAIN_BLEND_SIDE),
    DOMAIN_EASE:       lambda c, key, val, p, a: c._check_hw_enum(key, val, DOMAIN_EASE),
}

# Cinq de ces domaines étaient auparavant vérifiés par un contrôle accroché au
# NOM DE L'APPEL (`scene.switch`, `actor.get`, `global.*`, `const.get`) : une
# seconde fonction prenant le même domaine n'aurait rien déclenché, et
# `actor.spawn` n'était vérifié nulle part. Ils sont maintenant vérifiés par
# leur domaine, comme les autres. Ce qui reste accroché à un appel précis dans
# `_check_call_expr` ne porte plus sur un nom : le numéro d'emplacement d'un
# `save.*` (`global.get`/`set` et `const.get` ont depuis quitté RUNTIME_API,
# remplacés par l'accès pointé : chantier global/const).

# Domaines connus mais délibérément NON validés : la troisième case du contrôle
# de couverture (`validator._check_api_domains`), qui distingue « traité
# ailleurs » de « oublié ». Vide aujourd'hui : `tag` l'occupait au motif que
# `ACTOR_*` serait un espace ouvert, ce qui était faux : l'espace est celui des
# acteurs de scène et des prefabs, parfaitement énumérable, et c'est `BOXTAG_*`
# (champ libre d'une box de collision) qui ne l'est pas. La case reste, elle
# n'est pas un oubli : le prochain domaine sans liste de référence s'y range.
_DOMAINS_UNCHECKED: frozenset = frozenset()


def _prop_label(receiver: str, p) -> str:
    """`self.name` lu sur `other` s'annonce « other.name ».

    Le catalogue range les propriétés d'actor sous la clé `self.<champ>` : une
    clé, pas une restriction (cf. expr_types.resolve_prop) : et un message qui
    reprendrait la clé telle quelle citerait à l'auteur une ligne qu'il n'a pas
    écrite."""
    return f"{receiver}.{p.lua_name.split('.', 1)[1]}"


_COMPARISON_OPS = frozenset({"==", "~=", "<", "<=", ">", ">="})

# Type de paramètre du catalogue → (ce qui s'écrit dans le message, clés de `_arg_kind`
# acceptées). Les vecteurs n'y figurent pas : `_check_args` les juge avec `infer_vec_type`.
# Une référence de boîte ou un appel `actor:get` valent un acteur (`hb:overlaps(other)`).
_PARAM_TYPE_RULES: dict = {
    "int":         ("a number", {"number"}),
    "bool":        ("a boolean (true or false)", {"bool"}),
    "str":         ("a string", {"string"}),
    "str_literal": ("a string", {"string"}),
    "actor":       ("an actor (or a collision shape)", {"actor", REF_COLLISION_SHAPE}),
    "path":        ("a path", {REF_PATH}),
}


def _domain_example(domain: Optional[str]) -> Optional[str]:
    """Une valeur à MONTRER dans un message, pour un domaine qui en a une liste
    fixe. Rien pour un espace de noms du projet : citer un acteur au hasard
    ferait passer un exemple pour une valeur attendue."""
    valides = HARDWARE_ENUMS.get(domain or "")
    return next(iter(valides)) if valides else None

# Domaines dont le nom appartient au RÉCEPTEUR de l'appel, pas au script qui
# l'écrit. `BuildContext` décrit l'acteur qui EXÉCUTE : ses animations, son
# SoundFX. Un `other:play_anim("walk")` cite donc une ressource que ce script
# ne peut ni vérifier ni résoudre : cf. `_check_args`.
_RECEIVER_DOMAINS: frozenset = frozenset({DOMAIN_ANIM, DOMAIN_SPRITE_ID, DOMAIN_BOX_ID})

_ACTOR_STORED = (
    "`{name}` cannot hold an actor: an array element is stored as an integer and has no actor "
    "type. Keep the actor in a variable of its own (`local last = nil` at the top, assigned in a "
    "handler), or in a `local` inside the handler.")

_ACTOR_TOP_INIT = (
    "`{name}`: a variable at the top of the script is initialised before the scene exists, so it "
    "cannot start as an actor. Declare it `local {name} = nil` and assign it in a handler "
    "(`{name} = actor:get(\"Name\")`); it then keeps the reference from one frame to the next, "
    "and reads as nil once the actor is destroyed.")

# Ce que l'auteur peut faire quand le Build ne sait pas de quel acteur il parle.
_OTHER_ACTOR_HINT = (
    "The build must know which actor this is: reach it by a name written in full "
    "(`actor:get(\"Name\")`, `actor:spawn(\"Name\", pos)`, or `self.Child`) and keep it in a "
    "`local`. With `actor:get(i)` or a computed name, the actor is only known at run time.")


def covered_domains() -> frozenset:
    """Domaines dont le checker sait quoi faire : validés, ou explicitement
    laissés de côté.

    Rendus par une fonction et non par les tables elles-mêmes : le contrôle
    (`validator._check_api_domains`) demande « ce domaine t'est-il connu ? »,
    pas la mécanique interne. Les tables restent privées."""
    return frozenset(_DOMAIN_CHECKS) | _DOMAINS_UNCHECKED


# ─── Point d'entrée public ────────────────────────────────────────

def _mentions_self(node) -> bool:
    """Le nom `self` figure-t-il quelque part dans cet arbre ? Parcours générique des
    dataclasses de l'AST : un `self` peut être récepteur, cible d'assignation ou
    opérande, et aucun de ces cas ne doit passer entre les mailles."""
    if isinstance(node, ExprName):
        return node.name == "self"
    if isinstance(node, (list, tuple)):
        return any(_mentions_self(n) for n in node)
    if is_dataclass(node):
        return any(_mentions_self(getattr(node, f.name)) for f in fields(node))
    return False


def uses_self(script: LuaScript) -> bool:
    """Ce script écrit-il `self`, dans un corps ou comme nom de paramètre ?"""
    return (any("self" in fn.params for fn in script.functions)
            or _mentions_self(script))


def check(script: LuaScript, ctx: BuildContext, check_event_names: bool = True) -> list[CheckError]:
    errors = Checker(ctx).check(script, check_event_names)
    # Les diagnostics parlent au script tel que l'auteur l'a ÉCRIT : `sfx:play('Bip')`, pas la
    # clé `sfx.play` du catalogue (cf. `api.modernize_message`).
    for err in errors:
        err.message = modernize_message(err.message)
    return errors
