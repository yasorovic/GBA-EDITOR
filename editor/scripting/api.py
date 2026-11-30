"""
editor/scripting/api.py : Catalogue de l'API runtime GBA.

Chaque entrée décrit une fonction appelable depuis un script Lua,
avec sa signature Lua, sa traduction C, et le type de retour.

Le checker utilise ce catalogue pour valider les appels inconnus.
Le codegen l'utilise pour émettre le C correct (nom de fonction,
conversion des arguments string → constante entière, etc.).

Convention de nommage des clés :
  "actor:method"  →  méthode d'acteur (écrite `self:method`, `other:method`… ; 1er arg C = l'acteur)
  "module.func"   →  fonction de module (sfx.play, input.held…)
  "func"          →  fonction globale (send, broadcast)
"""

from dataclasses import dataclass, field
from typing import Optional

# Générateurs d'identifiants C utilisés par ce catalogue.
from codegen.c_names import c_ident, sym as c_sym


# Types de paramètres, utilisés pour convertir les arguments Lua en C.

PARAM_INT          = "int"
PARAM_STR          = "str"
PARAM_STR_LITERAL  = "str_literal"   # string passée telle quelle entre guillemets C (pas de résolution de constante)
PARAM_BOOL         = "bool"
PARAM_ACTOR        = "actor"         # nom Lua → &g_actors[ACTOR_NAME]
# Vecteurs : valeurs composées, également utilisées comme types de retour.
PARAM_VEC2         = "vec2"
PARAM_VEC3         = "vec3"
PARAM_RECT         = "rect"

# Types de référence renvoyés par les appels et utilisés avec `:`.
REF_SFX = "sfx"                   # un effet EN TRAIN de jouer : un mm_sfxhand
REF_COLLISION_SHAPE = "collision_shape"  # une boîte de collision d'un acteur : un rang, 0 = absente
REF_AREA = "area"                 # une Area de la scène : son rang dans `g_areas` plus un, 0 = absente
REF_PATH = "path"                 # un Path de la scène : son rang dans `g_paths` plus un, 0 = absent
REF_PHYSICS_BODY = "physics_body"    # l'état physique d'un acteur : le même Actor* sous une API dédiée
REF_UI_ELEMENT = "ui_element"     # un élément d'interface : son index, connu au build
# Les éléments d'interface héritent de `ui_element`.
REF_IMAGE = "image"               # un sprite à état : son index dans `g_ui_images`
REF_TEXT_BOX = "textBox"           # une textbox : son index dans `g_ui_regions`
# Un acteur est un `Actor*` ; `self` est un récepteur implicite, pas un type.
REF_ACTOR = "actor"
# Références matérielles distinctes des modules qui les créent.
REF_LAYER = "background_layer"    # un fond tuilé : son numéro matériel (bg_slot)
REF_WINDOW_REGION = "window_region"  # une région du pochoir : son rang (WINR_*)
REF_PALETTE_BANK = "palette_bank"    # une banque matérielle de palette : pool * 16 + banque
REF_PALETTE_POOL = "palette_pool"    # un pool de palettes entier : 0 = BG, 1 = OBJ


@dataclass(frozen=True)
class RefType:
    """La DÉCLARATION d'un type de référence : tout ce que le langage sait de lui
    en dehors de son catalogue.

    Ajouter un type se réduit à trois gestes, et à AUCUN cas spécial dans le
    checker ou le codegen :

    1. UNE ligne dans `REF_TYPE_TABLE` ci-dessous ;
    2. les entrées du catalogue : la fabrique (`ret=<type>`), les méthodes sous
       `"<type>:<méthode>"` et les propriétés sous `"<type>.<champ>"` ;
    3. les fonctions C qui les portent (prototype GÉNÉRÉ dans `runtime_api.h`).

    Tout le reste s'en DÉRIVE : le type C d'un `local` qui tient la référence
    (`codegen`), le refus d'une méthode ou d'un champ inconnu (`checker`), la
    préfixe des snippets (`api_snippets`), la portée du renommage (`refactor`).

    Seule une traduction C réellement atypique reste un cas de `_INVOKE_CUSTOM`
    (`ui_element:show` → `ui_element_show(h, 1)`), parce qu'elle change ce qui
    s'émet, pas ce que le type EST."""
    c_type:   str           # type C du `local` qui tient la référence
    prefix:   str           # ce qui précède « : » dans les snippets : le MODULE de la section (`layer:show()`), jamais une variable inventée
    # Indication ajoutée aux erreurs de méthode ou champ inconnu.
    hint:     str = ""
    # Type de base et fonction C de conversion pour les membres hérités.
    base:     str = ""
    to_base:  str = ""
    # Type d'élément et préfixe de constante renvoyés par `interface:get`.
    ui_kind:  str = ""
    constant: str = ""
    # Type de colonne de table de données stockant cette référence.
    column:   str = ""


REF_TYPE_TABLE: dict[str, RefType] = {
    REF_SFX: RefType(c_type="mm_sfxhand", prefix="sfx"),
    REF_COLLISION_SHAPE: RefType(c_type="int", prefix="collision_shape"),
    REF_AREA: RefType(c_type="int", prefix="area",
                      hint="An Area is received by the `on_area_*` events (`function on_area_enter(area, my_box)`), and is `self` in the script of an Area."),
    REF_PATH: RefType(c_type="int", prefix="path",
                      hint="A Path is acquired from its scene: `local route = path:get(\"Patrol\")`."),
    REF_PHYSICS_BODY: RefType(
        c_type="Actor*", prefix="body",
        hint="A PhysicsBody is acquired from its actor: `local body = self:physics_body()`."),
    # Le conteneur utilise les capacités de son type de base.
    REF_UI_ELEMENT: RefType(
        c_type="int", prefix="element", ui_kind="container", constant="UIELEM_",
        hint="The geometry of an element is authored: it does not open up at runtime."
             " A list, an image and a text zone have their own members: the type of "
             "`interface:get(name)` is that of the element."),
    REF_IMAGE: RefType(
        c_type="int", prefix="image", base=REF_UI_ELEMENT, to_base="ui_image_element",
        ui_kind="image", constant="IMAGE_", column="image"),
    REF_TEXT_BOX: RefType(
        c_type="int", prefix="textBox", base=REF_UI_ELEMENT, to_base="ui_region_element",
        ui_kind="text", constant="REGION_", column="region"),
    REF_LAYER: RefType(
        c_type="int", prefix="layer",
        hint="A background is numbered by the hardware, from 0 to 3: `layer:get(n)`."),
    REF_PALETTE_BANK: RefType(
        c_type="int", prefix="palette",
        hint="A palette bank is numbered by the hardware, from 0 to 15, in each pool: "
             "`palette:bg_bank(n)` or `palette:obj_bank(n)`."),
    REF_PALETTE_POOL: RefType(
        c_type="int", prefix="palette",
        hint="A palette pool is one of the two halves of the palette memory: "
             "`palette:bg_pool()` or `palette:obj_pool()`."),
    REF_ACTOR: RefType(
        c_type="Actor*", prefix="self",
        hint="An actor is called as `self:method()` on the actor running the script, "
             "or on an actor held by a variable (`local boss = actor:get(\"Boss\")`)."),
    REF_WINDOW_REGION: RefType(

        c_type="int", prefix="window",
        hint="A region is named: `window:get(\"Panel\")`, \"object\" or \"outside\"."),
}

# Des récepteurs de méthode qui ne sont PAS des types de référence (absents de
# `REF_TYPE_TABLE`) : une grille RAM est une variable de script, pas une référence
# matérielle acquise par `module.get`. Ses clés `grid:*` du catalogue sont des
# entrées VITRINE (sidebar et référence) ; le vrai appel est intercepté avant le
# catalogue par le checker et le codegen (indexation base 1, grilles passées par
# référence). Nommés ici une seule fois, pour que l'invariant « toute clé x:y
# désigne un type connu » reconnaisse l'exception sans la redeviner.
SCRIPT_LOCAL_RECEIVERS: frozenset[str] = frozenset({"grid"})

# Fonds tuilés disponibles par mode vidéo GBA.
LAYERS_BY_MODE: dict[int, tuple[int, ...]] = {
    0: (0, 1, 2, 3),
    1: (0, 1),
    2: (),
    3: (), 4: (), 5: (),
}

# Fonds par défaut hors build : ceux du mode 0.
LAYER_NUMBERS: tuple[int, ...] = LAYERS_BY_MODE[0]




def ref_lineage(ref: str) -> list[str]:
    """`list` → `["list", "ui_element"]` : le type puis ses ancêtres, du plus proche au
    plus lointain. C'est l'ordre dans lequel un membre se cherche."""
    out: list[str] = []
    while ref and ref not in out:
        out.append(ref)
        decl = REF_TYPE_TABLE.get(ref)
        ref = decl.base if decl else ""
    return out


def ref_member(ref: str, name: str, sep: str):
    """(type qui DÉCLARE le membre, entrée) : `sep` = ":" pour une méthode, "." pour une
    propriété. Cherché sur le type puis sur ses ancêtres ; None si personne ne le porte."""
    table = RUNTIME_API if sep == ":" else RUNTIME_PROPS
    for owner in ref_lineage(ref):
        entry = table.get(f"{owner}{sep}{name}")
        if entry is not None:
            return owner, entry
    return None


def ref_upcast(ref: str, owner: str, receiver: str) -> str:
    """Le récepteur C tel que `owner` l'attend, quand le membre est hérité : chaque
    marche du chemin `ref` → `owner` applique la conversion `to_base` de son type."""
    for step in ref_lineage(ref):
        if step == owner:
            break
        receiver = f"{REF_TYPE_TABLE[step].to_base}({receiver})"
    return receiver

# Vue des types de référence, dérivée de la table principale.
REF_TYPES = REF_TYPE_TABLE.keys()

# Domaines de résolution des paramètres texte, aussi utilisés lors des renommages.
DOMAIN_ANIM   = "anim"    # ANIM_{actor}_{name}
DOMAIN_SPRITE_ID = "sprite_id"  # SPRITE_{actor}_{id} : l'id d'un composant sprite de l'acteur
DOMAIN_SFX    = "sfx"     # SFX_{name}
DOMAIN_MUSIC  = "music"   # MUSIC_{name}
# Un jingle est un module comme une musique (même constante MUSIC_{name}), mais d'un
# AUTRE dossier : `music.jingle` n'accepte que lui, `music.play` que l'autre.
DOMAIN_JINGLE = "jingle"  # MUSIC_{name}
DOMAIN_KEY    = "key"     # BTN_{name} : enum fixe du hardware, jamais renommé
# Axe utilisé par `input:get_axis()`, distinct d'un bouton ou d'une action.
DOMAIN_AXIS   = "axis"
# Séquence déclarée, utilisée uniquement par `input:get_sequence()`.
DOMAIN_INPUT_SEQUENCE = "input_sequence"
# Identifiant d'acteur : acteurs de scène et prefabs poolés.
DOMAIN_ACTOR_NAME = "actor_name"
# Identifiant d'une forme de collision, local à l'acteur qui la porte.
DOMAIN_BOX_ID = "box_id"
# Étiquette libre d'une boîte de collision.
DOMAIN_BOX_TAG = "box_tag"
# Nom d'une Area de la scène : `area:get("Door")` et `area.name == "Door"` (AREA_<SCÈNE>_<NOM>, la référence elle-même).
DOMAIN_AREA_NAME = "area_name"
DOMAIN_PATH_NAME = "path_name"
DOMAIN_SCENE  = "scene"   # SCENE_IDX_{name}
DOMAIN_CAMERA = "camera"  # CAM_{SCÈNE}_{name} : caméra de la scène
# Chaque boîte sonore possède son propre espace de noms d'états.
DOMAIN_SOUND_BOX_STATE   = "sound_box_state"
DOMAIN_JINGLE_BOX_STATE  = "jingle_box_state"
DOMAIN_MUSIC_BOX_TRIGGER = "music_box_trigger"
DOMAIN_MUSIC_SECTION = "music_section"   # MSEC_{name} : section de boucle d'une musique (music.set_section)
DOMAIN_TEXT   = "text"    # TEXT_{key}  : clé de la table de textes du projet
# Langue déclarée du projet. Un projet monolingue n'admet aucun code de langue.
DOMAIN_LANG   = "lang"
DOMAIN_FONT   = "font"    # FONT_{name}
DOMAIN_PALETTE = "palette"  # PAL_{name} : palette du catalogue de couleurs
# État d'image d'interface, validé dans le sprite de l'image concernée.
DOMAIN_IMAGE_STATE = "image_state"
DOMAIN_PREFAB = "prefab"  # nom de Prefab : actor:spawn()
# Domaines résolus par un _emit_* dédié du codegen (pas de constante C
# générique) : ils n'en restent pas moins des références nommées.
DOMAIN_ACTOR  = "actor"   # Acteur de la scène, utilisé par `actor:get()`.
# Élément d'interface dont le type et la constante sont résolus au build.
DOMAIN_UI_ELEMENT = "ui_element"
DOMAIN_GLOBAL = "global"  # Globale citée littéralement par `save.read`.
# Nom de séquence de ce script, utilisé par `sequence:start()`.
DOMAIN_SEQUENCE = "sequence"
# Énumérations matérielles fixes, validées par le checker et le générateur.
DOMAIN_OBJ_MODE   = "obj_mode"    # mode OAM d'un sprite
DOMAIN_DIRECTION  = "direction"   # direction d'animation d'un acteur
DOMAIN_WIN_REGION = "win_region"  # région de window (WINR_*)
DOMAIN_BLEND_MODE = "blend_mode"  # mode de mélange (BLDCNT)
DOMAIN_BLEND_SIDE = "blend_side"  # dessus / dessous du mélange
DOMAIN_EASE       = "ease"        # courbe d'accélération de math.ease()

# Tous les domaines déclarés. Le validateur vérifie leur prise en charge.
ALL_DOMAINS: frozenset[str] = frozenset(
    value for name, value in list(globals().items())
    if name.startswith("DOMAIN_") and isinstance(value, str)
)


@dataclass
class Param:
    name: str
    ptype: str                        # PARAM_*
    domain: Optional[str] = None      # DOMAIN_* (seulement si ptype == PARAM_STR)
    # Autorise une chaîne non résolue dans le domaine, notamment pour `text.draw`.
    literal_ok: bool = False
    # Une phrase pour l'infobulle ; vide, la bulle ne dit rien du paramètre.
    doc: str = ""


@dataclass
class ApiFunc:
    """Décrit une fonction de l'API runtime."""
    lua_name:  str                          # clé d'accès (ex: "actor:play_anim")
    c_func:    str                          # nom C généré (ex: "actor_play_anim")
    params:    list[Param] = field(default_factory=list)
    ret:       str = "void"                 # type de retour C ("void", "int", "bool")
    self_first: bool = False                # True → émettre (self, ...) en C
    variadic:   bool = False                # True → args restants après params passés tels quels
    # Arguments C constants ajoutés après ceux du script.
    fixed_args: tuple = ()
    # Le type de retour dépend du premier nom littéral, par exemple avec `interface.get`.
    ret_by_name: bool = False
    doc:       str = ""
    legacy:    bool = False                    # compatible au build, masqué des nouvelles suggestions


@dataclass
class ApiProp:
    """Décrit une PROPRIÉTÉ d'objet : un état intrinsèque lu et écrit par accès
    pointé (`self.position`, `camera.bound`) plutôt que par un appel get/set.

    La frontière est celle de la grammaire de
    l'API : ce qui est un état de l'objet (`self.position`)
    se lit/s'écrit comme un champ ; ce qui est une ACTION (`self:play_anim`)
    reste un appel. Une propriété composite
    (PARAM_VEC2 / PARAM_RECT) est une valeur IMMUABLE : on lit `self.position.x`
    mais on écrit `self.position = vec2(x, y)` : jamais `self.position.x = 5`
    (le checker le refuse).

    Le `c_getter` rend une valeur composite (un Vec2/Rect) ou un scalaire, et
    `c_setter` en prend une. `scene.size` est la seule propriété sans fonction C
    : le codegen synthétise sa lecture depuis `g_scene_w/g_scene_h`
    (getter_expr), et elle est en lecture seule."""
    lua_name:   str                          # clé d'accès (ex: "actor.position")
    c_getter:   str                          # fonction C de lecture (ex: "actor_get_position")
    c_setter:   Optional[str] = None         # fonction C d'écriture (None → lecture seule)
    ptype:      str = PARAM_INT              # PARAM_INT / PARAM_VEC2 / PARAM_RECT
    self_first: bool = False                 # True → émettre (récepteur, ...) en C
    read_only:  bool = False
    getter_expr: Optional[str] = None        # lecture synthétique C (scène) au lieu d'un appel
    # Domaine matériel quand la propriété accepte un nom plutôt qu'un nombre.
    domain:     Optional[str] = None
    # Getter C utilisé quand la forme nommée diffère de la forme ordinaire.
    c_getter_named: Optional[str] = None
    c_setter_named: Optional[str] = None
    doc:        str = ""
    # Le type de RÉFÉRENCE que la propriété rend quand elle désigne un autre objet (`a.parent` : un acteur, ou nil). Vide pour
    # une valeur (`position`, `visible`). C'est ce qui fait de `other.parent.position` une chaîne typée.
    ref:        Optional[str] = None
    legacy:     bool = False                    # compatible au build, masqué des nouvelles suggestions


# ─── Énumérations matérielles : un nom, pas un nombre ─────────────
# Le catalogue distinguait deux familles d'arguments sans que rien ne l'explique
# à l'auteur : les éléments du PROJET se citaient par leur nom (`sfx:play("HIT")`,
# `scene:switch("ARENA")`), les énumérations du MATÉRIEL par un entier nu
# (`blend:set_layer("top", ...)`, `window.set("object", ...)`), leur sens vivant
# dans une phrase de documentation. Rien ne permettait de deviner laquelle
# s'appliquait.
#
# Or `DOMAIN_KEY` prouvait déjà que le mécanisme des noms convient à une
# énumération figée : `input:held("A")` se vérifie, se complète et se lit. Les
# tables ci-dessous étendent ce traitement aux cinq énumérations restantes.
#
# UNE table par énumération, {nom Lua: constante C}. Ses deux consommateurs en
# dérivent : le checker y valide le nom, le codegen y lit la constante à
# émettre. Pas de seconde liste à tenir d'accord, et le C généré reste lisible
# (`WINR_OBJ` plutôt que `2`).
#
# Un `domain` d'énumération se porte indifféremment sur un PARAMÈTRE (`Param`)
# ou sur une PROPRIÉTÉ (`ApiProp`) : `window.set_layer("MyPanel", ...)` et
# `self.obj_mode = "window"` passent par la même table. C'est ce qui empêche
# qu'un réglage retombe sur un entier nu le jour où il devient une propriété.
# DOMAIN_WIN_REGION fait exception (cf. plus bas) : ses noms rectangle sont
# propres au projet, la table ne peut donc pas être figée ici.

# nom Lua → (constante C, VALEUR). La valeur vit ICI, une seule fois : le
# `#define` correspondant est GÉNÉRÉ dans `runtime_api.h` (cf.
# codegen/runtime_codegen/api_prototypes.build_enum_defines), au lieu d'être
# redéclaré à la main dans `runtime_api_inline.h`. Même geste que les prototypes
# (le « 4e lecteur »), pour les constantes.
OBJ_MODES: dict[str, tuple[str, int]] = {
    "normal": ("OBJ_MODE_NORMAL", 0),   # sprite dessiné normalement
    "blend":  ("OBJ_MODE_BLEND",  1),   # semi-transparent (réservé au mélange)
    "window": ("OBJ_MODE_WINDOW", 2),   # masque : découpe la fenêtre-objet
}

# Les huit directions plus le neutre. Noms complets et non abrégés (« north »
# et non « n ») : la règle de nommage du projet vaut aussi pour les valeurs.
# L'ordre suit les tables de `actor_set_dir` du runtime (nord, puis sens horaire).
DIRECTIONS: dict[str, tuple[str, int]] = {
    "none":       ("DIR_NONE",       0),   # (0, 0), aucune direction
    "north":      ("DIR_NORTH",      1),
    "north_east": ("DIR_NORTH_EAST", 2),
    "east":       ("DIR_EAST",       3),
    "south_east": ("DIR_SOUTH_EAST", 4),
    "south":      ("DIR_SOUTH",      5),
    "south_west": ("DIR_SOUTH_WEST", 6),
    "west":       ("DIR_WEST",       7),
    "north_west": ("DIR_NORTH_WEST", 8),
}

# Les deux SEULS mots-clés fixes de DOMAIN_WIN_REGION (réglé le 2026-08-25) : ni géométrie ni rang
# disputé, jamais alloués. "win0"/"win1" ont disparu : un rectangle se nomme
# maintenant comme une caméra (`WindowSlot.name`), résolu par
# `window_region_constant`/`window_alloc.py`, pas par un enum statique.
WIN_REGIONS: dict[str, str] = {
    "object":  "WINR_OBJ",  # fenêtre-objet, découpée par les sprites
    "outside": "WINR_OUT",  # tout le reste
}

BLEND_MODES: dict[str, tuple[str, int]] = {
    "none":     ("BLD_MODE_NONE",     0),
    "alpha":    ("BLD_MODE_ALPHA",    1),   # dessus×EVA + dessous×EVB
    "brighten": ("BLD_MODE_BRIGHTEN", 2),   # vers le blanc
    "darken":   ("BLD_MODE_DARKEN",   3),   # vers le noir
}

BLEND_SIDES: dict[str, tuple[str, int]] = {
    "top":    ("BLD_SIDE_TOP",    0),   # la source du mélange
    "bottom": ("BLD_SIDE_BOTTOM", 1),   # ce sur quoi elle se mélange
}

EASE_KINDS: dict[str, tuple[str, int]] = {
    "in":     ("EASE_IN",     0),   # démarre lentement, accélère à l'arrivée
    "out":    ("EASE_OUT",    1),   # démarre vite, ralentit à l'arrivée
    "in_out": ("EASE_IN_OUT", 2),   # les deux, symétriques autour du milieu
}

# Les tables portant (constante, valeur), dans l'ordre : la SOURCE des `#define`
# générés (`build_enum_defines`). L'ordre = l'ordre d'émission.
_ENUM_TABLES: tuple[dict[str, tuple[str, int]], ...] = (
    OBJ_MODES, DIRECTIONS, BLEND_MODES, BLEND_SIDES, EASE_KINDS,
)

# Domaine → {nom Lua: constante}. VUE dérivée des tables ci-dessus (dont la
# valeur est retirée) : le checker (le nom est-il dans l'ensemble ?) et le codegen
# (quelle constante émettre ?) sont inchangés, ils n'ont jamais lu la valeur.
#
# DOMAIN_WIN_REGION n'y figure PAS : depuis le 2026-08-25 ce n'est plus un
# enum statique : "object"/"outside" restent fixes (WIN_REGIONS ci-dessus),
# mais un nom de `WindowSlot` est propre au PROJET. Validé par
# `CheckContext.window_names` (miroir de `camera_names`), résolu par
# `window_region_constant`, pas par `hardware_enum_constant`.
HARDWARE_ENUMS: dict[str, dict[str, str]] = {
    dom: {name: sym for name, (sym, _v) in table.items()}
    for dom, table in (
        (DOMAIN_OBJ_MODE,   OBJ_MODES),
        (DOMAIN_DIRECTION,  DIRECTIONS),
        (DOMAIN_BLEND_MODE, BLEND_MODES),
        (DOMAIN_BLEND_SIDE, BLEND_SIDES),
        (DOMAIN_EASE,       EASE_KINDS),
    )
}


