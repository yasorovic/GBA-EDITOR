"""
editor/scripting/codegen.py : Transpileur AST normalisé → C.

Reçoit un LuaScript (parser.py) et un CodegenContext (informations de
build) et produit le source C d'un fichier actor_<Name>.c.

Règles de génération :
  - Variables locales top-level  → static <type> <name>; (scope fichier)
  - … sauf pour le script d'un prefab, où celles que le script ÉCRIT deviennent un
    champ de sa structure d'état, rangée dans le bloc de l'emplacement (g_obj_state)
  - Variables globales (globals.h) → accès direct par nom
  - self:method(args)  → actor_method(self, args) via RUNTIME_API
  - module.func(args)  → func_c(args) via RUNTIME_API
  - Opérateurs Lua     → opérateurs C (and→&&, or→||, ~=→!=, not→!)
  - Strings d'args API → constantes entières (ANIM_*, SFX_*, BTN_*, ACTOR_*)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .parser import (
    LuaScript, LuaFunction, LuaLocal,
    StmtCall, StmtAssign, StmtLocalAssign, StmtIf, StmtWhile,
    StmtForNum, StmtReturn, StmtBreak, StmtUnsupported,
    ExprNumber, ExprBool, ExprNil, ExprString, ExprName, ExprUnsupported,
    ExprIndex, ExprIndexAt, ExprTable, ExprInvoke, ExprCall, ExprBinop, ExprUnop,
    array_dims, grid_dims, require_target, DATA_NS, data_grid_ref, data_table_ref,
    assigned_names, sequence_name, signal_name, wait_call, WAIT_FN, WAIT_UNTIL_FN, WAIT_SIGNAL_FN,
    local_names,
)
# Les volumes du modèle sont des POURCENTAGES ; chaque appel maxmod a sa
# propre échelle, et c'est ici qu'on convertit (cf. models/audio.py).
from core.app_info import APP_NAME
from codegen.c_names import c_ident
from core.lua_scripts import require_name
from core.models.audio import (
    volume_to_effect, volume_to_module, pitch_to_rate, panning_to_hardware,
    volume_to_effect_expr, volume_to_module_expr, pitch_to_rate_expr,
    panning_to_hardware_expr, tempo_to_module, pitch_to_module,
    tempo_to_module_expr, pitch_to_module_expr,
)
from .api import (
    RUNTIME_API, EVENT_C_SIGNATURES, KNOWN_EVENTS, ApiFunc, REF_TYPE_TABLE,
    KNOWN_EVENTS_BY_KIND, OWNER_KINDS_WITH_SELF, scene_event_sig,
    DOMAIN_OBJ_MODE, DOMAIN_DIRECTION, DOMAIN_WIN_REGION,
    DOMAIN_BLEND_MODE, DOMAIN_BLEND_SIDE, DOMAIN_EASE,
    hardware_enum_constant,
    DOMAIN_ANIM, DOMAIN_SPRITE_ID, DOMAIN_SFX, DOMAIN_MUSIC, DOMAIN_JINGLE, DOMAIN_KEY, DOMAIN_AXIS,
    DOMAIN_INPUT_SEQUENCE,
    DOMAIN_ACTOR_NAME, DOMAIN_SCENE, DOMAIN_LANG,
    DOMAIN_SOUND_BOX_STATE, DOMAIN_JINGLE_BOX_STATE, DOMAIN_MUSIC_BOX_TRIGGER,
    DOMAIN_MUSIC_SECTION, music_section_constant,
    DOMAIN_CAMERA, camera_constant, DOMAIN_BOX_ID, DOMAIN_BOX_TAG, box_tag_constant, DOMAIN_AREA_NAME, area_name_constant,
    DOMAIN_PATH_NAME, path_name_constant,
    window_region_constant,
    DOMAIN_TEXT, DOMAIN_FONT, DOMAIN_IMAGE_STATE,
    DOMAIN_PALETTE, DOMAIN_UI_ELEMENT, ui_list_constant,
    ref_member, ref_upcast, ref_constant, REF_ACTOR, REF_UI_ELEMENT, REF_TEXT_BOX,
    REF_COLLISION_SHAPE, COLLISION_EVENTS, BOX_PARAMS, REF_AREA, AREA_EVENTS, AREA_PARAM,
    DOMAIN_PREFAB, DOMAIN_ACTOR, DOMAIN_GLOBAL, DOMAIN_SEQUENCE,
    anim_constant, sprite_id_constant, sfx_constant, music_constant, key_constant, actor_name_constant, scene_constant,
    text_constant, font_constant, region_constant, anon_text_key, palette_constant,
    lang_constant,
    image_constant, image_state_constant, ui_element_constant,
    SCREEN_CONSTANTS,
)
from .checker import check as _lua_check, BuildContext as _BuildContext
from .expr_types import (VEC_CONSTRUCTORS, VEC_FUNCTIONS, C_TYPES,
                         infer_vec_type, infer_ref_type, resolve_prop, element_of,
                         literal_actor_library, literal_actor_target, EXPORT_SCALARS,
                         EXPORT_COMPOSITES, EXPORT_NAMED, EXPORT_ACCESSIBLE, held_actor_refs,
                         ACTOR_NAV_PROPS, child_of_ref, RefEnv)


# ─── Types C des variables exposées (table `exports`) ─────────────
# Le type déclaré dans le .lua pilote la déclaration C émise. Le moteur est
# entièrement entier, aucun float dans runtime/, donc `float` devient un int
# (le parser tronque déjà les littéraux, cf. ExprNumber). TOUS les types
# scalaires tombent sur un `int` : un `*_ref` est un index/handle (SFX_*,
# SCENE_IDX_*, ACTOR_*) et une `string` est un index de la table de textes
# (TEXT_*, entrée anonyme) : la résolution éditeur/spawn → valeur d'instance
# est câblée par le résolveur de lua_compiler (chantier « Les exports de
# script »). Rien n'est plus déclaré `const char *` : une string qui reste
# brute ne pourrait alimenter aucun appel du moteur (text.draw prend un index).
_EXPORT_C_TYPE: dict[str, str] = {
    "int":       "int",
    "float":     "int",
    "bool":      "int",
    "enum":      "int",
    "actor_ref": "int",
    "scene_ref": "int",
    "sfx_ref":   "int",
    "string":    "int",
}
# Types composites : pas de scalaire C, mais un type composé du moteur (Vec2/
# Vec3/Rect, cf. expr_types.C_TYPES). Déclarés dès qu'une valeur d'instance les
# résout (export_inits), sinon laissés en commentaire.
_EXPORT_COMPOSITE = ("vec2", "vec3", "rect")

# Les verbes du CYCLE DE VIE d'un acteur : ils s'appliquent aussi à un acteur désactivé (qu'on réactive,
# ou qu'on détruit). Tout autre verbe d'acteur agit dans le jeu et exige un acteur actif.
_LIFECYCLE_VERBS = frozenset({"activate", "deactivate", "destroy"})

# Types d'export réglables par instance (au build pour un posé, au spawn pour un
# poolé). Tous les types câblés : les scalaires tombent sur un `int`, les
# composites sur un Vec2/Vec3/Rect. Cf. chantier « Les exports de script ».
_EXPORT_SETTABLE = frozenset({
    "int", "float", "bool", "enum",
    "string", "actor_ref", "scene_ref", "sfx_ref",
    "vec2", "vec3", "rect",
})

# Ce qu'un champ d'état pèse par instance. Tout est aligné sur 4 octets côté
# ARM, donc la somme des champs est la taille de la structure : ce que le build
# annonce pour un prefab poolé (cf. CodeGen._emit_pool_state).
_STATE_BYTES = {"vec2": 8, "vec3": 12, "rect": 16}

# Les mêmes poids, lus par le TYPE C du champ : l'état d'une séquence est décrit
# par son type C (cf. `_lifted_types`), pas par le nom de type Lua.
_STATE_BYTES_BY_CTYPE = {C_TYPES[k]: v for k, v in _STATE_BYTES.items()}
# Un composite s'initialise par `{0}`, un scalaire par `0`.
_C_COMPOSITES = frozenset(_STATE_BYTES_BY_CTYPE)


def export_setter_c_type(export_type: str) -> str:
    """Type C de l'argument d'un setter de spawn pour cet export : un scalaire
    câblé passe un `int` (index/handle ou entier), un composite passe son
    Vec2/Vec3/Rect. Un seul endroit, partagé par la DÉFINITION du setter (dans
    le `.c` du prefab) et son EXTERN (dans le `.c` du spawner) : sinon les deux
    déclarations divergeraient sur le type et le C ne lierait pas."""
    return C_TYPES.get(export_type, "int") if export_type in _EXPORT_COMPOSITE else "int"


# ─── Séquences : découpage ────────────────────────────────────────

@dataclass
class _Step:
    """Une tranche de séquence : soit du code, soit une attente."""
    kind:  str          # "body" | WAIT_FN | WAIT_UNTIL_FN | WAIT_SIGNAL_FN
    stmts: list = field(default_factory=list)   # kind == "body"
    arg:   Any = None                            # l'attente : durée ou condition
    targets: list = field(default_factory=list)  # sorties de wait_signal
    # Dernière tranche du corps d'une boucle bornée : au lieu
    # de passer à la tranche suivante, on incrémente le compteur et on REVIENT
    # en arrière tant qu'il reste des tours. Porté par la tranche plutôt que
    # par une tranche à part, pour que la boucle ne coûte PAS une frame de
    # plus par tour : un `case` rend la main, donc un `case` de bouclage se
    # paierait à chaque itération.
    loop_back: Any = None    # _LoopBack | None


@dataclass
class _LoopBack:
    """De quoi refermer une boucle bornée : `for var = start, stop [, step]`.

    `stop` est soit un entier écrit en clair (replié à l'émission), soit le
    nom du champ d'état où sa valeur a été rangée AU DÉBUT de la boucle : Lua
    n'évalue la borne qu'une fois, et la ré-évaluer à chaque tour donnerait un
    comportement différent le jour où elle change en cours de route."""
    var:   str          # champ d'état du compteur
    stop:  Any          # int littéral, ou nom de champ d'état
    step:  int          # le pas, écrit en clair (cf. checker._check_for_step)
    back:  int          # rang de la tranche où reprendre


@dataclass
class _SequencePlan:
    name:    str                # "intro"
    steps:   list               # list[_Step], numérotées 1..N à l'émission
    lifted:  list               # noms des locals qui traversent une attente
    timer:   bool               # au moins un wait(n) → un compteur partagé
    # Les locals hissés qui tiennent un ACTEUR : rangés en RÉFÉRENCE (un entier,
    # cf. `actor_ref_make`), comme une variable de tête, parce qu'un pointeur ne
    # survit pas à l'image (l'emplacement peut changer de main pendant l'attente).
    lifted_actors: set = field(default_factory=set)


def _local_assigns(stmts):
    """Les `local x = …` d'un corps, dans l'ordre de la source, blocs imbriqués
    compris. Sert à typer les locals d'une séquence AVANT de l'émettre."""
    for s in stmts or ():
        if isinstance(s, StmtLocalAssign):
            yield s
        elif isinstance(s, StmtIf):
            yield from _local_assigns(s.then)
            for _cond, body in s.elseifs:
                yield from _local_assigns(body)
            yield from _local_assigns(s.else_)
        elif isinstance(s, (StmtWhile, StmtForNum)):
            yield from _local_assigns(s.body)


def referenced_names(nodes) -> set[str]:
    """Tous les noms LUS ou ÉCRITS dans ces statements/expressions.

    Sert à une seule question : ce `local` est-il encore regardé APRÈS une
    attente ? Si oui il doit survivre, donc vivre dans l'état de la séquence."""
    found: set[str] = set()

    def expr(e):
        if e is None:
            return
        if isinstance(e, ExprName):
            found.add(e.name)
        elif isinstance(e, ExprIndex):
            expr(e.obj)
        elif isinstance(e, ExprIndexAt):
            expr(e.obj); expr(e.index)
        elif isinstance(e, ExprBinop):
            expr(e.left); expr(e.right)
        elif isinstance(e, ExprUnop):
            expr(e.operand)
        elif isinstance(e, ExprCall):
            expr(e.func)
            for a in e.args:
                expr(a)
        elif isinstance(e, ExprInvoke):
            expr(e.obj)
            for a in e.args:
                expr(a)
        elif isinstance(e, ExprTable):
            for it in e.items:
                expr(it)

    def walk(stmts):
        for s in stmts:
            if isinstance(s, StmtCall):
                expr(s.call)
            elif isinstance(s, StmtLocalAssign):
                expr(s.value)
            elif isinstance(s, StmtAssign):
                expr(s.target); expr(s.value)
            elif isinstance(s, StmtIf):
                expr(s.cond); walk(s.then)
                for c, b in s.elseifs:
                    expr(c); walk(b)
                walk(s.else_)
            elif isinstance(s, StmtWhile):
                expr(s.cond); walk(s.body)
            elif isinstance(s, StmtForNum):
                expr(s.start); expr(s.stop); expr(s.step); walk(s.body)
            elif isinstance(s, StmtReturn):
                for v in s.values:
                    expr(v)

    walk(nodes)
    return found



# ─── Contexte de génération ───────────────────────────────────────

@dataclass
class CodegenContext:
    """
    Informations fournies par build.py pour la génération du C.
    Permet de résoudre les constantes (ANIM_*, SFX_*…) à la compilation.
    """
    actor_name:   str            # "Hero" : utilisé comme préfixe C
    actor_sym:    str            # "Hero" nettoyé pour C (ex: "Mon_Hero")
    anim_names:   list[str]      # ["idle", "walk", "attack"] : depuis SpriteAsset
    sfx_names:    list[str]      # noms des Sfx du projet
    music_names:  list[str]      # noms des modules du projet (musiques ET jingles)
    global_names: set[str]       # noms des variables globales (depuis globals.h)
    const_names:  set[str]       # noms des constantes (depuis constants.h)
    all_actor_syms: list[str]    # tous les acteurs de la scène
    # Les ENFANTS de ce propriétaire, nom Lua → expression C qui les désigne.
    # `self.bras` s'y lit : pour un acteur de scène c'est
    # une constante `&g_actors[ACTOR_*]`, pour la racine d'un prefab poolé un
    # décalage constant dans son groupe (`self + 2`). Résolu au BUILD dans
    # les deux cas : un enfant se NOMME, il ne se construit pas.
    child_refs: dict = field(default_factory=dict)
    # Les sprites de chaque enfant (`SpriteLibrary`), nom Lua → bibliothèque : l'état cité
    # dans `self.bras:play_anim("tir")` se range dans le sprite de l'ENFANT.
    child_sprites: dict = field(default_factory=dict)
    # Les sprites de l'acteur que `actor:get("X")` (acteurs de la scène) ou `actor:spawn("X")`
    # (prefabs) désigne par un littéral : nom -> bibliothèque. Un état cité sur la référence
    # se range dans le sprite de CET acteur.
    actor_sprites: dict = field(default_factory=dict)
    prefab_sprites: dict = field(default_factory=dict)
    # Les parties de chaque prefab segmenté : prefab -> { partie -> rang dans le groupe }, et leurs sprites. `boss.Canon`
    # (`boss` tenant une instance de ce prefab) s'y résout au build, comme `self.Canon` pour le script du prefab.
    prefab_children: dict = field(default_factory=dict)
    prefab_child_sprites: dict = field(default_factory=dict)
    # Idem pour les acteurs POSÉS qui ont des enfants de scène : acteur -> { enfant -> expression C de son adresse }, et leurs sprites.
    actor_children: dict = field(default_factory=dict)
    actor_child_sprites: dict = field(default_factory=dict)
    # Les exports de chaque acteur posé de la scène : nom -> { export -> {"type", "values"} }.
    # Ceux des prefabs sont dans `spawn_exports`.
    actor_exports: dict = field(default_factory=dict)
    # Les acteurs posés qui sont des INSTANCES d'un modèle (cf. `pool_model.model_members`) : nom de
    # l'acteur -> symbole du modèle. Ils n'ont pas de code à eux : leurs accesseurs d'export sont
    # ceux du modèle (`<Scène>_<Prefab>_get_<export>`).
    actor_models: dict = field(default_factory=dict)
    # Parmi `music_names`, les modules de assets/jingles/ : `music.jingle` n'accepte qu'eux.
    jingle_names: list[str] = field(default_factory=list)
    # Les noms de section des musiques, TRIÉS : l'index est la constante `MSEC_*` (cf.
    # `core/music_structure.music_section_names`, qui est aussi la clé de la table de main.c).
    music_section_names: list[str] = field(default_factory=list)
    # Fonctions citées par une frame de sprite : elles sont appelées depuis
    # main.c et doivent donc rester publiques, pas devenir des helpers static.
    frame_event_names: list[str] = field(default_factory=list)
    signal_ids: dict[str, int] = field(default_factory=dict)
    # `id` des composants sprite de ce propriétaire (ses apparences), dans l'ordre :
    # SPRITE_<ACTEUR>_<ID> = le rang que `OamEntry.appearance` désigne.
    sprite_ids: list[str] = field(default_factory=list)
    # Ids des CollisionShapeComponent, dans l'ordre de `Actor.collision.boxes`.
    box_ids: list[str] = field(default_factory=list)
    # Porteur à PLUSIEURS apparences : `anim_names` est l'UNION des noms d'état de
    # leurs sprites, et `anim_maps[a][k]` le rang de l'état `anim_names[k]` dans le
    # sprite de l'apparence `a` (255 = cet état n'existe pas dans ce sprite). Vide
    # pour un porteur à une apparence : `anim_names` est alors ses états, tels quels.
    anim_maps: list[list[int]] = field(default_factory=list)
    # Famille du PROPRIÉTAIRE du script : "actor" | "prefab" | "scene" | "camera" | "area". Elle
    # décide de tout ce qui dépend d'où le script est attaché : l'existence de `self`
    # (`has_self`), les événements admis (`KNOWN_EVENTS_BY_KIND`) et, sans `self`, le mot
    # du symbole C émis (`<sym>_scene_on_update` / `<sym>_camera_on_update`). Une caméra a
    # les mêmes points d'entrée qu'une scène et emprunte donc le même chemin.
    owner_kind: str = "actor"
    # Script d'une Area (`owner_kind == "area"`) : la référence de CETTE Area (son rang dans `g_areas` plus un). `self` y est
    # une constante du fichier, puisque le script est compilé une fois par Area.
    area_ref: int = 0
    behavior_paths: dict | None = None  # {nom: fichier} des behaviors du projet, pour résoudre les require()
    # {nom logique: fichier}. Le vieux champ ci-dessus reste un repli pour les
    # tests et anciens appelants.
    module_paths: dict | None = None
    # Prefab : les variables de tête que le script ÉCRIT deviennent un champ de sa structure d'état,
    # rangée dans le bloc de l'emplacement de chaque instance (cf. _emit_pool_state).
    is_pooled: bool = False
    # Valeurs d'export résolues PAR INSTANCE (chantier « Les exports de script »).
    # nom d'export → initialiseur C déjà prêt, calculé par lua_compiler : l'override
    # d'instance (`ScriptComponent.exports_values`) s'il existe, sinon le `default`
    # du script, résolu selon le type (bool/enum → entier). Ne couvre que les types
    # entiers du premier jet (int/bool/float/enum) ; vide pour un prefab poolé
    # (D2 = tranche suivante). `_local_decl` s'en sert comme initialiseur prioritaire.
    export_inits: dict = field(default_factory=dict)
    # Exports RÉGLABLES d'un prefab, pour la table d'`actor:spawn("X", pos, {k=v})`
    # (chantier « Les exports de script », tranche poolé). nom de prefab → { nom
    # d'export → {"type": t, "values": [...]} }. Sert au spawner à résoudre une
    # valeur (bool→0/1, enum→index) et à nommer le setter. Rempli par lua_compiler.
    spawn_exports: dict = field(default_factory=dict)
    # Symbole C de la scène qui compile ce script. Les pools
    # étant per-scène, `actor:spawn("Bullet")` cible `spawn_<Scène>_Bullet` : il
    # faut donc savoir DANS QUELLE scène on compile. "" pour les unités partagées
    # (caméras) qui ne peuvent pas résoudre une scène : spawn y est refusé.
    scene_sym: str = ""
    scene_names: list[str] = field(default_factory=list)  # noms de scènes du projet
    sfx_component_name: Optional[str] = None  # Sfx lié au SoundFxComponent de cet actor (si présent)
    # Les triggers AUTOMATIQUES (on_spawn/on_destroy/un nom de bouton ou
    # d'action) ne passent plus par ici : `runtime_codegen` les injecte directement au site d'appel
    # connu au build, pour qu'ils marchent aussi sur un actor SANS script (cf.
    # `SFX_AUTO_TRIGGERS`, core/models/components.py). Seul `self:play_sfx()`
    # (déclenchement manuel depuis un script) reste résolu ici.
    sfx_volumes: dict = field(default_factory=dict)  # {nom Sfx: volume EN %} : converti à l'émission
    music_info: dict = field(default_factory=dict)
    jingle_policy: dict = field(default_factory=dict)   # {nom de jingle: (code, niveau 0-1024, remontée en frames)} : cf. `Jingle.runtime_policy`
    # {nom d'état: rang dans SA boîte}, par famille, et {déclencheur: rang}
    sound_box_states: dict = field(default_factory=dict)
    jingle_box_states: dict = field(default_factory=dict)
    music_box_triggers: dict = field(default_factory=dict)
    text_keys:  list[str] = field(default_factory=list)  # clés de la table de textes (ordre = index C)
    string_globals: frozenset = frozenset()  # globales de type string (valeur = index de texte)
    lang_codes: list[str] = field(default_factory=list)  # langues déclarées (ordre = index g_lang), [] en monolingue
    font_names: list[str] = field(default_factory=list)  # polices encodables (ordre = index dans g_fonts)
    palette_names: list[str] = field(default_factory=list)  # catalogue de couleurs (ordre = index dans g_palettes)
    region_names: list[str] = field(default_factory=list)  # emplacements de texte (ordre = index dans g_ui_regions)
    # Panneaux marqués LISTE (ordre = index dans g_ui_lists)
    ui_list_names: list[str] = field(default_factory=list)
    image_names:  list[str] = field(default_factory=list)  # images d'interface (ordre = index dans g_ui_images)
    # TOUS les éléments d'UI, tous types confondus (ordre = index dans la table
    # de visibilité plate, UIELEM_*) : cf. Project.all_elements.
    element_names: list[str] = field(default_factory=list)
    # nom d'élément → type de référence que `interface:get(nom)` rend (`list`, `image`,
    # `textBox`, `ui_element`) : le même dictionnaire que `BuildContext.ref_kinds` :
    # le type jugé par le checker et la constante émise par le codegen parlent du même élément.
    ref_kinds: Optional[dict] = None
    # nom simple écrit dans le script -> symbole projet qualifié (`layout.nom`).
    # Le checker reste local à la scène, tandis que les tables C sont globales.
    ui_ref_symbols: dict = field(default_factory=dict)
    # {nom d'image: [noms d'état de SON sprite]} : un état n'a de sens que dans
    # un sprite, et c'est l'image que le script nomme (cf. api.image_state_constant).
    image_states: dict = field(default_factory=dict)
    # Tables de données : {nom: (noms de colonnes, nombre de lignes)}. Le nombre
    # de lignes sert à `#data.X`, qui est une constante de compilation comme
    # `#t` sur un tableau : la taille est connue, elle n'est rangée nulle part.
    data_tables: dict = field(default_factory=dict)
    # Grilles de valeurs lisibles de la scène : nom -> `GridAccess` (qui porte la
    # géométrie ET les noms C, cf. codegen/runtime_codegen/grids.py).
    scene_grids: dict = field(default_factory=dict)
    # Sauvegarde : deux faits du projet, portés jusqu'ici pour que le checker des
    # BEHAVIORS (relancé depuis ce contexte-ci) voie ce que voit celui des
    # acteurs. Sans eux, `save:write(7)` passerait dans un behavior et pas dans
    # un script d'acteur, ce qui serait incompréhensible.
    save_slots: Optional[int] = None
    has_persistent: Optional[bool] = None
    # {nom d'accord : masque C}, dérivé des `InputBinding` du projet : un
    # simple ET de boutons (cases à cocher), plus de mini-langage ici depuis
    # la décision du 2026-09-27. Les boutons physiques restent
    # résolus par `key_constant`.
    input_masks: dict = field(default_factory=dict)
    # {nom de séquence : (tables C, longueurs, fenêtre)} : le mini-langage
    # complet reste réservé aux séquences (`InputSequence`), lu par
    # `get_sequence` (cf. `codegen/runtime_codegen/input_layout.py`).
    input_sequences: dict = field(default_factory=dict)
    # Nom d'accord interrogé par `buffered()` → index de bit dans le bitset
    # `_g_input_buffered_consumed`. Absent = jamais bufferisé, aucun coût.
    input_buffered_bits: dict = field(default_factory=dict)
    # Nom d'axe (built-in "horizontal"/"vertical" ou `InputAxis` déclaré) →
    # (masque C négatif, masque C positif), pour `get_axis`.
    input_axes: dict = field(default_factory=dict)
    # Pour que gcc cite le SCRIPT et non le `.c` généré : `lua_file` est le script source,
    # `c_file` le fichier C qu'on écrit. Vides, aucune directive `#line` n'est émise (le C
    # d'un test unitaire reste tel quel).
    lua_file: str = ""
    c_file:   str = ""

    @property
    def has_self(self) -> bool:
        """Ce script a-t-il une instance attachée à désigner ? Un acteur ou un prefab, oui ;
        une scène ou une caméra, non : le C émis n'a alors pas de paramètre `Actor* self`."""
        return self.owner_kind in OWNER_KINDS_WITH_SELF


# ─── Générateur ───────────────────────────────────────────────────

# Marqueur d'une ligne à remplacer, à la toute fin, par `#line <n> "<fichier .c>"`. Le numéro
# n'est connu qu'une fois le texte final assemblé (l'état par instance est inséré après coup).
_LINE_RESET = "/*@@line-reset@@*/"


def _c_octal(data: bytes) -> str:
    r"""Des octets en échappements octaux à trois chiffres : contrairement à `\x`, ils ne mangent pas le caractère suivant."""
    return "".join(f"\\{b:03o}" for b in data)


# Un échappement Lua, ou un `"` nu, ou tout autre caractère (laissé tel quel).
_LUA_PIECE = re.compile(
    r"\\(?:(?P<dec>\d{1,3})|x(?P<hex>[0-9A-Fa-f]{2})|u\{(?P<uni>[0-9A-Fa-f]+)\}|(?P<skip>z\s*)"
    r"|(?P<nl>\r\n|\n\r|\n|\r)|(?P<other>.))|(?P<quote>\")", re.S)


def _c_quoted(raw: str) -> str:
    r"""Un littéral Lua (`ExprString.value`, gardé tel qu'écrit : `\n` et `\"` restent des échappements)
    en chaîne C entre guillemets. Un `"` nu, dans une chaîne Lua à apostrophes, est à échapper. Les échappements que
    Lua et C lisent différemment sont réécrits : `\65` est DÉCIMAL en Lua (octal en C), `\xHH`, `\u{…}` et `\z`
    n'ont pas d'équivalent exact en C."""
    def convert(m):
        if m["dec"] is not None:
            return _c_octal(bytes([int(m["dec"]) & 0xFF]))
        if m["hex"] is not None:
            return _c_octal(bytes([int(m["hex"], 16)]))
        if m["uni"] is not None:
            return _c_octal(chr(int(m["uni"], 16)).encode("utf-8", "surrogatepass"))
        if m["skip"] is not None:
            return ""
        if m["nl"] is not None:
            return "\\n"
        if m["quote"] is not None:
            return '\\"'
        return m.group(0)
    return '"' + _LUA_PIECE.sub(convert, raw) + '"'


def _c_file_name(name: str) -> str:
    """Un nom de fichier sûr dans une chaîne C de directive `#line`."""
    return name.replace("\\", "/").replace('"', "")


def _resolve_line_resets(code: str, c_file: str) -> str:
    """Remplace chaque marqueur par une directive qui rend gcc à son vrai fichier, à sa vraie
    ligne : la directive occupe la ligne i+1, la suivante est donc i+2."""
    if _LINE_RESET not in code:
        return code
    lines = code.split("\n")
    for i, text in enumerate(lines):
        if text == _LINE_RESET:
            lines[i] = f'#line {i + 2} "{_c_file_name(c_file)}"'
    return "\n".join(lines)


class CodeGen:

    def __init__(self, ctx: CodegenContext):
        self.ctx   = ctx
        self._lines: list[str] = []
        self._indent = 0
        self._lua_file = ctx.lua_file   # le script dont on émet les statements (un behavior le change)
        self._block_depth = 0
        self._required_behaviors: dict[str, str] = {}  # alias Lua → sym C
        self._module_sources: dict[str, tuple] = {}    # cible -> (sym, path, AST, alias->sym)
        self._helpers: dict[str, LuaFunction] = {}
        self._in_helper = False
        # Prefab poolé : état par instance : nom Lua → champ de `<sym>State`.
        # C'est `_state_ref` qui en fait un accès (`_st->fx`), pour que la
        # forme vive à UN endroit. Vide pour un propriétaire unique.
        self._pool_state: dict[str, str] = {}
        self._pool_state_init: str = ""   # « .fx = FX_POP, .fx_t = 0 »
        self.pool_state_bytes: int = 0
        # Séquences : remplis par `_plan_sequences`, avant toute émission.
        self._seq_plans: list = []                 # list[_SequencePlan], ordre source
        self._plan_of: dict[str, _SequencePlan] = {}   # nom de handler → plan
        # (type C, champ, init) de l'état des séquences. Champs de `<sym>State`
        # pour un prefab poolé, statiques de fichier sinon.
        self._state_extra: list[tuple[str, str, str]] = []
        # Actif pendant l'émission d'UNE séquence : ses locals qui traversent
        # une attente, et le champ d'état où ils vivent (cf. _emit_sequence).
        self._local_state: dict[str, str] = {}
        # Le corps en cours d'émission a-t-il touché l'état de l'instance ?
        # C'est ce qui décide de poser `_st` en tête (cf. _close_state_scope).
        self._state_touched: bool = False
        # Tableaux déclarés dans ce script : nom → dimensions. Sert à `#t`, qui
        # est une constante de compilation : la taille fait partie du type, donc
        # elle n'est rangée nulle part à l'exécution.
        self._arrays: dict[str, tuple[int, ...]] = {}
        # Grilles RAM déclarées dans ce script : nom → (cols, rows, step). Comme
        # `_arrays`, c'est de la géométrie connue au build : l'accès par case
        # (`g[x][y]`) et par pixel (`g:at`) et les littéraux `.cols` / `.rows`
        # la lisent ici. Une grille est un `unsigned char[rows*cols]` à plat,
        # pour partager le lecteur `grid_value_at` avec les grilles peintes.
        self._grids: dict[str, tuple[int, int, int]] = {}
        # Locals vec2/vec3 : nom → type. Rempli au fil de l'émission (comme
        # `_arrays` ci-dessus), pour que `_expr` sache émettre `vec2_add(...)`
        # plutôt que `+` sur un `a + b` dont les deux côtés sont des vecteurs.
        # Cf. scripting/vec_types.py : même règle que checker.py.
        self._vec_types: dict[str, str] = {}
        # Étiquettes des exports `enum` : l'index de l'étiquette est la valeur C.
        self._enum_exports: dict[str, list[str]] = {}
        # Locals qui tiennent une référence : nom → type (cf. expr_types).
        self._ref_types: dict[str, str] = RefEnv()
        self._ref_types.child_of = lambda expr: self._child_of(expr) is not None
        # Le script d'une Area : `self` est l'Area elle-même, une référence `area` (jamais un acteur).
        if self.ctx.owner_kind == "area":
            self._ref_types["self"] = REF_AREA
        # Sprites de l'acteur que tient une variable locale (`local b = actor:get("X")`).
        self._ref_libs: dict[str, object] = {}
        # Idem pour l'identité de cet acteur : ("get" | "spawn", nom), qui donne ses exports.
        self._ref_targets: dict[str, object] = {}
        # Accesseurs d'export d'un AUTRE acteur utilisés par ce script : leurs `extern` se posent
        # en tête de fichier une fois le corps émis, quand on sait lesquels servent.
        self._export_externs: dict[str, str] = {}
        # Variables de tête qui tiennent un acteur d'une image à l'autre : stockées en RÉFÉRENCE
        # (un entier, cf. `actor_ref_make`), lues par `actor_ref_get`.
        self._held_refs: set[str] = set()
        # Exports `actor_ref` du script : un entier, l'emplacement de l'acteur posé désigné (-1 : aucun), que le script
        # emploie comme une référence d'acteur, lue par `actor_at`.
        self._export_actors: set[str] = set()
        self._export_extern_mark = 0
        # Le nom de l'élément d'interface qu'un local tient (cf. expr_types.element_of),
        # ou None s'il en tient plusieurs : l'état d'une image se nomme dans SON sprite.
        self._ref_elements: dict[str, Optional[str]] = {}
        self._local_names: set[str] = set()
        self.warnings: list[str] = []  # diagnostics non bloquants (ex: behavior manquant/invalide)

    @property
    def _kinds(self):
        """Nom d'élément d'interface → type de référence (`CodegenContext.ref_kinds`), lu
        dans la mise en page : le même dictionnaire que celui du checker, sans quoi le
        type jugé et la constante émise ne parleraient pas du même élément."""
        return self.ctx.ref_kinds

    def _note_ref(self, name: str, value) -> Optional[str]:
        """Retient le type d'une référence tenue par un `local`, et l'élément d'interface
        qu'elle désigne. Rend le type (None si `value` n'en rend pas une)."""
        rt = infer_ref_type(value, self._kinds, self._ref_types) if value is not None else None
        if rt:
            self._ref_types[name] = rt
            element = element_of(value)
            if name in self._ref_elements and self._ref_elements[name] != element:
                self._ref_elements[name] = None
            else:
                self._ref_elements[name] = element
        return rt

    # ── API publique ──────────────────────────────────────────────

    def generate(self, script: LuaScript) -> str:
        """Retourne le source C complet pour ce script."""
        # Le découpage des séquences vient d'abord : il dit quel état déclarer,
        # et `_emit_locals` en a besoin pour le poser au bon endroit (champ de
        # la structure de pool, ou statique de fichier).
        self._script = script
        self._note_held_refs(script)
        self._export_actors = {loc.name for loc in script.locals if loc.export_type == "actor_ref"}
        for name in self._export_actors:
            self._ref_types[name] = REF_ACTOR
        # Un `local` de tête qui tient une référence (`interface:get`, `sfx.play`) est typé
        # comme dans le checker : sans cela, `zone:clear()` retombait sur une méthode d'acteur.
        for loc in script.locals:
            self._note_ref(loc.name, loc.value)
        self._enum_exports = {loc.name: list(loc.export_values) for loc in script.locals
                              if loc.export_type == "enum" and loc.export_values}
        self._plan_sequences(script)
        self._local_names = local_names(script)
        self._helpers = {fn.name: fn for fn in script.functions
                         if self._is_internal_helper(fn)}
        self._emit_header()
        self._emit_locals(script)
        # Inline des behaviors requis (collectés pendant _emit_locals via StmtLocalAssign)
        self._emit_inlined_behaviors(script)
        self._emit_helper_declarations()
        for fn in self._helpers.values():
            self._emit_helper(fn)
        # Remise à l'état de départ du slot, pour les prefabs poolés (avant les handlers)
        if self.ctx.is_pooled:
            self._emit_init_script_state()
        defined = set()
        for fn in script.functions:
            if fn.name in self._helpers:
                continue
            plan = self._plan_of.get(fn.name)
            if plan is not None:
                self._emit_sequence(plan)
            else:
                self._emit_function(fn)
                defined.add(fn.name)
        self._emit_signal_dispatch(script)
        # Stubs vides pour les events non définis (évite les erreurs de linker)
        known = self._known_hooks()
        for event in known:
            if event not in defined:
                self._emit_stub(event)
        if self._export_externs:
            self._lines[self._export_extern_mark:self._export_extern_mark] = (
                [""] + list(self._export_externs.values()))
        return _resolve_line_resets("\n".join(self._lines) + "\n", self.ctx.c_file)

    def _note_held_refs(self, script: LuaScript) -> None:
        """Les variables de tête qui reçoivent un acteur : typées comme un `local` qui en tient
        un, avec la bibliothèque et l'identité de l'acteur quand tous leurs affectés sont le
        même."""
        for name, values in held_actor_refs(script).items():
            self._held_refs.add(name)
            self._ref_types[name] = REF_ACTOR
            libs = [literal_actor_library(v, self.ctx.actor_sprites, self.ctx.prefab_sprites)
                    for v in values]
            targets = {literal_actor_target(v) for v in values}
            if libs and all(lib is libs[0] and lib is not None for lib in libs):
                self._ref_libs[name] = libs[0]
            if len(targets) == 1 and None not in targets:
                self._ref_targets[name] = next(iter(targets))

    def _is_internal_helper(self, fn: LuaFunction) -> bool:
        known = self._known_hooks()
        return ("." not in fn.name
                and fn.name not in known
                and fn.name not in (self.ctx.frame_event_names or ())
                and sequence_name(fn.name) is None
                and signal_name(fn.name) is None)

    def _helper_signature(self, fn: LuaFunction) -> str:
        params = [f"int {p}" for p in fn.params]
        if self.ctx.has_self:
            params.insert(0, "Actor* self")
        return f"static int {self.ctx.actor_sym}_{fn.name}({', '.join(params) or 'void'})"

    def _emit_helper_declarations(self):
        if not self._helpers:
            return
        self._w("/* Private functions of the script */")
        for fn in self._helpers.values():
            self._w(self._helper_signature(fn) + ";")
        self._w("")

    def _emit_helper(self, fn: LuaFunction):
        self._w(self._helper_signature(fn) + " {")
        self._indent += 1
        mark = self._open_state_scope()
        self._in_helper = True
        self._emit_block(fn.body)
        self._in_helper = False
        # Un helper rend toujours un entier. Ignorer sa valeur est permis et
        # `return` nu reste une sortie valide, avec 0 comme valeur neutre.
        self._w("return 0;")
        self._close_state_scope(mark)
        self._indent -= 1
        self._w("}")
        self._w("")

    # ── Séquences ─────────────────────────────────────────────────

    @staticmethod
    def _literal_int(e) -> Any:
        """La valeur d'un littéral entier, signe compris, sinon None. Même
        lecture que `checker._literal_int` : un `-1` est un moins unaire posé
        sur un nombre, pas un nombre négatif, et les deux doivent en tirer la
        même conclusion sous peine de se contredire."""
        if isinstance(e, ExprNumber):
            return e.value
        if (isinstance(e, ExprUnop) and e.op == "-"
                and isinstance(e.operand, ExprNumber)):
            return -e.operand.value
        return None

    @staticmethod
    def _block_has_wait(stmts) -> bool:
        """Une attente quelque part dans ce bloc, si profond soit-elle. C'est
        ce qui distingue une boucle ORDINAIRE : émise telle quelle dans une
        tranche : d'une boucle qu'il faut dérouler en tranches."""
        for s in stmts:
            if wait_call(s) is not None:
                return True
            for sub in (getattr(s, "body", None), getattr(s, "then", None),
                        getattr(s, "else_", None)):
                if sub and CodeGen._block_has_wait(sub):
                    return True
            for _c, b in getattr(s, "elseifs", []) or []:
                if CodeGen._block_has_wait(b):
                    return True
        return False

    def _slice_block(self, stmts, seq: str, steps: list, loop_fields: list):
        """Découpe un bloc en tranches, en descendant dans les boucles bornées.

        Récursif, et c'est ce qui rend une boucle imbriquée gratuite : chaque
        niveau referme la sienne sur la dernière tranche de son corps. Une
        boucle SANS attente n'est pas touchée : elle reste un `for` C ordinaire
        au milieu d'une tranche, comme avant la v0.23."""
        buf: list = []

        def flush():
            if buf:
                steps.append(_Step("body", stmts=list(buf)))
                buf.clear()

        for stmt in stmts:
            w = wait_call(stmt)
            if w is not None:
                flush()
                targets = stmt.call.args[1:] if w[0] == WAIT_SIGNAL_FN else []
                steps.append(_Step(w[0], arg=w[1], targets=targets))
                continue
            if isinstance(stmt, StmtForNum) and self._block_has_wait(stmt.body):
                # Le compteur (et la borne, si elle n'est pas écrite en clair)
                # traversent des attentes : ils vivent dans l'état de la
                # séquence, comme n'importe quel `local` qui survit.
                var_field = stmt.var
                loop_fields.append(var_field)
                init = [StmtAssign(target=ExprName(stmt.var), value=stmt.start)]
                stop_lit = self._literal_int(stmt.stop)
                if stop_lit is None:
                    bound = f"{stmt.var}_bound_{len(loop_fields)}"
                    loop_fields.append(bound)
                    init.append(StmtAssign(target=ExprName(bound), value=stmt.stop))
                    stop_ref: Any = bound
                else:
                    stop_ref = int(stop_lit)
                # L'initialisation rejoint la tranche EN COURS : elle ne coûte
                # pas une frame, elle prépare celle qui suit.
                buf.extend(init)
                flush()
                first = len(steps) + 1          # rang 1-based de la 1re tranche du corps
                self._slice_block(stmt.body, seq, steps, loop_fields)
                if len(steps) < first:
                    # Corps vide après découpage : rien à répéter.
                    continue
                step_val = 1
                if stmt.step is not None:
                    lit = self._literal_int(stmt.step)
                    if lit is not None:
                        step_val = int(lit)
                # Une CHAÎNE et non une seule refermeture : deux boucles
                # imbriquées se referment sur la même tranche : celle de
                # l'attente la plus profonde : et c'est la plus INTÉRIEURE qui
                # doit être testée en premier. Écraser au lieu d'empiler
                # laissait la boucle intérieure sans fin de course.
                steps[-1].loop_back = (steps[-1].loop_back or []) + [
                    _LoopBack(var=stmt.var, stop=stop_ref,
                              step=step_val, back=first)]
                continue
            buf.append(stmt)
        flush()

    def _plan_sequences(self, script: LuaScript):
        """Découpe chaque séquence à ses attentes, et dit quel état elle demande.

        Rien n'est émis ici : le résultat sert d'abord à DÉCLARER l'état (au bon
        endroit selon que le propriétaire est poolé ou non), et seulement
        ensuite à écrire le `switch`."""
        for fn in script.functions:
            name = sequence_name(fn.name)
            if name is None:
                continue
            steps: list = []
            loop_fields: list[str] = []
            self._slice_block(fn.body, name, steps, loop_fields)
            if not steps:
                # Une séquence vide garde une tranche : elle démarre et
                # s'arrête, plutôt que de rester sur une étape que rien ne fait
                # avancer.
                steps.append(_Step("body", stmts=[]))

            # Un `local` de la séquence encore regardé après une attente doit
            # survivre : il devient un champ de l'état. Ceux qui vivent et
            # meurent dans leur tranche restent des locals C.
            lifted, plus_tard = [], set()
            for i in range(len(steps) - 1, -1, -1):
                st = steps[i]
                if st.kind == "body":
                    for s in st.stmts:
                        if isinstance(s, StmtLocalAssign) and s.name in plus_tard:
                            if s.name not in lifted:
                                lifted.append(s.name)
                    plus_tard |= referenced_names(st.stmts)
                else:
                    plus_tard |= referenced_names([StmtCall(call=ExprCall(
                        func=ExprName(st.kind), args=[st.arg] if st.arg else []))])
            lifted.reverse()
            # Le compteur d'une boucle bornée (et sa borne calculée) traversent
            # forcément une attente : c'est la définition même du chantier
            # v0.23. Ils rejoignent donc l'état, sans passer par l'analyse
            # ci-dessus : celle-ci ne voit que les `local`, et un compteur de
            # `for` n'en est pas un.
            for f in loop_fields:
                if f not in lifted:
                    lifted.append(f)
            signal_actors = set()
            for step in steps:
                if step.kind != WAIT_SIGNAL_FN:
                    continue
                for index, target in enumerate(step.targets):
                    if isinstance(target, ExprName):
                        if target.name not in lifted:
                            lifted.append(target.name)
                        if index == 1:
                            signal_actors.add(target.name)

            types, actors = self._lifted_types(fn, lifted)
            actors.update(signal_actors)
            for actor_target in signal_actors:
                types[actor_target] = "int"
            plan = _SequencePlan(
                name=name, steps=steps, lifted=lifted,
                timer=any(st.kind == WAIT_FN for st in steps),
                lifted_actors=actors)
            self._seq_plans.append(plan)
            self._plan_of[fn.name] = plan

            # L'état demandé par cette séquence : l'étape, le compteur s'il y a
            # une durée à décompter, et les locals qui traversent. Un local
            # hissé garde le type C de sa valeur : `int` en dur rangeait un
            # `Vec2` ou un `mm_sfxhand` dans un entier, et gcc refusait la
            # ligne générée.
            self._state_extra.append(("int", f"seq_{name}_step", "0"))
            if plan.timer:
                self._state_extra.append(("int", f"seq_{name}_timer", "0"))
            for loc in lifted:
                c_type = types.get(loc, "int")
                self._state_extra.append((c_type, f"seq_{name}_{loc}",
                                          "{0}" if c_type in _C_COMPOSITES else "0"))

    def _lifted_types(self, fn, lifted: list) -> tuple[dict, set]:
        """Le type C de chaque local hissé dans l'état d'une séquence, et ceux
        qui tiennent un acteur.

        Le type se lit sur la valeur du `local`, par les mêmes fonctions que sa
        déclaration dans une tranche (`_local_value_ctype`) : une seule décision,
        au même endroit, pour le champ et pour l'affectation qui l'écrit. Un
        acteur fait exception : un `Actor*` ne survit pas à l'image, il est rangé
        en RÉFÉRENCE (un entier), comme une variable de tête.

        Le plan tourne AVANT l'émission : les types des locals de la séquence ne
        sont pas encore connus. On les note au passage, puis on rend les
        dictionnaires à leur état : ce qu'une séquence déclare n'a pas à teinter
        le handler émis avant elle."""
        saved_vec, saved_ref = dict(self._vec_types), dict(self._ref_types)
        types: dict[str, str] = {}
        actors: set[str] = set()
        try:
            for s in _local_assigns(fn.body):
                c_type = self._local_value_ctype(s.value)
                self._note_ref(s.name, s.value)
                vt = (infer_vec_type(s.value, self._vec_types, self._ref_types, self._kinds)
                      if s.value is not None else None)
                if vt:
                    self._vec_types[s.name] = vt
                if s.name not in lifted:
                    continue
                if c_type == "Actor*":
                    actors.add(s.name)
                    c_type = "int"
                types[s.name] = c_type
        finally:
            self._vec_types.clear(); self._vec_types.update(saved_vec)
            self._ref_types.clear(); self._ref_types.update(saved_ref)
        return types, actors

    def _local_value_ctype(self, value) -> str:
        """Le type C que prend `local x = value`. Même ordre de décision pour la
        déclaration dans une tranche et pour le champ d'état d'une séquence."""
        vt = ((infer_vec_type(value, self._vec_types, self._ref_types, self._kinds)
               or self._export_vec_type(value)) if value is not None else None)
        if vt:
            return C_TYPES[vt]
        if self._holds_actor(value):
            return "Actor*"
        rt = infer_ref_type(value, self._kinds, self._ref_types) if value is not None else None
        return REF_TYPE_TABLE[rt].c_type if rt else "int"

    def _holds_actor(self, value) -> bool:
        """`local b = …` tient-il un acteur ? `actor:get` et `actor:spawn` en
        rendent un ; une variable de tête qui en garde la référence le résout en
        acteur ; `self.Canon` nomme un enfant, qui en est un aussi."""
        if value is None:
            return False
        if isinstance(value, ExprName):
            return (value.name in (self._held_refs | self._export_actors)
                    or self._ref_types.get(value.name) == REF_ACTOR)
        return infer_ref_type(value, self._kinds, self._ref_types) == REF_ACTOR

    def _state_ref(self, field: str) -> str:
        """Où vit ce morceau d'état : dans le bloc de l'emplacement de l'instance pour un prefab,
        dans une statique de fichier pour un propriétaire unique.

        Côté prefab, l'accès passe par `_st`, un pointeur posé en tête de la
        fonction qui en a besoin (cf. `_close_state_scope`). Écrire
        `Ball_state(self)->fx` à chaque site laissait gcc recalculer le bloc plus souvent que
        nécessaire ; `Actor.slot_index` évite en plus la division par `sizeof(Actor)`, qui n'est pas une
        puissance de deux, qu'une soustraction de pointeurs coûterait."""
        if self.ctx.is_pooled:
            self._state_touched = True
            return f"_st->{field}"
        return f"{self.ctx.actor_sym}_{field}"

    # ── Le pointeur d'état d'un prefab poolé ──────────────────────

    def _open_state_scope(self) -> int:
        """Retient où insérer `_st`, et repart d'un corps qui n'y a pas encore
        touché. À appeler juste après l'accolade ouvrante d'une fonction."""
        self._state_touched = False
        return len(self._lines)

    def _close_state_scope(self, mark: int, receiver: str = "self"):
        """Pose `_st` en tête du corps, s'il y a servi.

        S'il n'a pas servi, ne rien poser : un pointeur déclaré et jamais lu,
        c'est un `-Wunused-variable` à chaque build."""
        if not self._state_touched:
            return
        sym = self.ctx.actor_sym
        self._lines.insert(
            mark,
            "    " * self._indent
            + f"{sym}State* _st = {sym}_state({receiver});")
        self._state_touched = False

    def _emit_sequence_statics(self):
        """L'état des séquences d'un propriétaire NON poolé : une statique par
        champ. Pour un prefab poolé, ces mêmes champs sont déjà entrés dans
        `<sym>State` (cf. _emit_pool_state)."""
        if not self._state_extra or self.ctx.is_pooled:
            return
        sym = self.ctx.actor_sym
        self._w("/* Sequence state: 0 = stopped, 1..N = the current step */")
        for c_type, field, init in self._state_extra:
            self._w(f"static {c_type} {sym}_{field} = {init};")
        self._w("")

    def _emit_sequence_decls(self):
        """Déclarations avancées des tranches : `on_update` les appelle, et il
        peut être écrit avant elles dans le fichier Lua."""
        if not self._seq_plans:
            return
        arg = "Actor* self" if self.ctx.has_self else "void"
        for plan in self._seq_plans:
            self._w(f"static void {self._sequence_sym(plan)}({arg});")
        self._w("")

    def _sequence_sym(self, plan: _SequencePlan) -> str:
        kind = "" if self.ctx.has_self else f"_{self.ctx.owner_kind}"
        return f"{self.ctx.actor_sym}{kind}_sequence_{plan.name}"

    def _emit_sequence(self, plan: _SequencePlan):
        """Le `switch` d'une séquence : un `case` par tranche, dans l'ordre de
        la source, et une tranche par frame.

        Pas de boucle autour du `switch` : chaque case rend la main. Une
        séquence à N attentes coûte donc N frames de plus qu'une exécution en
        ligne droite, et ne peut structurellement pas tourner en rond."""
        arg  = "Actor* self" if self.ctx.has_self else "void"
        # Les locals qui traversent une attente sont lus et écrits dans l'état
        # pour toute la durée de l'émission de cette séquence : y compris leur
        # `local x = …`, qui devient une simple affectation.
        self._local_state = {loc: f"seq_{plan.name}_{loc}" for loc in plan.lifted}
        # Un local hissé qui tient un acteur se lit et s'écrit comme une
        # variable de tête : `actor_ref_make` à l'écriture, `actor_ref_get` à la
        # lecture, le temps de cette séquence.
        held = set(self._held_refs)
        self._held_refs |= plan.lifted_actors
        ref_types = dict(self._ref_types)
        for actor_target in plan.lifted_actors:
            self._ref_types[actor_target] = REF_ACTOR
        self._w(f"/* Sequence \"{plan.name}\" : one slice per wait, in source order.")
        if plan.lifted:
            self._w(f"   Survive the wait: {', '.join(plan.lifted)}. */")
        else:
            self._w("   No variable crosses a wait. */")
        self._w(f"static void {self._sequence_sym(plan)}({arg}) {{")
        self._indent += 1
        mark = self._open_state_scope()
        step_ref = self._state_ref(f"seq_{plan.name}_step")
        finish_id = self.ctx.signal_ids.get(f"sequence_{plan.name}_finished")
        finish_emitter = "self" if self.ctx.has_self else "0"
        self._w(f"switch ({step_ref}) {{")
        if finish_id is not None:
            self._w(f"case -1: if (signal_emit({finish_id}, {finish_emitter}, 0)) {step_ref} = 0; break;")
        for i, st in enumerate(plan.steps, start=1):
            suivant = i + 1 if i < len(plan.steps) else 0
            fin = "   /* last slice: the sequence stops */" if suivant == 0 else ""
            if st.kind == "body":
                self._w(f"case {i}: {{")
            elif st.kind == WAIT_FN:
                self._w(f"case {i}: {{   /* {WAIT_FN}({self._expr(st.arg)}) */")
            elif st.kind == WAIT_UNTIL_FN:
                self._w(f"case {i}: {{   /* {WAIT_UNTIL_FN} */")
            else:
                self._w(f"case {i}: {{   /* {WAIT_SIGNAL_FN} */")
            self._indent += 1
            if st.kind == "body":
                self._emit_block(st.stmts)
            elif st.kind == WAIT_FN:
                timer = self._state_ref(f"seq_{plan.name}_timer")
                self._w(f"if (++{timer} < {self._expr(st.arg)}) break;")
                self._w(f"{timer} = 0;")
            elif st.kind == WAIT_UNTIL_FN:
                self._w(f"if (!({self._expr(st.arg)})) break;")
            else:
                ident = self.ctx.signal_ids.get(st.arg.value, -1) if isinstance(st.arg, ExprString) else -1
                if st.targets:
                    self._w("int _signal_value = 0; Actor* _signal_emitter = 0;")
                    self._w(f"if (!signal_payload({ident}, &_signal_value, &_signal_emitter)) break;")
                    if isinstance(st.targets[0], ExprName):
                        self._w(f"{self._name_storage(st.targets[0].name)} = _signal_value;")
                    if len(st.targets) > 1 and isinstance(st.targets[1], ExprName):
                        self._w(f"{self._name_storage(st.targets[1].name)} = actor_ref_make(_signal_emitter);")
                else:
                    self._w(f"if (!signal_delivered({ident})) break;")
            if not st.loop_back:
                if suivant == 0 and finish_id is not None:
                    self._w(f"{step_ref} = signal_emit({finish_id}, {finish_emitter}, 0) ? 0 : -1;{fin}")
                else:
                    self._w(f"{step_ref} = {suivant};{fin}")
            else:
                # Refermeture des boucles bornées qui finissent sur cette
                # tranche : on incrémente le compteur puis on
                # décide où reprendre. Le SENS de la comparaison vient du signe
                # du pas, écrit en clair : même règle que pour un `for`
                # ordinaire (checker._check_for_step), et pour la même raison :
                # rien n'est testé à l'exécution qui puisse l'être au build.
                # De la plus INTÉRIEURE à la plus extérieure : la boucle du
                # dessus ne reprend que lorsque celle du dessous a fini.
                depth = 0
                for lb in st.loop_back:
                    counter = self._state_ref(f"seq_{plan.name}_{lb.var}")
                    stop = (str(lb.stop) if isinstance(lb.stop, int)
                            else self._state_ref(f"seq_{plan.name}_{lb.stop}"))
                    cmp_op = "<=" if lb.step >= 0 else ">="
                    delta = f"+ {lb.step}" if lb.step >= 0 else f"- {-lb.step}"
                    self._w(f"{counter} = {counter} {delta};")
                    self._w(f"if ({counter} {cmp_op} {stop}) {{ "
                            f"{step_ref} = {lb.back}; }} else {{")
                    self._indent += 1
                    depth += 1
                if suivant == 0 and finish_id is not None:
                    self._w(f"{step_ref} = signal_emit({finish_id}, {finish_emitter}, 0) ? 0 : -1;{fin}")
                else:
                    self._w(f"{step_ref} = {suivant};{fin}")
                for _ in range(depth):
                    self._indent -= 1
                    self._w("}")
            self._indent -= 1
            self._w("} break;")
        self._w("}")
        self._close_state_scope(mark)
        self._indent -= 1
        self._w("}")
        self._w("")
        self._local_state = {}
        self._held_refs = held
        self._ref_types.clear(); self._ref_types.update(ref_types)

    def _emit_sequence_pump(self):
        """Les séquences avancent à la FIN de `on_update`, dans l'ordre de
        déclaration. Un seul endroit, visible dans le C émis, et rien à ajouter
        à la boucle de frame de `main.c` : elle appelle déjà `on_update` pour
        chaque propriétaire. Le test sur l'étape évite l'appel quand la
        séquence est arrêtée."""
        if not self._seq_plans:
            return
        arg = "self" if self.ctx.has_self else ""
        self._w("/* Sequences: in declaration order */")
        for plan in self._seq_plans:
            step_ref = self._state_ref(f"seq_{plan.name}_step")
            self._w(f"if ({step_ref}) {self._sequence_sym(plan)}({arg});")

    def _emit_init_script_state(self):
        """Génère void SYM_init_script_state(Actor* self) : appelée par spawn avant
        on_start. Une seule affectation de structure : elle couvre les tableaux
        et les vecteurs, qu'un champ à la fois ne saurait pas réinitialiser."""
        sym = self.ctx.actor_sym
        self._w(f"void {sym}_init_script_state(Actor* self) {{")
        self._indent += 1
        mark = self._open_state_scope()
        if self._pool_state_init:
            # Littéral composé, et non un `static const` de fichier : l'état de
            # départ cite les constantes du script (`.fx = FX_POP`), qui sont
            # des variables C : le C n'accepte pas une variable dans
            # l'initialiseur d'un objet statique, même déclarée `const`.
            self._state_touched = True
            self._w(f"*_st = ({sym}State){{ {self._pool_state_init} }};")
        else:
            self._w("(void)self;")
        self._close_state_scope(mark)
        self._indent -= 1
        self._w("}")
        self._w("")

    def _emit_inlined_behaviors(self, script: LuaScript):
        """Emet le graphe de Behaviors et modules prives, dependances d'abord."""
        from .parser import parse as lua_parse, LuaParseError
        from core.lua_scripts import require_name

        if not self._required_behaviors:
            return

        def symbol(target: str) -> str:
            return f"library_{require_name(target)}"

        def locate(target: str):
            if self.ctx.module_paths is not None:
                return self.ctx.module_paths.get(target)
            if self.ctx.behavior_paths is not None:
                return self.ctx.behavior_paths.get(require_name(target))
            return None

        self._w("/* Inlined static modules */")
        ordered: list[str] = []
        visiting: list[str] = []

        def collect(target: str):
            if target in self._module_sources:
                return
            if target in visiting:
                self.warnings.append("static import cycle: " + " -> ".join(
                    visiting[visiting.index(target):] + [target]))
                return
            path = locate(target)
            if path is None or not path.exists():
                self.warnings.append(f"static library '{target}' not found")
                return
            visiting.append(target)
            try:
                ast = lua_parse(path.read_text(encoding="utf-8"))
            except (LuaParseError, UnicodeDecodeError) as ex:
                self.warnings.append(f"{path.name}: {ex}")
                visiting.pop()
                return
            aliases = {name: symbol(target) for name in ast.module_names}
            for loc in ast.locals:
                imported = require_target(loc.value)
                if imported is not None:
                    aliases[loc.name] = symbol(imported)
                    collect(imported)
            self._module_sources[target] = (symbol(target), path, ast, aliases)
            visiting.pop()
            ordered.append(target)

        roots = {loc.name: require_target(loc.value) for loc in script.locals}
        for alias in self._required_behaviors:
            target = roots.get(alias)
            if target:
                collect(target)

        for target in ordered:
            sym, _path, ast, _aliases = self._module_sources[target]
            for fn in ast.functions:
                params = ", ".join(f"Actor* {p}" if i == 0 else f"int {p}"
                                   for i, p in enumerate(fn.params)) or "void"
                self._w(f"static int {sym}_{fn.name.split('.')[-1]}({params});")
        self._w("")

        for target in ordered:
            sym, path, ast, aliases = self._module_sources[target]
            check_ctx = _BuildContext(
                actor_name=self.ctx.actor_name, owner_kind="behavior", anim_names=self.ctx.anim_names,
                sprite_ids=self.ctx.sprite_ids, box_ids=self.ctx.box_ids, sfx_names=self.ctx.sfx_names,
                music_names=self.ctx.music_names, jingle_names=self.ctx.jingle_names,
                music_section_names=self.ctx.music_section_names, scene_names=self.ctx.scene_names,
                global_names=list(self.ctx.global_names) if self.ctx.global_names else None,
                const_names=list(self.ctx.const_names) if self.ctx.const_names else None,
                sfx_component_name=self.ctx.sfx_component_name, save_slots=self.ctx.save_slots,
                has_persistent=self.ctx.has_persistent, data_tables=self.ctx.data_tables or None,
                ref_kinds=self.ctx.ref_kinds, image_states=self.ctx.image_states or None)
            for err in _lua_check(ast, check_ctx, check_event_names=False):
                self.warnings.append(f"static module '{target}': {err.message}")
            previous = self._required_behaviors
            self._required_behaviors = aliases
            for fn in ast.functions:
                params = ", ".join(f"Actor* {p}" if i == 0 else f"int {p}"
                                   for i, p in enumerate(fn.params)) or "void"
                self._w(f"static int {sym}_{fn.name.split('.')[-1]}({params}) {{")
                self._indent += 1
                mark = self._open_state_scope()
                host_file, self._lua_file = self._lua_file, (path.name if self._lua_file else "")
                self._emit_block(fn.body)
                self._lua_file = host_file
                if fn.params:
                    self._close_state_scope(mark, receiver=fn.params[0])
                self._state_touched = False
                self._w("return 0;")
                self._indent -= 1
                self._w("}")
                self._w("")
            self._required_behaviors = previous

    # ── En-tête ───────────────────────────────────────────────────

    def _known_hooks(self) -> list:
        """Les points d'entrée admis pour ce propriétaire : une scène en a
        trois, une caméra deux, un acteur ou un prefab tous ceux de l'acteur (cf. KNOWN_EVENTS_BY_KIND)."""
        return KNOWN_EVENTS_BY_KIND[self.ctx.owner_kind]

    def _emit_header(self):
        sym = self.ctx.actor_sym
        if not self.ctx.has_self:
            kind = self.ctx.owner_kind
            self._w(f"/* {sym}.c : {kind} script, generated by {APP_NAME} (do not edit) */")
        else:
            self._w(f"/* actor_{sym}.c : generated by {APP_NAME} (do not edit) */")
        # `runtime_api.h` et non `runtime.h` : c'est l'en-tête généré qui porte
        # la vraie struct Actor et l'API. Le C émis l'incluait autrefois sous le
        # nom `runtime.h`, que chaque appelant remplaçait ensuite par celui-ci :
        # un détour dont il ne restait que le nom.
        self._w('#include "runtime_api.h"')
        self._w('#include "globals.h"')
        self._w('#include "constants.h"')
        self._w('#include "gba_debug.h"')   # debug.log
        # Toujours inclus, même sans table : l'en-tête est toujours généré, et
        # un include conditionnel serait un second chemin pour un cas vide.
        self._w('#include "data_tables.h"')
        # Même règle pour les grilles de valeurs des scènes : `grids.h` est
        # toujours généré, donc toujours inclus.
        self._w('#include "grids.h"')
        if self.ctx.owner_kind == "area":
            # `self` : l'Area à laquelle ce script est attaché, une référence `area` comme celle d'`area:get`.
            self._w(f"static const int self __attribute__((unused)) = {self.ctx.area_ref};")
        # Setters d'exports des prefabs que CE script spawne avec une table de
        # valeurs (tranche poolé D2) : ils sont définis dans le `.c` du prefab
        # visé, on les forward-déclare ici pour compiler l'appel.
        externs = self._spawn_setter_externs(getattr(self, "_script", None))
        if externs:
            self._w("")
            for e in externs:
                self._w(e)
        self._export_extern_mark = len(self._lines)   # les accesseurs d'export s'y poseront
        # Forward declarations pour éviter les erreurs d'ordre (ex: destroy appelle on_destroy)
        if self.ctx.has_self:
            self._w("")
            known = KNOWN_EVENTS
            for event in known:
                sig_tpl = EVENT_C_SIGNATURES.get(event)
                if sig_tpl:
                    self._w(sig_tpl.format(prefix=sym) + ";")
        # Constantes d'animation pour cet acteur
        if self.ctx.anim_names:
            self._w("")
            self._w(f"/* Animations de {self.ctx.actor_name} */")
            if self.ctx.anim_maps:
                # Plusieurs apparences : le rang d'un état dépend du sprite AFFICHÉ,
                # inconnu à la compile. La constante est donc une expression qui lit
                # l'apparence de `self` : `self` existe dans tout script d'acteur, et
                # `other:play_anim` est refusé par le checker (domaine du récepteur).
                rows = ",".join("{" + ",".join(str(v) for v in m) + "}" for m in self.ctx.anim_maps)
                self._w(f"static const unsigned char {sym}_anim_map"
                        f"[{len(self.ctx.anim_maps)}][{len(self.ctx.anim_names)}] = {{{rows}}};")
                for i, name in enumerate(self.ctx.anim_names):
                    self._w(f"#define {anim_constant(sym, name)} "
                            f"((int){sym}_anim_map[actor_get_appearance(self)][{i}])")
            else:
                for i, name in enumerate(self.ctx.anim_names):
                    self._w(f"#define {anim_constant(sym, name)} {i}")
        # Constantes des apparences (composants sprite) de cet acteur
        if self.ctx.sprite_ids:
            self._w("")
            self._w(f"/* Sprites (apparences) de {self.ctx.actor_name} */")
            for i, sid in enumerate(self.ctx.sprite_ids):
                self._w(f"#define {sprite_id_constant(sym, sid)} {i}")
        # Constantes SFX
        if self.ctx.sfx_names:
            self._w("")
            self._w("/* SFX */")
            for i, name in enumerate(self.ctx.sfx_names):
                self._w(f"#define {sfx_constant(name)} {i}")
        # Constantes Music
        if self.ctx.music_names:
            self._w("")
            self._w("/* Music */")
            for i, name in enumerate(self.ctx.music_names):
                self._w(f"#define {music_constant(name)} {i}")
        # Constantes de section : l'index est le rang du NOM dans la liste triée des noms
        # de section du projet, la même qui clé la table `g_music_sec` de main.c.
        if self.ctx.music_section_names:
            self._w("")
            self._w("/* Music sections (music.set_section) */")
            for i, name in enumerate(self.ctx.music_section_names):
                self._w(f"#define {music_section_constant(name)} {i}")
        # Constantes Texte : index dans la table g_texts émise par main_gen
        if self.ctx.text_keys:
            self._w("")
            self._w("/* Textes */")
            for i, key in enumerate(self.ctx.text_keys):
                self._w(f"#define {text_constant(key)} {i}")
        # Constantes Langue : même index que g_texts[lang]/g_lang_font[lang]
        # (source en 0, puis settings.languages dans l'ordre déclaré). Absent
        # d'un projet monolingue : lang.set/lang.get n'y compilent alors plus,
        # ce qui est le comportement voulu.
        if self.ctx.lang_codes:
            self._w("")
            self._w("/* Langues */")
            for i, code in enumerate(self.ctx.lang_codes):
                self._w(f"#define {lang_constant(code)} {i}")
        # Constantes Police : index dans g_fonts (même ordre que main_gen)
        if self.ctx.font_names:
            self._w("")
            self._w("/* Fonts */")
            for i, name in enumerate(self.ctx.font_names):
                self._w(f"#define {font_constant(name)} {i}")
        # Constantes Palette : index dans g_palettes. Le catalogue ENTIER y
        # passe : une palette pèse 32 octets en ROM, là où la réservation des
        # polices coûtait de la mémoire vidéo. Rien à dériver des scripts, donc
        # aucun risque de réserver trop peu : le piège que `scene_font_names`
        # doit désamorcer n'existe pas ici.
        if self.ctx.palette_names:
            self._w("")
            self._w("/* Palettes */")
            for i, name in enumerate(self.ctx.palette_names):
                self._w(f"#define {palette_constant(name)} {i}")
        # Constantes Zone de texte : index dans g_ui_regions. L'espace de noms
        # est le PROJET, pas la mise en page (cf. models/ui_region.py) : c'est
        # ce qui permet à cette table d'être plate, comme celle des textes.
        if self.ctx.region_names:
            self._w("")
            self._w("/* Text slots */")
            for i, name in enumerate(self.ctx.region_names):
                self._w(f"#define {region_constant(name)} {i}")
        # Constantes de LISTE : index dans g_ui_lists. Espace
        # séparé de REGION_*/UIELEM_* : une liste est un panneau, mais son rang
        # est celui des LISTES, pas celui de tous les éléments.
        if self.ctx.ui_list_names:
            self._w("")
            self._w("/* Listes d'interface (navigation) */")
            for i, name in enumerate(self.ctx.ui_list_names):
                self._w(f"#define {ui_list_constant(name)} {i}")
        # Constantes Image : index dans g_ui_images, même espace de noms projet
        # et même raison. Les ÉTATS suivent, indexés par IMAGE : un nom d'état
        # n'existe que dans un sprite, et c'est l'image que le script nomme.
        if self.ctx.image_names:
            self._w("")
            self._w("/* Images d'interface */")
            for i, name in enumerate(self.ctx.image_names):
                self._w(f"#define {image_constant(name)} {i}")
                for k, st in enumerate(self.ctx.image_states.get(name, [])):
                    self._w(f"#define {image_state_constant(name, st)} {k}")
        # Constantes d'élément d'UI : index dans la table de visibilité plate,
        # espace SÉPARÉ de REGION_*/IMAGE_* : elle couvre aussi les panels-
        # groupes purs, qui n'y figurent dans aucune des deux autres tables.
        if self.ctx.element_names:
            self._w("")
            self._w("/* Interface elements (visibility) */")
            for i, name in enumerate(self.ctx.element_names):
                self._w(f"#define {ui_element_constant(name)} {i}")
        self._w("")

    # ── Variables locales top-level (static = scope fichier) ──────

    def _emit_locals(self, script: LuaScript):
        # Pré-enregistrer les require() et les exclure des déclarations C. La
        # FORME est reconnue par `parser.require_target`, où vit déjà celle du
        # tableau : elle était réécrite ici, et une deuxième fois plus bas.
        non_require = []
        for loc in script.locals:
            target = require_target(loc.value)
            if target is None:
                non_require.append(loc)
            else:
                self._required_behaviors[loc.name] = f"library_{require_name(target)}"
        # Ce qui change appartient à l'INSTANCE, ce qui ne change pas appartient
        # au PREFAB. Un `local FX_POP = 1` qu'aucune ligne n'assigne est une
        # constante : la recopier dans chaque slot du pool ferait payer seize
        # fois une valeur qui ne bouge jamais, et ferait mentir la mesure du
        # build : qui annoncerait la longueur de l'en-tête du fichier au lieu de
        # l'état. Un acteur de scène n'a qu'une instance : tout y reste partagé.
        #
        # EXCEPTION (chantier « Les exports de script », tranche poolé) : un export
        # de type réglable est TOUJOURS par instance, même lu seulement : deux
        # spawns du même prefab peuvent lui donner des valeurs différentes. On
        # renonce donc à le fondre en constante (uniformisation décidée avec
        # l'auteur : quelques octets par instance contre un scan inter-script).
        if self.ctx.is_pooled:
            written = assigned_names(script)
            def _instance(loc):
                return loc.name in written or loc.export_type in _EXPORT_SETTABLE
            state  = [loc for loc in non_require if _instance(loc)]
            shared = [loc for loc in non_require if not _instance(loc)]
        else:
            state, shared = [], non_require

        if shared:
            self._w("/* Script constants: never assigned, hence shared by all "
                    "instances */" if self.ctx.is_pooled
                    else "/* Local variables of this actor */")
            for loc in shared:
                self._emit_shared_local(loc)
            self._w("")
            self._emit_export_accessors([loc for loc in shared if loc.export_type in EXPORT_ACCESSIBLE])
        if state or (self.ctx.is_pooled and self._state_extra):
            self._emit_pool_state(state)
        self._emit_sequence_statics()
        self._emit_sequence_decls()

    def _emit_export_accessors(self, exports: list) -> None:
        """Lecture et écriture des exports scalaires d'un acteur posé, pour les AUTRES scripts :
        la variable est `static` dans ce fichier, seuls ces deux points d'entrée en sortent.
        Un acteur posé n'a qu'une instance, d'où l'argument `self` ignoré : la signature est
        celle d'un prefab poolé, que l'appelant écrit pareil (`<Scène>_<Acteur>_get_<export>`)."""
        sym = self.ctx.actor_sym
        for loc in exports:
            c_type = export_setter_c_type(loc.export_type)
            self._w(f"{c_type} {sym}_get_{loc.name}(Actor* self __attribute__((unused))) "
                    f"{{ return {loc.name}; }}")
            self._w(f"void {sym}_set_{loc.name}(Actor* self __attribute__((unused)), {c_type} v) "
                    f"{{ {loc.name} = v; }}")
        if exports:
            self._w("")

    def _emit_shared_local(self, loc: LuaLocal):
        """Un local de tête déclaré au scope FICHIER : une seule copie pour
        tout le programme."""
        # Export composite (Vec2/Vec3/Rect) AVANT le test tableau : son défaut de
        # source est une table `{x, y}`, que `array_dims` prendrait pour un
        # tableau `int[2]`. La valeur d'instance (export_inits) a déjà résolu le
        # littéral ; on note le type pour que `_expr` reconnaisse ses usages
        # ultérieurs comme un vec, puis `_local_decl` rend le type composé.
        if (loc.export_type in _EXPORT_COMPOSITE
                and self.ctx.export_inits.get(loc.name) is not None):
            self._vec_types[loc.name] = loc.export_type
            c_type, init, _note = self._local_decl(loc)
            self._w(f"static {c_type} {self._unused_attr(loc)}{loc.name} = {init};")
            return
        gdims = grid_dims(loc.value)
        if gdims:
            self._grids[loc.name] = gdims
            self._w(f"static {self._grid_decl(loc.name, gdims)} = {{0}};")
            return
        dims = array_dims(loc.value)
        if dims:
            self._arrays[loc.name] = dims
            self._w(f"static {self._array_decl(loc.name, dims)} = "
                    f"{self._array_init(loc.value, dims)};")
            return
        vt = infer_vec_type(loc.value, self._vec_types, self._ref_types, self._kinds) if loc.value is not None else None
        if vt:
            self._vec_types[loc.name] = vt
            self._w(f"static {C_TYPES[vt]} {loc.name} = {self._expr(loc.value)};")
            return
        c_type, init, note = self._local_decl(loc)
        if c_type is None:
            self._w(f"/* {loc.name} : {note} */")
            return
        suffix = f"   /* {note} */" if note else ""
        self._w(f"static {c_type} {self._unused_attr(loc)}{loc.name} = {init};{suffix}")

    def _emit_pool_state(self, locals_: list[LuaLocal]):
        """L'état par instance d'un prefab poolé : une structure par slot du
        pool, un champ par variable de tête que le script écrit.

        L’indice de l’emplacement est rangé dans l’acteur (`Actor.slot_index`, posé
        par le spawn et à l'entrée de scène) : l'état ne suppose plus les instances d'un
        modèle contiguës dans `g_actors[]`.

        La taille vient du #define et non d'un littéral recalculé ici : un écart
        avec la boucle de pool de `main.c` serait un débordement de tableau
        silencieux. C'est `_INSTANCES` qui la donne : une instance segmentée occupe un
        GROUPE d'entrées de `g_actors` tout en n'exécutant qu'un script."""
        sym      = self.ctx.actor_sym
        struct_t = f"{sym}State"
        fields, inits, per_instance = [], [], 0
        export_fields: list[tuple[str, str]] = []   # (nom, type) réglables → un setter chacun
        for loc in locals_:
            if loc.export_type in _EXPORT_SETTABLE:
                export_fields.append((loc.name, loc.export_type))
            if (loc.export_type in _EXPORT_COMPOSITE
                    and self.ctx.export_inits.get(loc.name) is not None):
                # Export composite d'un prefab poolé : type Vec2/Vec3/Rect, valeur
                # résolue par le template (export_inits). AVANT le test tableau :
                # le défaut de source `{0,0}` passerait pour un `int[2]`. L'init
                # n'est pas `infer_vec_type(loc.value)` (qui ne reconnaît pas une
                # table nue) mais le littéral « { x, y } » déjà résolu.
                ex_typ = loc.export_type
                self._vec_types[loc.name] = ex_typ
                fields.append(f"{C_TYPES[ex_typ]} {loc.name};")
                inits.append(f".{loc.name} = {self.ctx.export_inits[loc.name]}")
                per_instance += _STATE_BYTES[ex_typ]
                self._pool_state[loc.name] = loc.name
                continue
            gdims = grid_dims(loc.value)
            if gdims:
                # Une grille de tête d'un prefab poolé vit dans l'état de CHAQUE
                # instance, comme un tableau. Un octet par case y pèse donc son
                # poids par slot : la question « par instance ou partagée » reste
                # ouverte dans la fiche ; le défaut suit le précédent d'`array`.
                self._grids[loc.name] = gdims
                cols, rows, _ = gdims
                fields.append(f"{self._grid_decl(loc.name, gdims)};")
                inits.append(f".{loc.name} = {{0}}")
                per_instance += cols * rows
                self._pool_state[loc.name] = loc.name
                continue
            dims = array_dims(loc.value)
            if dims:
                self._arrays[loc.name] = dims
                count = 1
                for d in dims:
                    count *= d
                fields.append(f"{self._array_decl(loc.name, dims)};")
                inits.append(f".{loc.name} = {self._array_init(loc.value, dims)}")
                per_instance += 4 * count
            else:
                vt = infer_vec_type(loc.value, self._vec_types, self._ref_types, self._kinds) if loc.value is not None else None
                if vt:
                    self._vec_types[loc.name] = vt
                    fields.append(f"{C_TYPES[vt]} {loc.name};")
                    inits.append(f".{loc.name} = {self._expr(loc.value)}")
                    per_instance += _STATE_BYTES[vt]
                else:
                    c_type, init, note = self._local_decl(loc)
                    if c_type is None:
                        self._w(f"/* {loc.name} : {note} */")
                        continue
                    fields.append(f"{c_type} {loc.name};")
                    inits.append(f".{loc.name} = {init}")
                    per_instance += 4
            self._pool_state[loc.name] = loc.name

        # L'état des séquences rejoint la même structure : une séquence d'un
        # prefab poolé avance indépendamment dans chaque instance, exactement
        # comme ses variables de tête.
        for c_type, field_name, init in self._state_extra:
            fields.append(f"{c_type} {field_name};")
            inits.append(f".{field_name} = {init}")
            per_instance += _STATE_BYTES_BY_CTYPE.get(c_type, 4)

        if not fields:
            return
        self.pool_state_bytes = per_instance
        self._pool_state_init = ", ".join(inits)
        self._w("/* Per-instance state: one field per top-level variable the script")
        self._w(f"   writes, plus the step of each sequence. {per_instance} bytes per instance, kept in the "
                "block of the actor's slot (g_obj_state). */")
        self._w(f"typedef struct {{")
        self._indent += 1
        for f in fields:
            self._w(f)
        self._indent -= 1
        self._w(f"}} {struct_t};")
        # L'état d'une instance vit dans le BLOC de son emplacement (`g_obj_state`, un bloc de
        # `OBJ_STATE_STRIDE` octets par entrée de `g_actors`) : aucun tableau par modèle, donc aucun
        # nombre d'instances à connaître ici. Le plus grand état du projet fixe la taille d'un bloc ; un
        # état plus grand serait refusé à la compilation C, avec cette ligne.
        self._w(f'_Static_assert(sizeof({struct_t}) <= OBJ_STATE_STRIDE, '
                f'"{sym}: the script state does not fit in an object state block");')
        self._w(f"static inline {struct_t}* {sym}_state(Actor* self) {{ "
                f"return ({struct_t}*)(g_obj_state + (int)self->slot_index * (OBJ_STATE_STRIDE / 4)); }}")
        # Un setter par export réglable : c'est le SEUL point d'accès de l'état
        # depuis un autre `.c` (le script qui spawne). `<sym>_state` reste privé :
        # le setter, lui, est extern (le spawner le forward-
        # déclare, cf. `_emit_spawn_setter_externs`). Chantier « Les exports de
        # script », tranche poolé (D2).
        for name, ex_typ in export_fields:
            arg_t = export_setter_c_type(ex_typ)
            self._w(f"void {sym}_set_{name}(Actor* self, {arg_t} v) {{ "
                    f"{sym}_state(self)->{name} = v; }}")
            if ex_typ in EXPORT_ACCESSIBLE:
                self._w(f"{arg_t} {sym}_get_{name}(Actor* self) {{ "
                        f"return {sym}_state(self)->{name}; }}")
        self._w("")

    @staticmethod
    def _unused_attr(loc: LuaLocal) -> str:
        """Une variable exposée est déclarée pour l'éditeur : elle peut
        légitimement n'être lue par aucune ligne du script (-Wunused-variable
        à chaque build sinon). Un vrai `local` inutilisé reste signalé."""
        return "__attribute__((unused)) " if loc.export_type else ""

    def _local_decl(self, loc: LuaLocal) -> tuple[Optional[str], str, str]:
        """(type C, initialiseur, commentaire) pour un local top-level ou une
        variable exposée. Type C = None → rien à déclarer (composite).

        Le type déclaré dans `exports` fait foi ; pour un vrai `local`, il est
        déduit de la valeur d'initialisation (une string littérale n'est pas
        un int)."""
        typ = (loc.export_type or "").strip()

        # Valeur d'INSTANCE prioritaire (chantier « Les exports de script ») :
        # lua_compiler a déjà résolu l'override ou le défaut en un initialiseur C
        # : un entier pour un scalaire (bool/enum → index, string/*_ref → TEXT_*/
        # SFX_*/…), un littéral composé « { x, y } » pour un vec2/vec3/rect. Elle
        # prime sur le défaut déduit ci-dessous : c'est ce qui donne à CET acteur
        # posé sa valeur propre. Absente = pas un export câblé, ou un prefab poolé
        # sans init (map vide) : on retombe sur le défaut.
        override = self.ctx.export_inits.get(loc.name)
        if override is not None:
            if typ in _EXPORT_COMPOSITE:
                return C_TYPES[typ], override, ""
            return _EXPORT_C_TYPE.get(typ, "int"), override, ""

        # Pas de valeur résolue : un composite reste non déclaré (un `local`
        # vec2 sans init ne sait pas s'écrire en scalaire), un scalaire retombe
        # sur son défaut de source.
        if typ in _EXPORT_COMPOSITE:
            return None, "", (f"type '{typ}' cannot be represented as a C scalar : not "
                              "declared")

        init = self._expr(loc.value) if loc.value is not None else None

        if typ in _EXPORT_C_TYPE:
            c_type = _EXPORT_C_TYPE[typ]   # tous scalaires câblés → "int"
            # Aucun acteur : -1, jamais 0, qui est l'emplacement du premier acteur posé.
            none = "-1" if typ == "actor_ref" else "0"
            if init is None:
                return c_type, none, ""
            # Un défaut string/nom (string, actor_ref…) non résolu ne peut pas
            # initialiser un int : on repart de rien. (Chemin quasi mort : le
            # résolveur remplit désormais export_inits pour tout export câblé.)
            if isinstance(loc.value, ExprString):
                return c_type, none, f"value '{loc.value.value or 'empty'}' not resolved at build"
            # Un défaut à `unit` est écrit dans l'unité déclarée : il porte le même
            # facteur que par `export_inits` (lua_compiler._unit_scaled), sinon ce
            # repli émettrait 4 là où l'éditeur montre 4 px/f, c'est-à-dire 1024.
            if loc.export_unit and isinstance(loc.value, ExprNumber):
                from .exports_parser import UNIT_TYPES, unit_factor
                if typ in UNIT_TYPES:
                    return c_type, str(int(loc.value.value) * unit_factor(loc.export_unit)), ""
            # Les littéraux flottants sont déjà tronqués par le parser
            # (ExprNumber(int(...)) : le moteur n'a pas de flottants).
            return c_type, init, ""

        if typ:
            self.warnings.append(
                f"exports: unknown type '{typ}' for '{loc.name}' : declared as int."
            )

        # Vrai `local` (ou export de type inconnu) : déduction depuis la valeur.
        if isinstance(loc.value, ExprString):
            return "const char *", init, ""
        return "int", init if init is not None else "0", ""

    # ── Tableaux ──────────────────────────────────────────────────

    @staticmethod
    def _array_decl(name: str, dims: tuple[int, ...]) -> str:
        """`grille`, (20, 12) → « int grille[20][12] ». Le premier argument
        d'`array` est le premier index, en Lua comme en C."""
        return f"int {name}" + "".join(f"[{d}]" for d in dims)

    @staticmethod
    def _grid_decl(name: str, dims: tuple[int, int, int]) -> str:
        """`g`, (cols, rows, step) → « unsigned char g[rows*cols] ».

        À PLAT, en rangées concaténées comme les grilles peintes (`grids.c`) :
        une case fait un octet, et cette disposition partage le lecteur
        `grid_value_at` avec elles. L'accès par case le remet en forme."""
        cols, rows, _step = dims
        return f"unsigned char {name}[{rows * cols}]"

    @staticmethod
    def _grid_shift(step: int) -> int:
        """Le décalage de bits qui passe d'un pixel à une case (`px >> shift`).
        Le pas est une puissance de deux ; la GBA n'a pas de division."""
        return step.bit_length() - 1

    def _array_init(self, value, dims: tuple[int, ...]) -> str:
        """L'initialiseur C. `{1, 2, 4, 8}` recopie les valeurs écrites ;
        `array(n)` remplit de zéros."""
        if isinstance(value, ExprTable):
            if len(dims) == 2:
                return "{" + ", ".join(
                    "{" + ", ".join(self._expr(v) for v in row.items) + "}"
                    for row in value.items) + "}"
            return "{" + ", ".join(self._expr(v) for v in value.items) + "}"
        return "{0}" if len(dims) == 1 else "{{0}}"

    def _array_length(self, operand) -> Optional[int]:
        """La valeur de `#x`, connue au build. `#t` est le nombre d'éléments,
        `#t[i]` la longueur d'une ligne d'un tableau à deux dimensions, et
        `#data.table.X` le nombre de lignes de la table."""
        name = data_table_ref(operand)
        if name is not None:
            entry = self.ctx.data_tables.get(name)
            return entry[1] if entry else None
        if isinstance(operand, ExprName):
            dims = self._arrays.get(operand.name)
            return dims[0] if dims else None
        if isinstance(operand, ExprIndexAt) and isinstance(operand.obj, ExprName):
            dims = self._arrays.get(operand.obj.name)
            return dims[1] if dims and len(dims) == 2 else None
        return None

    def _index(self, e) -> str:
        """Lua indexe à partir de 1, le C à partir de 0 : la traduction se fait
        ici, une fois. Un index littéral est replié tout de suite : `t[1]`
        devient `t[0]` et non `t[(1) - 1]`."""
        if isinstance(e, ExprNumber):
            return str(e.value - 1)
        return f"({self._expr(e)}) - 1"

    # ── Fonctions / handlers ──────────────────────────────────────

    def _emit_function(self, fn: LuaFunction):
        signal = signal_name(fn.name)
        if signal is not None:
            owner = self.ctx.owner_kind if self.ctx.owner_kind in ("area", "camera") else "scene"
            if self.ctx.has_self:
                sig = f"static void {self.ctx.actor_sym}_{fn.name}(Actor* self, Actor* emitter, int value)"
            else:
                sig = f"static void {self.ctx.actor_sym}_{owner}_{fn.name}(Actor* emitter, int value)"
            self._w(sig + " {")
            self._indent += 1
            if "emitter" in fn.params:
                self._ref_types["emitter"] = REF_ACTOR
            # Un handler de signal d'un Prefab peut lire ou écrire son état par
            # instance, exactement comme un hook normal.
            mark = self._open_state_scope()
            self._emit_block(fn.body)
            self._close_state_scope(mark)
            self._ref_types.pop("emitter", None)
            self._indent -= 1
            self._w("}")
            self._w("")
            return
        if not self.ctx.has_self:
            sym = self.ctx.actor_sym
            if fn.name in self._known_hooks():
                sig = scene_event_sig(sym, fn.name, self.ctx.owner_kind)   # "void PONG_scene_on_start(void)"
            else:
                sig = f"static void {sym}_scene_{fn.name}(void)"
        else:
            sig_tpl = EVENT_C_SIGNATURES.get(fn.name)
            if sig_tpl is None:
                # PAS static : une fonction personnalisée (ni un hook connu, ni
                # `EVENT_C_SIGNATURES`) est le point d'entrée d'un EventCall :
                # une frame d'animation du sprite de CET actor peut l'appeler
                # depuis `main.c`, une autre unité de compilation.
                # Rien ne distingue ici « appelée par une frame » de « jamais
                # appelée » : les deux cas restent corrects avec une liaison
                # externe, et le linker élague ce qui ne sert à personne.
                sig = f"void {self.ctx.actor_sym}_{fn.name}(Actor* self)"
            else:
                sig = sig_tpl.format(prefix=self.ctx.actor_sym)
        # Un acteur reçoit ses boîtes en tag ; le script d'une Area aussi, pour l'acteur qui la touche (`on_actor_*`).
        box_params = (self.ctx.has_self or self.ctx.owner_kind == "area") and fn.name in COLLISION_EVENTS
        # `area` d'un événement d'Area : le C passe un `Area*`, le script tient une référence (le rang plus un).
        area_param = self.ctx.has_self and fn.name in AREA_EVENTS and AREA_PARAM in fn.params
        if box_params:
            # Les appelants passent des tags (`u8`) ; le script reçoit des RÉFÉRENCES de boîte.
            sig = sig.replace("u8 my_box", "u8 my_box_tag").replace("u8 other_box", "u8 other_box_tag")
        if area_param:
            sig = sig.replace("Area* area", "Area* area_ptr")
        self._w(sig + " {")
        self._indent += 1
        if box_params:
            for name, owner in BOX_PARAMS:
                if name in fn.params:
                    self._w(f"int {name} __attribute__((unused)) = actor_get_box({owner}, {name}_tag);")
                    self._ref_types[name] = REF_COLLISION_SHAPE
        if area_param:
            self._w(f"int {AREA_PARAM} __attribute__((unused)) = area_ref(area_ptr);")
            self._ref_types[AREA_PARAM] = REF_AREA
        mark = self._open_state_scope()
        self._emit_block(fn.body)
        if fn.name == "on_update":
            self._emit_sequence_pump()
        self._close_state_scope(mark)
        if area_param:
            self._ref_types.pop(AREA_PARAM, None)    # un `local area` d'une autre fonction n'en hérite pas
        self._indent -= 1
        self._w("}")
        self._w("")

    # ── Blocs et statements ───────────────────────────────────────

    def _emit_signal_dispatch(self, script: LuaScript):
        handlers = [(signal_name(fn.name), fn) for fn in script.functions]
        handlers = [(name, fn) for name, fn in handlers if name in self.ctx.signal_ids]
        if not handlers:
            return
        if self.ctx.has_self:
            sig = f"void {self.ctx.actor_sym}_on_signal(Actor* self, int signal, Actor* emitter, int value)"
        else:
            owner = self.ctx.owner_kind if self.ctx.owner_kind in ("area", "camera") else "scene"
            sig = f"void {self.ctx.actor_sym}_{owner}_on_signal(int signal, Actor* emitter, int value)"
        self._w(sig + " {")
        self._indent += 1
        self._w("switch(signal) {")
        self._indent += 1
        for name, fn in handlers:
            target = (f"{self.ctx.actor_sym}_{fn.name}" if self.ctx.has_self
                      else f"{self.ctx.actor_sym}_{owner}_{fn.name}")
            args = "self, emitter, value" if self.ctx.has_self else "emitter, value"
            self._w(f"case {self.ctx.signal_ids[name]}: {target}({args}); break;")
        self._w("default: break;")
        self._indent -= 1
        self._w("}")
        self._indent -= 1
        self._w("}")
        self._w("")

    def _emit_block(self, stmts: list):
        self._block_depth += 1
        for s in stmts:
            self._emit_stmt(s)
        self._block_depth -= 1
        if self._block_depth == 0 and self._lua_file:
            # Le corps d'une fonction est fini : ce qui suit (accolade, tranche suivante)
            # est du C généré, pas du script.
            self._lines.append(_LINE_RESET)

    def _mark_source(self, s):
        """`#line N "Script.lua"` avant un statement : une erreur de gcc sur le C émis cite
        alors la ligne du script. Une directive commence en colonne 0, d'où l'écriture directe."""
        line = getattr(s, "line", 0)
        if self._lua_file and line:
            self._lines.append(f'#line {line} "{_c_file_name(self._lua_file)}"')

    def _emit_stmt(self, s):
        self._mark_source(s)
        if isinstance(s, StmtCall):
            # `sfx:play(...)` posé SEUL ne tient pas sa référence : son canal
            # reste volable par l'effet suivant quand tout est plein (cf.
            # `hold` dans headers.py). C'est la seule décision
            # de tout le générateur qui dépend de la POSITION de l'appel et non
            # de ce qu'il contient : d'où ce test ici, et pas dans l'émetteur.
            if (isinstance(s.call, ExprCall)
                    and self._call_key(s.call.func) == "sfx.play"):
                self._w(self._emit_sfx_play(s.call.args, hold=False) + ";")
            elif self._live_guard_receiver(s.call) is not None:
                # Une action sur la référence d'un autre acteur : il a pu disparaître depuis
                # qu'on l'a obtenu. L'appel est sauté et signalé (log debug), jamais exigé.
                guard = "actor_exists_warn" if s.call.method in _LIFECYCLE_VERBS else "actor_active_warn"
                self._w(f'if ({guard}({self._live_guard_receiver(s.call)}, '
                        f'"{s.call.method}()")) {self._call_expr(s.call)};')
            else:
                self._w(self._call_expr(s.call) + ";")

        elif isinstance(s, StmtAssign):
            prop = resolve_prop(s.target, self._ref_types, self._kinds)
            if prop is not None:
                receiver, p = prop
                receiver = self._prop_receiver_c(s.target, p)
                if p.c_setter is None:
                    # lecture seule : le checker a déjà refusé ; on trace plutôt
                    # que d'émettre du C qui ne compile pas.
                    self.warnings.append(
                        f"{p.lua_name} is read-only : the assignment is ignored.")
                    return
                setter, value = self._prop_write(p, s.value, s.target)
                c_args = [receiver] if p.self_first else []
                c_args.append(value)
                guard = self._prop_guard(s.target.obj, receiver, p, "setting")
                self._w(f"{'if (' + guard + ') ' if guard else ''}{setter}({', '.join(c_args)});")
                return
            # `self.position.x = v` : un champ d'une propriété composée. Le C n'a
            # que le setter de la valeur ENTIÈRE, donc on lit, on change la
            # composante, on réécrit : dans un bloc, pour que le temporaire ne
            # survive pas à l'instruction.
            if isinstance(s.target, ExprIndex):
                owner = resolve_prop(s.target.obj, self._ref_types, self._kinds)
                if (owner is not None and owner[1].ptype in VEC_CONSTRUCTORS
                        and owner[1].c_setter is not None):
                    receiver, p = owner
                    receiver = self._prop_receiver_c(s.target.obj, p)
                    c_args = [receiver] if p.self_first else []
                    guard = self._prop_guard(s.target.obj.obj, receiver, p, "setting")
                    self._w(f"{'if (' + guard + ') ' if guard else ''}"
                            f"{{ {C_TYPES[p.ptype]} _field = {self._prop_read(receiver, p)}; "
                            f"_field.{s.target.field} = {self._expr(s.value)}; "
                            f"{p.c_setter}({', '.join(c_args + ['_field'])}); }}")
                    return
            if isinstance(s.target, ExprName) and s.target.name in self._held_refs:
                self._emit_held_ref_write(s.target.name, s.value)
                return
            access = self._export_access(s.target)
            if access is not None:
                self._emit_export_write(access, s.value)
                return
            if isinstance(s.target, ExprIndex):
                owner = self._export_access(s.target.obj)
                if owner is not None and owner[2].get("type") in EXPORT_COMPOSITES:
                    self._emit_export_field_write(owner, s.target.field, s.value)
                    return
            tgt = self._expr(s.target)
            index = self._enum_label_index(s.target, s.value)
            if index is not None:
                self._w(f"{tgt} = {index};")
                return
            # `global.titre = "Bonjour"` : une globale string tient un index de
            # texte, le littéral se résout comme celui d'un export string.
            if (isinstance(s.value, ExprString) and isinstance(s.target, ExprIndex)
                    and isinstance(s.target.obj, ExprName) and s.target.obj.name == "global"
                    and s.target.field in self.ctx.string_globals):
                val = self._ref_or_text_literal("string", s.value.value)
            else:
                val = self._expr(s.value)
            self._w(f"{tgt} = {val};")

        elif isinstance(s, StmtLocalAssign):
            # local M = require("Mouvement") : enregistre l'alias, pas de
            # déclaration C, la bibliothèque statique est inlinée dans l'en-tête.
            target = require_target(s.value)
            if target is not None:
                self._required_behaviors[s.name] = f"library_{require_name(target)}"
                return
            # Une variable de séquence qui traverse une attente est DÉJÀ
            # déclarée, dans l'état : son `local` n'est plus qu'une affectation.
            # Sans ça, le C redéclarerait un homonyme local à la tranche, et la
            # valeur ne survivrait pas à l'attente qui suit.
            lifted = self._local_state.get(s.name)
            if lifted is not None:
                # Le type de la référence se note même quand la variable est
                # HISSÉE dans l'état d'une séquence : c'est le même nom, et
                # `pas:set_volume(…)` doit rester un réglage d'effet après
                # l'attente qui l'a fait monter là.
                self._note_ref(s.name, s.value)
                if s.name in self._held_refs:
                    # Un acteur hissé est rangé en RÉFÉRENCE, comme une variable
                    # de tête : l'emplacement peut changer de main pendant l'attente.
                    self._emit_held_ref_write(s.name, s.value)
                    return
                val = self._expr(s.value) if s.value is not None else "0"
                self._w(f"{self._state_ref(lifted)} = {val};")
                return
            gdims = grid_dims(s.value)
            if gdims:
                # Une grille déclarée DANS un handler est reconstruite à chaque
                # appel, comme n'importe quel `local` de Lua.
                self._grids[s.name] = gdims
                self._w(f"{self._grid_decl(s.name, gdims)} = {{0}};")
                return
            dims = array_dims(s.value)
            if dims:
                # Un tableau déclaré DANS un handler est reconstruit à chaque
                # appel, comme n'importe quel `local` de Lua.
                self._arrays[s.name] = dims
                self._w(f"{self._array_decl(s.name, dims)} = "
                        f"{self._array_init(s.value, dims)};")
                return
            vt = ((infer_vec_type(s.value, self._vec_types, self._ref_types, self._kinds)
                   or self._export_vec_type(s.value)) if s.value is not None else None)
            if vt:
                self._vec_types[s.name] = vt
                self._w(f"{C_TYPES[vt]} {s.name} = {self._expr(s.value)};")
                return
            val = self._expr(s.value) if s.value is not None else "0"
            # `local b = actor:get("X")`, `actor:spawn(...)`, une variable de
            # tête qui tient une référence, ou un enfant (`self.bras`) : un
            # `Actor*` et non un `int`, sans quoi `b:destroy()` ne compilerait
            # pas. Même décision que pour le champ d'état d'une séquence.
            is_actor_ref = self._holds_actor(s.value)
            # Une RÉFÉRENCE rendue par un appel (`sfx.play`) porte le type C du
            # handle, et le nom est retenu : c'est lui qui dira à `_invoke` que
            # `pas:set_volume(80)` est un réglage d'effet et non d'acteur.
            rt = self._note_ref(s.name, s.value)
            library = self._literal_library(s.value)
            if library is not None:
                self._ref_libs[s.name] = library
            else:
                self._ref_libs.pop(s.name, None)
            target = self._target_of(s.value) if not isinstance(s.value, ExprName) else literal_actor_target(s.value)
            if target is not None:
                self._ref_targets[s.name] = target
            else:
                self._ref_targets.pop(s.name, None)
            ctype = "Actor*" if is_actor_ref else (REF_TYPE_TABLE[rt].c_type if rt else "int")
            self._w(f"{ctype} {s.name} = {val};")

        elif isinstance(s, StmtIf):
            cond = self._expr(s.cond)
            self._w(f"if ({cond}) {{")
            self._indent += 1
            self._emit_block(s.then)
            self._indent -= 1
            for elif_cond, elif_body in s.elseifs:
                self._w(f"}} else if ({self._expr(elif_cond)}) {{")
                self._indent += 1
                self._emit_block(elif_body)
                self._indent -= 1
            if s.else_:
                self._w("} else {")
                self._indent += 1
                self._emit_block(s.else_)
                self._indent -= 1
            self._w("}")

        elif isinstance(s, StmtWhile):
            self._w(f"while ({self._expr(s.cond)}) {{")
            self._indent += 1
            self._emit_block(s.body)
            self._indent -= 1
            self._w("}")

        elif isinstance(s, StmtForNum):
            # for i = start, stop[, step] do
            start = self._expr(s.start)
            stop  = self._expr(s.stop) if s.stop else "0"
            step  = self._expr(s.step) if s.step else "1"
            v     = s.var
            # Le SENS de la comparaison se décide au build, donc le pas doit
            # être un littéral (le checker le refuse autrement) : un pas calculé
            # obligerait à tester son signe à chaque tour, dans un moteur qui ne
            # teste rien ailleurs.
            descend = ((isinstance(s.step, ExprUnop) and s.step.op == "-")
                       or (isinstance(s.step, ExprNumber) and s.step.value < 0))
            cmp     = ">=" if descend else "<="
            self._w(f"for (int {v} = {start}; {v} {cmp} {stop}; {v} += {step}) {{")
            self._indent += 1
            self._emit_block(s.body)
            self._indent -= 1
            self._w("}")

        elif isinstance(s, StmtReturn):
            if s.values:
                self._w(f"return {self._expr(s.values[0])};")
            elif self._in_helper:
                self._w("return 0;")
            else:
                self._w("return;")

        elif isinstance(s, StmtBreak):
            self._w("break;")

        elif isinstance(s, StmtUnsupported):
            # Le checker a déjà refusé, et une erreur bloque le build : on
            # n'arrive ici que par le chemin des behaviors, où ses erreurs sont
            # relayées en avertissements. Le trou est alors ÉCRIT dans le C
            # plutôt que laissé invisible : c'est tout ce que ce fichier peut
            # faire d'honnête avec un code qu'il ne sait pas traduire.
            self._w(f"/* not translated: {s.node} (line {s.line}) */")

    # ── Expressions ───────────────────────────────────────────────

    def _expr(self, e) -> str:
        if e is None:
            return "0"
        if isinstance(e, ExprNumber):
            return str(e.value)
        if isinstance(e, ExprBool):
            return "1" if e.value else "0"
        if isinstance(e, ExprNil):
            return "0"
        if isinstance(e, ExprUnsupported):
            # Même chemin que StmtUnsupported ci-dessus : refusé par le checker,
            # atteint seulement depuis un behavior. `0` et le nœud en commentaire
            # valent mieux que l'ancien `__unsupported_Concat`, identifiant C
            # inexistant qui n'échouait qu'au `make`.
            return f"0 /* not translated: {e.node} (line {e.line}) */"
        if isinstance(e, ExprString):
            # String littérale en dehors d'un appel API → chaîne C (rare en v1)
            return _c_quoted(e.value)
        if isinstance(e, ExprName):
            raw = self._name_storage(e.name)
            # Une variable de tête qui tient un acteur range une RÉFÉRENCE : on la résout en
            # `Actor*` (ou nil si l'emplacement a changé de main depuis).
            if e.name in self._held_refs:
                return f"actor_ref_get({raw})"
            # Un export `actor_ref` range l'emplacement d'un acteur posé : `Actor*`, ou nil s'il est vide (-1) ou détruit.
            if e.name in self._export_actors:
                return f"actor_at({raw})"
            return raw
        if isinstance(e, ExprIndex):
            # screen.width / screen.height / etc. → littéral C
            if isinstance(e.obj, ExprName) and e.obj.name == "screen":
                val = SCREEN_CONSTANTS.get(e.field)
                if val is not None:
                    return str(val)
            # g.cols / g.rows d'une grille RAM : la géométrie est connue au build,
            # donc un littéral, pas un champ rangé en mémoire (comme `#t`).
            if (isinstance(e.obj, ExprName) and e.obj.name in self._grids
                    and e.field in ("cols", "rows")):
                cols, rows, _step = self._grids[e.obj.name]
                return str(cols if e.field == "cols" else rows)
            # PROPRIÉTÉ : self.position, camera.bound, other.velocity, scene.size…
            # Un accès pointé se traduit par le GETTER (appel C, ou expression
            # synthétique pour scene.size). Le champ qui suit (`self.position.x`)
            # se compose tout seul sur le résultat, comme en Lua.
            prop = resolve_prop(e, self._ref_types, self._kinds)
            if prop is not None:
                receiver, p = prop
                recv_c = self._prop_receiver_c(e, p)
                read = self._prop_read(recv_c, p)
                guard = self._prop_guard(e.obj, recv_c, p, "reading")
                return f"({guard} ? {read} : {self._prop_zero(p)})" if guard else read
            # `boss.Canon` : une partie de l'instance que `boss` tient. Nil si la référence est nil/périmée ou si la
            # partie a été détruite : `actor_child` ne fabrique jamais un pointeur à partir de NULL.
            child = self._child_of(e)
            if child is not None:
                if child.kind == "spawn":
                    return f"actor_child({self._expr(e.obj)}, {child.spec})"
                return f"actor_placed_child({self._expr(e.obj)}, {child.spec})"
            # `boss.hp` : un export d'un autre acteur, connu par son nom.
            access = self._export_access(e)
            if access is not None:
                sym, key, meta, recv = access
                c_type = export_setter_c_type(meta.get("type"))
                self._export_externs[f"{sym}_get_{key}"] = (
                    f"extern {c_type} {sym}_get_{key}(Actor* self);")
                # Un acteur disparu se lit comme zéro : 0, ou le composite nul `(Vec2){0}`.
                zero = f"({c_type}){{0}}" if meta.get("type") in EXPORT_COMPOSITES else "0"
                return (f'(actor_exists_warn({recv}, "reading {key}") ? '
                        f'{sym}_get_{key}({recv}) : {zero})')
            # Une grille citée seule n'a pas d'émission : le checker l'a refusée
            # (`_check_data_grid`), et il n'y a pas de valeur à produire.
            # `data.Objets` → le tableau const émis par data_tables.c. Ce qui
            # suit (l'indexation puis la colonne) se compose tout seul : le
            # `.champ` ci-dessous et `ExprIndexAt` s'appliquent au résultat,
            # exactement comme en Lua.
            table = data_table_ref(e)
            if table is not None:
                return f"g_data_{table}"
            # `global.nom` → la variable C émise par globals.c : NU (scalaire,
            # chantier global/const) ou base d'une indexation qui se compose toute
            # seule via `ExprIndexAt` (tableau), exactement
            # comme pour une table de données. Le nom du projet se cite en
            # clair : c'est la grammaire déjà LIVRÉE pour `data.Objets[i].prix`,
            # pas une forme inventée ici. Le checker a déjà refusé un nom
            # inconnu (`_check_global_scalar`/`_check_global_indexed`).
            if (isinstance(e.obj, ExprName) and e.obj.name == "global"
                    and e.field in self.ctx.global_names):
                return f"g_{e.field}"
            # `const.nom` → le symbole émis par constants.h : toujours nu, une
            # constante ne s'indexe jamais. Même geste, même garde côté
            # checker (`_check_const_scalar`).
            if (isinstance(e.obj, ExprName) and e.obj.name == "const"
                    and self.ctx.const_names and e.field in self.ctx.const_names):
                return f"CONST_{e.field.upper()}"
            # `self.bras` → l'enfant, désigné par une expression CONSTANTE.
            # Même geste que dans Godot : on tient son parent,
            # on nomme l'enfant. Rien n'est construit, rien n'est cherché au
            # runtime : c'est un `&g_actors[...]` ou un décalage de groupe.
            if (isinstance(e.obj, ExprName) and e.obj.name == "self"
                    and e.field in (self.ctx.child_refs or {})):
                return self.ctx.child_refs[e.field]
            # module.field : retourne le nom composé pour la résolution ultérieure
            return f"{self._expr(e.obj)}.{e.field}"
        if isinstance(e, ExprIndexAt):
            cell = self._grid_cell(e)
            if cell is not None:
                return cell
            return f"{self._expr(e.obj)}[{self._index(e.index)}]"
        if isinstance(e, ExprTable):
            # Un constructeur n'a de sens que comme initialiseur de déclaration
            # (`_array_init`) : ailleurs, il n'y a pas de tableau à écrire dedans.
            self.warnings.append("a { } constructor can only initialise an array "
                                 "declared with `local`.")
            return "0"
        if isinstance(e, (ExprInvoke, ExprCall)):
            return self._call_expr(e)
        if isinstance(e, ExprBinop):
            enum_cmp = self._prop_enum_compare(e)
            if enum_cmp is not None:
                return enum_cmp
            if e.op in ("==", "!="):
                for side, other in ((e.left, e.right), (e.right, e.left)):
                    index = self._enum_label_index(side, other)
                    if index is not None:
                        return f"({self._expr(side)} {e.op} {index})"
            lt = infer_vec_type(e.left, self._vec_types, self._ref_types, self._kinds)
            rt = infer_vec_type(e.right, self._vec_types, self._ref_types, self._kinds)
            vt = lt or rt
            if vt and e.op in ("+", "-", "*", "/"):
                # Pas d'opérateur `+`/`-`/`*` sur les structs en C : ce sont
                # les fonctions vec2_*/vec3_* de runtime_api_inline.h qui portent
                # l'opération (checker.py a déjà refusé vec2+vec3, vec*vec…).
                left, right = self._expr(e.left), self._expr(e.right)
                if e.op == "*" and not (lt and rt):
                    vecexpr, scalar = (left, right) if lt else (right, left)
                    return f"{vt}_scale({vecexpr}, {scalar})"
                fn = {"+": "add", "-": "sub", "*": "mul", "/": "div"}[e.op]
                # Un entier d'un côté : il vaut un vecteur dont toutes les composantes
                # sont cet entier (`v + 2`, `10 - v`).
                if not lt:
                    left = f"{vt}_splat({left})"
                elif not rt:
                    right = f"{vt}_splat({right})"
                return f"{vt}_{fn}({left}, {right})"
            if e.op in ("<<", ">>"):
                # Le C seul diffère du Lua sur un décalage (indéfini à 32+, `>>`
                # arithmétique) : cf. `bits_shl`/`bits_shr` de runtime_api_inline.h.
                fn = "bits_shl" if e.op == "<<" else "bits_shr"
                return f"{fn}({self._expr(e.left)}, {self._expr(e.right)})"
            return f"({self._expr(e.left)} {e.op} {self._expr(e.right)})"
        if isinstance(e, ExprUnop):
            if e.op == "#":
                n = self._array_length(e.operand)
                if n is None:
                    self.warnings.append("`#` applied to something other than an "
                                         "array declared in this script.")
                    return "0"
                return str(n)
            op = "!" if e.op == "not" else e.op
            return f"({op}{self._expr(e.operand)})"
        return "0"

    # ── Propriétés à domaine ──────────────────────────────────────
    # `self.obj_mode = "window"`, `blend.mode == "alpha"`, `other.name == "Ball"`.
    # Le C reste un entier ; ce qui change est ce que l'auteur écrit, et la
    # constante émise (`OBJ_MODE_WINDOW` plutôt que `2`, `ACTOR_BALL` plutôt
    # qu'un index de scène). La résolution passe par `_DOMAIN_CONSTANT`, la même
    # table que pour un ARGUMENT du même domaine : le domaine décide, pas ce
    # qui le porte.

    def _prop_constant(self, p, name: str, access=None) -> str:
        if p.domain in (DOMAIN_ANIM, DOMAIN_SPRITE_ID) and access is not None:
            library = self._child_library(access.obj)
            if library is not None:       # `self.Canon.anim == "tir"` : le sprite de l'enfant
                return _library_constant(p.domain, library, name, self._expr(access.obj))
        if p.domain == DOMAIN_IMAGE_STATE and access is not None:
            # L'état se nomme dans le sprite de l'image que le RÉCEPTEUR désigne
            # (`IMGST_{image}_{état}`) : le checker a déjà refusé une image inconnue.
            image = element_of(access.obj, self._ref_elements)
            if image:
                image = self.ctx.ui_ref_symbols.get(image, image)
                return image_state_constant(image, name)
        make = _DOMAIN_CONSTANT.get(p.domain)
        return make(self, name) if make else f'"{name}"'

    def _prop_write(self, p, value, access=None) -> tuple[str, str]:
        """(fonction C d'écriture, valeur C) pour une assignation de propriété.

        Le nom d'une énumération devient sa constante : et, quand la propriété
        a une porte NOMMÉE distincte (`self.direction`, un vec2 côté calcul mais
        une boussole côté nom), c'est elle qu'on emprunte : `actor_set_dir` prend
        un index 0-8, `actor_set_direction` prend un Vec2. Une propriété, deux
        écritures, deux fonctions : l'état atteint est le même."""
        if p.domain is not None and isinstance(value, ExprString):
            return ((p.c_setter_named or p.c_setter),
                    self._prop_constant(p, value.value, access))
        return p.c_setter, self._expr(value)

    def _prop_receiver_c(self, access, p=None) -> str:
        """Le récepteur C d'un accès de propriété, demandé à `_expr` : lui seul
        sait où vit un nom (état de séquence, slot de pool) et comment il se lit
        (une référence d'acteur se résout par `actor_ref_get`). Ce que
        `resolve_prop` rend à côté n'est qu'un LIBELLÉ, bon pour un message du
        checker : l'émettre tel quel citait un nom Lua absent du C."""
        c = self._expr(access.obj)
        # Une propriété HÉRITÉE (`menu.visible`, de `ui_element`) attend le récepteur de
        # son parent : la même conversion que pour une méthode héritée.
        if p is not None and "." in p.lua_name:
            owner = p.lua_name.split(".", 1)[0]
            ref = (self._ref_types.get(access.obj.name) if isinstance(access.obj, ExprName)
                   else infer_ref_type(access.obj, self._kinds, self._ref_types))
            if ref and owner in REF_TYPE_TABLE and owner != ref:
                c = ref_upcast(ref, owner, c)
        return c

    def _prop_read(self, receiver: str, p, named: bool = False) -> str:
        """Lecture d'une propriété, par sa porte ordinaire ou par sa porte
        nommée quand la comparaison porte sur un nom."""
        if not named and p.getter_expr is not None:
            return p.getter_expr
        fn = (p.c_getter_named or p.c_getter) if named else p.c_getter
        return f"{fn}({receiver})" if p.self_first else f"{fn}()"

    def _nullable_actor(self, obj) -> bool:
        """Le récepteur d'une propriété peut-il valoir nil ? Une variable qui tient un acteur, `actor:get`, `parent()` /
        `root()`, une partie nommée depuis une référence. `self`, `other`, `who` (le contexte du handler) et les enfants de
        `self` (une adresse du build) ne le sont jamais."""
        if isinstance(obj, ExprIndex) and isinstance(obj.obj, ExprName) and obj.obj.name == "self":
            return False
        return self._guardable_actor(obj)

    def _prop_guard(self, obj, receiver: str, p, what: str) -> Optional[str]:
        """Le test de vie à poser devant la lecture ou l'écriture de la propriété `p` d'un acteur que `obj` désigne, ou None.
        Les ACTIONS d'un acteur disparu sont sautées ; ses propriétés l'étaient mal : lire `s->oam_entry` à l'adresse 0, puis
        écrire `g_oam_entries[cette valeur]`. Même règle qu'un export : une lecture rend 0, une écriture est sautée, et un build
        debug le dit dans le log (`warning: reading position skipped, the actor is destroyed or nil`)."""
        if p.ref:
            return None                       # `a.parent` / `a.root` : `actor_parent(NULL)` rend déjà nil
        if not (p.lua_name.startswith("actor.") and p.self_first and p.getter_expr is None and self._nullable_actor(obj)):
            return None
        return f'actor_exists_warn({receiver}, "{what} {p.lua_name.split(".", 1)[1]}")'

    @staticmethod
    def _prop_zero(p) -> str:
        """La valeur d'une propriété qu'on n'a pas pu lire : 0, ou le composite nul `(Vec2){0}`."""
        return f"({C_TYPES[p.ptype]}){{0}}" if p.ptype in VEC_CONSTRUCTORS else "0"

    def _enum_label_index(self, var, label):
        """`team` / `"BLUE"` → 1, quand `var` est un export `enum` et `label` une
        de ses étiquettes (le checker a déjà refusé une étiquette inconnue). `var` peut
        aussi être l'export d'un autre acteur (`boss.state`)."""
        if not isinstance(label, ExprString):
            return None
        if isinstance(var, ExprName):
            labels = self._enum_exports.get(var.name)
        else:
            access = self._export_access(var)
            if access is not None and access[2].get("type") in EXPORT_NAMED:
                # `boss.target == "Player"` : le nom devient sa constante (ACTOR_*, SFX_*...).
                return self._ref_or_text_literal(access[2]["type"], label.value)
            labels = (access[2].get("values") if access and access[2].get("type") == "enum"
                      else None)
        if labels is None or label.value not in labels:
            return None
        return labels.index(label.value)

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

    def _export_access(self, expr):
        """(symbole C du propriétaire, export, méta, récepteur C) quand `expr` désigne un export
        scalaire d'un acteur connu par son nom (`boss.hp`), sinon None. Le symbole est celui
        du fichier qui DÉFINIT l'accesseur : `<Scène>_<Acteur>` pour un acteur posé, `<Scène>_<Prefab>`
        pour un prefab, comme pour les setters de `actor:spawn`."""
        if not isinstance(expr, ExprIndex):
            return None
        target = self._target_of(expr.obj)
        if target is None:
            return None
        kind, name = target
        metas = self.ctx.actor_exports if kind == "get" else self.ctx.spawn_exports
        meta = ((metas or {}).get(name) or {}).get(expr.field)
        if meta is None or meta.get("type") not in EXPORT_ACCESSIBLE:
            return None
        from codegen.c_names import sym as c_sym
        owner = ((self.ctx.actor_models or {}).get(name) if kind == "get" else None)
        return (owner or f"{self.ctx.scene_sym}_{c_sym(name)}", expr.field, meta, self._expr(expr.obj))

    def _emit_export_write(self, access, value) -> None:
        """`boss.hp = 3` → le setter de l'acteur, sauté et signalé si l'acteur a disparu."""
        sym, key, meta, recv = access
        typ = meta.get("type")
        c_type = export_setter_c_type(typ)
        self._export_externs[f"{sym}_set_{key}"] = (
            f"extern void {sym}_set_{key}(Actor* self, {c_type} v);")
        if typ == "enum" and isinstance(value, ExprString):
            labels = meta.get("values") or []
            cval = str(labels.index(value.value)) if value.value in labels else "0"
        elif typ in EXPORT_NAMED and isinstance(value, ExprString):
            cval = self._ref_or_text_literal(typ, value.value)
        else:
            cval = self._expr(value)
        self._w(f'if (actor_exists_warn({recv}, "writing {key}")) {sym}_set_{key}({recv}, {cval});')

    def _name_storage(self, name: str) -> str:
        """Où vit ce nom dans le C émis, avant toute conversion de lecture.

        Une variable d'une séquence qui traverse une attente vit dans l'état de
        cette séquence, et masque un éventuel homonyme de tête, comme un `local`
        masque en Lua. Dans un prefab poolé, une variable de tête écrite par le
        script vit dans le slot de CETTE instance, pas au scope fichier. Une
        seule réponse, pour la lecture comme pour l'écriture : deux endroits qui
        la calculaient séparément ont divergé (le récepteur d'une propriété
        citait le nom Lua, absent du C émis)."""
        field = self._local_state.get(name)
        if field is None:
            field = self._pool_state.get(name)
        return self._state_ref(field) if field is not None else name

    def _emit_held_ref_write(self, name: str, value) -> None:
        """`last = actor:spawn(...)` sur une variable de tête : on range la RÉFÉRENCE de l'acteur
        (sa génération y est retenue), `nil` la vide."""
        raw = self._name_storage(name)
        if isinstance(value, ExprNil):
            self._w(f"{raw} = 0;")
        else:
            self._w(f"{raw} = actor_ref_make({self._expr(value)});")

    def _emit_export_field_write(self, access, field: str, value) -> None:
        """`boss.tint.x = 3` : le C n'a que le setter de la valeur ENTIÈRE, on lit, on change la
        composante, on réécrit, dans un bloc pour que le temporaire ne survive pas."""
        sym, key, meta, recv = access
        c_type = export_setter_c_type(meta.get("type"))
        self._export_externs[f"{sym}_get_{key}"] = f"extern {c_type} {sym}_get_{key}(Actor* self);"
        self._export_externs[f"{sym}_set_{key}"] = (
            f"extern void {sym}_set_{key}(Actor* self, {c_type} v);")
        self._w(f'if (actor_exists_warn({recv}, "writing {key}")) '
                f'{{ {c_type} _field = {sym}_get_{key}({recv}); _field.{field} = {self._expr(value)}; '
                f'{sym}_set_{key}({recv}, _field); }}')

    def _export_vec_type(self, expr) -> Optional[str]:
        """`vec2` / `vec3` / `rect` quand `expr` lit un export composite d'un autre acteur : le
        type d'une variable locale qui le reçoit (`local t = boss.tint`)."""
        access = self._export_access(expr)
        if access is not None and access[2].get("type") in EXPORT_COMPOSITES:
            return access[2]["type"]
        return None

    def _prop_enum_compare(self, e) -> Optional[str]:
        """`blend.mode == "alpha"` → `(blend_get_mode() == BLD_MODE_ALPHA)`, et
        `self.direction == "west"` → `(actor_get_dir(self) == DIR_WEST)`.

        Sans ça, la comparaison partirait sur une chaîne C là où le getter rend
        un entier : gcc accepterait le pointeur, et le test serait toujours
        faux. Pire pour `self.direction`, dont le getter ordinaire rend un
        `Vec2` : que le C ne sait pas comparer du tout. La lecture passe donc
        par la même porte que l'écriture."""
        if e.op not in ("==", "!="):
            return None
        for prop_side in (e.left, e.right):
            prop = resolve_prop(prop_side, self._ref_types, self._kinds)
            if prop is None or prop[1].domain is None:
                continue
            receiver, p = prop
            receiver, p = prop
            receiver = self._prop_receiver_c(prop_side, p)
            other = e.right if prop_side is e.left else e.left
            if not isinstance(other, ExprString):
                continue
            const = self._prop_constant(p, other.value, prop_side)
            read  = self._prop_read(receiver, p, named=True)
            guard = self._prop_guard(prop_side.obj, receiver, p, "reading")
            if guard:
                read = f"({guard} ? {read} : 0)"
            left  = read  if prop_side is e.left else const
            right = const if prop_side is e.left else read
            return f"({left} {e.op} {right})"
        return None

    # ── Résolution des appels API ──────────────────────────────────

    def _call_expr(self, e) -> str:
        """Génère le C pour un appel de fonction/méthode."""
        if isinstance(e, ExprInvoke):
            return self._invoke(e)
        if isinstance(e, ExprCall):
            return self._call(e)
        return "/* unhandled call */"

    def _grid_of(self, expr):
        """La fiche d'accès de la grille que cette expression désigne, ou None."""
        name = data_grid_ref(expr)
        return (self.ctx.scene_grids or {}).get(name) if name is not None else None

    def _grid_cell(self, e: ExprIndexAt) -> Optional[str]:
        """`data.grid.T[x][y]` → l'indexation du tableau mis à plat.

        La grille est émise en une dimension (rangées concaténées), donc la chaîne
        `[x][y]` ne se compose pas toute seule comme celle d'une table : l'ordre est
        la colonne puis la rangée, et les index partent de 1 comme tout tableau du
        sous-ensemble."""
        if not isinstance(e.obj, ExprIndexAt):
            return None
        # Grille RAM du script : `g[x][y]`, LECTURE ET ÉCRITURE. Le tableau est à
        # plat (comme les grilles peintes), donc la chaîne `[x][y]` se remet en
        # forme ici. Dans un prefab poolé, le nom vit dans l'état de l'instance :
        # `_name_storage` donne `state->g`.
        if isinstance(e.obj.obj, ExprName) and e.obj.obj.name in self._grids:
            cols, _rows, _step = self._grids[e.obj.obj.name]
            base = self._name_storage(e.obj.obj.name)
            x, y = self._index(e.obj.index), self._index(e.index)
            return f"{base}[({y}) * {cols} + ({x})]"
        grid = self._grid_of(e.obj.obj)
        if grid is None:
            return None
        self._uses_grids = True
        # `_index` fait déjà la traduction de la base 1 vers la base 0, une fois.
        x, y = self._index(e.obj.index), self._index(e.index)
        return f"{grid.sym}[({y}) * {grid.width} + ({x})]"

    def _grid_at(self, e: ExprInvoke) -> Optional[str]:
        """`g:value_at(px, py)` → `grid_value_at(...)` (la valeur de la case) et
        `g:contains(px, py)` → `grid_contains(...)` (le point tombe-t-il dans la
        grille), en pixels monde.

        Toute la géométrie est connue à la compilation : la fonction inline ne
        fait qu'un décalage et un test de bornes (cf. `runtime_api_inline.h`), et
        hors de la grille `value_at` vaut 0. Vaut pour une grille peinte
        (`data.grid.T`, résolue par son nom au build) comme pour une grille RAM du
        script."""
        if not (e.method in ("value_at", "contains") and len(e.args) == 2):
            return None
        if isinstance(e.obj, ExprName) and e.obj.name in self._grids:
            cols, rows, step = self._grids[e.obj.name]
            base, shift = self._name_storage(e.obj.name), self._grid_shift(step)
        else:
            grid = self._grid_of(e.obj)
            if grid is None:
                return None
            self._uses_grids = True
            cols, rows, base, shift = grid.width, grid.height, grid.sym, grid.shift
        px, py = (self._expr(a) for a in e.args)
        # `contains` ne lit aucune case : juste la géométrie (le point tombe-t-il
        # dans la grille), là où `value_at` rend la valeur de la case.
        if e.method == "contains":
            return f"grid_contains({cols}, {rows}, {shift}, {px}, {py})"
        return f"grid_value_at({base}, {cols}, {rows}, {shift}, {px}, {py})"

    def _grid_write(self, e: ExprInvoke) -> Optional[str]:
        """`g:fill(v)` / `g:fill_rect(x, y, w, h, v)` / `g:regions(out)` : une
        opération récepteur d'ÉCRITURE ou d'analyse locale, posée comme une
        instruction. Le récepteur est soit une grille RAM du script (une variable),
        soit une grille RAM de la scène (`data.grid.<Nom>`, partagée par tous ses
        scripts) : le même tampon RAM. Le checker a déjà validé la méthode, ses
        arguments et que la grille est inscriptible ; une grille peinte en ROM est
        en lecture seule, refusée là-bas. L'ANALYSE de passage (coût, chemin, flux,
        vue) passe par le module `navigation` (`_emit_nav_*`), pas par le récepteur."""
        if isinstance(e.obj, ExprName) and e.obj.name in self._grids:
            cols, rows, _step = self._grids[e.obj.name]
            base = self._name_storage(e.obj.name)
        else:
            grid = self._grid_of(e.obj)
            if grid is None or not grid.ram:
                return None
            cols, rows, _step = grid.cols, grid.rows, grid.step
            base = grid.sym
            self._uses_grids = True
        if e.method == "fill" and len(e.args) == 1:
            return f"grid_fill({base}, {rows * cols}, {self._expr(e.args[0])})"
        if e.method == "fill_rect" and len(e.args) == 5:
            x, y, w, h, v = e.args
            # L'origine passe de la base 1 à la base 0 ici, une fois (comme `_index`
            # pour une case) ; la taille et la valeur sont des expressions nues.
            return (f"grid_fill_rect({base}, {cols}, {rows}, "
                    f"{self._index(x)}, {self._index(y)}, "
                    f"{self._expr(w)}, {self._expr(h)}, {self._expr(v)})")
        if e.method == "regions" and len(e.args) == 1:
            # Le récepteur est la carte à découper ; `out` reçoit un id par case.
            # Le checker a déjà vérifié que `out` est une grille inscriptible.
            optr = self._grid_pointer(e.args[0])
            if optr is None:
                return None
            return f"grid_regions({base}, {optr}, {cols}, {rows})"
        if e.method == "copy_from" and len(e.args) == 1:
            # `source` est copiée dans le récepteur ; le checker a vérifié la même
            # géométrie. `n = rows * cols` cases, un octet chacune.
            sptr = self._grid_pointer(e.args[0])
            if sptr is None:
                return None
            return f"grid_copy_from({base}, {sptr}, {rows * cols})"
        return None

    # ── Le module navigation : analyser une ou plusieurs grilles ─────
    # Même émission inline qu'avant, mais la grille vient d'un ARGUMENT (plus du
    # récepteur). `_grid_emit` rend (base, cols, rows, step) de la grille PRIMAIRE
    # (celle dont la géométrie fait autorité) ; les autres grilles sont de simples
    # pointeurs (`_grid_pointer`). Le checker a déjà validé le rôle de chaque
    # argument : une sortie fautive rend "0", le C ne sera pas atteint.

    def _grid_emit(self, expr):
        """(base, cols, rows, step) de la grille désignée par `expr` : une grille RAM
        du script (nom) ou une grille de la scène (`data.grid.<Nom>`). None sinon."""
        if isinstance(expr, ExprName) and expr.name in self._grids:
            cols, rows, step = self._grids[expr.name]
            return self._name_storage(expr.name), cols, rows, step
        grid = self._grid_of(expr)
        if grid is None:
            return None
        self._uses_grids = True
        return grid.sym, grid.cols, grid.rows, grid.step

    def _emit_nav_sample_collision(self, args: list) -> str:
        info = self._grid_emit(args[0])     # out : grille primaire
        if info is None:
            return "0"
        base, cols, rows, step = info
        return f"collision_sample({base}, {cols}, {rows}, {step})"

    def _emit_nav_line_of_sight(self, args: list) -> str:
        info = self._grid_emit(args[0])     # blockers : grille primaire
        if info is None:
            return "0"
        base, cols, rows, _step = info
        x0, y0, x1, y1 = args[1:5]
        return (f"grid_line_of_sight({base}, {cols}, {rows}, "
                f"{self._index(x0)}, {self._index(y0)}, "
                f"{self._index(x1)}, {self._index(y1)})")

    def _emit_nav_spread_from(self, args: list) -> str:
        info = self._grid_emit(args[0])     # out : carte de coûts, grille primaire
        if info is None:
            return "0"
        base, cols, rows, _step = info
        sx, sy, budget = args[1:4]
        terrain = args[4] if len(args) >= 6 else None
        couts = args[5] if len(args) >= 6 else None
        bloque = args[6] if len(args) == 7 else None
        # Terrain et coûts facultatifs : sans eux, coût uniforme (terrain NULL,
        # costs NULL, costs_len 0), l'inline ajoute 1 par pas.
        tptr, cp0, cp1 = "0", "0", "0"
        if terrain is not None:
            t = self._grid_pointer(terrain)
            c = self._array_pointer(couts)
            if t is None or c is None:
                return "0"
            tptr, cp0, cp1 = t, c[0], c[1]
        bptr = "0"
        if bloque is not None:
            b = self._grid_pointer(bloque)
            if b is None:
                return "0"
            bptr = b
        return (f"grid_flood({base}, {tptr}, {bptr}, {cols}, {rows}, "
                f"{self._index(sx)}, {self._index(sy)}, {self._expr(budget)}, "
                f"{cp0}, {cp1})")

    def _emit_nav_path_to(self, args: list) -> str:
        info = self._grid_emit(args[0])     # cost_map : grille primaire
        if info is None:
            return "0"
        base, cols, rows, _step = info
        tx, ty, out = args[1], args[2], args[3]
        optr = self._array_pointer(out)
        if optr is None:
            return "0"
        return (f"grid_path_to({base}, {cols}, {rows}, "
                f"{self._index(tx)}, {self._index(ty)}, {optr[0]}, {optr[1]})")

    def _emit_nav_make_flow(self, args: list) -> str:
        info = self._grid_emit(args[0])     # cost_map : grille primaire
        if info is None:
            return "0"
        base, cols, rows, _step = info
        dptr = self._grid_pointer(args[1])  # out
        if dptr is None:
            return "0"
        return f"grid_flow_map({base}, {dptr}, {cols}, {rows})"

    def _emit_nav_flow_to(self, args: list) -> str:
        info = self._grid_emit(args[0])     # out : champ de flux, grille primaire
        if info is None:
            return "0"
        base, cols, rows, step = info
        pe = self._expr(args[1])
        budget = self._expr(args[2]) if len(args) == 3 else "254"
        return (f"grid_target({base}, {cols}, {rows}, {self._grid_shift(step)}, "
                f"({pe}).x, ({pe}).y, {budget})")

    def _emit_nav_direction_at(self, args: list) -> str:
        info = self._grid_emit(args[0])     # flow : grille primaire
        if info is None:
            return "0"
        base, cols, rows, step = info
        pe = self._expr(args[1])
        return (f"grid_step_at({base}, {cols}, {rows}, {self._grid_shift(step)}, "
                f"({pe}).x, ({pe}).y)")

    def _emit_nav_reachable(self, args: list) -> str:
        info = self._grid_emit(args[0])     # cost_map : grille primaire
        if info is None:
            return "0"
        base, cols, rows, step = info
        pe = self._expr(args[1])
        return (f"grid_reachable({base}, {cols}, {rows}, {self._grid_shift(step)}, "
                f"({pe}).x, ({pe}).y)")

    def _emit_nav_cost_at(self, args: list) -> str:
        info = self._grid_emit(args[0])     # cost_map : grille primaire
        if info is None:
            return "0"
        base, cols, rows, step = info
        pe = self._expr(args[1])
        return (f"grid_cost_at({base}, {cols}, {rows}, {self._grid_shift(step)}, "
                f"({pe}).x, ({pe}).y)")

    def _emit_nav_arrived(self, args: list) -> str:
        info = self._grid_emit(args[0])     # flow : grille primaire
        if info is None:
            return "0"
        base, cols, rows, step = info
        pe = self._expr(args[1])
        return (f"grid_arrived({base}, {cols}, {rows}, {self._grid_shift(step)}, "
                f"({pe}).x, ({pe}).y)")

    # Navigation sans grille : des positions vec2 en entrée, un vec2 en sortie ;
    # aucune grille à résoudre, juste les expressions d'arguments.
    def _emit_nav_approach(self, args: list) -> str:
        a = [self._expr(x) for x in args]
        return f"nav_approach({a[0]}, {a[1]}, {a[2]}, {a[3]}, {a[4]})"

    def _emit_nav_keep_distance(self, args: list) -> str:
        a = [self._expr(x) for x in args]
        return f"nav_keep_distance({a[0]}, {a[1]}, {a[2]}, {a[3]}, {a[4]})"

    def _grid_pointer(self, expr) -> Optional[str]:
        """Le pointeur C d'une grille désignée par `expr` : une grille RAM (son
        nom) ou une grille peinte (`data.grid.X`, son symbole const). None sinon."""
        if isinstance(expr, ExprName) and expr.name in self._grids:
            return self._name_storage(expr.name)
        grid = self._grid_of(expr)
        return grid.sym if grid is not None else None

    def _array_pointer(self, expr) -> Optional[tuple[str, int]]:
        """(pointeur C, longueur) d'un array à une dimension désigné par `expr`,
        None sinon. La longueur, connue au build, borne la table des coûts."""
        if isinstance(expr, ExprName):
            dims = self._arrays.get(expr.name)
            if dims is not None and len(dims) == 1:
                return (self._name_storage(expr.name), dims[0])
        return None

    def _invoke(self, e: ExprInvoke) -> str:
        """var:method(args) : var peut être self, une variable Actor*/référence,
        OU une expression qui rend directement un actor (`actor:get("X")`,
        `actor:spawn(...)`, `self.<enfant>`) ou une référence (`sfx:play(...)`).
        Ce dernier cas évite d'imposer un local intermédiaire pour chaîner :
        `actor:get("Foe"):move_to(p, 2)` marche sans `local u = actor:get(...)`."""
        cell = self._grid_at(e)
        if cell is not None:
            return cell
        write = self._grid_write(e)
        if write is not None:
            return write
        if isinstance(e.obj, ExprName):
            name = e.obj.name          # "self", "other", "paddle", ...
            ref  = self._ref_types.get(name)
        else:
            # Chaîne directe : on ne l'accepte que si l'expression réceptrice a un
            # type connu : un actor ou une référence. Sinon le repli `actor_*`
            # plus bas inventerait un appel sur n'importe quelle expression.
            name = None
            ref  = infer_ref_type(e.obj, self._kinds, self._ref_types)
            if not (ref or self._is_actor_expr(e.obj)):
                return "/* invoke on complex expression ignored */"
        # Le NOM écrit sert de clé (type de référence, tables de dispatch) ; ce
        # qui est ÉMIS passe par `_expr`, parce qu'une variable peut vivre
        # ailleurs que sous son nom : hissée dans l'état d'une séquence qui
        # traverse une attente, ou dans le slot d'un prefab poolé. Une expression
        # réceptrice, elle, s'émet directement.
        receiver = self._expr(e.obj)
        # Les méthodes d'actor sont indexées sous "self:" ; celles d'une
        # référence sous le type qu'elle porte (`sfx:`). Le repli `actor_*`
        # plus bas ne doit surtout pas s'appliquer à une référence : il
        # inventerait un `actor_set_volume(pas, …)` qui ne compile pas.
        # Un type HÉRITE de son parent : `menu:hide()` est une méthode de `ui_element`, dont
        # le C attend l'index d'ÉLÉMENT, pas celui de la liste (cf. `RefType.to_base`).
        found = ref_member(ref, e.method, ":") if ref else None
        if found is not None:
            key = f"{found[0]}:{e.method}"
            receiver = ref_upcast(ref, found[0], receiver)
        else:
            key = f"{ref}:{e.method}" if ref else f"{REF_ACTOR}:{e.method}"
        custom = _INVOKE_CUSTOM.get(key)
        if custom:
            return custom(self, e.args, receiver)
        api = RUNTIME_API.get(key)
        if api is None:
            if ref:
                return f"/* {name or '?'}:{e.method}(): unknown on a {ref} reference */"
            args = ", ".join(self._expr(a) for a in e.args)
            return f"actor_{e.method}({receiver}, {args})"
        return self._emit_api_call(api, e.args, receiver=receiver,
                                   library=self._child_library(e.obj))

    def _live_guard_receiver(self, call) -> Optional[str]:
        """Le récepteur C d'une action d'acteur posée SEULE sur la référence d'un autre
        acteur (`boss:move(...)`, `self.Tete:hide()`, `actor:get("X"):hide()`), sinon None.
        `self`, `other` et `who` sont le contexte du handler, donc toujours vivants. Le récepteur est répété
        dans le test : seules les formes sans effet (variable, `get`, enfant) sont gardées,
        jamais `actor:spawn(...)` qui naîtrait deux fois."""
        if not isinstance(call, ExprInvoke):
            return None
        obj = call.obj
        return self._expr(obj) if self._guardable_actor(obj) else None

    def _guardable_actor(self, obj) -> bool:
        """Le récepteur peut-il être répété dans le test de vie sans effet de bord ? Une variable qui tient un acteur,
        `actor:get`, un enfant de `self`, et `parent()` / `root()` de l'un d'eux ou de `self` / `other` / `who` : ces
        deux-là peuvent rendre nil, c'est justement ce que le garde attrape."""
        if isinstance(obj, ExprName):
            return (obj.name not in ("self", "other", "who")
                    and self._ref_types.get(obj.name) == REF_ACTOR)
        if isinstance(obj, ExprCall):
            return self._call_key(obj.func) == "actor.get"
        if isinstance(obj, ExprIndex):
            prop = resolve_prop(obj, self._ref_types, self._kinds)
            if prop is not None and prop[1].ref == REF_ACTOR:
                return True
        if isinstance(obj, ExprIndex) and obj.field in ACTOR_NAV_PROPS:
            base = obj.obj                                   # `other.parent` : nil possible, et sans effet de bord
            return (isinstance(base, ExprName) and base.name in ("self", "other", "who")) or self._guardable_actor(base)
        if self._child_of(obj) is not None:
            return self._guardable_actor(obj.obj)          # `boss.Canon` : pur tant que `boss` l'est
        return (isinstance(obj, ExprIndex) and isinstance(obj.obj, ExprName)
                and obj.obj.name == "self" and obj.field in (self.ctx.child_refs or {}))

    def _child_library(self, expr):
        """Les sprites de l'acteur que `expr` désigne quand ce n'est pas `self` : un enfant
        (`self.bras`), un littéral (`actor:get("Boss")`) ou une variable qui en tient un."""
        if isinstance(expr, ExprName):
            return self._ref_libs.get(expr.name)
        if (isinstance(expr, ExprIndex) and isinstance(expr.obj, ExprName)
                and expr.obj.name == "self"):
            return (self.ctx.child_sprites or {}).get(expr.field)
        return self._literal_library(expr)

    def _literal_library(self, expr):
        """Les sprites de l'acteur qu'`expr` désigne par un littéral (`actor:get("X")`, `actor:spawn("X")`) ou par une
        partie de prefab connue (`boss.Canon`), sinon None."""
        child = self._child_of(expr)
        if child is not None:
            libs = self.ctx.prefab_child_sprites if child.kind == "spawn" else self.ctx.actor_child_sprites
            return ((libs or {}).get(child.owner) or {}).get(child.name)
        return literal_actor_library(expr, self.ctx.actor_sprites, self.ctx.prefab_sprites)

    def _is_actor_expr(self, expr) -> bool:
        """L'expression rend-elle un `Actor*` ? Mêmes cas que la détection de
        type d'un `local` (actor.get, actor.spawn, `self.<enfant>` d'un prefab
        segmenté : cf. StmtLocal dans `_emit_block`)."""
        if isinstance(expr, ExprCall):
            if self._call_key(expr.func) == "actor.get":
                return True
            if self._call_key(expr.func) == "actor.spawn":
                return True
        return (isinstance(expr, ExprIndex)
                and isinstance(expr.obj, ExprName)
                and expr.obj.name == "self"
                and expr.field in (self.ctx.child_refs or {}))

    def _emit_signal_emit(self, args: list) -> str:
        if not args or not isinstance(args[0], ExprString):
            return "0"
        ident = self.ctx.signal_ids.get(args[0].value)
        if ident is None:
            return "0"
        emitter = self._expr(args[1]) if len(args) > 1 else "0"
        value = self._expr(args[2]) if len(args) > 2 else "0"
        return f"signal_emit({ident}, {emitter}, {value})"

    def _call(self, e: ExprCall) -> str:
        """func(args) ou module.func(args)"""
        key = self._call_key(e.func)

        if key in VEC_CONSTRUCTORS:
            # vec2(x, y) / vec3(x, y, z) / rect(x, y, w, h) → littéral composé
            # C, pas un appel : aucune fonction `vec2`/`rect` n'existe côté runtime.
            args = ", ".join(self._expr(a) for a in e.args)
            return f"({C_TYPES[key]}){{{args}}}"

        if key in VEC_FUNCTIONS:
            # dot(a, b) → vec2_dot(a, b) : le type des arguments choisit la fonction C.
            vt = infer_vec_type(e.args[0], self._vec_types, self._ref_types, self._kinds)                 if e.args else None
            if vt not in ("vec2", "vec3") or len(e.args) != 2:
                return "0"   # le checker a déjà refusé : rien de valide à émettre
            return f"{vt}_{key}({self._expr(e.args[0])}, {self._expr(e.args[1])})"

        if key in self._helpers:
            args = [self._expr(a) for a in e.args]
            if self.ctx.has_self:
                args.insert(0, "self")
            return f"{self.ctx.actor_sym}_{key}({', '.join(args)})"

        # Appel sur un behavior requis : AI.update(self, x) → beh_foo_update(self, x)
        if (isinstance(e.func, ExprIndex)
                and isinstance(e.func.obj, ExprName)
                and e.func.obj.name in self._required_behaviors):
            sym  = self._required_behaviors[e.func.obj.name]
            func = f"{sym}_{e.func.field}"
            args = ", ".join(self._expr(a) for a in e.args)
            return f"{func}({args})"

        # Cas spéciaux résolus directement par le codegen (table de dispatch,
        # cf. _CALL_CUSTOM en bas de fichier : pas d'appel de fonction C simple,
        # ou arguments C synthétisés depuis le contexte de build).
        custom = _CALL_CUSTOM.get(key) if key else None
        if custom:
            return custom(self, e.args)

        api = RUNTIME_API.get(key) if key else None
        if api is None:
            # Appel à une fonction helper interne ou inconnue
            func_c = key or self._expr(e.func)
            args   = ", ".join(self._expr(a) for a in e.args)
            return f"{func_c}({args})"
        return self._emit_api_call(api, e.args, with_self=False)

    def _call_key(self, func_expr) -> Optional[str]:
        if isinstance(func_expr, ExprName):
            return func_expr.name
        if isinstance(func_expr, ExprIndex):
            if isinstance(func_expr.obj, ExprName):
                return f"{func_expr.obj.name}.{func_expr.field}"
        return None

    def _emit_api_call(self, api: ApiFunc, lua_args: list,
                       with_self: bool = False, receiver: str | None = None,
                       library=None) -> str:
        """Génère l'appel C en résolvant les args string → constantes. `library` : les
        sprites du récepteur quand ce n'est pas `self` (cf. `_child_library`)."""
        c_args = []
        if receiver is not None:
            c_args.append(receiver)
        elif with_self:
            c_args.append("self")
        for param, arg in zip(api.params, lua_args):
            c_args.append(self._resolve_arg(param, arg, receiver, library))
        # Args variadiques : tous ceux qui dépassent les params déclarés
        if api.variadic:
            for extra in lua_args[len(api.params):]:
                c_args.append(self._expr(extra))
        c_args.extend(str(a) for a in api.fixed_args)
        return f"{api.c_func}({', '.join(c_args)})"

    def _emit_text_literal(self, api_key: str, args: list, text_arg: int,
                           receiver: Optional[str] = None) -> str:
        """Un littéral texte pose ses `$locale` puis appelle l'API.

        Les textes nommés, et les littéraux qui ne citent que globals/constantes,
        gardent l'appel direct historique. Une locale est reconnue dans le
        littéral par le même parseur de balisage que la table de textes : aucune
        seconde grammaire cachée dans le codegen.
        """
        api = RUNTIME_API[api_key]
        call = self._emit_api_call(api, args, receiver=receiver)
        if len(args) <= text_arg or not isinstance(args[text_arg], ExprString):
            return call
        literal = args[text_arg].value
        if literal in (self.ctx.text_keys or []):
            return call
        from core.text_markup import parse, KIND_VALUE
        globals_ = set(self.ctx.global_names or [])
        constants = set(self.ctx.const_names or [])
        names = []
        for marker in parse(literal).markers:
            # Les constantes sont cuites dans l'entrée anonyme par font_emit.
            # Toute autre valeur, locale OU globale, passe par son rang de
            # tampon, afin qu'une locale homonyme puisse masquer la globale.
            if marker.kind == KIND_VALUE and marker.value not in constants \
                    and marker.value not in names:
                names.append(marker.value)
        if not names:
            return call
        setters = ["text_args_clear()"]
        values = []
        for name in names:
            # Même règle que Lua : une locale visible masque une globale. Les
            # globals passaient autrefois directement par la table de textes ;
            # un littéral passe désormais uniformément par son site d'appel,
            # afin que les deux cas restent distinguables.
            values.append(self._expr(ExprName(name)) if name in self._local_names
                          else f"g_{name}" if name in globals_ else "0")
        setters += [f"text_arg_set({i}, {value})"
                    for i, value in enumerate(values)]
        return "(" + ", ".join(setters + [call]) + ")"

    def _emit_text_draw(self, args: list) -> str:
        return self._emit_text_literal("text.draw", args, 2)

    def _emit_text_box_draw(self, args: list, receiver: str) -> str:
        return self._emit_text_literal(f"{REF_TEXT_BOX}:draw", args, 0, receiver)

    def _resolve_arg(self, param, arg, receiver: str = "self", library=None) -> str:
        """Convertit un arg Lua en expression C, résolvant les strings → constantes."""
        from .api import PARAM_STR_LITERAL
        if param.ptype == PARAM_STR_LITERAL:
            # Chaîne littérale → guillemets C, sans résolution de constante
            val = arg.value if isinstance(arg, ExprString) else self._expr(arg)
            return _c_quoted(val) if isinstance(arg, ExprString) else val
        if not isinstance(arg, ExprString) or param.domain is None:
            return self._expr(arg)
        name = arg.value
        if library is not None and param.domain in (DOMAIN_ANIM, DOMAIN_SPRITE_ID, DOMAIN_BOX_ID):
            return _library_constant(param.domain, library, name, receiver)
        make_constant = _DOMAIN_CONSTANT.get(param.domain)
        if make_constant is None:
            # Domaine sans constante générique : la chaîne part telle quelle.
            # Légitime pour les domaines résolus par un émetteur dédié
            # (_DOMAIN_EMITTED_ELSEWHERE), qui n'arrivent pas jusqu'ici : et
            # c'est `validator._check_api_domains` qui garantit qu'aucun autre
            # domaine ne tombe dans ce cas par oubli.
            return f'"{name}"'
        return make_constant(self, name)

    # ── Cas spéciaux ──────────────────────────────────────────────

    def _emit_play_sfx(self, args: list, receiver: str) -> str:
        """self:play_sfx() → sfx_play(SFX_X, volume) où X/volume viennent du SoundFxComponent."""
        if not self.ctx.sfx_component_name:
            return ("(void)0 /* self:play_sfx(): no SoundFX configured on this actor "
                    "*/")
        name   = self.ctx.sfx_component_name
        volume = volume_to_effect(self.ctx.sfx_volumes.get(name, 100))
        return f"sfx_play({sfx_constant(name)}, {volume}, 0)"

    def _emit_destroy(self, args: list, receiver: str) -> str:
        """`self:destroy()` → appelle on_destroy() (le hook SCRIPTÉ) puis
        `actor_destroy_with_sfx()`, qui joue le SoundFxComponent en
        `trigger="on_destroy"` DE LA CIBLE (table indexée par tag, cf.
        `gen_sfx_trigger.sfx_on_destroy_table`) avant de désactiver l'actor.

        Sur QUELQU'UN D'AUTRE : `other:destroy()`, ou `MonBras:destroy()` depuis
        la v0.23 : le hook SCRIPTÉ n'est pas appelé, et c'est le seul choix
        honnête : le symbole du script de la cible n'est pas connu à ce site
        d'appel (`other` peut être n'importe quel acteur, et un enfant n'a pas
        de script propre). Le C émis appelait jusqu'ici le `on_destroy` de
        CELUI QUI DÉTRUIT en lui passant l'acteur d'autrui : donc le mauvais
        handler, sur la mauvaise cible. Ne rien appeler laisse le hook scripté
        de la cible muet, ce qui est une limite ; appeler le mauvais était un
        bug. Le SoundFxComponent, lui, JOUE dans les deux cas : c'est piloté
        par la donnée du tag, pas par un symbole résolu au build."""
        if receiver != "self":
            return f"actor_destroy_with_sfx({receiver})"
        sym = self.ctx.actor_sym
        return f"{sym}_on_destroy({receiver}); actor_destroy_with_sfx({receiver})"

    def _emit_sfx_play(self, args: list, hold: bool = True) -> str:
        """sfx:play("Name") → sfx_play(SFX_NAME, volume, hold).

        Volume lu depuis la ressource Sfx. `hold` dit si l'appelant garde la
        référence : vrai quand l'appel est une VALEUR (`local h = sfx.play…`),
        faux quand il est posé seul : c'est `_emit_stmt` qui le sait."""
        if not args or not isinstance(args[0], ExprString):
            return "/* sfx:play() : argument invalide */"
        name   = args[0].value
        volume = volume_to_effect(self.ctx.sfx_volumes.get(name, 100))
        return f"sfx_play({sfx_constant(name)}, {volume}, {1 if hold else 0})"

    def _percent_arg(self, args: list, fold, to_expr, default: int = 100) -> str:
        """Un pourcentage écrit DANS l'appel → la graduation du registre visé.

        Plié au build quand c'est un littéral : le C reste lisible et l'arrondi
        est exact : et converti à l'exécution sinon, parce qu'un niveau peut
        venir d'une variable (`global.Volume`). Les deux formes de
        conversion vivent côte à côte dans `models/audio.py`, pour qu'aucune ne
        dérive de l'autre.
        """
        if not args:
            return str(fold(default))
        a = args[0]
        # `-50` est un moins UNAIRE sur un littéral, pas un littéral négatif :
        # sans ce cas, le seul panning qu'on écrit vraiment (« à gauche »)
        # partirait en arithmétique C au lieu d'être plié.
        if isinstance(a, ExprUnop) and a.op == "-" and isinstance(a.operand, ExprNumber):
            return str(fold(-int(a.operand.value)))
        if isinstance(a, ExprNumber):
            return str(fold(int(a.value)))
        return to_expr(self._expr(a))

    def _emit_box_overlaps(self, args: list, receiver: str) -> str:
        """`hb:overlaps(x)` : `x` est un acteur OU une autre boîte, et le C en a
        deux versions : le langage ne type pas ses variables, c'est donc le type
        de référence relevé sur le `local` (ou rendu par l'appel) qui tranche."""
        other = args[0]
        is_box = (infer_ref_type(other, self._kinds, self._ref_types) == "collision_shape"
                  or (isinstance(other, ExprName)
                      and self._ref_types.get(other.name) == "collision_shape"))
        fn = "collision_shape_overlaps_box" if is_box else "collision_shape_overlaps_actor"
        return f"{fn}({receiver}, {self._expr(other)})"

    def _emit_sfx_set_volume(self, args: list, receiver: str) -> str:
        return (f"sfx_set_volume({receiver}, "
                f"{self._percent_arg(args, volume_to_effect, volume_to_effect_expr)})")

    def _emit_sfx_set_pitch(self, args: list, receiver: str) -> str:
        return (f"sfx_set_pitch({receiver}, "
                f"{self._percent_arg(args, pitch_to_rate, pitch_to_rate_expr)})")

    def _emit_sfx_set_panning(self, args: list, receiver: str) -> str:
        """Le panning s'écrit −100..+100 et le registre prend 0-255 : ce n'est
        pas une mise à l'échelle mais un décalage autour du centre."""
        return (f"sfx_set_panning({receiver}, "
                f"{self._percent_arg(args, panning_to_hardware, panning_to_hardware_expr, 0)})")

    def _emit_music_set_volume(self, args: list) -> str:
        return (f"music_set_volume("
                f"{self._percent_arg(args, volume_to_module, volume_to_module_expr)})")

    def _emit_music_set_tempo(self, args: list) -> str:
        return (f"music_set_tempo("
                f"{self._percent_arg(args, tempo_to_module, tempo_to_module_expr)})")

    def _emit_music_set_pitch(self, args: list) -> str:
        return (f"music_set_pitch("
                f"{self._percent_arg(args, pitch_to_module, pitch_to_module_expr)})")

    def _emit_music_fade_in(self, args: list) -> str:
        """music:fade_in("Name", frames) → music_fade_in(MUSIC_NAME, loop, volume, frames) :
        comme `music.play`, loop et volume lus sur la ressource ; seul le fondu vient de l'appel."""
        if len(args) < 2 or not isinstance(args[0], ExprString):
            return "/* music:fade_in() : argument invalide */"
        loop, volume = self.ctx.music_info.get(args[0].value, (True, 100))
        return (f"music_fade_in({music_constant(args[0].value)}, {1 if loop else 0}, "
                f"{volume_to_module(volume)}, {self._expr(args[1])})")

    def _emit_sound_box_set_volume(self, args: list) -> str:
        return (f"sfx_set_effects_volume("
                f"{self._percent_arg(args, volume_to_module, volume_to_module_expr)})")

    def _emit_jingle_box_set_volume(self, args: list) -> str:
        return (f"music_jingle_volume("
                f"{self._percent_arg(args, volume_to_module, volume_to_module_expr)})")

    def _emit_music_play(self, args: list) -> str:
        """music:play("Name") → music_play(MUSIC_NAME, loop, volume) : loop/volume lus depuis la ressource Music."""
        if not args or not isinstance(args[0], ExprString):
            return "/* music:play() : argument invalide */"
        name = args[0].value
        loop, volume = self.ctx.music_info.get(name, (True, 100))
        return (f"music_play({music_constant(name)}, {1 if loop else 0}, "
                f"{volume_to_module(volume)})")

    def _emit_music_transition(self, args: list, c_func: str, extra: str = "") -> str:
        """Les deux transitions se traduisent pareil : loop et volume viennent
        de la RESSOURCE, comme pour `music.play` : un fondu ne change pas ce
        qu'est la piste d'arrivée, seulement la façon d'y aller."""
        if not args or not isinstance(args[0], ExprString):
            return f"/* {c_func}() : argument invalide */"
        name = args[0].value
        loop, volume = self.ctx.music_info.get(name, (True, 100))
        tail = f", {extra}" if extra else ""
        return (f"{c_func}({music_constant(name)}, {1 if loop else 0}, "
                f"{volume_to_module(volume)}{tail})")

    def _emit_box_set_state(self, kind: str, index: dict, args: list) -> str:
        """`<boîte>.set_state("sable")` → `<boîte>_set_state(1)`.

        L'index est le RANG de l'état dans SA boîte : chaque boîte a son propre
        espace de noms, donc deux boîtes peuvent porter « sable » sans que
        l'appel devienne ambigu : c'est l'appel qui nomme la boîte.
        """
        if not args or not isinstance(args[0], ExprString):
            return f"/* {kind}.set_state() : argument invalide */"
        name = args[0].value
        idx = index.get(name, -1)
        if idx < 0:
            return f"/* {kind}.set_state(\"{name}\"): unknown state */"
        return f"{kind}_set_state({idx})"

    def _emit_sound_box_set_state(self, args: list) -> str:
        return self._emit_box_set_state("sound_box", self.ctx.sound_box_states, args)

    def _emit_jingle_box_set_state(self, args: list) -> str:
        return self._emit_box_set_state("jingle_box", self.ctx.jingle_box_states, args)

    def _emit_sound_trigger(self, args: list) -> str:
        """music_box:trigger("combat_start") → music_box_trigger(0)."""
        if not args or not isinstance(args[0], ExprString):
            return "/* music_box:trigger() : argument invalide */"
        name = args[0].value
        idx = self.ctx.music_box_triggers.get(name, -1)
        if idx < 0:
            return f"/* music_box:trigger(\"{name}\"): no edge on this trigger */"
        return f"music_box_trigger({idx})"

    def _emit_music_jingle(self, args: list) -> str:
        """music:jingle("Fanfare") → music_jingle(MUSIC_X, volume, policy, level, release).

        `mmSetJingleVolume` partage l'échelle 0-1024 de `mmSetModuleVolume` :
        c'est bien la conversion « module », pas celle d'un effet.
        """
        if not args or not isinstance(args[0], ExprString):
            return "/* music:jingle() : argument invalide */"
        name = args[0].value
        _loop, volume = self.ctx.music_info.get(name, (True, 100))
        # La politique envers la musique est celle de l'ASSET, comme le volume : le script dit quel jingle, pas ce qui arrive à la musique.
        policy, level, release = self.ctx.jingle_policy.get(name, (0, 1024, 0))
        return f"music_jingle({music_constant(name)}, {volume_to_module(volume)}, {policy}, {level}, {release})"

    def _emit_music_fade_to(self, args: list) -> str:
        frames = self._expr(args[1]) if len(args) > 1 else "30"
        return self._emit_music_transition(args, "music_fade_to", frames)

    def _emit_music_cut_to(self, args: list) -> str:
        return self._emit_music_transition(args, "music_cut_to")

    def _emit_array_misuse(self, args: list) -> str:
        """`array(n)` DÉCLARE un tableau : il est lu à l'endroit du `local`
        (cf. `_emit_locals`), et n'arrive ici que s'il a été écrit ailleurs :
        dans un calcul, un argument. Il n'y a rien à émettre pour ça."""
        self.warnings.append("array() declares an array and can only be written in a "
                             "`local`: local bag = array(8).")
        return "0 /* array() outside a declaration */"

    def _emit_grid_misuse(self, args: list) -> str:
        """`grid(...)` DÉCLARE une grille RAM : elle est lue à l'endroit du
        `local`, et n'arrive ici que si elle a été écrite ailleurs. Rien à
        émettre, comme pour `array`."""
        self.warnings.append("grid() declares a grid and can only be written in a "
                             "`local`: local terrain = grid(30, 20, 16).")
        return "0 /* grid() outside a declaration */"

    def _emit_debug_log(self, args: list) -> str:
        """`debug:log("hp=", hp, " x=", x)` → une séquence d'appels C, un par
        argument (`debug_write_str`/`debug_write_int`), fermée par
        `debug_flush()` : jamais un unique appel variadique : le moteur
        n'émet pas de printf. L'opérateur virgule enchaîne
        les appels dans une seule expression, valide en position de
        statement comme n'importe quel autre appel de l'API.

        Le C émis ne change pas entre build debug et release : c'est
        `gba_debug.h` qui décide, en fournissant soit les vraies fonctions
        (canal mGBA), soit des stubs `inline` vides hors GBA_DEBUG_BUILD.
        À -O2 un appel à un stub vide disparaît par inlining : retiré à la
        compilation, sans qu'aucun drapeau ne soit testé au runtime."""
        calls = []
        for arg in args:
            if isinstance(arg, ExprString):
                calls.append(f"debug_write_str({_c_quoted(arg.value)})")
            else:
                calls.append(f"debug_write_int({self._expr(arg)})")
        calls.append("debug_flush()")
        return "(" + ", ".join(calls) + ")"

    def _input_mask_arg(self, args: list) -> str:
        """Le nom cité par `held`/`buffered` (1er arg) : un bouton nu ou un
        accord déclaré (`InputBinding`) : jamais une séquence, qui n'a plus le
        même espace de noms depuis la décision du 2026-09-27."""
        if not args:
            return "0"
        if not isinstance(args[0], ExprString):
            # Nom non littéral : comme tout autre domaine (cf. `_resolve_arg`),
            # l'expression part telle quelle : ce système est résolu au build,
            # un nom calculé n'a jamais été un cas supporté.
            return self._expr(args[0])
        name = args[0].value
        return self.ctx.input_masks.get(name, key_constant(name))

    def _emit_input_held(self, args: list) -> str:
        """`held(nom)` / `held(nom, frames)`."""
        mask = self._input_mask_arg(args)
        if len(args) > 1:
            return f"input_held_n({mask}, {self._expr(args[1])})"
        return f"input_held({mask})"

    def _emit_input_buffered(self, args: list) -> str:
        mask = self._input_mask_arg(args)
        name = args[0].value if args and isinstance(args[0], ExprString) else None
        bit = self.ctx.input_buffered_bits.get(name, 0)
        frames = self._expr(args[1]) if len(args) > 1 else "1"
        return f"input_buffered({bit}, {mask}, {frames})"

    def _emit_get_sequence(self, args: list) -> str:
        """`get_sequence(nom)` : une alternance dans l'expression de la
        séquence développe PLUSIEURS tables (une par alternative), réunies
        par un OU : n'importe laquelle qui matche suffit."""
        name = args[0].value if args and isinstance(args[0], ExprString) else None
        entry = self.ctx.input_sequences.get(name)
        if entry is None:
            return "0"
        tables, lens, window = entry
        calls = [f"input_seq_pressed({sym}, {n}, {window})" for sym, n in zip(tables, lens)]
        return calls[0] if len(calls) == 1 else "(" + " || ".join(calls) + ")"

    def _emit_get_axis(self, args: list) -> str:
        """`get_axis(x)` → scalaire (`input_get_axis`) ; `get_axis(x, y)` → vec2 (`input_get_vector`)."""
        def axis_masks(arg):
            name = arg.value if isinstance(arg, ExprString) else None
            return self.ctx.input_axes.get(name, ("0", "0"))

        neg_x, pos_x = axis_masks(args[0]) if args else ("0", "0")
        if len(args) < 2:
            return f"input_get_axis({neg_x}, {pos_x})"
        neg_y, pos_y = axis_masks(args[1])
        return f"input_get_vector({neg_x}, {pos_x}, {neg_y}, {pos_y})"

    def _emit_get_actor(self, args: list) -> str:
        """
        Deux formes :

        actor:get("PADDLE_AUTO")  →  &g_actors[ACTOR_<Scène>_PADDLE_AUTO]
            Nom LITTÉRAL, résolu à la compilation. Le nom est sanitisé avec la
            même fonction que celle qui définit les macros ACTOR_*
            (headers.py::generate_actor_types, via codegen.c_names.sym).

        actor:get(i)  →  actor_nth((i) - 1)
            Index DYNAMIQUE (« L'acteur appartient à sa scène ») : l'auteur
            compte à partir de 1 comme partout dans le langage (data.T[1],
            global.x[1]) ; `_index` replie vers le 0-based du C. `actor_nth`
            rend le i-ème acteur VIVANT de la scène, posé ou né (nil au-delà).
        """
        from codegen.c_names import sym as c_sym
        if not args:
            return "/* actor:get() : argument invalide */"
        if len(args) >= 2 and isinstance(args[0], ExprString):
            # actor:get("Bullet", i) → la i-ème instance VIVANTE du modèle (1-based).
            pool = self._pool_macro(args[0].value)
            if pool is None:
                return "/* actor:get(model, i): a scene is needed */(Actor*)0"
            return f"actor_model_nth({pool}, {self._index(args[1])})"
        if not isinstance(args[0], ExprString):
            # Index dynamique 1-based → rang 0-based parmi les vivants.
            return f"actor_nth({self._index(args[0])})"
        sym = c_sym(args[0].value)
        # Un acteur appartient à sa scène : le TAG est qualifié par la scène qui
        # compile ce script (« L'acteur appartient à sa scène »). Le nom reste
        # local : actor:get("curseur") vise LE curseur de CETTE scène.
        scene = self.ctx.scene_sym
        if scene:
            # `actor_live` rend nil si l'acteur a été détruit au runtime
            # (décision C') : le TAG reste résolu à la compilation.
            return f"actor_live(&g_actors[ACTOR_{scene.upper()}_{sym.upper()}])"
        # Script PARTAGÉ (caméra, sans scène connue au build) : résolution à
        # l'exécution, dans la scène active, nullable (décisions C/C'). Le NOM
        # est une clé de lookup GLOBALE (ACTORNAME_*), distincte des ACTOR_ qualifiés.
        return f"runtime_get_actor(ACTORNAME_{sym.upper()})"

    def _emit_actor_count(self, args: list) -> str:
        """actor:count() → actor_count() : les acteurs vivants de la scène active, posés
        ou nés, la borne de actor:get(i) (« L'acteur appartient à sa scène »).
        actor:count("Bullet") → les instances vivantes de ce modèle, la borne de
        actor:get("Bullet", i)."""
        if args and isinstance(args[0], ExprString):
            pool = self._pool_macro(args[0].value)
            return f"actor_model_count({pool})" if pool else "0 /* actor:count(model): a scene is needed */"
        return "actor_count()"

    def _emit_actor_clear(self, args: list) -> str:
        """actor:clear("Bullet") → actor_model_clear(<table des posés>, <nombre>, <identité dans le pool>) : détruit
        toutes les instances vivantes du modèle et rend leur nombre. Le nom est jugé par le vérificateur."""
        pool = self._pool_macro(args[0].value) if args and isinstance(args[0], ExprString) else None
        return f"actor_model_clear({pool})" if pool else "0 /* actor:clear(model): a scene is needed */"

    def _pool_macro(self, prefab: str):
        """`g_model_<S>, MODEL_<S>_COUNT, ROOT_TYPE_ID_<S>` : la table des instances posées (et de réserve) d'un
        modèle, leur nombre, et son identité dans le pool partagé (0 s'il n'y est pas), dans la scène
        qui compile ce script (headers.py, main.c), ou None sans scène (script partagé)."""
        if not self.ctx.scene_sym:
            return None
        from codegen.c_names import sym as c_sym
        sym = f"{self.ctx.scene_sym}_{c_sym(prefab)}"
        return f"g_model_{sym}, MODEL_{sym.upper()}_COUNT, ROOT_TYPE_ID_{sym.upper()}"

    def _emit_layer_get(self, args: list) -> str:
        """layer:get(2) → 2 : le numéro EST la référence (un fond n'a pas d'autre identité que
        son rang matériel). Une expression passe telle quelle : `for i = 0, 3` sur les fonds
        est légitime : ; le numéro écrit en clair a déjà été borné par le checker."""
        if not args:
            return "0 /* layer:get(): missing number */"
        return self._expr(args[0])

    def _emit_window_get(self, args: list) -> str:
        """window:get("Panneau") → WINR_PANNEAU : le rang de la région, résolu au build."""
        if not args or not isinstance(args[0], ExprString):
            return "0 /* window:get(): invalid name */"
        return self._resolve_arg(RUNTIME_API["window.get"].params[0], args[0])

    def _emit_ui_get(self, args: list) -> str:
        """interface:get("alerte") → UIELEM_ALERTE, ou UILIST_/IMAGE_/REGION_ selon la
        NATURE de l'élément : résolu à la compilation, comme actor.get. Pas de fonction
        runtime : l'index est la même constante que celle émise en tête de fichier, et
        c'est le type que le checker a jugé (`ref_kinds`) qui dit laquelle : une liste
        est tenue par son index de LISTE, ce que ses propriétés (`menu.index`) attendent."""
        if not args or not isinstance(args[0], ExprString):
            return "/* interface:get() : argument invalide */"
        name = args[0].value
        symbol = self.ctx.ui_ref_symbols.get(name, name)
        return ref_constant((self._kinds or {}).get(name, REF_UI_ELEMENT), symbol)

    def _sequence_step_arg(self, args: list, call: str) -> Optional[str]:
        """L'accès à l'étape de la séquence nommée, ou None si le nom n'est pas
        un littéral (le checker l'a déjà refusé)."""
        if not args or not isinstance(args[0], ExprString):
            self.warnings.append(f"{call}: sequence name is not a literal.")
            return None
        return self._state_ref(f"seq_{args[0].value}_step")

    def _emit_sequence_start(self, args: list) -> str:
        """`sequence:start("intro")` → l'étape passe à 1. Aucune fonction C :
        démarrer une séquence, c'est écrire 1 dans son entier d'état."""
        ref = self._sequence_step_arg(args, "sequence.start")
        return f"{ref} = 1" if ref else "0"

    def _emit_sequence_stop(self, args: list) -> str:
        """0 = arrêtée. Une séquence relancée repart de sa première tranche :
        l'étape est la seule chose qui dise où elle en était."""
        ref = self._sequence_step_arg(args, "sequence.stop")
        return f"{ref} = 0" if ref else "0"

    def _emit_sequence_running(self, args: list) -> str:
        ref = self._sequence_step_arg(args, "sequence.running")
        return f"({ref} != 0)" if ref else "0"

    def _emit_actor_spawn(self, args: list) -> str:
        """actor:spawn("PrefabName", pos) → spawn_<Scène>_PrefabName(pos.x, pos.y)

        Le pool est per-scène : la fonction de spawn appartient
        à la scène qui compile ce script, d'où le préfixe. Une unité partagée
        (caméra, `scene_sym` vide) n'a pas de scène à cibler : refusé."""
        if len(args) < 2 or not isinstance(args[0], ExprString):
            return "/* actor.spawn: non-literal prefab name */"
        if not self.ctx.scene_sym:
            self.warnings.append(
                "actor.spawn outside a scene (shared script): the pool is per-scene, "
                "there is no spawn function to target.")
            return "/* actor.spawn: no scene (shared script) */"
        from codegen.c_names import sym as c_sym
        sym = f"{self.ctx.scene_sym}_{c_sym(args[0].value)}"
        pos = args[1]
        # vec2(x, y) littéral → ses deux composantes une fois, pas d'expression
        # dupliquée ; toute autre expression vec2 (variable, get_position()…)
        # → composantes déréférencées, comme le ferait l'appelant.
        if (isinstance(pos, ExprCall)
                and self._call_key(pos.func) == "vec2"
                and len(pos.args) == 2):
            px, py = self._expr(pos.args[0]), self._expr(pos.args[1])
        else:
            e = self._expr(pos)
            px, py = f"({e}).x", f"({e}).y"
        table = self._spawn_table(args)
        calls = []
        if table is not None:
            tmp = f"_spawn{self._next_spawn_tmp()}"
            for key, val in zip(table.keys, table.items):
                if key is None:
                    continue
                cval = self._spawn_export_value(args[0].value, key, val)
                if cval is not None:
                    calls.append(f"{sym}_set_{key}({tmp}, {cval});")
        if not calls:
            return f"spawn_{sym}({px}, {py})"
        return (f"({{ Actor* {tmp} = actor_spawn_init_{sym}({px}, {py}); "
                f"if ({tmp}) {{ {' '.join(calls)} actor_spawn_start_{sym}({tmp}); }} {tmp}; }})")

    def _spawn_setter_externs(self, script) -> list[str]:
        """Les `extern void <Scène>_<Prefab>_set_<clé>(Actor*, int);` de tous les
        `actor:spawn("X", pos, {k=v})` du script : dédupliqués. Walk sur les
        statements (une table de spawn n'est valide qu'au niveau statement, cf.
        checker), y compris dans les blocs if/while/for."""
        if script is None or not self.ctx.scene_sym:
            return []
        from codegen.c_names import sym as c_sym
        seen: set = set()
        out: list[str] = []

        def look(call):
            if not (isinstance(call, ExprCall)
                    and self._call_key(call.func) == "actor.spawn"):
                return
            tbl = self._spawn_table(call.args)
            if tbl is None or not isinstance(call.args[0], ExprString):
                return
            prefab = call.args[0].value
            sym = f"{self.ctx.scene_sym}_{c_sym(prefab)}"
            meta = self.ctx.spawn_exports.get(prefab) or {}
            for key in tbl.keys:
                # Seules les clés RÉGLABLES du prefab ont un setter défini : une
                # clé inconnue (signalée en erreur par le checker) n'en a pas, et
                # la forward-déclarer référencerait un symbole qui n'existe pas.
                if not key or key not in meta or (sym, key) in seen:
                    continue
                seen.add((sym, key))
                arg_t = export_setter_c_type(meta[key].get("type"))
                if sym not in seen:
                    seen.add(sym)
                    out.extend([f"extern Actor* actor_spawn_init_{sym}(int x, int y);",
                                f"extern void actor_spawn_start_{sym}(Actor* actor);"])
                out.append(f"extern void {sym}_set_{key}(Actor* self, {arg_t} v);")

        def visit(stmts):
            for s in stmts or []:
                if isinstance(s, StmtCall):
                    look(s.call)
                elif isinstance(s, (StmtLocalAssign, StmtAssign)):
                    look(getattr(s, "value", None))
                visit(getattr(s, "then", None))
                visit(getattr(s, "body", None))
                visit(getattr(s, "else_", None))
                for _cond, body in getattr(s, "elseifs", None) or []:
                    visit(body)

        for fn in script.functions:
            visit(fn.body)
        return out

    def _next_spawn_tmp(self) -> int:
        n = getattr(self, "_spawn_tmp_n", 0)
        self._spawn_tmp_n = n + 1
        return n

    @staticmethod
    def _spawn_table(args: list):
        """La table d'exports d'`actor:spawn("X", pos, {k=v})` (3ᵉ argument), ou
        None. Une table à clés seulement : un tableau positionnel n'en est pas une."""
        if len(args) >= 3 and isinstance(args[2], ExprTable) and args[2].keys:
            return args[2]
        return None

    def _spawn_export_value(self, prefab_name: str, key: str, value_expr) -> Optional[str]:
        """La valeur d'une clé de table de spawn, en littéral C. Résolue DANS la
        scène du spawner (c'est là que le nom d'un acteur a un sens) :
          - enum → index de l'étiquette ; bool → 0/1 ; int/float → l'entier ;
          - sfx_ref/scene_ref → SFX_*/SCENE_IDX_* ; actor_ref → ACTOR_* qualifié
            par la scène du spawner ; string → index de texte (TEXT_*, anonyme) ;
          - vec2/vec3/rect → le littéral composé `(Vec2){x, y}` (via _expr).
        None si la clé n'est pas un export réglable du prefab (checker l'aura
        signalé). Les *_ref/string vides tombent sur 0 : pas de référence (-1 pour un
        actor_ref, cf. `_ref_or_text_literal`)."""
        meta = (self.ctx.spawn_exports.get(prefab_name) or {}).get(key)
        if not meta:
            return None
        typ = meta.get("type")
        if typ == "enum":
            if isinstance(value_expr, ExprString):
                vals = meta.get("values") or []
                return str(vals.index(value_expr.value)) if value_expr.value in vals else "0"
            return self._expr(value_expr)
        if typ == "bool" and isinstance(value_expr, ExprBool):
            return "1" if value_expr.value else "0"
        if typ in ("sfx_ref", "scene_ref", "actor_ref", "string"):
            name = value_expr.value if isinstance(value_expr, ExprString) else ""
            return self._ref_or_text_literal(typ, name)
        return self._expr(value_expr)

    def _ref_or_text_literal(self, typ: str, name: str) -> str:
        """Un nom d'export `*_ref`/`string` → sa constante C, dans le contexte de
        CE fichier (le posé, le template poolé, ou le spawner). Vide → « 0 », sauf un
        actor_ref : « -1 », car 0 est l'emplacement du premier acteur posé. Les
        macros émises (SFX_*, SCENE_IDX_*, ACTOR_*, TEXT_*) sont toutes en portée
        ici : l'en-tête du fichier les #define (cf. _emit_header)."""
        if not name:
            return "-1" if typ == "actor_ref" else "0"
        if typ == "sfx_ref":
            return sfx_constant(name)
        if typ == "scene_ref":
            return scene_constant(name)
        if typ == "actor_ref":
            from codegen.c_names import sym as c_sym
            return f"ACTOR_{(self.ctx.scene_sym + '_' + c_sym(name)).upper()}"
        # string → entrée de texte : une clé réelle du projet garde son rang,
        # sinon c'est un littéral, entré comme texte ANONYME au build (même
        # chemin que text:draw("…"), cf. project_texts.collect_literal_texts).
        key = name if name in self.ctx.text_keys else anon_text_key(name)
        return text_constant(key)

    def _emit_save_read(self, args: list) -> str:
        """save:read(slot, "nom") → save_read_var(slot, GLOBAL_NOM) : le nom
        reste un second argument LITTÉRAL ici (pas un accès pointé comme
        `global.nom`) : le premier argument est l'emplacement, pas le
        récepteur, et c'est GLOBAL_NOM (l'id de sauvegarde) qu'il faut, pas
        g_nom (la variable en mémoire vive)."""
        if len(args) >= 2 and isinstance(args[1], ExprString):
            slot = self._expr(args[0])
            return f"save_read_var({slot}, GLOBAL_{args[1].value.upper()})"
        return "/* save.read: non-literal name */"

    def _emit_stub(self, event_name: str):
        """Stub vide pour un event non défini dans le script.

        Sauf `on_update` quand le script déclare des séquences : c'est là
        qu'elles avancent, et un script peut très bien n'écrire QUE des
        séquences : le stub porte alors le pompage."""
        if event_name == "on_update" and self._seq_plans:
            if not self.ctx.has_self:
                sig = scene_event_sig(self.ctx.actor_sym, "on_update", self.ctx.owner_kind)
            else:
                sig = EVENT_C_SIGNATURES["on_update"].format(prefix=self.ctx.actor_sym)
            self._w(sig + " {")
            self._indent += 1
            mark = self._open_state_scope()
            self._emit_sequence_pump()
            self._close_state_scope(mark)
            self._indent -= 1
            self._w("}")
            self._w("")
            return
        if not self.ctx.has_self:
            if event_name not in self._known_hooks():
                return
            sig = scene_event_sig(self.ctx.actor_sym, event_name, self.ctx.owner_kind)
            self._w(sig + " {}")
        else:
            sig_tpl = EVENT_C_SIGNATURES.get(event_name)
            if sig_tpl is None:
                return
            sig = sig_tpl.format(prefix=self.ctx.actor_sym)
            sig = sig.replace("Actor* self", "Actor* self __attribute__((unused))")
            sig = sig.replace("Actor* other", "Actor* other __attribute__((unused))")
            sig = sig.replace("Actor* who", "Actor* who __attribute__((unused))")
            sig = sig.replace("int event_id", "int event_id __attribute__((unused))")
            sig = sig.replace("int value", "int value __attribute__((unused))")
            sig = sig.replace("u8 my_box", "u8 my_box __attribute__((unused))")
            sig = sig.replace("u8 other_box", "u8 other_box __attribute__((unused))")
            sig = sig.replace("int normal_x", "int normal_x __attribute__((unused))")
            sig = sig.replace("int normal_y", "int normal_y __attribute__((unused))")
            self._w(sig + " {}")
        self._w("")

    # ── Émission de lignes ────────────────────────────────────────

    def _w(self, line: str):
        self._lines.append("    " * self._indent + line)


# ─── Tables de dispatch : fonctions Lua qui ne se traduisent pas par un
# simple appel de fonction C (expression brute, args synthétisés depuis le
# contexte de build, émission multi-instructions...). Chaque clé existe
# aussi dans RUNTIME_API (scripting/api.py) pour la validation/doc : cette
# table ne gère que la traduction C, à un seul endroit plutôt qu'éparpillée
# en if/elif dans _invoke/_call.

_INVOKE_CUSTOM: dict = {
    # Les trois réglages d'une référence d'effet qui portent un POURCENTAGE :
    # ils passent par un émetteur parce que la valeur change de graduation
    # entre le script et le registre. `:stop()` et `:playing()` n'en ont pas
    # besoin : ils se traduisent terme à terme depuis le catalogue.
    "sfx:set_volume":  CodeGen._emit_sfx_set_volume,
    "sfx:set_pitch":   CodeGen._emit_sfx_set_pitch,
    "sfx:set_panning": CodeGen._emit_sfx_set_panning,
    "collision_shape:overlaps": CodeGen._emit_box_overlaps,
    "actor:destroy":  CodeGen._emit_destroy,
    "actor:play_sfx": CodeGen._emit_play_sfx,
    # Le littéral d'un texte pose ses `$locale` avant l'appel (cf. `_emit_text_literal`).
    f"{REF_TEXT_BOX}:draw": CodeGen._emit_text_box_draw,
}

# ── Résolution des domaines : un domaine → la constante C ──────────
# Une table et non un `match` : elle se compare à `ALL_DOMAINS` au build
# (`validator._check_api_domains`), ce qu'une suite de `case` ne permet pas.
# Un domaine ajouté sans entrée ici partait en littéral C, silencieusement.
_DOMAIN_CONSTANT: dict = {
    DOMAIN_ANIM:    lambda g, name: anim_constant(g.ctx.actor_sym, name),
    DOMAIN_SPRITE_ID: lambda g, name: sprite_id_constant(g.ctx.actor_sym, name),
    DOMAIN_SFX:     lambda g, name: sfx_constant(name),
    DOMAIN_MUSIC:   lambda g, name: music_constant(name),
    DOMAIN_MUSIC_SECTION: lambda g, name: music_section_constant(name),
    DOMAIN_JINGLE:  lambda g, name: music_constant(name),
    # `pressed`/`released` (accord simple, jamais une séquence depuis la
    # décision du 2026-09-27) passent par ce chemin générique ;
    # `held`/`buffered` ont leur propre émetteur (`_input_mask_arg`) pour
    # l'argument optionnel/le bit de tampon, mais lisent le MÊME dict.
    DOMAIN_KEY:     lambda g, name: g.ctx.input_masks.get(name, key_constant(name)),
    DOMAIN_ACTOR_NAME:     lambda g, name: actor_name_constant(name, g.ctx.scene_sym),
    DOMAIN_BOX_ID: lambda g, name: str(g.ctx.box_ids.index(name) if name in g.ctx.box_ids else 0),
    DOMAIN_BOX_TAG: lambda g, name: box_tag_constant(name),
    DOMAIN_AREA_NAME: lambda g, name: area_name_constant(name, g.ctx.scene_sym),
    DOMAIN_PATH_NAME: lambda g, name: path_name_constant(name, g.ctx.scene_sym),
    DOMAIN_SCENE:   lambda g, name: scene_constant(name),
    DOMAIN_LANG:    lambda g, name: lang_constant(name),
    DOMAIN_CAMERA:  lambda g, name: camera_constant(name, g.ctx.scene_sym),
    # Pas `hardware_enum_constant` : depuis le 2026-08-25 la moitié des noms
    # valides (les WindowSlot du projet) n'existe dans aucune table statique
    # : même mécanique que DOMAIN_CAMERA, dérivée du nom, pas d'une table.
    DOMAIN_WIN_REGION: lambda g, name: window_region_constant(name),
    # Une chaîne qui ne matche aucune clé est un LITTÉRAL (`text.draw` seul le
    # permet, cf. Param.literal_ok) : il a sa propre entrée de table, donc le C
    # ne voit qu'un index comme pour tout texte.
    DOMAIN_TEXT:    lambda g, name: text_constant(
        name if name in g.ctx.text_keys else anon_text_key(name)),
    DOMAIN_FONT:    lambda g, name: font_constant(name),
    DOMAIN_PALETTE: lambda g, name: palette_constant(name),
    # Énumérations matérielles : la constante C vient de `HARDWARE_ENUMS`, la
    # même table que celle où le checker a validé le nom. Le C généré porte donc
    # `WINR_OBJ` et non `2` : lisible pour qui relit le build.
    DOMAIN_OBJ_MODE:   lambda g, name: hardware_enum_constant(DOMAIN_OBJ_MODE, name),
    DOMAIN_DIRECTION:  lambda g, name: hardware_enum_constant(DOMAIN_DIRECTION, name),
    DOMAIN_BLEND_MODE: lambda g, name: hardware_enum_constant(DOMAIN_BLEND_MODE, name),
    DOMAIN_BLEND_SIDE: lambda g, name: hardware_enum_constant(DOMAIN_BLEND_SIDE, name),
    DOMAIN_EASE:       lambda g, name: hardware_enum_constant(DOMAIN_EASE, name),
}

def _library_constant(domain: str, library, name: str, receiver: str) -> str:
    """Le rang d'un nom local au récepteur connu, écrit directement en nombre.

    Les états et apparences viennent de ses sprites ; les formes de collision de
    ses composants. Aucun de leurs symboles locaux n'existe dans le C de l'appelant."""
    if domain == DOMAIN_SPRITE_ID:
        return str(library.sprite_ids.index(name))
    if domain == DOMAIN_BOX_ID:
        return str(library.box_ids.index(name))
    k = [c_ident(n) for n in library.anim_names].index(c_ident(name))
    if not library.anim_maps:
        return str(k)
    row = ",".join(str(m[k]) for m in library.anim_maps)
    return f"((const unsigned char[]){{{row}}})[actor_get_appearance({receiver})]"


# Domaines SANS constante générique : leur argument est résolu par un émetteur
# dédié de `_CALL_CUSTOM` (nom de prefab poolé, actor résolu à la compilation,
# variable C nommée) et n'atteint donc jamais `_resolve_arg`. Les déclarer est
# ce qui distingue « traité ailleurs » de « oublié ».
_DOMAIN_EMITTED_ELSEWHERE: frozenset = frozenset({
    # Résolus par les émetteurs des trois boîtes : l'index est le RANG de
    # l'état dans sa boîte, pas une constante par nom.
    DOMAIN_SOUND_BOX_STATE, DOMAIN_JINGLE_BOX_STATE, DOMAIN_MUSIC_BOX_TRIGGER,
    DOMAIN_PREFAB, DOMAIN_ACTOR, DOMAIN_GLOBAL,
    # Une séquence n'a pas de constante C : son nom désigne une variable
    # d'état, que `_emit_sequence_start/stop/running` écrit ou teste.
    DOMAIN_SEQUENCE,
    # L'état d'une image se résout avec l'image du RÉCEPTEUR (`IMGST_{image}_{état}`),
    # donc pas depuis le seul littéral : cf. `_prop_constant`.
    DOMAIN_IMAGE_STATE,
    # interface:get("nom") résout directement en UIELEM_<NOM>, comme actor.get résout
    # DOMAIN_ACTOR : cf. `_emit_ui_get`.
    DOMAIN_UI_ELEMENT,
    # `get_axis` n'a pas de constante par nom : chaque argument devient une
    # PAIRE d'expressions (masque négatif/positif), assemblées par l'émetteur
    # dédié (`_emit_get_axis`).
    DOMAIN_AXIS,
    # `get_sequence` n'a pas de constante par nom : une alternance dans
    # l'expression développe plusieurs tables C, réunies par un OU : cf.
    # `_emit_get_sequence`.
    DOMAIN_INPUT_SEQUENCE,
})


def covered_domains() -> frozenset:
    """Domaines dont le codegen sait quoi faire : constante générique, ou
    émetteur dédié. Pendant exact de `checker.covered_domains()`."""
    return frozenset(_DOMAIN_CONSTANT) | _DOMAIN_EMITTED_ELSEWHERE


_CALL_CUSTOM: dict = {
    "array":       CodeGen._emit_array_misuse,
    "grid":        CodeGen._emit_grid_misuse,
    "signal.emit": CodeGen._emit_signal_emit,
    "navigation.sample_collision": CodeGen._emit_nav_sample_collision,
    "navigation.line_of_sight":    CodeGen._emit_nav_line_of_sight,
    "navigation.spread_from":      CodeGen._emit_nav_spread_from,
    "navigation.path_to":          CodeGen._emit_nav_path_to,
    "navigation.make_flow":        CodeGen._emit_nav_make_flow,
    "navigation.flow_to":          CodeGen._emit_nav_flow_to,
    "navigation.direction_at":     CodeGen._emit_nav_direction_at,
    "navigation.reachable":        CodeGen._emit_nav_reachable,
    "navigation.cost_at":          CodeGen._emit_nav_cost_at,
    "navigation.arrived":          CodeGen._emit_nav_arrived,
    "navigation.approach":         CodeGen._emit_nav_approach,
    "navigation.keep_distance":    CodeGen._emit_nav_keep_distance,
    "actor.get":   CodeGen._emit_get_actor,
    # `pressed`/`released` n'ont plus de cas particulier depuis que les
    # séquences ont quitté leur espace de noms (2026-09-27) : un simple
    # accord, résolu par `_DOMAIN_CONSTANT[DOMAIN_KEY]` comme n'importe quel
    # bouton : le chemin générique (`_emit_api_call`) suffit.
    "input.held":         CodeGen._emit_input_held,
    "input.buffered":     CodeGen._emit_input_buffered,
    "input.get_sequence": CodeGen._emit_get_sequence,
    "input.get_axis":     CodeGen._emit_get_axis,
    "actor.count": CodeGen._emit_actor_count,
    "actor.clear": CodeGen._emit_actor_clear,
    "save.read":   CodeGen._emit_save_read,
    "actor.spawn": CodeGen._emit_actor_spawn,
    "text.draw": CodeGen._emit_text_draw,
    "sequence.start":   CodeGen._emit_sequence_start,
    "sequence.stop":    CodeGen._emit_sequence_stop,
    "sequence.running": CodeGen._emit_sequence_running,
    "sfx.play":    CodeGen._emit_sfx_play,
    "music.play":    CodeGen._emit_music_play,
    "music.set_volume":      CodeGen._emit_music_set_volume,
    "music.set_tempo":       CodeGen._emit_music_set_tempo,
    "music.set_pitch":       CodeGen._emit_music_set_pitch,
    "music.fade_in":         CodeGen._emit_music_fade_in,
    "sound_box.set_volume":  CodeGen._emit_sound_box_set_volume,
    "jingle_box.set_volume": CodeGen._emit_jingle_box_set_volume,
    "sound_box.set_state":  CodeGen._emit_sound_box_set_state,
    "jingle_box.set_state": CodeGen._emit_jingle_box_set_state,
    "music_box.trigger":    CodeGen._emit_sound_trigger,
    "music.jingle":  CodeGen._emit_music_jingle,
    "music.fade_to": CodeGen._emit_music_fade_to,
    "music.cut_to":  CodeGen._emit_music_cut_to,
    "interface.get":       CodeGen._emit_ui_get,
    "layer.get":           CodeGen._emit_layer_get,
    "window.get":          CodeGen._emit_window_get,

    "debug.log":    CodeGen._emit_debug_log,
}


# ─── Point d'entrée public ────────────────────────────────────────

def generate(script: LuaScript, ctx: CodegenContext) -> tuple[str, list[str], int]:
    """Retourne (code C, warnings, octets d'état par instance).

    `warnings` couvre les behaviors requis manquants/invalides, non bloquants
    mais à faire remonter à l'utilisateur. Le troisième terme est ce que
    l'état de ce script coûte dans UNE instance d'un prefab poolé : 0 partout
    ailleurs, un acteur de scène n'ayant qu'une instance et rangeant tout au
    scope fichier. C'est le chiffre que le build annonce."""
    gen = CodeGen(ctx)
    code = gen.generate(script)
    return code, gen.warnings, gen.pool_state_bytes