def hardware_enum_defines() -> list[tuple[str, int]]:
    """(constante, valeur) de toutes les énums matérielles, dans l'ordre : pour
    générer leurs `#define`. Une constante n'apparaît qu'une fois ; l'ordre est
    celui des tables."""
    return [(sym, v) for table in _ENUM_TABLES for (sym, v) in table.values()]


def hardware_enum_constant(domain: str, name: str) -> str:
    """Nom Lua → constante C, pour une énumération matérielle.

    Rend la chaîne telle quelle si elle est inconnue : le checker a déjà émis
    l'erreur, et fabriquer une valeur ici la masquerait au profit d'un C qui ne
    compile pas : même règle que partout, la faute se voit sur sa cause."""
    return HARDWARE_ENUMS.get(domain, {}).get(name.lower(), name)


# ─── Constantes écran (résolues par le codegen en littéraux C) ────
# Accessibles en Lua comme screen.width, screen.center_x, etc.
SCREEN_CONSTANTS: dict[str, int] = {
    "width":    240,
    "height":   160,
    "center_x": 120,
    "center_y": 80,
}


# ─── Catalogue complet ─────────────────────────────────────────────

RUNTIME_API: dict[str, ApiFunc] = {

    # La chaîne est résolue au build. Le bus est local à la scène et livre au
    # début de l'image suivante, jamais pendant l'appel qui l'émet.
    "signal.emit": ApiFunc(
        lua_name="signal:emit", c_func="signal_emit",
        params=[Param("name", PARAM_STR_LITERAL)], variadic=True,
        ret="bool",
        doc="Queues a scene-local signal for the next frame. Returns false when its 16-slot queue is full.",
    ),

    # ── Transform : position ─────────────────────────────────────────
    # Ce sont des ÉTATS de l'actor : des PROPRIÉTÉS (self.position, et
    # self.sprite_rotation, self.sprite_scale pour son sprite : cf. RUNTIME_PROPS), pas des appels get/set.
    # Le déplacement étalé (`self:move*`) reste un appel : une action, pas un
    # état stocké.
    "actor:move": ApiFunc(
        lua_name="actor:move", c_func="actor_move",
        params=[Param("dir", PARAM_VEC2), Param("speed", PARAM_INT)],
        self_first=True,
        doc=("Moves this frame by at most `speed` px in the direction `dir` (a vec2):"
             " normalised, so a diagonal does not move faster than an axis."),
    ),
    "actor:move_to": ApiFunc(
        lua_name="actor:move_to", c_func="actor_move_to",
        params=[Param("target", PARAM_VEC2), Param("speed", PARAM_INT)],
        self_first=True,
        doc=("Moves this frame by at most `speed` px toward the position `target` (a "
             "vec2); stops exactly on it without overshooting."),
    ),
    "actor:follow_path": ApiFunc(
        lua_name="actor:follow_path", c_func="actor_follow_path",
        params=[Param("path", REF_PATH, doc="A Path acquired with path:get"), Param("speed", PARAM_INT)],
        ret="bool", self_first=True,
        doc=("Moves toward the current waypoint of `path`, then advances its own cursor. The Path decides whether "
             "the end stops, loops or reverses. Returns true on the frame a waypoint is reached. Ex: "
             "local patrol = path:get(\"Patrol\"); self:follow_path(patrol, 2)"),
    ),
    "actor:move_and_collide": ApiFunc(
        lua_name="actor:move_and_collide", c_func="actor_move_and_collide",
        params=[Param("delta", PARAM_VEC2)], ret="bool", self_first=True,
        doc=("Moves by `delta` (a vec2 in sub-pixels, 256 = one pixel: direction AND "
             "distance) and stops at "
             "solid map tiles (walls), sliding along the free axis. The sub-pixel part is "
             "kept, so a move slower than one pixel per frame accumulates instead of "
             "rounding to zero. You normally get `delta` from a navigation helper "
             "(direction_at, approach, keep_distance), already at this scale. Returns true if "
             "a wall stopped part of the move. Unlike `move`, it reacts to the map; "
             "actor-vs-actor separation stays the job of block-response shapes. Ex: "
             "self:move_and_collide(navigation:direction_at(flow, self.position) * 2)"),
    ),

    # ── Physics : vélocité stockée sur l'actor ────────────────────────
    # La vélocité est un état : la propriété `body.velocity` (cf. RUNTIME_PROPS).
    # Seul l'ACCUMUL reste un appel : add_velocity est une action, pas une
    # affectation d'état.
    "actor:physics_body": ApiFunc(
        lua_name="actor:physics_body", c_func="actor_get_physics_body",
        params=[], ret=REF_PHYSICS_BODY, self_first=True,
        doc="The typed PhysicsBody view of this actor. Never nil: the build refuses the call on "
            "an actor without a PhysicsBody component. The body mode is not exposed. Keep the "
            "returned reference to read or change its velocity and grounded state. "
            "Ex: local body = self:physics_body()",
    ),
    f"{REF_PHYSICS_BODY}:add_velocity": ApiFunc(
        lua_name="physics_body:add_velocity", c_func="actor_add_velocity",
        params=[Param("dv", PARAM_VEC2)], self_first=True,
        doc="Adds `dv` (a vec2, in Q8: 256 = 1 px/frame) to this body's velocity.",
    ),
    f"{REF_PHYSICS_BODY}:drop_through": ApiFunc(
        lua_name="physics_body:drop_through", c_func="actor_drop_through",
        params=[Param("frames", PARAM_INT)], self_first=True,
        doc="Makes this body ignore one-way faces (collision map tiles and actor shapes) for `frames` frames, "
            "the calling frame included. Ex: body:drop_through(8) to step down through a platform.",
    ),
    f"{REF_PHYSICS_BODY}:apply_velocity": ApiFunc(
        lua_name="physics_body:apply_velocity", c_func="actor_apply_velocity",
        params=[], self_first=True,
        doc="Applies this CharacterBody's Q8 velocity while keeping sub-pixel movement.",
    ),

    # Compatibilité de transition. Les nouveaux scripts passent par
    # `self:physics_body()` afin que l'Actor ne porte plus directement l'API physique.
    "actor:add_velocity": ApiFunc(
        lua_name="actor:add_velocity", c_func="actor_add_velocity",
        params=[Param("dv", PARAM_VEC2)],
        self_first=True,
        doc="Legacy shortcut for `self:physics_body():add_velocity(dv)`.", legacy=True,
    ),
    # Le pendant de body.velocity : sans cet appel, un
    # sous-pixel accumulé n'a nulle part où s'appliquer : self.position ne
    # rend et n'accepte que des pixels entiers, donc `self.position =
    # self.position + body.velocity` n'a plus de sens dimensionnel. C'est lui
    # qui possède l'accumulateur (littéralement s->x/s->y en Q8), pas un
    # nouveau champ caché sur l'Actor.
    "actor:apply_velocity": ApiFunc(
        lua_name="actor:apply_velocity", c_func="actor_apply_velocity",
        params=[], self_first=True,
        doc="Legacy shortcut for `self:physics_body():apply_velocity()`.", legacy=True,
    ),

    # body.grounded (lecture seule) : cf. RUNTIME_PROPS : « y a-t-il un sol
    # sous les pieds » est une requête pure sans argument, donc de l'état.

    # ── Animation ─────────────────────────────────────────────────
    "actor:play_anim": ApiFunc(
        lua_name="actor:play_anim", c_func="actor_play_anim",
        params=[Param("name", PARAM_STR, DOMAIN_ANIM)],
        self_first=True,
        doc="Starts the named animation (defined in the SpriteAsset).",
    ),
    # Apparences (marche 3 de « La struct Actor allégée ») : un acteur affiche UN
    # sprite parmi plusieurs composants sprite ; activer l'un désactive l'autre.
    # Comme play_anim, c'est un GESTE : l'animation repart de l'état 0, frame 0, et
    # les tailles/la palette du sprite d'arrivée sont reposées : donc une méthode.
    "actor:activate_sprite": ApiFunc(
        lua_name="actor:activate_sprite", c_func="actor_set_appearance",
        params=[Param("id", PARAM_STR, DOMAIN_SPRITE_ID, doc="Id of the sprite component to display")],
        self_first=True,
        doc="Activates the sprite component whose id is given (\"Active\" box of the "
            "inspector) and deactivates the one that was: its sprite is now the one "
            "displayed. The animation restarts from its first state. Ex: "
            "self:activate_sprite(\"hurt\"). No effect on an actor that has a single "
            "appearance.",
    ),
    # self.frame / self.flip_h / self.flip_v / self.pal / self.obj_mode : cf.
    # RUNTIME_PROPS : l'état de l'acteur se lit/s'écrit en propriétés, pas en
    # appels set_*.

    # ── Juiciness : effets de feedback sur le sprite ─────────────────
    # Neuf helpers "prêts à l'emploi", mais qui ne composent QUE ce qui
    # précède (self.sprite_scale/sprite_offset/sprite_rotation/pal/visible,
    # math.ease/lerp/rand) : rien qu'un script ne pourrait écrire à la main.
    # `t`/`duration` sont en frames et fournis par l'appelant : sur GBA un
    # script ne peut pas "attendre" (pas de coroutine),
    # donc c'est lui qui fait avancer `t` d'une frame à l'autre : dans une
    # variable de tête du script, ou dans une GlobalVar quand plusieurs
    # scripts la regardent. Au-delà de `duration`, l'effet retombe à son état
    # neutre (scale 100, offset 0, rotation 0, pal 0, visible) tout seul.
    # squash/stretch/bounce/shake/pulse/pop/wobble écrivent sprite_scale,
    # sprite_offset ou sprite_rotation : comme ces propriétés, ils demandent
    # "Affine transform" coché sur le SpriteComponent, sinon rien ne s'affiche
    # (aucune erreur : même contrat que self.sprite_scale). flash/blink
    # (pal/visible) n'ont pas cette contrainte.
    "actor:squash": ApiFunc(
        lua_name="actor:squash", c_func="actor_squash",
        params=[Param("t", PARAM_INT), Param("duration", PARAM_INT), Param("amount", PARAM_INT)],
        self_first=True,
        doc="Flattens the sprite (wide and low) then returns to 100% in `duration` "
            "frames. `amount` = intensity in percentage points. Ex: ground impact → "
            "self:squash(t, 8, 30).",
    ),
    "actor:stretch": ApiFunc(
        lua_name="actor:stretch", c_func="actor_stretch",
        params=[Param("t", PARAM_INT), Param("duration", PARAM_INT), Param("amount", PARAM_INT)],
        self_first=True,
        doc="Stretches the sprite (thin and tall) then returns to 100% in `duration` "
            "frames. `amount` = intensity in percentage points. Ex: start of a jump →"
            " self:stretch(t, 6, 25).",
    ),
    "actor:bounce": ApiFunc(
        lua_name="actor:bounce", c_func="actor_bounce",
        params=[Param("t", PARAM_INT), Param("duration", PARAM_INT), Param("amount", PARAM_INT)],
        self_first=True,
        doc="Shifts the sprite upward then lets it fall back (self.sprite_offset.y), "
            "`amount` px of amplitude over `duration` frames.",
    ),
    "actor:shake": ApiFunc(
        lua_name="actor:shake", c_func="actor_shake",
        params=[Param("t", PARAM_INT), Param("duration", PARAM_INT), Param("amount", PARAM_INT)],
        self_first=True,
        doc="Makes the sprite shake (random self.sprite_offset), `amount` px max, "
            "fading to zero over `duration` frames. Overwrites any self.sprite_offset"
            " already set.",
    ),
    "actor:flash": ApiFunc(
        lua_name="actor:flash", c_func="actor_flash",
        params=[Param("t", PARAM_INT), Param("duration", PARAM_INT), Param("pal", PARAM_INT)],
        self_first=True,
        doc="Switches to palette bank `pal` (self.pal) while t < duration, then "
            "returns to bank 0. Ex: damage → self:flash(t, 4, WHITE_FLASH_BANK).",
    ),
    "actor:blink": ApiFunc(
        lua_name="actor:blink", c_func="actor_blink",
        params=[Param("t", PARAM_INT), Param("duration", PARAM_INT), Param("interval", PARAM_INT)],
        self_first=True,
        doc="Toggles self.visible on/off every `interval` frames while t < duration, "
            "then stays visible. Ex: invincibility → self:blink(t, 90, 4).",
    ),
    "actor:pulse": ApiFunc(
        lua_name="actor:pulse", c_func="actor_pulse",
        params=[Param("t", PARAM_INT), Param("duration", PARAM_INT), Param("amount", PARAM_INT)],
        self_first=True,
        doc="Grows then returns to 100% (self.sprite_scale), `amount` percentage "
            "points of amplitude over `duration` frames. Ex: collectible object → "
            "self:pulse(t, 30, 15).",
    ),
    "actor:pop": ApiFunc(
        lua_name="actor:pop", c_func="actor_pop",
        params=[Param("t", PARAM_INT), Param("duration", PARAM_INT), Param("amount", PARAM_INT)],
        self_first=True,
        doc="Appearance: grows from 0% up to 100+`amount`% then settles at 100%. Ex: "
            "power-up spawn → self:pop(t, 15, 20).",
    ),
    "actor:wobble": ApiFunc(
        lua_name="actor:wobble", c_func="actor_wobble",
        params=[Param("t", PARAM_INT), Param("duration", PARAM_INT), Param("amount", PARAM_INT)],
        self_first=True,
        doc="Oscillates in rotation around 0° (self.sprite_rotation), `amount` "
            "degrees max, amplitude fading to zero over `duration` frames.",
    ),

    # La direction s'écrivait de trois façons pour un seul état (`dir_x`/`dir_y`)
    # : un vec2, une boussole nommée, et un entier 0-8 en lecture. Il n'en reste
    # qu'UNE : la propriété `self.direction` (cf. RUNTIME_PROPS), qui accepte le
    # vecteur COMME le nom de boussole et se compare aux deux. `self.facing`
    # est son voisin (le regard : la dernière direction non nulle) et `self.facing_auto`
    # son calcul automatique.
    "actor:destroy": ApiFunc(
        lua_name="actor:destroy", c_func="_destroy",  # résolu par codegen
        params=[], self_first=True,
        doc=("Destroys the actor: calls on_destroy() then deactivates it (no more "
             "update, no more rendering)."),
    ),
    # self.name (lecture seule) et self.pal : cf. RUNTIME_PROPS.

    # ── Cycle de vie : les cinq verbes ────
    # La SEULE porte d'écriture de « visible » et « actif » ; l'état se lit par
    # `self.visible` / `self.active`, en lecture seule. `destroy` est plus haut.
    "actor:show": ApiFunc(
        lua_name="actor:show", c_func="actor_set_visible",
        params=[], self_first=True, fixed_args=(1,),
        doc="Shows the actor's sprite. Ex: self:show()",
    ),
    "actor:hide": ApiFunc(
        lua_name="actor:hide", c_func="actor_set_visible",
        params=[], self_first=True, fixed_args=(0,),
        doc="Hides the actor's sprite; it still exists, is still updated and still "
            "collides. Ex: self:hide()",
    ),
    "actor:activate": ApiFunc(
        lua_name="actor:activate", c_func="actor_set_active",
        params=[], self_first=True, fixed_args=(1,),
        doc=("Reactivates the actor: update, collisions and rendering resume. Ex: "
             "other:activate()"),
    ),
    "actor:deactivate": ApiFunc(
        lua_name="actor:deactivate", c_func="actor_set_active",
        params=[], self_first=True, fixed_args=(0,),
        doc="Deactivates the actor: no more update, collisions or rendering, but it "
            "still exists (unlike destroy) and can be reactivated. Ex: "
            "self:deactivate()",
    ),

    # ── Boîtes de collision : une référence typée ───────────────────
    # Ce que l'inspecteur du CollisionShapeComponent règle (actif, solide, décalage,
    # taille) est vivant au runtime : la résolution contre la carte et le test de
    # chevauchement lisent ces mêmes champs à chaque frame. La boîte est un objet
    # à part entière : on la demande à l'acteur par son id, on la tient dans une
    # variable, et ses champs sont des PROPRIÉTÉS (cf. RUNTIME_PROPS, clés
    # `collision_shape.*`), ses actions des MÉTHODES (`collision_shape:*`). Le tag est
    # Le tag reste le groupe que la matrice de collision compare.
    "actor:collision_shape": ApiFunc(
        lua_name="actor:collision_shape", c_func="actor_get_box_at",
        params=[Param("id", PARAM_STR, DOMAIN_BOX_ID, doc="Id of the CollisionShapeComponent")],
        ret=REF_COLLISION_SHAPE, self_first=True,
        doc="The collision shape of this actor designated by its component id. The id "
            "is resolved at build time, so the actor must be known (self or an actor "
            "reached by a literal name). Ex: local hb = self:collision_shape(\"Hitbox\")",
    ),
    "actor:collision_shape_by_tag": ApiFunc(
        lua_name="actor:collision_shape_by_tag", c_func="actor_get_box",
        params=[Param("tag", PARAM_STR, DOMAIN_BOX_TAG, doc="Collision group carried by the shape")],
        ret=REF_COLLISION_SHAPE, self_first=True,
        doc="The first collision shape of this actor carrying this collision tag. This "
            "runtime lookup is available for a dynamic actor such as `other`. Returns nil "
            "when no shape carries the tag. Ex: other:collision_shape_by_tag(\"hurtbox\")",
    ),
    # ── Les Areas : un module `area` pour l'acquisition, une référence `area` pour ses états et ses actions. Une Area
    # n'a ni sprite, ni vélocité, ni `destroy` : elle est posée dans la scène et n'en bouge que par sa position. Dans son propre
    # script, `self` est cette référence.
    "area.get": ApiFunc(
        lua_name="area.get", c_func="area_by_name",
        params=[Param("name", PARAM_STR, DOMAIN_AREA_NAME, doc="Name of an Area of the scene")], ret=REF_AREA,
        doc="An Area of the scene, by NAME (literal, resolved at compile time): local door = area:get(\"Door\"). "
            "Areas are named in the scene, and the name is local to the scene. The reference is valid for the "
            "whole time the scene is running.",
    ),
    "path.get": ApiFunc(
        lua_name="path.get", c_func="path_by_name",
        params=[Param("name", PARAM_STR, DOMAIN_PATH_NAME, doc="Name of a Path in the scene")], ret=REF_PATH,
        doc="A Path of the scene, by NAME (literal, resolved at build time). Its points can be read and it can be "
            "given to self:follow_path. Ex: local patrol = path:get(\"Patrol\")",
    ),
    f"{REF_PATH}:count": ApiFunc(
        lua_name="path:count", c_func="path_count", params=[], ret="int", self_first=True,
        doc="Number of waypoints in this Path. Ex: for i = 1, patrol:count() do ... end",
    ),
    f"{REF_PATH}:point": ApiFunc(
        lua_name="path:point", c_func="path_point",
        params=[Param("index", PARAM_INT, doc="Waypoint index, starting at 1")], ret=PARAM_VEC2, self_first=True,
        doc="World position of a waypoint. Indices start at 1; an out-of-range index returns vec2(0, 0). "
            "Ex: local first = patrol:point(1)",
    ),
    f"{REF_AREA}:activate": ApiFunc(
        lua_name="area:activate", c_func="area_set_active", params=[], self_first=True, fixed_args=(1,),
        doc="Puts the Area in play: it touches the actors again (an `on_area_enter` is sent to those it overlaps). "
            "Ex: door:activate()",
    ),
    f"{REF_AREA}:deactivate": ApiFunc(
        lua_name="area:deactivate", c_func="area_set_active", params=[], self_first=True, fixed_args=(0,),
        doc="Takes the Area out of play: it touches nobody, and the actors it was touching receive "
            "`on_area_exit`. Ex: door:deactivate()",
    ),
    f"{REF_AREA}:overlaps": ApiFunc(
        lua_name="area:overlaps", c_func="area_overlaps_actor",
        params=[Param("other", PARAM_ACTOR, doc="An actor: any of its active collision shapes")], ret="bool",
        self_first=True,
        doc="Does this Area overlap `other`? An inactive Area, or one without a shape, overlaps nobody. It does not "
            "look at the collision matrix: it is a geometric test. Ex: if door:overlaps(self) then ... end",
    ),
    f"{REF_COLLISION_SHAPE}:overlaps": ApiFunc(
        lua_name="collision_shape:overlaps", c_func="collision_shape_overlaps_actor",
        params=[Param("other", PARAM_ACTOR, doc="An actor, or another collision shape")], ret="bool", self_first=True,
        doc="Does this box overlap `other`? `other` is an actor (any of its active "
            "boxes) or another box (only that one). An inactive box overlaps nobody. "
            "Ex: if hb:overlaps(other) then ... end",
    ),
    f"{REF_COLLISION_SHAPE}:activate": ApiFunc(
        lua_name="collision_shape:activate", c_func="collision_shape_set_active",
        params=[], self_first=True, fixed_args=(1,),
        doc="Puts the box back in play: it collides with the map and the other boxes "
            "again. Ex: hb:activate()",
    ),
    f"{REF_COLLISION_SHAPE}:deactivate": ApiFunc(
        lua_name="collision_shape:deactivate", c_func="collision_shape_set_active",
        params=[], self_first=True, fixed_args=(0,),
        doc="Takes the box out of play: it no longer collides with anything, without "
            "being destroyed. Ex: hb:deactivate()",
    ),
    "actor:play_sfx": ApiFunc(
        lua_name="actor:play_sfx", c_func="_play_sfx",  # résolu par codegen (SoundFxComponent de l'actor)
        params=[], self_first=True,
        doc="Plays the Sfx configured in this actor's SoundFX component.",
    ),

    # ── Actors ─────────────────────────────────────────────────────
    "actor.spawn": ApiFunc(
        lua_name="actor.spawn", c_func="_spawn",     # résolu par codegen
        params=[Param("prefab", PARAM_STR, DOMAIN_PREFAB), Param("position", PARAM_VEC2)],
        # 3e argument FACULTATIF : une table { export = valeur } réglant l'instance
        # née (chantier « Les exports de script », tranche poolé). variadic pour
        # que le checker l'accepte ; sa validation dédiée vit dans _check_spawn_table.
        variadic=True,
        ret="actor",   # rend l'instance née, ou nil si le pool est plein
        doc=("Instantiates a prefab at `position` (a vec2) and returns the new "
             "instance, or nil if the scene has no free actor slot. An optional table sets its "
             "exports: actor:spawn(\"Bullet\", pos, { speed = 8, team = \"RED\" }); absent"
             " keys keep the prefab's value. Ex: local b = actor:spawn(\"Bullet\", "
             "vec2(116, 76)); if b then b.velocity = vec2(0, -512) end. A state name on the "
             "result (b:play_anim(\"boom\")) is judged in the prefab's sprites."),
    ),
    "actor.get": ApiFunc(
        lua_name="actor.get", c_func="_get_actor",   # résolu par codegen
        params=[Param("name", PARAM_STR, DOMAIN_ACTOR)],
        variadic=True,    # 2e argument : actor:get("Bullet", i), la i-ème instance d'un modèle
        ret="actor",
        doc=("An actor of the scene, by NAME (literal, resolved at compile time: "
             "actor:get(\"PADDLE_AUTO\"):move_to(vec2(120,80),2)) or by dynamic 1-based "
             "INDEX (actor:get(i), from 1 to actor:count(): the i-th LIVE actor, placed "
             "then spawned, in slot order). Returns nil if absent or destroyed, to be tested. To read a position, go "
             "through a local: local p = actor:get(i); then p.position.x. A state "
             "name (play_anim, activate_sprite, .anim) is judged in the sprites of "
             "the named actor; with an index the actor is only known at run time, so "
             "only methods without a state name apply. An actor that was only "
             "deactivated still exists and is returned (to reactivate it). "
             "actor:get(\"Bullet\", i) is the i-th LIVE instance of a prefab this scene "
             "spawns (1-based, in slot order), or nil: destroying one in the middle of a loop "
             "shifts the next ones, like removing from a list."),
    ),
    "actor.count": ApiFunc(
        lua_name="actor.count", c_func="_actor_count",   # résolu par codegen
        params=[], variadic=True, ret="int",
        doc=("Number of LIVE actors in the active scene, placed or spawned: the bound of actor:get(i)."
             " Ex: for i=1,actor:count() do local a=actor:get(i) ... end. Destroying one in the"
             " middle of the loop shifts the next ones, like removing from a list. "
             "actor:count(\"Bullet\") is the number of LIVE instances of a prefab this scene "
             "spawns: the bound of actor:get(\"Bullet\", i)."),
    ),
    # Même forme que `count` (sans paramètre déclaré) : un paramètre de domaine prefab ferait passer un script qui ne fait que
    # `clear` pour un script qui FAIT NAÎTRE le prefab, et la scène lui réserverait un pool. Le nom est jugé par le vérificateur.
    "actor.clear": ApiFunc(
        lua_name="actor.clear", c_func="_actor_clear",   # résolu par codegen
        params=[], variadic=True, ret="int",
        doc=("Destroys every LIVE instance of a prefab this scene spawns or declares (the placed ones "
             "included) and returns how many. The parts of an instance go with it. As with other:destroy(), "
             "the scripted on_destroy() of each is not called; a SoundFX set to play on destroy does. "
             "Ex: actor:clear(\"Bullet\")"),
    ),

    # ── Éléments d'interface, typés ─────────
    # `interface:get("Nom")` rend une référence du TYPE RÉEL de l'élément, lu dans la
    # mise en page au build : `list`, `image`, `textBox`, ou `ui_element` pour un
    # conteneur. Les membres d'un élément vivent sur SON type : `menu.index`,
    # `heart.state`, `box:draw(...)` : et le cycle de vie (`show`/`hide`/`visible`) sur
    # `ui_element`, dont les autres héritent. Plus aucune fonction de module ne prend
    # un nom d'élément en premier argument : c'était `list.index("menu")`,
    # `interface.image_set("heart", …)`, `interface.draw_text("box", …)`.
    #
    # Cacher un conteneur cache tout son sous-arbre SANS toucher ses enfants : la
    # visibilité effective remonte la chaîne des parents au runtime, elle ne
    # se propage jamais à l'écriture (cf. models/ui_region.UILayout.is_visible,
    # même règle côté éditeur).
    "interface.get": ApiFunc(
        lua_name="interface.get", c_func="_ui_get",   # résolu par codegen
        params=[Param("name", PARAM_STR, DOMAIN_UI_ELEMENT)],
        ret=REF_UI_ELEMENT, ret_by_name=True,
        doc="An interface element by its name, of the type of its nature in the "
            "layout (list, image, text zone…). Resolved at compile time, zero runtime"
            " overhead. Ex: interface:get(\"alert\"):show().",
    ),
    # Cycle de vie : `show`/`hide` sont deux valeurs du MÊME appel C (`fixed_args`).
    # `visible` (lecture seule, cf. RUNTIME_PROPS) est le seul moyen de lire l'état.
    f"{REF_UI_ELEMENT}:show": ApiFunc(
        lua_name=f"{REF_UI_ELEMENT}:show", c_func="ui_element_show",
        params=[], self_first=True, fixed_args=(1,),
        doc="Shows the element (and implicitly its children, unless they are "
            "individually hidden). Ex: interface:get(\"alert\"):show()",
    ),
    f"{REF_UI_ELEMENT}:hide": ApiFunc(
        lua_name=f"{REF_UI_ELEMENT}:hide", c_func="ui_element_show",
        params=[], self_first=True, fixed_args=(0,),
        doc=("Hides the element and its whole subtree. Ex: "
             "interface:get(\"alert\"):hide()"),
    ),
    # Une IMAGE : un sprite à état posé sur la mise en page. L'élément est AUTHORÉ dans le
    # canvas (position, sprite, état de départ) et le script ne fait que changer d'état
    # ou décaler : ce qui rouvrirait la géométrie au runtime reste fermé (cf.
    # models/ui_region.py, « Pas de FieldValue »). `state` et `offset` sont des
    # propriétés (cf. RUNTIME_PROPS, `image.*`).
    f"{REF_IMAGE}:play": ApiFunc(
        lua_name=f"{REF_IMAGE}:play", c_func="ui_image_play",
        params=[], self_first=True, fixed_args=(1,),
        doc="Starts scrolling the frames of the displayed state. Ex: heart:play()",
    ),
    f"{REF_IMAGE}:pause": ApiFunc(
        lua_name=f"{REF_IMAGE}:pause", c_func="ui_image_play",
        params=[], self_first=True, fixed_args=(0,),
        doc="Freezes the image on the first frame of its state. Ex: cursor:pause()",
    ),
    # Une ZONE DE TEXTE : c'est ELLE qui écrit, pas un module. La cible (BG ou sprites) ne
    # remonte pas jusqu'ici : c'est une conséquence de l'ancrage du nœud Interface, pas un
    # choix d'appel. `draw` se traduit par un émetteur (le littéral pose ses `$locale`).
    f"{REF_TEXT_BOX}:draw": ApiFunc(
        lua_name=f"{REF_TEXT_BOX}:draw", c_func="text_draw_in",
        params=[Param("id", PARAM_STR, DOMAIN_TEXT, literal_ok=True, doc="Key of a project text, or a literal written in place")], self_first=True,
        doc="Displays a text in this zone. A key is translatable; a literal can read "
            "a local with `$name` and truncate with `!1` to `!9`. Ex: "
            "interface:get(\"bottom_box\"):draw(\"HP: $hp!3\")",
    ),
    f"{REF_TEXT_BOX}:clear": ApiFunc(
        lua_name=f"{REF_TEXT_BOX}:clear", c_func="text_clear_in",
        params=[], self_first=True,
        doc="Clears this text zone. Ex: interface:get(\"bottom_box\"):clear()",
    ),
    # Un texte à tempo (`[speed=4]`, `[pause=30]`) introduit un ÉTAT par zone : il ne
    # s'affiche plus, il se lit (`reading`, cf. RUNTIME_PROPS). `skip` révèle tout d'un
    # coup, le bouton « passer »,, et sans les deux un script n'aurait aucun moyen de
    # savoir quand enchaîner.
    f"{REF_TEXT_BOX}:skip": ApiFunc(
        lua_name=f"{REF_TEXT_BOX}:skip", c_func="text_skip",
        params=[], self_first=True,
        doc=("Reveals the whole text at once. Ex: if input:pressed(\"A\") then "
             "box:skip() end"),
    ),

    # ── Input ──────────────────────────────────────────────────────
    # `held`/`pressed` gardent leur nom ; `n` optionnel sur `held` est vérifié à part
    # (`checker._check_input_call`) : `variadic` n'existe que pour ça, ce
    # n'est pas une vraie fonction à arité libre. Les quatre ne lisent qu'un
    # ACCORD (bouton ou InputBinding) : jamais une séquence, qui a son propre
    # nom d'appel (`get_sequence`, décision du 2026-09-27).
    "input.held": ApiFunc(
        lua_name="input.held", c_func="input_held",
        params=[Param("btn", PARAM_STR, DOMAIN_KEY)], variadic=True,
        ret="bool",
        doc="True if the chord is held this frame. With a 2nd argument (frames), true"
            " since AT LEAST that number of consecutive frames (long press).",
    ),
    "input.pressed": ApiFunc(
        lua_name="input.pressed", c_func="input_pressed",
        params=[Param("btn", PARAM_STR, DOMAIN_KEY)],
        ret="bool",
        doc="True if the chord has just been completed (rising edge).",
    ),
    "input.released": ApiFunc(
        lua_name="input.released", c_func="input_released",
        params=[Param("btn", PARAM_STR, DOMAIN_KEY)],
        ret="bool",
        doc="True if the chord was complete on the previous frame and no longer is "
            "(variable-height jump).",
    ),
    "input.buffered": ApiFunc(
        lua_name="input.buffered", c_func="input_buffered",
        params=[Param("btn", PARAM_STR, DOMAIN_KEY), Param("frames", PARAM_INT)],
        ret="bool",
        doc="True if the chord has just been pressed within the last `frames` frames "
            "(jump buffer) AND that press has not already been consumed. Answering "
            "true CONSUMES the press. `frames` must be a plain number (like wait()): "
            "it sets the depth of the ring at build. Trap: evaluated before an `and` "
            "that follows it: write `if on_ground and input:buffered(...)`, never "
            "the reverse, so that it is only consumed at the right moment.",
    ),
    "input.get_sequence": ApiFunc(
        lua_name="input.get_sequence", c_func="input_seq_pressed",
        params=[Param("nom", PARAM_STR, DOMAIN_INPUT_SEQUENCE)],
        ret="bool",
        doc="True on the frame the declared sequence (Project Settings → Input → "
            "Sequences) has just been completed: its LAST step has just been "
            "completed, the previous ones having been found earlier, in order, within"
            " the sequence's window.",
    ),
    "input.get_axis": ApiFunc(
        lua_name="input.get_axis", c_func="input_get_axis",
        params=[Param("x", PARAM_STR, DOMAIN_AXIS)], variadic=True,
        ret="int",
        doc="Position of axis `x`: -1, 0 or 1. With a 2nd argument (y), returns a "
            "vec2 of both axes, the 2D form. \"horizontal\"/\"vertical\" are always "
            "defined (the d-pad); a declared axis is added to them.",
    ),
    # ── Audio ──────────────────────────────────────────────────────
    "sfx.play": ApiFunc(
        lua_name="sfx.play", c_func="sfx_play",
        params=[Param("name", PARAM_STR, DOMAIN_SFX)],
        ret=REF_SFX,
        doc="Plays a one-shot sound effect. The call RETURNS the effect that has just"
            " started: `sfx:play(\"Beep\")` alone remains the common case, `local step "
            "= sfx:play(\"Step\")` follows it afterwards. The reference is 0 when "
            "maxmod did not give one: no free channel left (the effect does not "
            "sound), or the 16 references already taken (it sounds anyway).",
    ),
    # Les cinq méthodes de la référence. Elles ne valent que sur ce qu'un
    # `sfx.play` a rendu : la clé porte le TYPE, pas le nom d'une variable.
    # Une référence périmée, le son est fini, ne fait rien : maxmod range un
    # compteur dans le handle et le relit à chaque appel (mesuré, v0.8.6).
    f"{REF_SFX}:stop": ApiFunc(
        lua_name="sfx:stop", c_func="sfx_stop",
        params=[], self_first=True,
        doc="Cuts this effect. No effect if it has already finished.",
    ),
    f"{REF_SFX}:playing": ApiFunc(
        lua_name="sfx:playing", c_func="sfx_is_playing",
        params=[], ret="int", self_first=True,
        doc="True while this effect is sounding, false once it has finished or been stopped.",
    ),
    f"{REF_SFX}:set_volume": ApiFunc(
        lua_name="sfx:set_volume", c_func="sfx_set_volume",
        params=[Param("percent", PARAM_INT)], self_first=True,
        doc="Sets the volume of THIS effect, as a percentage (100 = the level of the "
            "resource). Unrelated to `sound_box.set_volume`, which sets the whole "
            "category.",
    ),
    f"{REF_SFX}:set_pitch": ApiFunc(
        lua_name="sfx:set_pitch", c_func="sfx_set_pitch",
        params=[Param("percent", PARAM_INT)], self_first=True,
        doc="Sets the pitch of THIS effect, as a percentage of its original pitch: "
            "200 = one octave above, 50 = one octave below. The value is absolute: "
            "the same one gives the same pitch, whatever the number of calls.",
    ),
    f"{REF_SFX}:set_panning": ApiFunc(
        lua_name="sfx:set_panning", c_func="sfx_set_panning",
        params=[Param("panning", PARAM_INT)], self_first=True,
        doc="Places this effect in the stereo field: −100 left, 0 centre, +100 right.",
    ),
    "music.play": ApiFunc(
        lua_name="music.play", c_func="music_play",
        params=[Param("name", PARAM_STR, DOMAIN_MUSIC)],
        doc="Starts a music track. It loops until it is stopped. Ex: music:play(\"Village\")",
    ),
    "music.stop": ApiFunc(
        lua_name="music.stop", c_func="music_stop",
        params=[],
        doc="Stops the music.",
    ),
    # Pas de référence côté musique : il n'y a qu'un module à la fois sur cette
    # console, donc rien à tenir : l'appel désigne le seul qui puisse jouer.
    "music.pause": ApiFunc(
        lua_name="music.pause", c_func="music_pause",
        params=[],
        doc="Pauses the music where it is. `music:resume()` resumes it at the same "
            "place.",
    ),
    "music.resume": ApiFunc(
        lua_name="music.resume", c_func="music_resume",
        params=[],
        doc="Resumes the paused music.",
    ),
    "music.is_playing": ApiFunc(
        lua_name="music.is_playing", c_func="music_is_playing",
        params=[], ret="int",
        doc="True while a module is playing. False after `music:stop()`, true during "
            "a pause.",
    ),
    "music.set_volume": ApiFunc(
        lua_name="music.set_volume", c_func="music_set_volume",
        params=[Param("percent", PARAM_INT)],
        doc="Sets the music volume, as a percentage. It is the ONLY level of the "
            "module layer: the hardware has a single scaler, and no box adds a second"
            " one.",
    ),
    # Les réglages d'une musique (tempo, hauteur, fondus, section de boucle) se posent sur
    # son ASSET ; ces six appels les SURCHARGENT pour la lecture en cours. Une musique qui
    # démarre reprend ceux de son asset : une surcharge ne survit pas à la piste suivante.
    "music.set_tempo": ApiFunc(
        lua_name="music.set_tempo", c_func="music_set_tempo",
        params=[Param("percent", PARAM_INT)],
        doc="Sets the tempo of the playing music, as a percentage of the file's own "
            "(50 to 200). The next track starts again at the tempo set on its asset. "
            "Not for a WAV track: its length is its tempo.",
    ),
    "music.set_pitch": ApiFunc(
        lua_name="music.set_pitch", c_func="music_set_pitch",
        params=[Param("percent", PARAM_INT)],
        doc="Sets the pitch of the playing music, as a percentage (50 to 200): a "
            "module plays higher and shorter, lower and longer. The next track starts "
            "again at the pitch set on its asset. Not for a WAV track.",
    ),
    "music.fade_in": ApiFunc(
        lua_name="music.fade_in", c_func="music_fade_in",
        params=[Param("name", PARAM_STR, DOMAIN_MUSIC), Param("frames", PARAM_INT)],
        doc="Starts a music track with a fade in of `frames` (60 per second), instead "
            "of the fade in set on its asset. The volume rises from zero.",
    ),
    "music.fade_out": ApiFunc(
        lua_name="music.fade_out", c_func="music_fade_out",
        params=[Param("frames", PARAM_INT)],
        doc="Stops the music with a fade out of `frames` (60 per second), instead of "
            "the fade out set on its asset. `music:is_playing()` stays true until it "
            "is over.",
    ),
    "music.set_section": ApiFunc(
        lua_name="music.set_section", c_func="music_set_section",
        params=[Param("section", PARAM_STR, DOMAIN_MUSIC_SECTION)],
        doc="Makes the playing track loop on another section of ITS OWN (a boss "
            "changing phase: the same song, another part of it). Nothing happens if the "
            "playing track has no section by this name. A WAV track has sections too: "
            "each one is a part of the track, cut at the nearest line of its module "
            "(about 11 ms).",
    ),
    "music.leave_loop": ApiFunc(
        lua_name="music.leave_loop", c_func="music_leave_loop",
        params=[],
        doc="Lets the playing track leave its loop section: it plays on through the "
            "rest of the song (the outro) and then stops. A WAV track does it like a "
            "module: what follows its loop section is its outro.",
    ),
    # Le jingle : la seule superposition que la console autorise. Il ne boucle
    # pas, prend jusqu'à 4 des 8 canaux, et il n'y en a qu'un à la fois : trois
    # faits matériels, énoncés dans la doc plutôt que corrigés en douce.
    "sound_box.set_state": ApiFunc(
        lua_name="sound_box.set_state", c_func="sound_box_set_state",
        params=[Param("state", PARAM_STR, DOMAIN_SOUND_BOX_STATE)],
        doc="Changes the state of the SoundBox: \"the floor is sand\", \"we are "
            "flying\". The actions placed on the animation frames then resolve to the "
            "samples of this new state: the same walk cycle sounds like sand or like "
            "pebbles without being authored twice.",
    ),
    "jingle_box.set_state": ApiFunc(
        lua_name="jingle_box.set_state", c_func="jingle_box_set_state",
        params=[Param("state", PARAM_STR, DOMAIN_JINGLE_BOX_STATE)],
        doc="Changes the state of the JingleBox: which module each jingle action now "
            "points to.",
    ),
    "sound_box.set_volume": ApiFunc(
        lua_name="sound_box.set_volume", c_func="sfx_set_effects_volume",
        params=[Param("percent", PARAM_INT)],
        doc="Sets the volume of ALL effects, as a percentage. It is a mixing setting:"
            " it multiplies the own volume of each effect, it does not replace it.",
    ),
    "jingle_box.set_volume": ApiFunc(
        lua_name="jingle_box.set_volume", c_func="music_jingle_volume",
        params=[Param("percent", PARAM_INT)],
        doc="Sets the volume of the jingle layer, as a percentage. Together with "
            "`music.set_volume`, it is a MANUAL duck. The usual case needs no call: "
            "each jingle asset says what happens to the music under it (keeps playing, "
            "lowered, paused).",
    ),
    "music_box.trigger": ApiFunc(
        lua_name="music_box.trigger", c_func="music_box_trigger",
        params=[Param("trigger", PARAM_STR, DOMAIN_MUSIC_BOX_TRIGGER)],
        doc="Emits a trigger of the MusicBox. The BOX decides which state it leads to"
            " and through which transition: the script only says that something "
            "happened.",
    ),
    "music.jingle": ApiFunc(
        lua_name="music.jingle", c_func="music_jingle",
        params=[Param("name", PARAM_STR, DOMAIN_JINGLE)],
        doc="Plays a jingle (a module of assets/jingles/) OVER the current music, without"
            " stopping it: a victory fanfare, a chime. It never loops and ends by itself. What the music does under it"
            " (keeps playing, lowered, paused) is a setting of the jingle asset. Only one at a time,"
            " and it takes up to 4 of the project's 8 channels. It is the only way to"
            " make two musics sound together on this console.",
    ),
    "music.jingle_playing": ApiFunc(
        lua_name="music.jingle_playing", c_func="music_jingle_playing",
        params=[], ret="int",
        doc="True while a jingle is sounding. A jingle never loops, so it turns false by itself when it ends.",
    ),

    # Les DEUX transitions du matériel. Il n'y en a pas de troisième : maxmod
    # n'a qu'une couche de module qui boucle, donc aucun fondu enchaîné n'est
    # possible sur cette console.
    "music.fade_to": ApiFunc(
        lua_name="music.fade_to", c_func="music_fade_to",
        params=[Param("name", PARAM_STR, DOMAIN_MUSIC),
                Param("frames", PARAM_INT)],
        doc="Switches to another track with a cross fade: the volume drops to zero, "
            "the track changes, the volume comes back up. Works between any two "
            "songs, at the cost of an audible dip. `frames` is the total duration of "
            "both halves.",
    ),
    "music.cut_to": ApiFunc(
        lua_name="music.cut_to", c_func="music_cut_to",
        params=[Param("name", PARAM_STR, DOMAIN_MUSIC)],
        doc="Switches to another track WITHOUT a dip, at the end of the current "
            "pattern, resuming at the same position. This is what chains two variants"
            " of the same song: the drums coming in, the theme intensifying. Wherever "
            "the current track can be, the target must have a pattern at the same "
            "position; the validator checks it.",
    ),

    # ── Scènes ─────────────────────────────────────────────────────
    "scene.switch": ApiFunc(
        lua_name="scene.switch", c_func="scene_switch",
        params=[Param("name", PARAM_STR, DOMAIN_SCENE, doc="Name of the scene to load")],
        doc="Switches to another scene at the start of the next frame.",
    ),

    # ── Langue ───────────────────────────────
    # Rien de plus que ces deux appels : la police EFFECTIVE (`g_lang_font`,
    # phase 3.2) et le sous-ensemble de glyphes ÉMIS (union de toutes les
    # langues, phase 3.3) sont déjà prêts pour n'importe laquelle : changer
    # `g_lang` n'a donc RIEN d'autre à faire lui-même. Rendre le changement
    # VISIBLE, en revanche, retraverse la scène courante comme un vrai
    # changement de scène (mêmes zones réécrites, même transition si le
    # projet en a une) : `lang_set` le déclenche, pas le script.
    "lang.set": ApiFunc(
        lua_name="lang.set", c_func="lang_set",
        params=[Param("code", PARAM_STR, DOMAIN_LANG)],
        doc="Changes the active language and reloads the current scene to apply it "
            "(like a scene.switch to itself: actors and scene state restart from "
            "zero). Ex: lang:set(\"fr\").",
    ),
    "lang.get": ApiFunc(
        lua_name="lang.get", c_func="lang_get",
        params=[], ret="int",
        doc="The active language: an index (0 = the source), comparable to "
            "LANG_<CODE>. Ex: if lang:get() == LANG_FR then ... end.",
    ),

    # ── Variables (globals + constantes) ──────────────────────────
    # Deux registres distincts (project.globals / project.constants, cf.
    # core/project_variables.py : un nom PEUT être partagé entre les deux,
    # leurs préfixes C ne collisionnent pas), regroupés ici sous un même
    # en-tête parce qu'ils répondent à la même question côté script : « lire
    # une valeur nommée du projet ». Rester deux modules Lua (`global.*` /
    # `const.*`) plutôt qu'un seul évite justement l'ambiguïté d'un nom
    # partagé : voir la discussion en tête de ce fichier avant d'y toucher.
    #
    # Pas d'entrée de catalogue ici : `global.nom` / `const.nom` ne sont pas
    # des APPELS mais un accès POINTÉ, comme `self.position` (RUNTIME_PROPS)
    # ou `data.table.Objets` : sauf que le membre est un nom de PROJET, pas un nom
    # de langage fixe, donc ni l'un ni l'autre catalogue ne convient. Le
    # checker (`_check_global_scalar`/`_check_const_scalar`/
    # `_check_global_indexed`) et le codegen (`_expr`, branche `ExprIndex`)
    # les résolvent directement contre `project.globals`/`.constants` : un
    # accès direct en C (g_nom / CONST_NOM), jamais un appel de fonction.
    # Lecture seule côté constante : `const.nom = …` est refusé par le
    # checker (`_check_const_write`). Un tableau s'indexe :
    # `global.nom[i]`, lecture ET écriture, borné par `_check_global_indexed`.

    # ── Tableaux ───────────────────────────────────────────────────
    # `array` n'a pas d'entrée ici : ce n'est pas un verbe du moteur mais une
    # CONSTRUCTION DU LANGAGE, au même titre que `for`, `vec2` ou `rect`. La
    # déclaration `local bag = array(8)` est lue en place par le parser
    # (`parser.array_dims`), puis par le checker et le codegen, qui ne consultent
    # jamais le catalogue pour elle. Sa place est la référence de scripting
    # (`docs/scripting-reference.md`), pas la sidebar de l'API ; la complétion la
    # propose quand même, rangée avec les constructeurs du langage
    # (`completion._bare_candidates`).

    # `grid`, lui, RESTE un verbe du moteur : une grille RAM est une structure de
    # données du moteur (un type de donnée 2D générique : `:fill`, `:value_at`,
    # `:regions`), pas une simple construction du langage. Sa déclaration `local
    # terrain = grid(30, 20, 16)` est elle aussi lue par le codegen
    # (`parser.grid_dims`), mais elle figure au catalogue pour peupler la sidebar
    # et la référence, et complète les grilles peintes de `data.grid` (en ROM,
    # lecture seule) qu'elle lit ET écrit. L'ANALYSE d'une grille (collision,
    # chemin, flux, vue) ne vit plus sur la grille : elle passe par le module
    # `navigation` (plus bas), qui prend la grille en argument.
    "grid": ApiFunc(
        lua_name="grid", c_func="_grid",     # résolu par codegen (déclaration)
        params=[Param("cols", PARAM_INT), Param("rows", PARAM_INT)],
        variadic=True,
        ret="int",
        doc="Declares a RAM grid of bytes filled with zeros: local terrain = "
            "grid(30, 20, 16). Columns, rows, then an optional cell step in pixels "
            "(8, 16 or 32, 16 by default). Read and write a cell by index, terrain[x][y] "
            "from 1, or read the cell at a world point with terrain:value_at(px, py); "
            "terrain.cols and terrain.rows give the size. Its methods (fill, fill_rect, "
            "value_at, regions) hold gameplay data (cost, range, zones); a grid draws "
            "nothing. Analyse a grid (cost, path, flow, sight) with the navigation module.",
    ),

    # ── Grid : les méthodes d'une grille RAM ────────────────────────
    # Entrées VITRINE : elles ne servent qu'à peupler la sidebar et la référence
    # sous « Grid » (rangées par `api_reference._FUNC_HOME`). Le vrai appel
    # (`terrain:value_at(...)`) est intercepté AVANT le catalogue, par le checker
    # (`_check_ram_grid_method`) et le codegen (`_grid_at`/`_grid_write`) : une
    # grille est une variable de script (indexation base 1, grilles et arrays
    # passés par RÉFÉRENCE) qu'aucun `c_func` générique ne sait exprimer. D'où le
    # `c_func` en « _ », jamais émis et jamais déclaré dans le moteur (même
    # convention que `grid`, `_destroy`, `_spawn` : le générateur de prototypes
    # l'ignore). Le récepteur s'écrit `grid:` comme `tilemap:` : la section tient
    # lieu de nom de variable. Grid = lire, écrire, découper une grille de valeurs ;
    # l'ANALYSE de passage (coût, chemin, flux, vue) est le module `navigation`.
    "grid:value_at": ApiFunc(
        lua_name="grid:value_at", c_func="_grid_value_at",   # vitrine
        params=[Param("px", PARAM_INT, doc="World x in pixels."),
                Param("py", PARAM_INT, doc="World y in pixels.")],
        ret="int",
        doc="Reads the cell value at a world point, terrain:value_at(px, py), in pixels "
            "like collision.tile_at. Read a cell by index instead with terrain[x][y] from 1.",
    ),
    "grid:contains": ApiFunc(
        lua_name="grid:contains", c_func="_grid_contains",   # vitrine
        params=[Param("px", PARAM_INT, doc="World x in pixels."),
                Param("py", PARAM_INT, doc="World y in pixels.")],
        ret="bool",
        doc="Tells whether the world point (px, py) falls inside the grid: "
            "terrain:contains(px, py). Distinguishes a point outside the grid from a cell "
            "that really holds 0, which value_at cannot tell apart.",
    ),
    "grid:fill": ApiFunc(
        lua_name="grid:fill", c_func="_grid_fill",   # vitrine
        params=[Param("value", PARAM_INT, doc="Byte written to every cell (0..255).")],
        doc="Sets every cell of the grid to one value: terrain:fill(0) clears it.",
    ),
    "grid:fill_rect": ApiFunc(
        lua_name="grid:fill_rect", c_func="_grid_fill_rect",   # vitrine
        params=[Param("x", PARAM_INT, doc="Left cell, from 1."),
                Param("y", PARAM_INT, doc="Top cell, from 1."),
                Param("w", PARAM_INT, doc="Width in cells."),
                Param("h", PARAM_INT, doc="Height in cells."),
                Param("value", PARAM_INT, doc="Byte written to the block.")],
        doc="Sets a rectangle of cells to one value: terrain:fill_rect(x, y, w, h, v). "
            "Cells, origin from 1.",
    ),
    "grid:copy_from": ApiFunc(
        lua_name="grid:copy_from", c_func="_grid_copy_from",   # vitrine
        params=[Param("source", PARAM_INT, doc="A grid of the same size and step.")],
        doc="Copies every cell of `source` into this grid: work:copy_from(data.grid.Terrain). "
            "Both grids must share columns, rows and step (checked at build when known). Clone "
            "a painted grid or a mask before changing it at runtime.",
    ),
    "grid:regions": ApiFunc(
        lua_name="grid:regions", c_func="_grid_regions",   # vitrine
        params=[Param("out", PARAM_INT, doc="The output grid, same size; gets a region id per cell.")],
        ret="int",
        doc="Labels each connected group of equal-value cells with an id 1..N into out and "
            "returns N: map:regions(out). out is a grid this script declares, same size.",
    ),

    # ── Navigation : analyser une grille (module, façon collision) ──
    # Un module récepteur singleton, appelé avec « : » comme `collision` : il
    # emploie une ou plusieurs grilles pour échantillonner un passage, propager un
    # coût, tracer un chemin ou produire un champ de directions. La grille est
    # TOUJOURS un argument explicite ; le module ne crée pas de faux types
    # `obstacles`, `costs` ou `flow`. Entrées VITRINE (`c_func` en « _nav_* »,
    # jamais émis) : l'appel réel `navigation:spread_from(...)` est intercepté par
    # le checker (`_check_navigation_call`) et le codegen (`_navigation_call`),
    # parce qu'une grille passée en argument est une référence qu'aucun `c_func`
    # générique n'exprime. `flow_to` est la couche itération (collision vivante,
    # flood uniforme, champ de flux en un appel) ; `spread_from`, `path_to` et
    # `make_flow` restent la couche moteur, composables.
    "navigation.sample_collision": ApiFunc(
        lua_name="navigation.sample_collision", c_func="_nav_sample_collision",   # vitrine
        params=[Param("out", PARAM_INT, doc="The output grid, filled 1 where an 8 px tile blocks.")],
        doc="Fills a grid from the live collision map (1 where an 8 px tile blocks): "
            "navigation:sample_collision(map). spread_from and make_flow then route the "
            "AI around real obstacles.",
    ),
    "navigation.line_of_sight": ApiFunc(
        lua_name="navigation.line_of_sight", c_func="_nav_line_of_sight",   # vitrine
        params=[Param("blockers", PARAM_INT, doc="The blocking grid: a non-zero cell blocks the view."),
                Param("x0", PARAM_INT, doc="Start cell x, from 1."),
                Param("y0", PARAM_INT, doc="Start cell y, from 1."),
                Param("x1", PARAM_INT, doc="End cell x, from 1."),
                Param("y1", PARAM_INT, doc="End cell y, from 1.")],
        ret="bool",
        doc="Tells whether the line between two cells is clear on a blocking grid: "
            "navigation:line_of_sight(blockers, x0, y0, x1, y1). A non-zero cell blocks "
            "the view. The blocking grid is a game rule, not the physical collision.",
    ),
    "navigation.spread_from": ApiFunc(
        lua_name="navigation.spread_from", c_func="_nav_spread_from",   # vitrine
        params=[Param("out", PARAM_INT, doc="The output grid: gets the cost map."),
                Param("x", PARAM_INT, doc="Source cell x, from 1."),
                Param("y", PARAM_INT, doc="Source cell y, from 1."),
                Param("budget", PARAM_INT, doc="Maximum cost spread from the source."),
                Param("terrain", PARAM_INT, doc="The terrain grid read for each cell's kind."),
                Param("costs", PARAM_INT, doc="An array: cost to enter a cell of each kind.")],
        variadic=True,   # argument optionnel `blockers`
        doc="Writes a cost map into out from a source cell, spending at most budget: "
            "navigation:spread_from(out, x, y, budget[, terrain, costs[, blockers]]). "
            "Without terrain and costs the cost is a uniform 1 per step; blockers, when "
            "given, is an occupancy grid that stops the spread. Feeds path_to and make_flow.",
    ),
    "navigation.path_to": ApiFunc(
        lua_name="navigation.path_to", c_func="_nav_path_to",   # vitrine
        params=[Param("cost_map", PARAM_INT, doc="A cost map written by spread_from."),
                Param("x", PARAM_INT, doc="Target cell x, from 1."),
                Param("y", PARAM_INT, doc="Target cell y, from 1."),
                Param("out", PARAM_INT, doc="An array this script declares; filled with steps.")],
        ret="int",
        doc="On a cost map from spread_from, reads the path to a cell: "
            "navigation:path_to(cost_map, x, y, out) fills out with direction steps 0..3 "
            "and returns their count. out is an array this script declares (the caller sizes it).",
    ),
    "navigation.make_flow": ApiFunc(
        lua_name="navigation.make_flow", c_func="_nav_make_flow",   # vitrine
        params=[Param("cost_map", PARAM_INT, doc="A cost map written by spread_from."),
                Param("out", PARAM_INT, doc="The output grid, same size; gets a direction per cell.")],
        doc="On a cost map from spread_from, writes into out a direction 0..3 per cell "
            "toward the source: navigation:make_flow(cost_map, out). Many agents then "
            "navigate by reading one cell. out is a grid this script declares.",
    ),
    "navigation.flow_to": ApiFunc(
        lua_name="navigation.flow_to", c_func="_nav_flow_to",   # vitrine
        params=[Param("out", PARAM_INT, doc="The output grid: gets a flow field toward the position."),
                Param("position", PARAM_VEC2, doc="A world position, a vec2 (the target)."),
                Param("budget", PARAM_INT, doc="Optional maximum range; default is the full range.")],
        variadic=True,   # argument optionnel `budget`
        doc="Iteration layer: fills out with a flow field toward a world position, going "
            "around the live collision: navigation:flow_to(out, position[, budget]). "
            "Samples collision, floods at a uniform cost and makes the flow in one call. "
            "Many agents then read it with direction_at. out's size is capped (internal scratch).",
    ),
    "navigation.direction_at": ApiFunc(
        lua_name="navigation.direction_at", c_func="_nav_direction_at",   # vitrine
        params=[Param("flow", PARAM_INT, doc="A flow grid written by flow_to or make_flow."),
                Param("position", PARAM_VEC2, doc="A world position, a vec2 (the agent).")],
        ret="vec2",
        doc="Reads the flow grid at a world position and returns the unit step (a vec2 in "
            "sub-pixels, -256/0/256 per axis, i.e. one pixel) toward the source: "
            "navigation:direction_at(flow, position). "
            "(0, 0) at the source or on an unreachable cell; the sign still reads directly "
            "(dir.x > 0). Apply it with "
            "self:move_and_collide(navigation:direction_at(flow, self.position) * 2).",
    ),
    "navigation.reachable": ApiFunc(
        lua_name="navigation.reachable", c_func="_nav_reachable",   # vitrine
        params=[Param("cost_map", PARAM_INT, doc="A cost map written by spread_from."),
                Param("position", PARAM_VEC2, doc="A world position, a vec2.")],
        ret="bool",
        doc="Tells whether the cell at a world position is reachable on a cost map: "
            "navigation:reachable(cost_map, position). Hides the internal 255 sentinel "
            "(out of range); a point outside the grid is not reachable.",
    ),
    "navigation.cost_at": ApiFunc(
        lua_name="navigation.cost_at", c_func="_nav_cost_at",   # vitrine
        params=[Param("cost_map", PARAM_INT, doc="A cost map written by spread_from."),
                Param("position", PARAM_VEC2, doc="A world position, a vec2.")],
        ret="int",
        doc="The cumulative cost of the cell at a world position on a cost map, or -1 if it "
            "is out of range or outside the grid: navigation:cost_at(cost_map, position).",
    ),
    "navigation.arrived": ApiFunc(
        lua_name="navigation.arrived", c_func="_nav_arrived",   # vitrine
        params=[Param("flow", PARAM_INT, doc="A flow grid written by flow_to or make_flow."),
                Param("position", PARAM_VEC2, doc="A world position, a vec2.")],
        ret="bool",
        doc="Tells whether the agent at a world position has reached the flow's source: "
            "navigation:arrived(flow, position). Distinguishes 'at destination' from 'no "
            "direction possible', which both give the zero vector with direction_at.",
    ),
    "navigation.approach": ApiFunc(
        lua_name="navigation.approach", c_func="_nav_approach",   # vitrine
        params=[Param("position", PARAM_VEC2, doc="The agent's world position, a vec2."),
                Param("target", PARAM_VEC2, doc="The world position to reach, a vec2."),
                Param("stop_radius", PARAM_INT, doc="Distance at which the move becomes (0, 0)."),
                Param("slow_radius", PARAM_INT, doc="Distance from which the speed ramps down."),
                Param("max_speed", PARAM_INT, doc="Top speed in pixels per call.")],
        ret="vec2",
        doc="Returns the move toward target, a vec2 in sub-pixels (256 = one pixel): (0, 0) "
            "within stop_radius, then "
            "ramped linearly up to max_speed between stop_radius and slow_radius, full speed "
            "beyond. The sub-pixel scale lets a slow approach survive: apply it with "
            "self:move_and_collide(...). No grid, no state.",
    ),
    "navigation.keep_distance": ApiFunc(
        lua_name="navigation.keep_distance", c_func="_nav_keep_distance",   # vitrine
        params=[Param("position", PARAM_VEC2, doc="The agent's world position, a vec2."),
                Param("target", PARAM_VEC2, doc="The world position to keep distance from, a vec2."),
                Param("min_distance", PARAM_INT, doc="Below this, the agent backs away."),
                Param("max_distance", PARAM_INT, doc="Above this, the agent closes in."),
                Param("speed", PARAM_INT, doc="Move speed in pixels per call.")],
        ret="vec2",
        doc="Returns a move (a vec2 in sub-pixels, 256 = one pixel) that closes in past "
            "max_distance, backs away below min_distance, and "
            "is (0, 0) inside the band: navigation:keep_distance(position, target, min, max, speed). "
            "Apply it with self:move_and_collide(...). No grid, no state.",
    ),

    # ── Diagnostic ───────────────────────────────────
    # Ni int ni string : chaque argument peut être l'un ou l'autre, ce
    # qu'aucun PARAM_* existant ne décrit : d'où params=[] plutôt qu'un type
    # inventé qui mentirait sur la moitié des appels. Résolu par codegen, pas
    # par `_emit_api_call` : la ligne devient une SÉQUENCE d'appels C
    # (debug_write_str/debug_write_int, un par argument, puis debug_flush),
    # jamais un unique appel variadique : le moteur n'émet pas de printf.
    # Disparaît des builds release (cf. runtime/include/gba_debug.h) : un
    # projet qui n'active jamais le build debug ne paie rien.
    "debug.log": ApiFunc(
        lua_name="debug.log", c_func="_debug_log",   # résolu par codegen
        params=[], variadic=True,
        doc="Writes a line in the mGBA log, never on the game screen. Concatenates "
            "its arguments, each already a string or an integer: debug:log(\"hp=\", hp,"
            " \" x=\", x). No effect, and removed from the ROM, outside a debug build "
            "(project setting).",
    ),

    # ── Affichage texte : voir `text.*` (cf. REMOVED_API) ─────────
    # `display.print` / `display.clear` (libtonc TTE) ont été RETIRÉS. Leur
    # chaîne de format vivait dans le script, donc hors de la table de textes :
    # intraduisible, alors que la table existe pour ça. Et la police de TTE
    # occupait les mêmes tuiles que la nôtre, les deux s'écrasant.
    #
    # Migration : un libellé devient une entrée de table (`text.draw`), une
    # valeur devient `text.draw_num`. Les noms retirés sont listés dans
    # REMOVED_API pour que le checker guide au lieu de dire « inconnu ».

    # ── Caméra ────────────────────────────────────────────────────
    # La position et les bornes sont des ÉTATS de la caméra : des PROPRIÉTÉS
    # (camera.position, camera.bound : cf. RUNTIME_PROPS). Ne restent des
    # appels que les ACTIONS : suivre, basculer, secouer.
    "camera.follow": ApiFunc(
        lua_name="camera.follow", c_func="camera_follow",
        params=[
            Param("target",   PARAM_VEC2),
            Param("margin_x", PARAM_INT),
            Param("margin_y", PARAM_INT),
        ],
        doc=("Follows `target` (a vec2) with a dead zone. Ex: "
             "camera:follow(camera.position, 40, 20)"),
    ),
    "camera.switch": ApiFunc(
        lua_name="camera.switch", c_func="camera_switch",
        params=[Param("name", PARAM_STR, DOMAIN_CAMERA, doc="Name of a camera of the scene")],
        doc="Activates another camera of the scene: its framing and bounds are set"
            " immediately. Only one camera is active at a time.",
    ),
    # ── Séquences ────────────────────────────────────────────────
    # Un seul entier porte l'état d'une séquence : 0 = arrêtée, 1..N = l'étape
    # en cours. Les trois portes ne sont donc qu'une écriture, une écriture et
    # un test : aucune fonction C derrière (cf. codegen._emit_sequence_*), d'où
    # `c_func` vide. Elles figurent au catalogue parce que c'est lui qui porte
    # la documentation, la validation d'arguments et la sidebar.
    "sequence.start": ApiFunc(
        lua_name="sequence.start", c_func="",
        params=[Param("name", PARAM_STR, DOMAIN_SEQUENCE)],
        doc="Starts (or restarts from the beginning) the sequence "
            "`on_sequence_<name>` of this script. Ex: sequence:start(\"intro\")",
    ),
    "sequence.stop": ApiFunc(
        lua_name="sequence.stop", c_func="",
        params=[Param("name", PARAM_STR, DOMAIN_SEQUENCE)],
        doc="Stops the sequence midway. It does not resume where it was: a "
            "`sequence.start` restarts it from the beginning.",
    ),
    "sequence.running": ApiFunc(
        lua_name="sequence.running", c_func="",
        params=[Param("name", PARAM_STR, DOMAIN_SEQUENCE)], ret="bool",
        doc="True as long as the sequence has not reached its last line. Ex: if not "
            "sequence:running(\"intro\") then … end",
    ),

    "camera.shake": ApiFunc(
        lua_name="camera.shake", c_func="camera_shake",
        params=[Param("amplitude", PARAM_INT, doc="Maximum offset, in pixels"), Param("frames", PARAM_INT, doc="Duration, in frames")],
        doc="Shakes the camera: amplitude in pixels, fading to zero over the "
            "duration. Ex: camera:shake(4, 20)",
    ),

    # ── Maths ────────────────────────────────────────────────────
    "math.abs": ApiFunc(
        lua_name="math.abs", c_func="math_abs",
        params=[Param("x", PARAM_INT)], ret="int",
        doc="Integer absolute value. Ex: math.abs(-5) → 5",
    ),
    "math.clamp": ApiFunc(
        lua_name="math.clamp", c_func="math_clamp",
        params=[Param("x", PARAM_INT), Param("lo", PARAM_INT), Param("hi", PARAM_INT)],
        ret="int",
        doc="Clamps x between lo and hi: below lo gives lo, above hi gives hi. Ex: math.clamp(hp, 0, 100)",
    ),
    "math.rand": ApiFunc(
        lua_name="math.rand", c_func="math_rand",
        params=[Param("lo", PARAM_INT, doc="Lowest value that can be drawn"), Param("hi", PARAM_INT, doc="Highest value that can be drawn")],
        ret="int",
        doc=("Random integer between lo and hi inclusive. Ex: math.rand(1, 3) → 1, 2 "
             "or 3."),
    ),
    "math.sign": ApiFunc(
        lua_name="math.sign", c_func="math_sign",
        params=[Param("x", PARAM_INT)], ret="int",
        doc="Sign of x: returns -1, 0 or 1.",
    ),
    "math.min": ApiFunc(
        lua_name="math.min", c_func="math_min",
        params=[Param("a", PARAM_INT), Param("b", PARAM_INT)], ret="int",
        doc="Smaller of the two integers a and b.",
    ),
    "math.max": ApiFunc(
        lua_name="math.max", c_func="math_max",
        params=[Param("a", PARAM_INT), Param("b", PARAM_INT)], ret="int",
        doc="Larger of the two integers a and b.",
    ),
    "math.lerp": ApiFunc(
        lua_name="math.lerp", c_func="math_lerp",
        params=[Param("a", PARAM_INT), Param("b", PARAM_INT), Param("num", PARAM_INT), Param("den", PARAM_INT)],
        ret="int",
        doc="Linearly interpolates between a and b at the fraction num/den. Ex: "
            "math.lerp(0, 100, frame, 30) slides from 0 to 100 over 30 frames.",
    ),
    "math.ease": ApiFunc(
        lua_name="math.ease", c_func="math_ease",
        params=[Param("a", PARAM_INT), Param("b", PARAM_INT), Param("num", PARAM_INT), Param("den", PARAM_INT),
                Param("kind", PARAM_STR, DOMAIN_EASE)],
        ret="int",
        doc="Like math.lerp, but bending the fraction before applying it. \"in\" starts"
            " slowly and accelerates, \"out\" starts fast and slows down, \"in_out\" "
            "combines both. Ex: math.ease(0, 100, frame, 30, \"out\").",
    ),
    "math.sin": ApiFunc(
        lua_name="math.sin", c_func="math_sin",
        params=[Param("deg", PARAM_INT, doc="Angle, in degrees")], ret="int",
        doc="Sine of deg (degrees), in Q8 fixed point (×256: -256 to 256, no floating"
            " point on the GBA): the same scale as the sprite's affine matrix. Ex: "
            "dx = amount * math.sin(deg) / 256.",
    ),
    "math.cos": ApiFunc(
        lua_name="math.cos", c_func="math_cos",
        params=[Param("deg", PARAM_INT, doc="Angle, in degrees")], ret="int",
        doc=("Cosine of deg (degrees), in Q8 fixed point (×256), same scale as "
             "math.sin."),
    ),
    "math.sqrt": ApiFunc(
        lua_name="math.sqrt", c_func="math_sqrt",
        params=[Param("x", PARAM_INT, doc="Value to take the root of")], ret="int",
        doc="Integer square root (truncated). Negative or zero x → 0.",
    ),
    "math.atan2": ApiFunc(
        lua_name="math.atan2", c_func="math_atan2",
        params=[Param("y", PARAM_INT, doc="Vertical component of the vector"), Param("x", PARAM_INT, doc="Horizontal component of the vector")], ret="int",
        doc="Angle in degrees (0-359) of the vector (x, y), same axis convention as "
            "self.sprite_rotation, so self.sprite_rotation = math.atan2(vel.y, vel.x) orients the "
            "sprite along its velocity.",
    ),

    # ── Scène ──────────────────────────────────────────────────────
    # scene.frame (int, lecture seule) et scene.size (rect) : cf. RUNTIME_PROPS
    # : la scène expose son état en propriétés.

    # ── Collision du monde ──────────────────────────────────────────
    # La carte appartient à la scène, pas à une CollisionShape. La forme module
    # est donc la porte normale ; l'ancienne méthode de boîte ci-dessous reste
    # uniquement pour les scripts déjà écrits.
    "collision.tile_at": ApiFunc(
        lua_name="collision.tile_at", c_func="collision_map_tile",
        params=[Param("x", PARAM_INT, doc="World position, in pixels"), Param("y", PARAM_INT, doc="World position, in pixels")], ret="int",
        doc="Type index of the collision-map tile at world position (x, y), in pixels: "
            "0 = empty (or off the map), 1 = solid block, 2 to 21 = slopes, 22 to 25 = one-way "
            "faces. The Collision tile types page lists every index; a one-way tile reads as "
            "non-zero like a solid one. Useful for triggers, spawn zones and custom movement.",
    ),
    # Écriture de la carte : seulement si la scène a sa collision modifiable (case à
    # cocher de l'inspecteur). Sinon l'appel est sans effet (la carte reste en ROM).
    "collision.set_tile": ApiFunc(
        lua_name="collision.set_tile", c_func="collision_set_tile",
        params=[Param("tx", PARAM_INT, doc="Column, in 8 px tiles (from 1)"),
                Param("ty", PARAM_INT, doc="Row, in 8 px tiles (from 1)"),
                Param("tile", PARAM_INT, doc="Tile type index to write (as collision:tile_at reads)")],
        doc="Writes the collision-map tile at (tx, ty), in 8 px tiles from 1, on a scene whose collision is "
            "mutable (the checkbox in the scene inspector). Same type indices as collision:tile_at (0 empty, "
            "1 solid, 2 to 21 slopes, 22 to 25 one-way). Ignored on a scene whose collision stays in ROM.",
    ),
    "collision.fill_rect": ApiFunc(
        lua_name="collision.fill_rect", c_func="collision_fill_rect",
        params=[Param("tx", PARAM_INT, doc="Column of the corner, in 8 px tiles (from 1)"),
                Param("ty", PARAM_INT, doc="Row of the corner, in 8 px tiles (from 1)"),
                Param("w", PARAM_INT, doc="Width, in tiles"), Param("h", PARAM_INT, doc="Height, in tiles"),
                Param("tile", PARAM_INT, doc="Tile type index to write")],
        doc="Writes a rectangle of w x h collision tiles from (tx, ty), in 8 px tiles from 1, on a "
            "mutable-collision scene: a collapsing bridge or a wall section in one call. Clamped to the map. "
            "Ignored on a scene whose collision stays in ROM.",
    ),

    # ── Compatibilité CollisionShape ─────────────────────────────────
    f"{REF_COLLISION_SHAPE}:get_collision_tile": ApiFunc(
        lua_name="collision_shape:get_collision_tile", c_func="collision_shape_get_collision_tile",
        params=[Param("x", PARAM_INT, doc="World position, in pixels"), Param("y", PARAM_INT, doc="World position, in pixels")], ret="int", self_first=True,
        doc="Legacy form of collision:tile_at(x, y). The point is absolute and does "
            "not depend on this box; migrate new scripts to collision:tile_at. "
            "A missing box still returns 0 for compatibility.",
    ),

    # ── Fonds (layers) : une référence NUMÉROTÉE par le matériel ───────
    # `layer:get(n)` rend le fond `n`, le même numéro que le bg_slot de l'inspecteur de
    # scène (`LAYER_NUMBERS`). Le numéro se résout au build : aucun slot, aucun test de
    # `nil` : et un numéro écrit en clair hors de 0-3 est refusé. Toute la

    # famille passe par le fond : son état (`visible`, `priority`, `scroll`, `map`) est une
    # PROPRIÉTÉ, ses actions des MÉTHODES, et les tuiles de sa carte en sont aussi
    # (`layer:get(0):set_tile(...)` : plus de module `tilemap`).
    # Priorité 0 = dessiné devant (convention alignée sur bg_slot).
    "layer.get": ApiFunc(
        lua_name="layer.get", c_func="_layer_get",   # résolu par codegen
        params=[Param("n", PARAM_INT, doc="Background number (0-3), as in the scene inspector")], ret=REF_LAYER,
        doc="Background `n` of the scene, from 0 to 3 (the number in the scene "
            "inspector). Resolved at compile time; a number written plainly outside "
            "0-3 is refused. Ex: layer:get(2):hide()",

    ),
    f"{REF_LAYER}:show": ApiFunc(
        lua_name=f"{REF_LAYER}:show", c_func="layer_show",
        params=[], self_first=True, fixed_args=(1,),
        doc="Shows the background. Ex: layer:get(2):show()",
    ),
    f"{REF_LAYER}:hide": ApiFunc(
        lua_name=f"{REF_LAYER}:hide", c_func="layer_show",
        params=[], self_first=True, fixed_args=(0,),
        doc="Hides the background. Ex: layer:get(2):hide()",
    ),
    f"{REF_LAYER}:scroll_by": ApiFunc(
        lua_name=f"{REF_LAYER}:scroll_by", c_func="layer_scroll_by",
        params=[Param("dx", PARAM_INT, doc="Horizontal shift to add, in pixels"), Param("dy", PARAM_INT, doc="Vertical shift to add, in pixels")], self_first=True,
        doc=("Adds (dx, dy) to the background's own offset. Ex: clouds drifting on "
             "their own."),
    ),
    # tx/ty en TUILES dans la map du fond (pas en pixels monde) ; les coordonnées
    # wrappent comme le hardware.
    f"{REF_LAYER}:set_tile": ApiFunc(
        lua_name=f"{REF_LAYER}:set_tile", c_func="tilemap_set",
        params=[Param("tx", PARAM_INT, doc="Column, in tiles"), Param("ty", PARAM_INT, doc="Row, in tiles"), Param("tile", PARAM_INT, doc="Tile index in the background's tileset")],
        self_first=True,
        doc=("Sets the tile of index `tile` at (tx, ty) on the background. Keeps the "
             "flip and the palette of the cell."),
    ),
    f"{REF_LAYER}:get_tile": ApiFunc(
        lua_name=f"{REF_LAYER}:get_tile", c_func="tilemap_get",
        params=[Param("tx", PARAM_INT, doc="Column, in tiles"), Param("ty", PARAM_INT, doc="Row, in tiles")], ret="int", self_first=True,
        doc="Tile index currently at (tx, ty) on the background.",
    ),
    f"{REF_LAYER}:set_tile_palette": ApiFunc(
        lua_name=f"{REF_LAYER}:set_tile_palette", c_func="tilemap_set_palette",
        params=[Param("tx", PARAM_INT, doc="Column, in tiles"), Param("ty", PARAM_INT, doc="Row, in tiles"), Param("bank", PARAM_INT, doc="Palette bank (0-15)")],
        self_first=True,
        doc=("Repaints the cell (tx, ty) with the palette bank `bank` (0-15): "
             "inpainting, at runtime."),
    ),
    f"{REF_LAYER}:set_tile_flip": ApiFunc(
        lua_name=f"{REF_LAYER}:set_tile_flip", c_func="tilemap_set_flip",
        params=[Param("tx", PARAM_INT, doc="Column, in tiles"), Param("ty", PARAM_INT, doc="Row, in tiles"),
                Param("h", PARAM_BOOL, doc="true to flip horizontally"), Param("v", PARAM_BOOL, doc="true to flip vertically")], self_first=True,
        doc="Flips the cell (tx, ty) horizontally and/or vertically.",
    ),
    f"{REF_LAYER}:fill": ApiFunc(
        lua_name=f"{REF_LAYER}:fill", c_func="tilemap_fill",
        params=[Param("tx", PARAM_INT, doc="Column, in tiles"), Param("ty", PARAM_INT, doc="Row, in tiles"),
                Param("w", PARAM_INT, doc="Width, in tiles"), Param("h", PARAM_INT, doc="Height, in tiles"), Param("tile", PARAM_INT, doc="Tile index in the background's tileset")],
        self_first=True,
        doc=("Fills a rectangle of w×h tiles starting at (tx, ty) with the tile "
             "`tile`."),
    ),

    # ── Texte ──────────────────────────────────────────────────────
    # Le texte se pose sur LE layer d'UI de la scène (Scene.text_bg) : les
    # glyphes vivent dans le charblock de ce layer. Pas de paramètre `layer`,
    # il serait mensonger. tx/ty en tuiles.
    #
    # GRAMMAIRE : position ou conteneur D'ABORD, contenu ENSUITE. Tenue par
    # toute la famille, y compris les primitives datées ci-dessous : une
    # grammaire mixte pendant l'intérim coûterait plus cher que de les aligner.
    # Le contenu finit la liste parce que c'est lui qui grandira (valeurs
    # interpolées) ; la géométrie, elle, ne bougera plus.
    #
    # L'ordre est celui du C : `zip(api.params, lua_args)` dans
    # `codegen._emit_api_call` est positionnel, donc réordonner ici réordonne
    # l'appel émis. Les signatures de `gba_engine.h` suivent, plutôt qu'une
    # permutation invisible entre Lua et C qu'il faudrait ensuite se rappeler.
    "text.draw": ApiFunc(
        lua_name="text.draw", c_func="text_draw",
        params=[Param("tx", PARAM_INT), Param("ty", PARAM_INT),
                Param("id", PARAM_STR, DOMAIN_TEXT, literal_ok=True)],
        doc="Displays a project text at (tx, ty), in tiles: a key of the table, or a"
            " literal written in place (which will not be translated). In a literal, "
            "`$name` reads a visible local, or a global if no local hides it; "
            "`$name!3` truncates the display to three characters (maximum `!9`). Ex: "
            "text:draw(2, 16, \"HP: $hp!3\")",
    ),
    "text.clear": ApiFunc(
        lua_name="text.clear", c_func="text_clear",
        params=[Param("tx", PARAM_INT), Param("ty", PARAM_INT),
                Param("w", PARAM_INT), Param("h", PARAM_INT)],
        doc="Clears a rectangle of w×h tiles on the UI layer.",
    ),
    "text.length": ApiFunc(
        lua_name="text.length", c_func="text_length",
        params=[Param("id", PARAM_STR, DOMAIN_TEXT)], ret="int",
        doc="Number of characters of a text: the bound of the typewriter.",
    ),
    "text.set_font": ApiFunc(
        lua_name="text.set_font", c_func="text_set_font",
        params=[Param("f", PARAM_STR, DOMAIN_FONT)],
        doc=("Loads a font into video memory. Only one at a time. Ex: "
             "text:set_font(\"Pixelia\")"),
    ),


    # ── Window ─────────────────────────────────────────────────────
    # Une window ne dessine rien : c'est un pochoir. Elle dit, par région
    # de l'écran, qui a le droit de s'afficher. L'apparence vient de ce
    # qu'on met dedans (tilemap, sprites) : jamais de la window elle-même.
    # Une région se NOMME (comme une caméra) : "object"/"outside" sont fixes,
    # tout le reste est un WindowSlot du projet, dont le rang matériel est
    # décidé par l'allocateur (réglé le 2026-08-25, plus de "win0"/"win1"
    # ni d'index brut).
    # `window:get(nom)` rend la région ; son état est `visible` (cf. RUNTIME_PROPS), ses
    # réglages des méthodes.
    "window.get": ApiFunc(
        lua_name="window.get", c_func="_window_get",   # résolu par codegen
        params=[Param("name", PARAM_STR, DOMAIN_WIN_REGION, doc="Name of a WindowSlot, or \"object\" / \"outside\"")], ret=REF_WINDOW_REGION,
        doc="A region of the stencil: the name of a WindowSlot, \"object\" (the object "
            "window) or \"outside\". Resolved at compile time. Ex: "
            "window:get(\"Panel\"):show()",
    ),
    f"{REF_WINDOW_REGION}:show": ApiFunc(
        lua_name=f"{REF_WINDOW_REGION}:show", c_func="window_show",
        params=[], self_first=True, fixed_args=(1,),
        doc=("Activates the window: a WindowSlot, or the object window. Ex: "
             "window:get(\"Panel\"):show()"),
    ),
    f"{REF_WINDOW_REGION}:hide": ApiFunc(
        lua_name=f"{REF_WINDOW_REGION}:hide", c_func="window_show",
        params=[], self_first=True, fixed_args=(0,),
        doc="Deactivates the window. Ex: window:get(\"Panel\"):hide()",
    ),
    f"{REF_WINDOW_REGION}:set": ApiFunc(
        lua_name=f"{REF_WINDOW_REGION}:set", c_func="window_set",
        params=[Param("x", PARAM_INT, doc="Left edge, in screen pixels"), Param("y", PARAM_INT, doc="Top edge, in screen pixels"),
                Param("w", PARAM_INT, doc="Width, in pixels"), Param("h", PARAM_INT, doc="Height, in pixels")], self_first=True,
        doc="Rectangle in screen pixels of a WindowSlot. Clamped to 240×160.",
    ),
    f"{REF_WINDOW_REGION}:set_layer": ApiFunc(
        lua_name=f"{REF_WINDOW_REGION}:set_layer", c_func="window_set_layer",
        params=[Param("bg", PARAM_INT, doc="Background number (0-3)"), Param("on", PARAM_BOOL, doc="true to allow the background in the region, false to hide it there")], self_first=True,
        doc=("Allows or not the background `bg` in the region (a WindowSlot, the "
             "object window or the outside)."),
    ),
    f"{REF_WINDOW_REGION}:get_layer": ApiFunc(
        lua_name=f"{REF_WINDOW_REGION}:get_layer", c_func="window_get_layer",
        params=[Param("bg", PARAM_INT, doc="Background number (0-3)")], ret="int", self_first=True,
        doc="1 if the background `bg` is allowed in the region, 0 otherwise.",
    ),
    f"{REF_WINDOW_REGION}:set_obj": ApiFunc(
        lua_name=f"{REF_WINDOW_REGION}:set_obj", c_func="window_set_obj",
        params=[Param("on", PARAM_BOOL, doc="true to allow sprites in the region")], self_first=True,
        doc="Allows or not the sprites in the region.",
    ),
    f"{REF_WINDOW_REGION}:set_blend": ApiFunc(
        lua_name=f"{REF_WINDOW_REGION}:set_blend", c_func="window_set_blend",
        params=[Param("on", PARAM_BOOL, doc="true to apply blending in the region")], self_first=True,
        doc=("Allows or not blending in the region. Darkening the world EXCEPT a panel"
             " = blending enabled in region 3, off in region 0."),
    ),

    # ── Blend ──────────────────────────────────────────────────────
    # Deux jeux de cibles : le dessus (side 0, ce qui est mélangé) et le
    # dessous (side 1, ce avec quoi : situé derrière selon les priorités).
    # window.set_blend() décide ensuite des RÉGIONS où tout ceci s'applique.
    # ── Palettes au runtime ────────────────────────────────────────
    # Remplacer les seize couleurs d'une banque matérielle. La rotation d'une plage
    # (`palette_bank:rotate`) est revenue avec le pipeline de palettes : elle sert
    # une eau ou des néons dessinés pour tourner. Une lave dessinée puis exportée
    # en planche, elle, a des index différents d'une image à l'autre et reste sur
    # le chemin ordinaire des fonds animés.
    #
    # Deux fonctions et non un paramètre de cible : les deux pools sont
    # PHYSIQUEMENT distincts sur GBA (PAL_BG_RAM / PAL_OBJ_RAM), la scène les
    # sélectionne déjà séparément, et une cible en argument laisserait croire
    # qu'une même banque existe des deux côtés.
    "palette.set_bg": ApiFunc(
        lua_name="palette.set_bg", c_func="palette_set_bg",
        params=[Param("bank", PARAM_INT, doc="Background palette bank (0-15)"), Param("p", PARAM_STR, DOMAIN_PALETTE, doc="Name of a palette of the project")],
        doc="Replaces the colours of the BACKGROUND bank `bank` (0-15). Ex: "
            "palette:set_bg(0, \"Night\")",
    ),
    "palette.set_obj": ApiFunc(
        lua_name="palette.set_obj", c_func="palette_set_obj",
        params=[Param("bank", PARAM_INT, doc="Sprite palette bank (0-15)"), Param("p", PARAM_STR, DOMAIN_PALETTE, doc="Name of a palette of the project")],
        doc="Replaces the colours of the SPRITE bank `bank` (0-15). Ex: "
            "palette:set_obj(1, \"Night\")",
    ),
    # Une banque TENUE par le script : lire et changer ses couleurs une à une, la
    # remplacer, la rendre à son début de scène. Toute écriture passe par la copie
    # des palettes en RAM et arrive à l'écran au VBlank suivant. Une écriture vaut
    # pour TOUT ce qui cite la banque : on vise une banque, pas un asset.
    "palette.bg_bank": ApiFunc(
        lua_name="palette.bg_bank", c_func="palette_bg_bank",
        params=[Param("bank", PARAM_INT, doc="Background palette bank (0-15)")], ret=REF_PALETTE_BANK,
        doc="The BACKGROUND palette bank `bank` (0-15). Everything that cites the bank "
            "sees its changes. Ex: palette:bg_bank(3):set_color(5, palette:rgb(31, 0, 0))",
    ),
    "palette.obj_bank": ApiFunc(
        lua_name="palette.obj_bank", c_func="palette_obj_bank",
        params=[Param("bank", PARAM_INT, doc="Sprite palette bank (0-15)")], ret=REF_PALETTE_BANK,
        doc="The SPRITE palette bank `bank` (0-15). Everything that cites the bank "
            "sees its changes. Ex: palette:obj_bank(1):reset()",
    ),
    "palette.rgb": ApiFunc(
        lua_name="palette.rgb", c_func="palette_rgb",
        params=[Param("r", PARAM_INT, doc="Red, 0-31"), Param("g", PARAM_INT, doc="Green, 0-31"),
                Param("b", PARAM_INT, doc="Blue, 0-31")], ret="int",
        doc="A colour as the GBA shows it: 5 bits per channel, 0-31 each, clamped. "
            "Ex: palette:rgb(31, 16, 0) is orange",
    ),
    f"{REF_PALETTE_BANK}:get_color": ApiFunc(
        lua_name=f"{REF_PALETTE_BANK}:get_color", c_func="palette_bank_get_color",
        params=[Param("index", PARAM_INT, doc="Colour index in the bank (0-15)")], ret="int",
        self_first=True,
        doc="Colour `index` of the bank as written, before any palette effect, as "
            "palette:rgb() builds it.",
    ),
    f"{REF_PALETTE_BANK}:set_color": ApiFunc(
        lua_name=f"{REF_PALETTE_BANK}:set_color", c_func="palette_bank_set_color",
        params=[Param("index", PARAM_INT, doc="Colour index in the bank (1-15)"),
                Param("color", PARAM_INT, doc="A colour from palette:rgb()")],
        self_first=True,
        doc="Changes colour `index` (1-15) of the bank. Index 0 is transparent and is "
            "left alone. Ex: palette:bg_bank(3):set_color(5, palette:rgb(31, 0, 0))",
    ),
    f"{REF_PALETTE_BANK}:replace": ApiFunc(
        lua_name=f"{REF_PALETTE_BANK}:replace", c_func="palette_bank_replace",
        params=[Param("p", PARAM_STR, DOMAIN_PALETTE, doc="Name of a palette of the project")],
        self_first=True,
        doc="Replaces colours 1 to 15 of the bank with those of a palette of the "
            "project. Ex: palette:bg_bank(0):replace(\"Night\")",
    ),
    f"{REF_PALETTE_BANK}:reset": ApiFunc(
        lua_name=f"{REF_PALETTE_BANK}:reset", c_func="palette_bank_reset",
        params=[], self_first=True,
        doc="Gives the bank back the colours it had when the scene started.",
    ),
    # Les effets de palette : un RÉGLAGE posé sur une banque ou sur un pool, qui
    # reste jusqu'à ce qu'on le remette à 0. Ils s'appliquent aux couleurs
    # d'origine au moment du VBlank : `get_color` rend toujours l'origine. Échelle
    # 0-16, celle du fondu matériel (BLDY), pour que la future pile d'effets passe
    # d'un étage à l'autre sans conversion. Les mêmes verbes sur la banque et sur
    # le pool ; l'effet de la banque passe avant celui du pool.
    f"{REF_PALETTE_BANK}:fade": ApiFunc(
        lua_name=f"{REF_PALETTE_BANK}:fade", c_func="palette_bank_fade",
        params=[Param("color", PARAM_INT, doc="A colour from palette:rgb()"), Param("amount", PARAM_INT, doc="Strength, 0 (none) to 16 (full)")],
        self_first=True,
        doc="Fades colours 1-15 of the bank toward `color`, by `amount` (0-16); 0 removes "
            "the fade. Ex: palette:obj_bank(2):fade(palette:rgb(31, 31, 31), 8)",
    ),
    f"{REF_PALETTE_BANK}:grayscale": ApiFunc(
        lua_name=f"{REF_PALETTE_BANK}:grayscale", c_func="palette_bank_grayscale",
        params=[Param("amount", PARAM_INT, doc="Strength, 0 (none) to 16 (full)")], self_first=True,
        doc="Turns colours 1-15 of the bank toward grey, by `amount` (0-16).",
    ),
    f"{REF_PALETTE_BANK}:invert": ApiFunc(
        lua_name=f"{REF_PALETTE_BANK}:invert", c_func="palette_bank_invert",
        params=[Param("amount", PARAM_INT, doc="Strength, 0 (none) to 16 (full)")], self_first=True,
        doc="Turns colours 1-15 of the bank toward their negative, by `amount` (0-16).",
    ),
    f"{REF_PALETTE_BANK}:rotate": ApiFunc(
        lua_name=f"{REF_PALETTE_BANK}:rotate", c_func="palette_bank_rotate",
        params=[Param("first", PARAM_INT, doc="First index of the range (1-15)"),
                Param("count", PARAM_INT, doc="Number of colours in the range"),
                Param("shift", PARAM_INT, doc="Steps of the rotation, negative backwards")],
        self_first=True,
        doc="Shows colours first..first+count-1 shifted by `shift` steps, without changing them. "
            "Raise `shift` over time to make water flow; count 0 stops it. "
            "Ex: palette:bg_bank(2):rotate(1, 4, scene.frame / 8)",
    ),
    "palette.bg_pool": ApiFunc(
        lua_name="palette.bg_pool", c_func="palette_bg_pool",
        params=[], ret=REF_PALETTE_POOL,
        doc="All 16 BACKGROUND banks at once, backdrop included. "
            "Ex: palette:bg_pool():fade(palette:rgb(0, 0, 0), 16)",
    ),
    "palette.obj_pool": ApiFunc(
        lua_name="palette.obj_pool", c_func="palette_obj_pool",
        params=[], ret=REF_PALETTE_POOL,
        doc="All 16 SPRITE banks at once. Ex: palette:obj_pool():grayscale(16)",
    ),
    f"{REF_PALETTE_POOL}:fade": ApiFunc(
        lua_name=f"{REF_PALETTE_POOL}:fade", c_func="palette_pool_fade",
        params=[Param("color", PARAM_INT, doc="A colour from palette:rgb()"), Param("amount", PARAM_INT, doc="Strength, 0 (none) to 16 (full)")],
        self_first=True,
        doc="Fades every colour of the pool toward `color`, by `amount` (0-16), after "
            "the effects of each bank; 0 removes the fade.",
    ),
    f"{REF_PALETTE_POOL}:grayscale": ApiFunc(
        lua_name=f"{REF_PALETTE_POOL}:grayscale", c_func="palette_pool_grayscale",
        params=[Param("amount", PARAM_INT, doc="Strength, 0 (none) to 16 (full)")], self_first=True,
        doc="Turns every colour of the pool toward grey, by `amount` (0-16).",
    ),
    f"{REF_PALETTE_POOL}:invert": ApiFunc(
        lua_name=f"{REF_PALETTE_POOL}:invert", c_func="palette_pool_invert",
        params=[Param("amount", PARAM_INT, doc="Strength, 0 (none) to 16 (full)")], self_first=True,
        doc="Turns every colour of the pool toward its negative, by `amount` (0-16).",
    ),

    # ── Sauvegarde (SRAM) ──────────────────────────────────────────
    # save.write/save.load écrivent ou relisent TOUTES les variables globales
    # MARQUÉES persistantes dans l'éditeur. Aucun nom de variable en argument :
    # ce qui est sauvé est une propriété du projet, pas de l'appel : sinon deux
    # endroits du jeu pourraient sauver deux ensembles différents et la
    # dernière écriture gagnerait en silence. save.read, plus bas, ne relève
    # pas de cette règle : elle ne touche à AUCUNE globale de la partie en
    # cours, donc pas de second ensemble en jeu à confondre avec le premier.
    #
    # L'écriture est toujours explicite : le moment où l'on peut sauver est une
    # règle de game design, pas quelque chose que le moteur décide.
    "save.write": ApiFunc(
        lua_name="save.write", c_func="save_write",
        params=[Param("slot", PARAM_INT)], ret="int",
        doc="Writes the persistent variables into slot `slot` (0 = the first). "
            "Returns 0 if the slot does not exist or existing saves cannot be migrated safely "
            "(not enough SRAM space or temporary memory).",
    ),
    "save.load": ApiFunc(
        lua_name="save.load", c_func="save_read",
        params=[Param("slot", PARAM_INT)], ret="int",
        doc="Reads slot `slot` again and REPLACES ALL the persistent variables of the"
            " current game. Returns 0 if the slot is empty or unreadable: the "
            "variables are then NOT touched. To read a single value without loading "
            "the game, see save.read.",
    ),
    # Une lecture SANS effet de bord : contrairement à save.load, elle ne
    # touche à aucune globale de la partie en cours. C'est ce qui manquait
    # pour peindre un écran de sélection de partie (chapitre, temps de jeu,
    # nom) sans écraser une partie déjà en cours pour aller regarder les
    # autres emplacements. Même nom que `global_read` en C,
    # pour le même sens : rendre une valeur par référence, rien d'autre.
    "save.read": ApiFunc(
        lua_name="save.read", c_func="_save_read",   # résolu par codegen
        params=[Param("slot", PARAM_INT), Param("name", PARAM_STR, DOMAIN_GLOBAL)],
        ret="int",
        doc="Returns the value of the persistent variable `name` in slot `slot`, "
            "WITHOUT touching the current game. Returns its default if the slot is "
            "empty, unreadable, or if the file does not contain this variable (game "
            "newer than the save). `name` must be a variable ticked \"persist\". Ex: "
            "save:read(0, \"chapter\")",
    ),
    "save.exists": ApiFunc(
        lua_name="save.exists", c_func="save_exists",
        params=[Param("slot", PARAM_INT)], ret="int",
        doc="True if slot `slot` holds a readable save. Enough to grey out a "
            "\"Continue\" entry.",
    ),
    "save.erase": ApiFunc(
        lua_name="save.erase", c_func="save_erase",
        params=[Param("slot", PARAM_INT)], ret="int",
        doc="Empties slot `slot`: save.exists then answers false for it. "
            "Returns 0 if the slot does not exist or existing saves cannot be migrated safely.",
    ),

    # blend.mode (int 0-3) : cf. RUNTIME_PROPS : l'état du mélange est une
    # propriété. set_layer/set_obj/set_alpha/set_fade restent des actions.
    "blend.set_layer": ApiFunc(
        lua_name="blend.set_layer", c_func="blend_set_layer",
        params=[Param("side", PARAM_STR, DOMAIN_BLEND_SIDE), Param("bg", PARAM_INT), Param("on", PARAM_BOOL)],
        doc=("Takes (or not) the background layer `bg` as a blending target, on the "
             "\"top\" side (the source) or the \"bottom\" side (what it blends onto)."),
    ),
    "blend.set_obj": ApiFunc(
        lua_name="blend.set_obj", c_func="blend_set_obj",
        params=[Param("side", PARAM_STR, DOMAIN_BLEND_SIDE), Param("on", PARAM_BOOL)],
        doc=("Takes (or not) the sprites as a blending target, on the \"top\" or "
             "\"bottom\" side."),
    ),
    "blend.set_backdrop": ApiFunc(
        lua_name="blend.set_backdrop", c_func="blend_set_backdrop",
        params=[Param("side", PARAM_STR, DOMAIN_BLEND_SIDE), Param("on", PARAM_BOOL)],
        doc=("Takes (or not) the scene's background colour as a target. Often the "
             "missing bottom when nothing is drawn behind."),
    ),
    "blend.set_alpha": ApiFunc(
        lua_name="blend.set_alpha", c_func="blend_set_alpha",
        params=[Param("eva", PARAM_INT), Param("evb", PARAM_INT)],
        doc=("Mix of mode 1, in sixteenths (0-16): eva for the top, evb for the "
             "bottom. Ex: blend:set_alpha(8, 8) = half and half."),
    ),
    "blend.set_fade": ApiFunc(
        lua_name="blend.set_fade", c_func="blend_set_fade",
        params=[Param("evy", PARAM_INT)],
        doc=("Intensity of modes 2 and 3, in sixteenths (0 = nothing, 16 = full white "
             "or black). A fade = incrementing evy frame after frame."),
    ),

}

# ─── Propriétés (RUNTIME_PROPS) ────────────────────────────────────
# L'autre versant de l'API : ce qui est un ÉTAT d'objet se lit/s'écrit par accès
# pointé (`self.position`, `camera.bound`) au lieu d'un appel get/set. La
# frontière est celle de la grammaire :
#   - position, vélocité d'un actor, rotation et échelle de son sprite → self.*
#   - position et zone scrollable de la caméra → camera.*
#   - taille du monde de la scène → scene.size (lecture seule, .w/.h)
# Les propriétés d'actor s'accèdent sur n'importe quel Actor* nommé (self,
# other, ou une variable d'actor) : c'est `expr_types.resolve_prop` qui le gère.
#
# Une propriété composite (PARAM_VEC2 / PARAM_RECT) est une valeur IMMUABLE :
# `self.position.x` se lit, `self.position = vec2(x, y)` s'écrit, mais
# `self.position.x = 5` est refusé par le checker.

RUNTIME_PROPS: dict[str, ApiProp] = {

    # ── Actor : transform ──────────────────────────────────────────
    "actor.position": ApiProp(
        lua_name="actor.position", c_getter="actor_get_position",
        c_setter="actor_set_position", ptype=PARAM_VEC2, self_first=True,
        doc="World position of the actor (a vec2, .x/.y), in whole PIXELS, always, "
            "even on an actor that accumulates sub-pixel via body:apply_velocity(). "
            "self.position = vec2(x, y) teleports it instantly and clears the "
            "accumulated sub-pixel.",
    ),
    # ── Actor : transform du sprite ───────────────────────────────
    # Un acteur n'a ni rotation ni échelle (retirées le 2026-11-08) : sur GBA, c'est un sprite affine qui tourne ou
    # change d'échelle. Le sprite n'a pas de position monde : son offset se compte depuis la position de l'acteur.
    # Ne s'affichent que si le SpriteComponent a "Affine transform" coché : sans matrice, rien n'atteint l'écran.
    "actor.sprite_rotation": ApiProp(
        lua_name="actor.sprite_rotation", c_getter="actor_get_sprite_rotation",
        c_setter="actor_set_sprite_rotation", ptype=PARAM_INT, self_first=True,
        doc="Rotation of the sprite in degrees (0-359), around its pivot. Only displayed if"
            " this sprite has \"Affine transform\" ticked.",
    ),
    "actor.sprite_scale": ApiProp(
        lua_name="actor.sprite_scale", c_getter="actor_get_sprite_scale",
        c_setter="actor_set_sprite_scale", ptype=PARAM_VEC2, self_first=True,
        doc="Scale of the sprite in percent (100 = normal), a vec2 (.x, .y), around its pivot. "
            "Only displayed if this sprite has \"Affine transform\" ticked.",
    ),
    "actor.sprite_offset": ApiProp(
        lua_name="actor.sprite_offset", c_getter="actor_get_sprite_offset",
        c_setter="actor_set_sprite_offset", ptype=PARAM_VEC2, self_first=True,
        doc="Offset of the sprite from its actor's position, in pixels. The"
            " sprite has no world position: the world position is self.position. "
            "Only applies if this sprite has \"Affine transform\" ticked.",
    ),

    "actor.sprite_pivot": ApiProp(
        lua_name="actor.sprite_pivot", c_getter="actor_get_sprite_pivot",
        c_setter="actor_set_sprite_pivot", ptype=PARAM_VEC2, self_first=True,
        doc="Pivot point of the sprite, in pixels from the CENTER of its frame "
            "((0, 0) = the center). Rotation, scale and flip happen around it, and "
            "it stays fixed on screen while the rest of the sprite turns. Unlike "
            "sprite_offset, it does not move the sprite. Only applies if this sprite "
            "has \"Affine transform\" ticked.",
    ),

    # ── Actor : physique ───────────────────────────────────────────
    # unité Q8 (256 = 1 px), pas des pixels : la
    # rupture assumée qui rend le sous-pixel utilisable sans un second nom
    # 128 = un demi-pixel/frame,
    # 256 = un pixel/frame, 384 = un pixel et demi/frame. self.position, elle,
    # reste en pixels (décision verrouillée, inchangée).
    f"{REF_PHYSICS_BODY}.velocity": ApiProp(
        lua_name="physics_body.velocity", c_getter="actor_get_velocity",
        c_setter="actor_set_velocity", ptype=PARAM_VEC2, self_first=True,
        doc="Velocity of this body (a vec2, .x/.y), in Q8: 256 = 1 pixel/frame, 128 ="
            " half a pixel/frame. Kinematic and Rigid bodies apply it automatically; a Character "
            "uses body:apply_velocity() to keep sub-pixel movement.",
    ),
    f"{REF_PHYSICS_BODY}.grounded": ApiProp(
        lua_name="physics_body.grounded", c_getter="actor_on_ground", ptype=PARAM_BOOL,
        self_first=True, read_only=True,
        doc="True if this body was resting on the collision map, a StaticBody, a KinematicBody, or a "
            "RigidBody at the end of the previous frame, on the side gravity pulls it towards "
            "(below under the usual downward gravity, to the right under a rightward one). A scene with "
            "no gravity keeps the bottom as the supporting side. Read-only.",
    ),
    f"{REF_PHYSICS_BODY}.floor": ApiProp(
        lua_name="physics_body.floor", c_getter="actor_get_floor", ptype=PARAM_INT,
        self_first=True, read_only=True, ref=REF_ACTOR,
        doc="Actor currently acting as the floor for this CharacterBody, or nil when grounded on the "
            "collision map or in the air. Read-only.",
    ),

    # Compatibilité de transition pour les scripts existants.
    "actor.velocity": ApiProp(
        lua_name="actor.velocity", c_getter="actor_get_velocity",
        c_setter="actor_set_velocity", ptype=PARAM_VEC2, self_first=True,
        doc="Legacy shortcut for `self:physics_body().velocity`.", legacy=True,
    ),

    # ── Actor : état général ───────────────────────────────────────
    # `visible` et `active` se LISENT ici ; ils s'écrivent par les verbes
    # `:show()` / `:hide()` / `:activate()` / `:deactivate()` : une seule porte
    # d'écriture.
    "actor.visible": ApiProp(
        lua_name="actor.visible", c_getter="actor_get_visible",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="Is the sprite displayed? Read-only: self:show() / self:hide() write it.",
    ),
    "actor.active": ApiProp(
        lua_name="actor.active", c_getter="actor_get_active",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="Is the actor active (update, collisions and rendering running)? "
            "Read-only: self:activate() / self:deactivate() write it.",
    ),
    # Se compare par le NOM de l'acteur ou du prefab : sans quoi la propriété
    # rendait un entier opaque qu'aucune écriture Lua ne permettait de nommer :
    # « utile pour identifier other », disait sa doc, sans dire comment.
    "actor.name": ApiProp(
        lua_name="actor.name", c_getter="actor_get_name", ptype=PARAM_INT,
        self_first=True, read_only=True, domain=DOMAIN_ACTOR_NAME,
        doc="Name of this actor (read-only): the name of its scene actor or of "
            "its prefab. It is what lets you recognise who you touch. Ex: if "
            "other.name == \"Ball\" then self:destroy() end. Not to be confused "
            "with `tag`, which belongs to collision shapes.",
    ),

    # ── Actor : navigation dans un acteur à parties ─────────────────
    # Une RELATION lue sans argument : un état, donc une propriété (cf. `ApiProp`). Elle rend un autre acteur de la même
    # instance, ou nil : le résultat se teste (`if p then`) comme celui d'un `actor:get`, et s'enchaîne (`other.parent.position`).
    "actor.parent": ApiProp(
        lua_name="actor.parent", c_getter="actor_parent", ptype=PARAM_INT,
        self_first=True, read_only=True, ref=REF_ACTOR,
        doc="The part this actor hangs from (read-only): the root of its prefab, or another part. nil for "
            "a root and for a destroyed actor (destroying a parent destroys its children). For an actor placed in "
            "the scene it is its scene parent. Ex: local boss = other.parent; if boss then boss:hide() end",
    ),
    "actor.root": ApiProp(
        lua_name="actor.root", c_getter="actor_root", ptype=PARAM_INT,
        self_first=True, read_only=True, ref=REF_ACTOR,
        doc="The root of the instance this actor belongs to (read-only): the actor itself for a root. nil for a "
            "destroyed actor. On a part touched in a collision it gives the whole instance. "
            "Ex: local boss = other.root; if boss then boss:hide() end",
    ),

    # ── Actor : animation ──────────────────────────────────────────
    # Lecture seule, comparable par son nom : symétrique de self:play_anim qui
    # l'écrit par son nom. Pas de self.anim = "Walk" : changer d'état est un
    # GESTE (il remet frame/timer à zéro), pas une propriété qu'on assigne.
    "actor.anim": ApiProp(
        lua_name="actor.anim", c_getter="actor_get_anim", ptype=PARAM_INT,
        self_first=True, read_only=True, domain=DOMAIN_ANIM,
        doc="Current animation state (read-only), comparable by its name. Ex: if "
            "self.anim == \"Walk\" then ... end. To change it, self:play_anim(name).",
    ),
    "actor.active_sprite": ApiProp(
        lua_name="actor.active_sprite", c_getter="actor_get_appearance", ptype=PARAM_INT,
        self_first=True, read_only=True, domain=DOMAIN_SPRITE_ID,
        doc="Id of the active sprite component (read-only), comparable by its name. "
            "Ex: if self.active_sprite == \"hurt\" then ... end. To change it, "
            "self:activate_sprite(id).",
    ),
    "actor.anim_speed": ApiProp(
        lua_name="actor.anim_speed", c_getter="actor_get_anim_speed",
        c_setter="actor_set_anim_speed", ptype=PARAM_INT, self_first=True,
        doc="Overrides the speed (GBA ticks between two frames) of the current "
            "animation. -1 = the speed set for this state in the Sprite Editor, which "
            "remains the source of truth (the default). 0 = freeze the animation on "
            "the current frame. A positive value is an explicit tick count. Does not "
            "reset to -1 by itself: a temporary effect (slow motion, freeze) is closed "
            "explicitly by the script that opened it.",
    ),
    "actor.anim_length": ApiProp(
        lua_name="actor.anim_length", c_getter="actor_get_anim_length",
        ptype=PARAM_INT, self_first=True, read_only=True,
        doc="Number of frames of the currently played direction of the current "
            "animation state. Read-only.",
    ),
    "actor.anim_loop": ApiProp(
        lua_name="actor.anim_loop", c_getter="actor_get_anim_loop",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="True if the current animation state loops (\"Loop\" setting of the Sprite "
            "Editor for this state). Read-only.",
    ),
    "actor.anim_finished": ApiProp(
        lua_name="actor.anim_finished", c_getter="actor_get_anim_finished",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="True if the current animation state does NOT loop and has reached its "
            "last frame (self.anim_length). Stays true until the state changes "
            "(self:play_anim), just as body.grounded stays true until the actor "
            "leaves the ground. Always false for a looping state. Read-only.",
    ),
    "actor.frame_w": ApiProp(
        lua_name="actor.frame_w", c_getter="actor_get_frame_w",
        ptype=PARAM_INT, self_first=True, read_only=True,
        doc="Width of a sprite frame, in pixels (Sprite Editor setting). Read-only: "
            "the frame size is fixed at build.",
    ),
    "actor.frame_h": ApiProp(
        lua_name="actor.frame_h", c_getter="actor_get_frame_h",
        ptype=PARAM_INT, self_first=True, read_only=True,
        doc="Height of a sprite frame, in pixels (Sprite Editor setting). Read-only:"
            " the frame size is fixed at build.",
    ),
    "actor.frame": ApiProp(
        lua_name="actor.frame", c_getter="actor_get_frame",
        c_setter="actor_set_frame", ptype=PARAM_INT, self_first=True,
        doc=("Current frame of the animation. self.frame = 0 puts it back at the "
             "start."),
    ),
    "actor.flip_h": ApiProp(
        lua_name="actor.flip_h", c_getter="actor_get_flip_h",
        c_setter="actor_set_flip_h", ptype=PARAM_BOOL, self_first=True,
        doc="Sprite flipped horizontally (true) or normal (false). self.flip_h = "
            "self.direction.x < 0 follows the gaze.",
    ),
    "actor.flip_v": ApiProp(
        lua_name="actor.flip_v", c_getter="actor_get_flip_v",
        c_setter="actor_set_flip_v", ptype=PARAM_BOOL, self_first=True,
        doc="Sprite flipped vertically (true) or normal (false).",
    ),
    "actor.pal": ApiProp(
        lua_name="actor.pal", c_getter="actor_get_pal",
        c_setter="actor_set_pal", ptype=PARAM_INT, self_first=True,
        doc="Current OAM palette bank (0-15). Damage flash, invincibility…",
    ),
    "actor.obj_mode": ApiProp(
        lua_name="actor.obj_mode", c_getter="actor_get_obj_mode",
        c_setter="actor_set_obj_mode", ptype=PARAM_INT, self_first=True,
        domain=DOMAIN_OBJ_MODE,
        doc="OAM mode, by its name: \"normal\", \"blend\" (semi-transparent, reserved for"
            " blending) or \"window\" (mask: cuts the object window). Ex: self.obj_mode"
            " = \"window\"",
    ),
    "actor.priority": ApiProp(
        lua_name="actor.priority", c_getter="actor_get_priority",
        c_setter="actor_set_priority", ptype=PARAM_INT, self_first=True,
        doc="Display order against the BG layers (0-3): 0 = in front of all "
            "backgrounds, 3 = behind all. Same OAM register as "
            "self.pal/self.obj_mode.",
    ),

    # ── Actor : direction ──────────────────────────────────────────
    # UN état, deux écritures : et c'est la même propriété. Le vecteur sert au
    # CALCUL (`self.direction.x < 0` suit le regard), le nom de boussole sert à
    # POSER une direction sans avoir à se rappeler quel axe monte. Les deux
    # atteignent `dir_x`/`dir_y` ; seule la porte C diffère (cf. ApiProp).
    "actor.direction": ApiProp(
        lua_name="actor.direction", c_getter="actor_get_direction",
        c_setter="actor_set_direction", ptype=PARAM_VEC2, self_first=True,
        domain=DOMAIN_DIRECTION,
        c_getter_named="actor_get_dir", c_setter_named="actor_set_dir",
        doc="Discrete animation direction. Read as a vec2 whose components are each "
            "-1, 0 or 1 (.x = left/right, .y = up/down), and written both ways: "
            "self.direction = vec2(1, -1) or self.direction = \"north_east\". Also "
            "compared by its name: if self.direction == \"west\". Write the WHOLE "
            "vector, never self.direction.x alone.",
    ),
    "actor.facing": ApiProp(
        lua_name="actor.facing", c_getter="actor_get_facing",
        c_setter="actor_set_facing", ptype=PARAM_VEC2, self_first=True,
        domain=DOMAIN_DIRECTION,
        c_getter_named="actor_get_facing_named", c_setter_named="actor_set_facing_named",
        doc="Where the actor LOOKS: the last non-zero direction, kept when it stops "
            "(self.direction, the trajectory, falls back to 0). Same two writings as "
            "self.direction: self.facing = vec2(0, -1) or self.facing = \"north\". "
            "Followed automatically while self.facing_auto is true. Write the WHOLE vector.",
    ),
    "actor.facing_auto": ApiProp(
        lua_name="actor.facing_auto", c_getter="actor_get_facing_auto",
        c_setter="actor_set_facing_auto", ptype=PARAM_BOOL, self_first=True,
        doc="Follows (true) or not (false) the last non-zero direction in self.facing. "
            "When false, self.facing is whatever the script makes of it. self.direction "
            "is always computed from the velocity.",
    ),

    # ── Actor : collision ──────────────────────────────────────────
    "actor.grounded": ApiProp(
        lua_name="actor.grounded", c_getter="actor_on_ground", ptype=PARAM_BOOL,
        self_first=True, read_only=True,
        doc="Legacy shortcut for `self:physics_body().grounded`.", legacy=True,
    ),
    "actor.box_count": ApiProp(
        lua_name="actor.box_count", c_getter="actor_get_box_count", ptype=PARAM_INT,
        self_first=True, read_only=True,
        doc="Number of collision shapes of this actor, active or not (fixed at build, "
            "read-only). The boxes themselves are requested by their component id: "
            "self:collision_shape(\"Hitbox\").",
    ),

    # ── La boîte de collision (référence `collision_shape`) ──────────
    # Clés `collision_shape.<champ>` : le récepteur est une VARIABLE qui tient la
    # référence (`hb.solid`), pas un module. `expr_types.resolve_prop` les
    # résout d'après le type que porte le `local`.
    "collision_shape.tag": ApiProp(
        lua_name="collision_shape.tag", c_getter="collision_shape_get_tag",
        ptype=PARAM_INT, self_first=True, read_only=True, domain=DOMAIN_BOX_TAG,
        doc="The tag of this box: the key that designated it. Read-only; used to "
            "compare: hb.tag == \"hitbox\".",
    ),
    "collision_shape.active": ApiProp(
        lua_name="collision_shape.active", c_getter="collision_shape_get_active",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="Is the box in play? When inactive, it collides with neither the map nor "
            "the other boxes. Read-only: hb:activate() / hb:deactivate() write it. It"
            " is the \"Active\" box of the inspector, which only sets the starting "
            "state.",
    ),
    # ── Une Area (référence `area`) ───────────────────────────────────
    # Reçue par les événements `on_area_*` : le récepteur est la VARIABLE `area` (cf. `collision_shape.*`).
    "area.tag": ApiProp(
        lua_name="area.tag", c_getter="area_get_tag",
        ptype=PARAM_INT, self_first=True, read_only=True, domain=DOMAIN_BOX_TAG,
        doc="The tag of the shape of this Area: the key the collision matrix reads. Read-only; used to "
            "compare: area.tag == \"door\".",
    ),
    "area.active": ApiProp(
        lua_name="area.active", c_getter="area_get_active",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="Is the Area in play? An inactive Area touches nobody: an `on_area_exit` is sent to the actors it was "
            "touching, and it never overlaps anything. Read-only: area:activate() / area:deactivate() write it. It is "
            "the \"Active on start\" box of the inspector, which only sets the starting state.",
    ),
    # Se compare par le NOM, comme `actor.name` : la propriété rend la référence elle-même, que la constante
    # `AREA_<SCÈNE>_<NOM>` désigne.
    "area.name": ApiProp(
        lua_name="area.name", c_getter="area_get_name", ptype=PARAM_INT,
        self_first=True, read_only=True, domain=DOMAIN_AREA_NAME,
        doc="Name of this Area (read-only), as set in the scene. It is what lets you recognise which Area you "
            "touch. Ex: if area.name == \"Door\" then ... end",
    ),
    "area.position": ApiProp(
        lua_name="area.position", c_getter="area_get_position", c_setter="area_set_position",
        ptype=PARAM_VEC2, self_first=True,
        doc="World position of this Area, in pixels (the origin its shape is measured from). Written as a whole: "
            "area.position = vec2(x, y). Moving an Area is immediate: the next contact test uses the new place. An Area "
            "with a parent (area.parent) cannot be moved by a script: it is placed from its parent every frame.",
    ),
    "area.parent": ApiProp(
        lua_name="area.parent", c_getter="area_get_parent", ptype=PARAM_INT,
        self_first=True, read_only=True, ref=REF_ACTOR,
        doc="The actor this Area follows (read-only), set in the scene. nil without a parent, or when the parent was "
            "destroyed. An Area with a parent is placed from it every frame: writing area.position has no effect, and "
            "while the parent is inactive or destroyed the Area touches nobody. Ex: local boss = area.parent",
    ),
    "area.size": ApiProp(
        lua_name="area.size", c_getter="area_get_size", c_setter="area_set_size", ptype=PARAM_VEC2, self_first=True,
        doc="Width and height of the shape of this Area, in pixels (0 to 255, clamped). A zone that grows: "
            "door.size = vec2(32 + t, 32). It reads zero for an Area without a shape, which a write does not give one.",
    ),
    "area.bounds": ApiProp(
        lua_name="area.bounds", c_getter="area_get_bounds", ptype=PARAM_RECT,
        self_first=True, read_only=True,
        doc="The world rectangle of the shape of this Area, in pixels (position plus the offset of the shape). "
            "Read-only; empty when the Area has no shape.",
    ),
    # ── Une IMAGE ────────────────────────────────────────────────
    # L'état se pose par son NOM dans le sprite de CETTE image (`IMGST_{image}_{état}`) :
    # deux images de sprites différents citent légitimement des états différents. Le
    # checker et le codegen lisent donc l'image sur le RÉCEPTEUR : un littéral
    # `interface:get("Cœur")` ou un `local` qui en tient un.
    f"{REF_IMAGE}.state": ApiProp(
        lua_name=f"{REF_IMAGE}.state", c_getter="ui_image_state",
        c_setter="ui_image_set_state", ptype=PARAM_INT, self_first=True,
        domain=DOMAIN_IMAGE_STATE,
        doc="The displayed state, by its name in the image's sprite: heart.state = "
            "\"empty\", if heart.state == \"empty\". The image must be known at build.",
    ),
    f"{REF_IMAGE}.offset": ApiProp(
        lua_name=f"{REF_IMAGE}.offset", c_getter="ui_image_offset",
        c_setter="ui_image_set_offset", ptype=PARAM_VEC2, self_first=True,
        doc="The offset of the image, in pixels, RELATIVE to the position set in the "
            "canvas: (0, 0) brings it back. On a BG target the origin snaps to the 8"
            " px grid; for a pixel-level move, the anchoring of the root container "
            "must give the OBJ target. Ex: cursor.offset = vec2(0, 16 * menu.index)",
    ),
    # ── Une ZONE DE TEXTE ────────────────────────────────────────
    f"{REF_TEXT_BOX}.reading": ApiProp(
        lua_name=f"{REF_TEXT_BOX}.reading", c_getter="text_reading",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="True while the text is being written in this zone (typewriter). "
            "Read-only. Ex: if not box.reading then scene.goto(\"NEXT\") end",
    ),
    # ── Un FOND (layer) ──────────────────────────────────────────
    # `visible` se lit ici ; `:show()` / `:hide()` l'écrivent.
    f"{REF_LAYER}.visible": ApiProp(
        lua_name=f"{REF_LAYER}.visible", c_getter="layer_is_visible",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="Is the background displayed? Read-only: :show() / :hide() write it.",
    ),
    f"{REF_LAYER}.priority": ApiProp(
        lua_name=f"{REF_LAYER}.priority", c_getter="layer_get_priority",
        c_setter="layer_set_priority", ptype=PARAM_INT, self_first=True,
        doc="Display order of the background (0 = in front, 3 = behind), sprites "
            "included. Ex: layer:get(1).priority = 0",
    ),
    # Le moteur tient le décalage en deux entiers ; `Vec2` n'existe que côté scripts : la
    # conversion vit dans la façade `runtime_api_inline.h`.
    f"{REF_LAYER}.scroll": ApiProp(
        lua_name=f"{REF_LAYER}.scroll", c_getter="layer_get_scroll",
        c_setter="layer_set_scroll_to", ptype=PARAM_VEC2, self_first=True,
        doc="The background's OWN offset, in pixels, added to the camera scroll (a "
            "vec2). Ex: layer:get(0).scroll = vec2(0, 8)",
    ),
    f"{REF_LAYER}.scroll_speed": ApiProp(
        lua_name=f"{REF_LAYER}.scroll_speed", c_getter="layer_get_scroll_speed",
        c_setter="layer_set_scroll_speed", ptype=PARAM_INT, self_first=True,
        doc="Parallax speed of the background, as a percentage of the camera's (100 ="
            " the background follows the camera, 50 = it scrolls twice as slowly, 0 ="
            " it stays fixed). The \"Scroll speed\" setting of the inspector only sets "
            "the starting value. Ex: layer:get(1).scroll_speed = 50",
    ),
    f"{REF_LAYER}.pal_bank": ApiProp(
        lua_name=f"{REF_LAYER}.pal_bank", c_getter="layer_get_pal_bank",
        ptype=PARAM_INT, self_first=True, read_only=True,
        doc="BASE palette bank of the background (0-15): the one its map cites, "
            "including when the inspector leaves \"own palette\" (the build then placed"
            " it). Read-only: the bank is engraved in each cell of the map. Used to "
            "recolour the background: palette:set_bg(layer:get(1).pal_bank, \"Night\")."
            " A background whose tiles are painted with different banks returns its "
            "base bank, not all those in use. A background with several sub-palettes "
            "returns the bank of the first one: the others are not always the next banks.",
    ),
    f"{REF_LAYER}.map": ApiProp(
        lua_name=f"{REF_LAYER}.map", c_getter="layer_get_map",
        c_setter="layer_set_map", ptype=PARAM_INT, self_first=True,
        doc="Advanced: the screenblock (0-31) displayed by the background. Writing "
            "switches at once to a prepared map, without tearing.",
    ),
    # ── Une REGION de window ─────────────────────────────────────
    f"{REF_WINDOW_REGION}.visible": ApiProp(
        lua_name=f"{REF_WINDOW_REGION}.visible", c_getter="window_is_visible",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="Is the window active? Read-only: :show() / :hide() write it.",
    ),
    f"{REF_UI_ELEMENT}.visible": ApiProp(
        lua_name=f"{REF_UI_ELEMENT}.visible", c_getter="ui_element_is_visible",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="Is the element displayed? Takes its parents into account: a child of a "
            "hidden container is not. Read-only: :show() / :hide() write it.",
    ),
    "collision_shape.is_grounded": ApiProp(
        lua_name="collision_shape.is_grounded", c_getter="collision_shape_get_grounded",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="Was this box resting on the ground at the end of the previous frame "
            "(slopes included)? Always false for a non-solid box: the collision map "
            "ignores it. `body.grounded` is the OR over all the boxes of the actor. "
            "Read-only."),
    "collision_shape.solid": ApiProp(
        lua_name="collision_shape.solid", c_getter="collision_shape_get_solid",
        c_setter="collision_shape_set_solid", ptype=PARAM_BOOL, self_first=True,
        doc="Stopped by the collision map (true) or a simple trigger (false). Ex: "
            "Set hb.solid = false to pass through walls. This affects the collision map only; "
            "Block or Sensor controls actor-to-actor response.",
    ),
    "collision_shape.offset": ApiProp(
        lua_name="collision_shape.offset", c_getter="collision_shape_get_offset",
        c_setter="collision_shape_set_offset", ptype=PARAM_VEC2, self_first=True,
        doc="Offset of the box relative to the sprite's pivot, in pixels (−128 to "
            "127, clamped). Immutable value: hb.offset = vec2(8, -4).",
    ),
    "collision_shape.size": ApiProp(
        lua_name="collision_shape.size", c_getter="collision_shape_get_size",
        c_setter="collision_shape_set_size", ptype=PARAM_VEC2, self_first=True,
        doc="Width and height of the box, in pixels (0 to 255, clamped). A hitbox "
            "that grows: hb.size = vec2(12 + t, 8).",
    ),
    "collision_shape.bounds": ApiProp(
        lua_name="collision_shape.bounds", c_getter="collision_shape_get_bounds",
        ptype=PARAM_RECT, self_first=True, read_only=True,
        doc="The rectangle of the box in WORLD coordinates (actor position + offset +"
            " size), in pixels. Read-only: it is what detection compares, and what is"
            " queried by collision:tile_at using its x and y components.",
    ),

    # ── Actor : réglages d'inspecteur fixés au build (lecture seule) ─
    # Ce que l'inspecteur règle mais que le runtime ne SAIT pas changer : le C
    # émis diffère selon la valeur, ou elle réserve du matériel. Ils se lisent
    # pour qu'un script s'adapte, sans dupliquer la valeur dans une variable.
    "actor.screen_space": ApiProp(
        lua_name="actor.screen_space", c_getter="actor_get_screen_space",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="True if the position of this actor is in SCREEN pixels (interface as a "
            "sprite: the camera does not move it) rather than world pixels. Read-only"
            ": set in the editor (\"Screen space\" box).",
    ),
    "actor.affine": ApiProp(
        lua_name="actor.affine", c_getter="actor_get_affine",
        ptype=PARAM_BOOL, self_first=True, read_only=True,
        doc="True if this actor's sprite has an affine matrix slot (\"Affine "
            "transform\" box of the SpriteComponent), hence if its sprite rotation and scale"
            " are SEEN. Read-only: the slot is reserved at build.",
    ),

    # ── Caméra ─────────────────────────────────────────────────────
    "camera.position": ApiProp(
        lua_name="camera.position", c_getter="camera_get_position",
        c_setter="camera_set_position", ptype=PARAM_VEC2,
        doc="Current position of the camera (a vec2, .x/.y). camera.position = "
            "vec2(x, y) places it exactly.",
    ),
    "camera.margin": ApiProp(
        lua_name="camera.margin", c_getter="camera_get_margin",
        c_setter="camera_set_margin", ptype=PARAM_VEC2,
        doc="Dead zone of the active camera's follow, in pixels (a vec2: .x = "
            "horizontal, .y = vertical): the target can move this far from the screen"
            " edge before the camera moves. 0 = permanent re-centring. The \"Margin\" "
            "setting of the inspector only sets the value at activation. Ex: "
            "camera.margin = vec2(60, 30)",
    ),
    "camera.frame": ApiProp(
        lua_name="camera.frame", c_getter="camera_get_frame",
        c_setter="camera_set_frame", ptype=PARAM_VEC2,
        doc="Size of the on-screen rendering, in pixels (a vec2: .x = width, .y = "
            "height; 240×160 = full screen). When smaller, the camera only renders "
            "within this frame, anchored at the top left. Clamped to the screen. Ex: "
            "camera.frame = vec2(240, 120)",
    ),
    "camera.name": ApiProp(
        lua_name="camera.name", c_getter="camera_get_active", ptype=PARAM_INT,
        read_only=True, domain=DOMAIN_CAMERA,
        doc="Name of the active camera (read-only), comparable by its name. Ex: if "
            "camera.name == \"Boss\" then ... end. To change it, camera:switch(name).",
    ),
    "camera.bound": ApiProp(
        lua_name="camera.bound", c_getter="camera_get_bounds",
        c_setter="camera_set_bounds", ptype=PARAM_RECT,
        doc="Scrollable area of the world, a rect (.x/.y = origin, .w/.h = size in "
            "px; 0 = unlimited axis). camera.bound = rect(x, y, w, h) unlocks an area"
            " at runtime.",
    ),

    # ── Blend ──────────────────────────────────────────────────────
    "blend.mode": ApiProp(
        lua_name="blend.mode", c_getter="blend_get_mode",
        c_setter="blend_set_mode", ptype=PARAM_INT,
        domain=DOMAIN_BLEND_MODE,
        doc="Current blending mode, by its name: \"none\", \"alpha\" (top×EVA + "
            "bottom×EVB), \"brighten\" (toward white) or \"darken\" (toward black). Ex: "
            "blend.mode = \"alpha\"",
    ),

    # ── Scène ──────────────────────────────────────────────────────
    "scene.frame": ApiProp(
        lua_name="scene.frame", c_getter="scene_frame",
        ptype=PARAM_INT, read_only=True,
        doc="Global frame counter since the start of the scene. Read-only, useful "
            "for timers without a local variable.",
    ),
    "scene.scroll_h": ApiProp(
        lua_name="scene.scroll_h", c_getter="", ptype=PARAM_BOOL, read_only=True,
        getter_expr="g_scene_scroll_h",
        doc="Does the scene scroll horizontally (\"Scroll H\" box of the scene "
            "inspector)? Read-only: camera follow made it a build choice.",
    ),
    "scene.scroll_v": ApiProp(
        lua_name="scene.scroll_v", c_getter="", ptype=PARAM_BOOL, read_only=True,
        getter_expr="g_scene_scroll_v",
        doc="Does the scene scroll vertically (\"Scroll V\" box of the scene "
            "inspector)? Read-only: camera follow made it a build choice.",
    ),
    "scene.collision_layer": ApiProp(
        lua_name="scene.collision_layer", c_getter="", ptype=PARAM_INT, read_only=True,
        getter_expr="g_scene_collision_layer",
        doc="Number of the background (0-3) that carries the scene's collision map: "
            "the \"collision layer\" radio button of the inspector. Read-only: the map "
            "is chosen at build. Ex: layer:get(scene.collision_layer):hide()",
    ),
    "scene.gravity": ApiProp(
        lua_name="scene.gravity", c_getter="scene_get_gravity", c_setter="scene_set_gravity", ptype=PARAM_VEC2,
        doc="Gravity of the scene (a vec2, .x/.y), in Q8: 256 = 1 pixel/frame². It starts at the scene's own gravity "
            "(the project default or the scene override). Writing it changes the gravity of every RigidBody (scaled "
            "by its gravity_scale) and the side a body rests on: grounded, floor and the carrying of a "
            "KinematicBody follow the dominant axis (the bottom when the gravity is zero). A one-way face set to "
            "`gravity` keeps the direction it had when the scene started. A CharacterBody and a KinematicBody follow it "
            "automatically unless their Use scene gravity option is off; then read it here to apply it. Ex: scene.gravity = vec2(0, 0 - 64)",
    ),
    "scene.size": ApiProp(
        lua_name="scene.size", c_getter="", ptype=PARAM_RECT, read_only=True,
        getter_expr="(Rect){0, 0, g_scene_w, g_scene_h}",
        doc="Size of the scene's world (a rect: .x/.y = 0, .w/.h = canvas in px). "
            "Read-only.",
    ),
}


# ─── API retirée ──────────────────────────────────────────────────
# Le checker laisse passer un appel inconnu : ce peut être un helper défini
# par l'utilisateur. Une fonction RETIRÉE mériterait, elle, un message de
# migration plutôt qu'un simple « inconnu ».
#
# {clé retirée: message de migration}. VIDE avant la 1.0 : tant que l'API
# bouge encore, une suppression est un RETRAIT SEC : l'ancien nom devient
# « inconnu », sans guide. Le guidage de migration redevient
# un engagement le jour où la 1.0 fige l'API : c'est là qu'une entrée par
# suppression retrouvera son sens, sur une surface qu'on promet stable.

REMOVED_API: dict[str, str] = {}

# Les propriétés d'acteur retirées, par nom de champ, avec ce qui les remplace. Sans ce message, un `self.rotation`
# deviendrait une variable du script et compilerait sans rien faire (un champ inconnu de `self` est un état de script).
REMOVED_ACTOR_PROPS: dict[str, str] = {
    "rotation": "an actor no longer has a rotation: turn its sprite with `self.sprite_rotation` "
                "(the sprite needs \"Affine transform\" ticked).",
    "scale": "an actor no longer has a scale: scale its sprite with `self.sprite_scale` "
             "(the sprite needs \"Affine transform\" ticked).",
}


# Les dix `on_button_*` sont un cas à part : ce ne sont pas des appels d'API
# mais des noms de fonction de PREMIER NIVEAU (des handlers), qui ne passent
# jamais par `REMOVED_API` (celui-ci ne couvre que les appels `récepteur:méthode`
# ou `module.fonction`). Retrait sec ailleurs, mais nous avons explicitement
# demandé un message ici : aucun `.lua`/doc/démo du dépôt ne les utilisait déjà,
# donc un guide ne coûte rien et évite la confusion avec `input:pressed`.
REMOVED_EVENTS: dict[str, str] = {
    name: (f"Event '{name}' no longer exists: write if input:pressed(\"{btn}\") then ... end "
           "in on_update.")
    for name, btn in (
        ("on_button_a", "a"), ("on_button_b", "b"),
        ("on_button_l", "l"), ("on_button_r", "r"),
        ("on_button_start", "start"), ("on_button_select", "select"),
        ("on_button_up", "up"), ("on_button_down", "down"),
        ("on_button_left", "left"), ("on_button_right", "right"),
    )
}


# ─── Registre des événements ──────────────────────────────────────
# Source unique de vérité pour tous les events Lua/C.
# Clés par event :
#   icon    : icône affichée dans le script editor sidebar
#   stub    : template Lua inséré au clic
#   desc    : description courte (tooltip)
#   params  : liste de {name, type, description} (args Lua)
#   c_sig   : signature C générée par build.py / codegen
#
# Pour ajouter un event : une seule entrée ici suffit.

EVENT_REGISTRY: dict[str, dict] = {
    "on_start": {
        "icon": "▶",
        "icon_key": "ev_start",
        "stub": "function on_start()\n\nend\n",
        "desc": "Called once at the start of the scene.",
        "params": [],
        "c_sig": "void {prefix}_on_start(Actor* self)",
    },
    "on_update": {
        "icon": "↺",
        "icon_key": "ev_update",
        "stub": "function on_update()\n\nend\n",
        "desc": "Called every frame (60 fps). Main logic.",
        "params": [],
        "c_sig": "void {prefix}_on_update(Actor* self)",
    },
    "on_late_update": {
        "icon": "↻",
        "icon_key": "ev_late_update",
        "stub": "function on_late_update()\n\nend\n",
        "desc": "Called after physics and collisions. Ideal for the camera and the "
                "HUD.",
        "params": [],
        "c_sig": "void {prefix}_on_late_update(Actor* self)",
    },
    "on_collide": {
        "icon": "⬡",
        "icon_key": "ev_collide",
        "stub": "function on_collide(other, my_box, other_box)\n\nend\n",
        "desc": "Called every frame in which this actor touches another.",
        "params": [
            {"name": "other",     "type": "actor", "description": "Reference to the "
                                                                  "actor in contact"},
            {"name": "my_box",    "type": "int",   "description": "My collision shape"
                                                                  " involved"},
            {"name": "other_box", "type": "int",   "description": "The collision shape of "
                                                                  "the other actor"},
        ],
        "c_sig": "void {prefix}_on_collide(Actor* self, Actor* other, u8 my_box, u8 other_box)",
    },
    "on_collision_enter": {
        "icon": "→",
        "icon_key": "ev_collision_enter",
        "stub": "function on_collision_enter(other, my_box, other_box)\n\nend\n",
        "desc": "First frame of contact with another actor.",
        "params": [
            {"name": "other",     "type": "actor", "description": "Reference to the "
                                                                  "actor entering "
                                                                  "into contact"},
            {"name": "my_box",    "type": "int",   "description": "My collision shape"
                                                                  " involved"},
            {"name": "other_box", "type": "int",   "description": "The collision shape of "
                                                                  "the other actor"},
        ],
        "c_sig": "void {prefix}_on_collision_enter(Actor* self, Actor* other, u8 my_box, u8 other_box)",
    },
    "on_tile_collide": {
        "icon": "▦",
        "icon_key": "ev_tile_collide",
        "stub": "function on_tile_collide(normal_x, normal_y)\n\nend\n",
        "desc": "Called when this actor hits a solid tile of the collision map.",
        "params": [
            {"name": "normal_x", "type": "int", "description": "-1/0/1: horizontal "
                                                               "direction of the hit"},
            {"name": "normal_y", "type": "int", "description": "-1/0/1: vertical "
                                                               "direction of the hit"},
        ],
        "c_sig": "void {prefix}_on_tile_collide(Actor* self, int normal_x, int normal_y)",
    },
    "on_crushed": {
        "icon": "▣",
        "icon_key": "ev_crushed",
        "stub": "function on_crushed(obstacle)\n\nend\n",
        "desc": "Called every frame when a moving KinematicBody pushes this CharacterBody into an obstacle. obstacle is nil for the collision map.",
        "params": [
            {"name": "obstacle", "type": "actor", "description": "StaticBody causing the crush, or nil for the collision map"},
        ],
        "c_sig": "void {prefix}_on_crushed(Actor* self, Actor* obstacle)",
    },
    "on_collision_exit": {
        "icon": "←",
        "icon_key": "ev_collision_exit",
        "stub": "function on_collision_exit(other, my_box, other_box)\n\nend\n",
        "desc": "First frame without contact after a collision. A destroyed actor cancels its contacts silently.",
        "params": [
            {"name": "other",     "type": "actor", "description": "Reference to the "
                                                                  "actor that moved "
                                                                  "away"},
            {"name": "my_box",    "type": "int",   "description": "My collision shape"
                                                                  " involved"},
            {"name": "other_box", "type": "int",   "description": "The collision shape of "
                                                                  "the other actor"},
        ],
        "c_sig": "void {prefix}_on_collision_exit(Actor* self, Actor* other, u8 my_box, u8 other_box)",
    },
    # Les événements d'Area : reçus par l'acteur qui TOUCHE une Area à déclencheur (TriggerComponent). Le script de l'Area,
    # s'il existe, reçoit en plus `on_actor_*` (plus bas). `area` est une référence `area`, `my_box` la boîte de `self` en contact.
    "on_area_enter": {
        "icon": "→",
        "icon_key": "ev_collision_enter",
        "stub": "function on_area_enter(area, my_box)\n\nend\n",
        "desc": "First frame of contact with a trigger Area.",
        "params": [
            {"name": "area",   "type": "area", "description": "The Area this actor enters"},
            {"name": "my_box", "type": "int",  "description": "My collision shape involved"},
        ],
        "c_sig": "void {prefix}_on_area_enter(Actor* self, Area* area, u8 my_box)",
    },
    "on_area_collide": {
        "icon": "⬡",
        "icon_key": "ev_collide",
        "stub": "function on_area_collide(area, my_box)\n\nend\n",
        "desc": "Called every frame in which this actor touches a trigger Area.",
        "params": [
            {"name": "area",   "type": "area", "description": "The Area in contact"},
            {"name": "my_box", "type": "int",  "description": "My collision shape involved"},
        ],
        "c_sig": "void {prefix}_on_area_collide(Actor* self, Area* area, u8 my_box)",
    },
    "on_area_exit": {
        "icon": "←",
        "icon_key": "ev_collision_exit",
        "stub": "function on_area_exit(area, my_box)\n\nend\n",
        "desc": "First frame without contact with a trigger Area. Sent when the Area is deactivated; a destroyed actor "
                "cancels its contacts silently.",
        "params": [
            {"name": "area",   "type": "area", "description": "The Area this actor leaves"},
            {"name": "my_box", "type": "int",  "description": "My collision shape involved"},
        ],
        "c_sig": "void {prefix}_on_area_exit(Actor* self, Area* area, u8 my_box)",
    },
    # Le revers des précédents : reçus par le script de l'AREA (famille « area », `owner`), pour l'acteur qui la touche.
    # Un seul test de recouvrement prévient les deux côtés. `other` est l'acteur, `other_box` sa boîte en contact. Pas de
    # `self` dans la signature C : `self` est l'Area elle-même, une constante du fichier (cf. codegen).
    "on_actor_enter": {
        "owner": "area",
        "icon": "→",
        "icon_key": "ev_collision_enter",
        "stub": "function on_actor_enter(other, other_box)\n\nend\n",
        "desc": "First frame in which an actor touches this trigger Area.",
        "params": [
            {"name": "other",     "type": "actor", "description": "The actor that enters the Area"},
            {"name": "other_box", "type": "int",   "description": "The collision shape of the actor involved"},
        ],
    },
    "on_actor_collide": {
        "owner": "area",
        "icon": "⬡",
        "icon_key": "ev_collide",
        "stub": "function on_actor_collide(other, other_box)\n\nend\n",
        "desc": "Called every frame in which an actor touches this trigger Area.",
        "params": [
            {"name": "other",     "type": "actor", "description": "The actor in contact"},
            {"name": "other_box", "type": "int",   "description": "The collision shape of the actor involved"},
        ],
    },
    "on_actor_exit": {
        "owner": "area",
        "icon": "←",
        "icon_key": "ev_collision_exit",
        "stub": "function on_actor_exit(other, other_box)\n\nend\n",
        "desc": "First frame without contact after an actor touched this trigger Area. Sent when the Area is "
                "deactivated; a destroyed actor cancels its contacts silently.",
        "params": [
            {"name": "other",     "type": "actor", "description": "The actor that leaves the Area"},
            {"name": "other_box", "type": "int",   "description": "The collision shape of the actor involved"},
        ],
    },
    "on_interact": {
        "icon": "☞",
        "icon_key": "ev_interact",
        "stub": "function on_interact(who)\n\nend\n",
        "desc": "Called when the player interacts with this actor, as set by its Interactive "
                "component (an input gesture on the \"interact\" input, on its zone).",
        "params": [
            {"name": "who", "type": "actor", "description": "The actor that interacts (the "
                                                            "player)"},
        ],
        "c_sig": "void {prefix}_on_interact(Actor* self, Actor* who)",
    },
    "on_destroy": {
        "icon": "✕",
        "icon_key": "ev_destroy",
        "stub": "function on_destroy()\n\nend\n",
        "desc": "Called just before the actor is deactivated by destroy().",
        "params": [],
        "c_sig": "void {prefix}_on_destroy(Actor* self)",
    },
}

# Aliases dérivés : ne plus éditer, générés depuis EVENT_REGISTRY
KNOWN_EVENTS: list[str] = [k for k, v in EVENT_REGISTRY.items() if "owner" not in v]
EVENT_C_SIGNATURES: dict[str, str] = {k: v["c_sig"] for k, v in EVENT_REGISTRY.items() if "c_sig" in v}
# Les contacts reçus par le script d'une Area (famille « area ») : `other` et sa boîte `other_box`.
AREA_SCRIPT_CONTACT_EVENTS = tuple(k for k, v in EVENT_REGISTRY.items() if v.get("owner") == "area")

# Les événements de contact reçoivent DEUX boîtes : `my_box` (sur `self`) et `other_box` (sur
# `other`). Le C les passe en tag (`u8`) ; le script les tient comme des références
# `collision_shape`, `other_box.tag == "Player"`, `my_box:overlaps(other_box)`,, le codegen
# posant la référence en tête de fonction (`actor_get_box(<propriétaire>, tag)`).
AREA_EVENTS = ("on_area_enter", "on_area_collide", "on_area_exit")
# Les événements d'Area reçoivent `my_box` seulement (une Area n'a pas de boîte-acteur) : le paramètre `other_box` n'y
# figure pas, et `BOX_PARAMS` ne s'applique qu'aux paramètres que le handler déclare.
COLLISION_EVENTS = ("on_collide", "on_collision_enter", "on_collision_exit", *AREA_EVENTS, *AREA_SCRIPT_CONTACT_EVENTS)
BOX_PARAMS = (("my_box", "self"), ("other_box", "other"))   # (nom du paramètre, acteur qui la porte)
AREA_PARAM = "area"   # le paramètre `area` des événements d'Area : une référence REF_AREA


# ─── Les modules, dérivés du catalogue ────────────────────────────
# `math`, `text`, `layer`… : le préfixe d'une clé pointée. Dérivés et non
# listés, comme KNOWN_EVENTS ci-dessus : un module naît de sa première
# fonction, il n'a rien à déclarer. Sert au checker pour distinguer « ce module
# n'existe pas » de « ce module n'a pas cette fonction-là », distinction qui
# vaut surtout pour `math` : le nom est celui de Lua, le contenu non.

# `self` en est exclu : ce n'est pas un module mais un RÉCEPTEUR : ses champs
# sont des propriétés (`self.position`) et ses fonctions des méthodes, appelées
# avec deux points (`self:play_anim`). Le confondre ferait dire « le module self
# n'a pas de … » à quelqu'un qui a juste écrit un point de trop.
API_MODULES: frozenset[str] = frozenset(
    key.split(".", 1)[0] for key in (*RUNTIME_API, *RUNTIME_PROPS) if "." in key
) - {"self"}


# ─── L'appel d'un module : « : », sauf pour une bibliothèque ──────────
# Un module du moteur est un récepteur SINGLETON : son état s'écrit `module.propriété`
# (`camera.bound`, `scene.frame`), son action `module:action(…)` (`music:play("Combat")`,
# `input:pressed("A")`, `save:write(0)`, `text:draw(…)`, `layer:get(0)`), exactement comme
# `menu.index` et `menu:hide()` sur une instance. Le module et le type ne se distinguent que
# par leur durée de vie, jamais par une ponctuation à mémoriser.
#
# Une seule EXCEPTION, nommée : une bibliothèque sans état ni identité runtime garde
# l'appel pointé, `math.abs(x)`,, parce que `math` n'est pas un récepteur du moteur.
# Les clés du catalogue restent `module.fonction` : seule l'ÉCRITURE change.
STATELESS_MODULES: frozenset[str] = frozenset({"math"})

# Les modules qui portent des fonctions et s'appellent donc avec « : ».
MODULE_CALLS: frozenset[str] = frozenset(
    key.split(".", 1)[0] for key in RUNTIME_API if "." in key
) - STATELESS_MODULES


def module_call_form(key: str) -> str:
    """`input.pressed` → `input:pressed` : la clé du catalogue, dans la forme que l'auteur
    ÉCRIT. Une clé qui n'est pas la fonction d'un module (`math.abs`, `self:move`,
    `sfx:stop`) se rend inchangée."""
    if key.startswith("actor:") and key in RUNTIME_API:
        return "self:" + key[len("actor:"):]         # un acteur s'écrit `self:` (ou `other:`…)
    module, dot, name = key.partition(".")
    return f"{module}:{name}" if dot and key in RUNTIME_API and module in MODULE_CALLS else key


def canonical_key(shown: str) -> str:
    """L'inverse de `module_call_form` : `input:pressed` → `input.pressed`. Un nom qui est
    déjà une clé du catalogue (`sfx:stop`, méthode d'un type) se rend inchangé : `sfx` est à
    la fois un module (`sfx:play`) et un type (`sfx:stop`), et le catalogue dit lequel."""
    if shown in RUNTIME_API or shown in RUNTIME_PROPS:
        return shown
    # `self:move_to` / `self.position` : l'acteur qui exécute le script, dont le catalogue dit `actor`.
    if shown.startswith("self:") and f"actor:{shown[5:]}" in RUNTIME_API:
        return f"actor:{shown[5:]}"
    if shown.startswith("self.") and f"actor.{shown[5:]}" in RUNTIME_PROPS:
        return f"actor.{shown[5:]}"
    module, colon, name = shown.partition(":")

    dotted = f"{module}.{name}"
    return dotted if colon and dotted in RUNTIME_API else shown


_CALL_KEY_IN_TEXT = None


def modernize_message(message: str) -> str:
    """Réécrit dans un message les clés de fonctions de module en leur forme écrite :
    « sfx:play('Bip') : … » devient « sfx:play('Bip') : … ». Les diagnostics parlent au
    script tel que l'auteur l'a écrit, pas à la clé interne du catalogue."""
    global _CALL_KEY_IN_TEXT
    if _CALL_KEY_IN_TEXT is None:
        import re
        modules = "|".join(sorted(MODULE_CALLS))
        _CALL_KEY_IN_TEXT = re.compile(rf"(?<![\w.:])({modules})\.(\w+)(?=\()")
    return _CALL_KEY_IN_TEXT.sub(
        lambda m: module_call_form(f"{m.group(1)}.{m.group(2)}"), message)


def module_members(module: str) -> list[str]:

    """Ce que ce module offre : fonctions et propriétés confondues, puisque
    c'est ce que l'auteur cherche."""
    prefix = f"{module}."
    # Les propriétés d'un TYPE (`actor.position`) ne sont pas celles du MODULE du même nom
    # (`actor:get`) : elles ne se lisent que sur une référence de ce type.
    props = () if module in REF_TYPES else RUNTIME_PROPS
    return sorted(key[len(prefix):]
                  for key in (*RUNTIME_API, *props)
                  if key.startswith(prefix))



# ─── Résolution des constantes "str" ──────────────────────────────
# Helpers utilisés par le codegen pour convertir "nom_lua" → "NOM_C"

@dataclass(frozen=True)
class SpriteLibrary:
    """Ce qu'un porteur connu offre à un script qui le pilote de l'extérieur."""
    anim_names: tuple = ()
    anim_maps: tuple = ()
    sprite_ids: tuple = ()
    box_ids: tuple = ()


def anim_constant(actor_sym: str, anim_name: str) -> str:
    """'walk' pour Hero → 'ANIM_HERO_WALK'"""
    return f"ANIM_{actor_sym.upper()}_{c_ident(anim_name)}"


def sprite_id_constant(actor_sym: str, sprite_id: str) -> str:
    """'blesse' pour Hero → 'SPRITE_HERO_BLESSE'"""
    return f"SPRITE_{actor_sym.upper()}_{c_ident(sprite_id)}"


def sfx_constant(sfx_name: str) -> str:
    return f"SFX_{c_ident(sfx_name)}"


def music_constant(music_name: str) -> str:
    return f"MUSIC_{c_ident(music_name)}"


def music_section_constant(section_name: str) -> str:
    """'Main' → 'MSEC_MAIN'. Le nom d'une section est propre à SA musique (deux musiques
    peuvent toutes deux avoir « Main ») : la constante ne désigne donc que le NOM, et c'est
    la table de `main.c` qui dit où il tombe dans le module qui joue."""
    return f"MSEC_{c_ident(section_name)}"


def key_constant(key_name: str) -> str:
    """'a' → 'BTN_A', 'left' → 'BTN_LEFT'"""
    return f"BTN_{c_ident(key_name)}"


def actor_name_constant(actor_name: str, scene_sym: str = "") -> str:
    """'enemy' → 'ACTOR_ENEMY' ; avec une scène, 'ACTOR_<SCÈNE>_ENEMY' : le symbole que
    `main_gen` écrit dans `Actor.name` (acteur posé ou prefab poolé, qualifié par scène).
    Sans scène (script partagé), le nom nu : aucun symbole C ne le porte."""
    if scene_sym:
        return f"ACTOR_{(scene_sym + '_' + c_sym(actor_name)).upper()}"
    return f"ACTOR_{c_ident(actor_name)}"


def area_name_constant(area_name: str, scene_sym: str = "") -> str:
    """'Door' → 'AREA_<SCÈNE>_DOOR' : le `#define` que `headers.py` écrit par scène, égal à la référence de l'Area (son rang
    dans `g_areas`, plus un). Sans scène (script partagé), le nom nu : aucun symbole C ne le porte."""
    if scene_sym:
        return f"AREA_{(scene_sym + '_' + c_sym(area_name)).upper()}"
    return f"AREA_{c_ident(area_name)}"


def path_name_constant(path_name: str, scene_sym: str = "") -> str:
    """'Patrol' -> 'PATH_<SCENE>_PATROL', the scene-local Path handle."""
    if scene_sym:
        return f"PATH_{(scene_sym + '_' + c_sym(path_name)).upper()}"
    return f"PATH_{c_ident(path_name)}"


def box_tag_constant(tag: str) -> str:
    """'hitbox' → 'BOXTAG_HITBOX' : EXACTEMENT la dérivation du `#define` émis par
    codegen/runtime_codegen/headers.py (`sym(tag).upper()`) : `c_ident` diffère
    de `sym` sur un tag qui commence par un chiffre."""
    return f"BOXTAG_{c_sym(tag).upper()}"


def scene_constant(scene_name: str) -> str:
    """'Victory' → 'SCENE_IDX_VICTORY' : EXACTEMENT la dérivation du `#define` émis par
    codegen/runtime_codegen/headers.py (`c_sym(nom).upper()`) : `c_ident` diffère
    de `c_sym` sur un nom de scène qui commence par un chiffre."""
    return f"SCENE_IDX_{c_sym(scene_name).upper()}"


def camera_constant(camera_name: str, scene_sym: str = "") -> str:
    """'Boss' → 'CAM_<SCÈNE>_BOSS' : le `#define` que `headers.py` écrit par caméra, qualifié par la scène puisque le
    nom d'une caméra est local à sa scène. Sans scène (script partagé), le nom nu : aucun symbole C ne le porte."""
    if scene_sym:
        return f"CAM_{(scene_sym + '_' + c_sym(camera_name)).upper()}"
    return f"CAM_{c_ident(camera_name)}"


def lang_constant(code: str) -> str:
    """'fr' → 'LANG_FR' : même index que `g_texts[lang]`/`g_lang_font[lang]`
    (source en 0, puis `settings.languages` dans l'ordre déclaré)."""
    return f"LANG_{c_ident(code)}"


def window_region_constant(name: str) -> str:
    """"object"/"outside" → les deux mots-clés fixes (jamais disputés). Tout autre nom → le nom d'un
    `WindowSlot` du projet, dérivé comme `camera_constant` ('MyPanel' →
    'WIN_MYPANEL') : le rang matériel réel est décidé par l'allocateur
    (`codegen/window_alloc.py`), le `#define` correspondant est émis par
    `headers.py` : jamais un index brut ici."""
    low = name.lower()
    if low in ("object", "outside"):
        return WIN_REGIONS[low]
    return f"WIN_{c_ident(name)}"


def text_constant(text_key: str) -> str:
    """'village_garde_01' → 'TEXT_VILLAGE_GARDE_01'"""
    return f"TEXT_{c_ident(text_key)}"


# Primitives qui acceptent un littéral à la place d'une clé : DÉDUIT du
# catalogue, jamais listé à la main : marquer un `Param.literal_ok` suffit à
# faire suivre le checker, le codegen et la collecte de littéraux.
LITERAL_TEXT_CALLS: frozenset = frozenset(
    k for k, f in RUNTIME_API.items()
    for prm in f.params if prm.domain == DOMAIN_TEXT and prm.literal_ok
)


def anon_text_key(literal: str) -> str:
    """Clé de l'entrée ANONYME que fabrique un littéral passé à `text.draw*`.

    Dérivée du CONTENU : la même phrase écrite dans deux scripts partage une
    seule entrée, et la clé ne bouge pas d'un build à l'autre. Un compteur, lui,
    se décalerait au premier littéral ajouté plus haut, décalant des index C
    sans que rien n'ait changé côté auteur.

    Le préfixe la range hors du chemin de l'utilisateur. Si une vraie clé
    s'appelait pareil, c'est elle qui gagnerait : la résolution essaie la table
    d'abord : donc le pire cas reste un texte affiché à la place d'un autre,
    jamais une table incohérente."""
    import hashlib
    return "_lit_" + hashlib.sha1(literal.encode("utf-8")).hexdigest()[:8]


def font_constant(font_name: str) -> str:
    """'Pixelia' → 'FONT_PIXELIA'"""
    return f"FONT_{c_ident(font_name)}"


def palette_constant(palette_name: str) -> str:
    """'Nuit' → 'PAL_NUIT'"""
    return f"PAL_{c_ident(palette_name)}"


def region_constant(region_name: str) -> str:
    """'boite_bas' → 'REGION_BOITE_BAS'"""
    return f"REGION_{c_ident(region_name)}"


def image_constant(image_name: str) -> str:
    """'coeur_2' → 'IMAGE_COEUR_2' : index dans `g_ui_images`."""
    return f"IMAGE_{c_ident(image_name)}"


def ui_list_constant(list_name: str) -> str:
    """'Inventaire' → 'UILIST_INVENTAIRE' : index dans `g_ui_lists`. Ce n'est
    PAS l'index d'élément : une liste a sa propre table, et son rang y est
    celui des panneaux-listes, pas celui de tous les éléments."""
    return f"UILIST_{c_ident(list_name)}"


def ref_constant(ref: str, name: str) -> str:
    """('list', 'Menu') → 'UILIST_MENU' : la constante C que `interface:get(nom)` émet pour
    un élément de ce TYPE. Le préfixe se déclare avec le type (`RefType.constant`) : les
    quatre fonctions ci-dessous n'en sont que les cas nommés, pour les `#define`."""
    return f"{REF_TYPE_TABLE[ref].constant}{c_ident(name)}"


def ui_element_constant(element_name: str) -> str:
    """'alerte' → 'UIELEM_ALERTE' : index dans la table de visibilité plate,
    qui couvre TOUS les éléments d'une mise en page (texte, conteneur, image),
    contrairement à REGION_*/IMAGE_* qui n'indexent que ce qui dessine."""
    return f"UIELEM_{c_ident(element_name)}"


def image_state_constant(image_name: str, state_name: str) -> str:
    """('coeur_2', 'vide') → 'IMGST_COEUR_2_VIDE'.

    Indexé par IMAGE et non par sprite : c'est l'image que le script nomme, et
    deux images du même sprite doivent pouvoir citer le même état sans que
    l'auteur ait à savoir quel asset est derrière. Le build émet une constante
    par (image, état de son sprite) : quelques `#define`, contre une résolution
    de chaîne au runtime que le moteur ne fait pas."""
    return f"IMGST_{c_ident(image_name)}_{c_ident(state_name)}"


# ─── Événements de scène ───────────────────────────────────────────
# Distinct des events d'acteur : pas de paramètre `self`.

KNOWN_SCENE_EVENTS: list[str] = [
    "on_start",
    "on_update",
    "on_late_update",
]

# Points d'entrée d'une CAMÉRA : les mêmes, moins `on_late_update` : le moteur
# n'exécute le script d'une caméra qu'à un seul moment de la frame (juste après
# le suivi déclaratif). Deux hooks s'y enchaîneraient sans
# que rien ne les sépare, donc l'un d'eux serait un mensonge.
KNOWN_CAMERA_EVENTS: list[str] = [
    "on_start",
    "on_update",
]

# Points d'entrée d'une AREA : ceux d'une caméra, plus les contacts des acteurs qui la touchent (le revers des
# `on_area_*` de l'acteur). `self` y est la référence de l'Area, jamais un acteur.
KNOWN_AREA_EVENTS: list[str] = ["on_start", "on_update", *AREA_SCRIPT_CONTACT_EVENTS]

# Les événements ADMIS par famille de propriétaire. Un script n'a pas de type : c'est
# ce à quoi il est attaché qui décide de ce qu'il peut écrire. Un acteur et un prefab
# partagent la famille (mêmes événements, même `self`).
KNOWN_EVENTS_BY_KIND: dict[str, list[str]] = {
    "actor":  KNOWN_EVENTS,
    "prefab": KNOWN_EVENTS,
    "scene":  KNOWN_SCENE_EVENTS,
    "camera": KNOWN_CAMERA_EVENTS,
    "area":   KNOWN_AREA_EVENTS,
}

# Un événement de N'IMPORTE quelle famille : ce qui n'en est pas un est une fonction privée.
ALL_KNOWN_EVENTS: frozenset[str] = frozenset(
    ev for events in KNOWN_EVENTS_BY_KIND.values() for ev in events)

# Les familles qui ont un `self` : l'instance à laquelle le script est attaché.
OWNER_KINDS_WITH_SELF: frozenset[str] = frozenset({"actor", "prefab"})

def scene_event_sig(scene_sym: str, event: str, kind: str = "scene") -> str:
    """Signature C namespacée pour un hook sans `self`.

    `kind` nomme la famille de propriétaire : une CAMÉRA a exactement les mêmes
    points d'entrée qu'une scène et emprunte donc toute
    cette machinerie : seul le mot dans le symbole change, pour qu'un
    `camera_Boss_camera_on_update` ne prétende pas être une scène.

    Les contacts d'une Area reçoivent l'acteur et le TAG de sa boîte (`other_box`, que le codegen renomme et convertit en
    référence de boîte, comme pour un acteur)."""
    if kind == "area" and event in AREA_SCRIPT_CONTACT_EVENTS:
        return (f"void {scene_sym}_{kind}_{event}(Actor* other __attribute__((unused)), "
                f"u8 other_box __attribute__((unused)))")
    return f"void {scene_sym}_{kind}_{event}(void)"


# (Une table `SCENE_EVENT_C_SIGNATURES` doublait `scene_event_sig` avec les
#  mêmes trois signatures en dur ; personne ne la lisait, et elle aurait figé le
#  mot « scene » que la caméra vient de rendre variable. Retirée.)
