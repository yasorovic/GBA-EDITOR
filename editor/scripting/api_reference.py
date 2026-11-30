"""Loader pour api_reference.json : la PRÉSENTATION de l'API (groupes, ordre,
descriptions rédigées, exemples choisis).

`api.py` reste la source de vérité de ce qui EXISTE ; ce fichier ne décide que
de la mise en rayon. Les deux ont divergé en silence : le JSON proposait encore
`display.print`, `display.clear` et `text.draw_box`, retirées de l'API, tout en
ignorant `scene.switch`, `interface.draw_text` et douze autres. Un utilisateur cherchant
comment écrire du texte y trouvait donc trois fonctions mortes et pas la vivante.

D'où la réconciliation ci-dessous, faite à chaque chargement : le JSON est
FILTRÉ par le catalogue (une fonction retirée disparaît de l'écran) puis COMPLÉTÉ
par lui (une fonction ajoutée apparaît sans qu'on ait à toucher au JSON). Le
fichier peut donc rester incomplet ou en retard sans jamais mentir.
"""
from __future__ import annotations
import json
from pathlib import Path

from scripting.api import RUNTIME_API, RUNTIME_PROPS, REMOVED_API, canonical_key

from scripting import api_snippets

_JSON_PATH = Path(__file__).parent / "api_reference.json"
_cache: list[dict] | None = None

# Renseignés par la réconciliation, à fin de diagnostic. Vides en régime normal.
STALE: list[str] = []      # décrit par le JSON, inconnu du catalogue
RELABELED: list[str] = []  # libellé du JSON permuté par rapport au catalogue

# Catégorie d'accueil des méthodes d'actor ajoutées au catalogue sans avoir été
# rangées à la main. Les `self:*` sont répartis entre plusieurs catégories
# (Mouvement, Animation, Position…), donc leur module ne suffit pas à déduire
# laquelle : on ne devine pas, on les regroupe visiblement. « Instance » : ce sont
# des gestes sur UN acteur (cycle de vie, état) ; « Actor » ne garde que les
# fonctions du module `actor` (retrouver, compter, créer).
_ACTOR_FALLBACK = "Instance"
_MISC_FALLBACK  = "Other"

# ─── `group` interne des catégories ─────────────────────────────────
# Étiquette héritée que chaque catégorie porte encore (dans le JSON, ou posée
# par les fallbacks ci-dessous). Elle ne pilote plus AUCUNE navigation depuis
# le rangement par sections : les trois « grosses parties »
# Gameplay/Scripting/Hardware ont disparu de la sidebar, remplacées par une
# navigation unique par NOM (cf. `SECTIONS`). On garde le champ tel quel pour
# ne pas toucher au JSON : il n'a simplement plus de lecteur.
GROUP_GAMEPLAY  = "gameplay"
GROUP_LANGUAGE  = "language"
GROUP_HARDWARE  = "hardware"
_FALLBACK_GROUP: dict[str, str] = {
    _ACTOR_FALLBACK: GROUP_GAMEPLAY,
    _MISC_FALLBACK:  GROUP_GAMEPLAY,
}

# ─── Les sections : une par CHOSE qu'on tient ───────
# La navigation de la sidebar. Chaque section absorbe plusieurs des 24
# catégories du catalogue, qui deviennent de simples SOUS-TITRES en son sein
# (`blend` reste `blend` pour qui le connaît, mais cesse d'être une porte
# d'entrée). L'ordre ici est l'ordre d'affichage ; une catégorie inconnue de
# cette table n'est jamais perdue : `get_sections` lui rend sa propre section
# en queue.
# Le premier terme est une CLÉ de label (résolue par l'UI : base anglaise dans
# labels.json, français dans labels_fr.json) : la sidebar traduit, cette couche
# ne code pas de texte visible en dur.
SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("scrsb.sec.gameplay", ("Actor", "Instance", "Transform", "Movement", "Physics", "CollisionShape", "Collision", "Navigation", "Area", "Path", "Sprite", "Animation", "Juiciness", "Input")),
    ("scrsb.sec.scene",   ("Scene", "Layer", "Palette", "Window", "Blend")),
    ("scrsb.sec.camera",  ("Camera",)),
    ("scrsb.sec.sound",   ("Audio",)),
    ("scrsb.sec.text_ui", ("Text", "Interface", "Language")),
    ("scrsb.sec.data",    ("Save", "Grid", "Tilemap")),
    ("scrsb.sec.script",  ("Math", "Sequences", "Signal", "Debug")),
)

# ─── La couche MOTEUR : repliée sous « Aller plus loin » ────────────
# La frontière itération / moteur est une MARQUE sur l'entrée, pas une seconde
# navigation : dans chaque section, l'itération se montre, le
# moteur se replie. Elle est PLUS FINE que la catégorie : `sfx.play` est de
# l'itération, `sound_box.set_state` du moteur, alors qu'ils partagent « Audio »
# :, d'où une liste d'entrées et non de catégories. Curée à la main, comme
# `_PROP_HOME` : aucune règle ne la dérive, c'est un choix de mise en rayon.
# Tout ce qui n'y figure pas est de l'itération (le défaut, le cas courant).
_ENGINE_KEYS: frozenset[str] = frozenset({
    # Le décor : les registres avancés du matériel. Le calque garde sa face
    # simple (show/scroll/priority) ; seul le rebranchement de screenblock est
    # moteur. Fenêtre et mélange sont du pur pochoir/BLDCNT.
    "background_layer.map",
    "window.get", "window_region:show", "window_region:hide", "window_region.visible",
    "window_region:set", "window_region:set_layer", "window_region:get_layer",
    "window_region:set_obj", "window_region:set_blend",
    "blend.set_layer", "blend.set_obj", "blend.set_backdrop",
    "blend.set_alpha", "blend.set_fade", "blend.mode",
    # Les palettes : remplacer une banque entière (`palette:set_bg`) reste l'itération ;
    # la tenir couleur par couleur est le moteur.
    "palette.bg_bank", "palette.obj_bank", "palette.rgb",
    "palette_bank:get_color", "palette_bank:set_color", "palette_bank:replace", "palette_bank:reset",
    "palette_bank:fade", "palette_bank:grayscale", "palette_bank:invert", "palette_bank:rotate",
    "palette.bg_pool", "palette.obj_pool",
    "palette_pool:fade", "palette_pool:grayscale", "palette_pool:invert",
    # La grille garde sa face simple (value_at, fill, fill_rect) en itération ;
    # découper en zones (regions) est de l'analyse, repliée en moteur. La couche
    # itération du module navigation est flow_to + direction_at (remplir un champ
    # de flux, le lire) ; le reste (coût, chemin, vue, échantillon de collision)
    # est la couche moteur.
    "grid:regions",
    "navigation.sample_collision", "navigation.line_of_sight",
    "navigation.spread_from", "navigation.path_to", "navigation.make_flow",
    # Le son ne replie pas ses trois boîtes ici. Elles sont peu fréquentes,
    # mais les cacher sous un vague « Aller plus loin » les rendait
    # indécouvrables. Elles vivent plus bas dans des sous-groupes nommés de
    # la section Sound, avec leur préfixe complet.
    # L'interface : le module moteur. `text.*` (afficher un
    # texte ponctuel) reste l'itération ; les zones nommées et images
    # sont le moteur.
    "interface.get", "ui_element:show", "ui_element:hide", "ui_element.visible",
    "image:play", "image:pause", "image.state", "image.offset",
    "textBox:draw", "textBox:clear", "textBox:skip", "textBox.reading",
})

# Noms concis réservés à l'affichage de l'API Interface. Les clés du catalogue
# restent techniques (`ui_element:*`) afin que le checker et le codegen ne
# changent pas de contrat.
_DISPLAY_LABELS: dict[str, str] = {
    "ui_element:show": "element:show()",
    "ui_element:hide": "element:hide()",
}

# Où ranger les PROPRIÉTÉS (RUNTIME_PROPS) : contrairement aux fonctions, un
# module (`self`) ne suffit pas à dire la catégorie : self.position est du
# Transform, self.velocity de la Physics. Une petite table à jour à la main,
# le JSON restant lui completé automatiquement (cf. `_reconcile`).
_PROP_HOME: dict[str, str] = {
    "actor.position":  "Transform",
    "actor.velocity":  "Physics",
    "physics_body.velocity": "Physics",
    "physics_body.grounded": "Physics",
    "physics_body.floor": "Physics",
    "actor.visible":   "Instance",
    "actor.active":    "Instance",
    "actor.name":      "Instance",
    "actor.parent":    "Instance",
    "actor.root":      "Instance",
    "actor.frame":     "Animation",
    "actor.anim":      "Animation",
    "actor.active_sprite": "Sprite",
    "actor.anim_speed":    "Animation",
    "actor.anim_length":   "Animation",
    "actor.anim_loop":     "Animation",
    "actor.anim_finished": "Animation",
    "actor.frame_w":   "Sprite",
    "actor.frame_h":   "Sprite",
    "actor.flip_h":    "Sprite",
    "actor.flip_v":    "Sprite",
    "actor.pal":       "Sprite",
    "actor.obj_mode":  "Sprite",
    "actor.priority":  "Sprite",
    "actor.sprite_rotation": "Sprite",
    "actor.sprite_scale":    "Sprite",
    "actor.sprite_offset":   "Sprite",
    "actor.sprite_pivot":    "Sprite",
    "actor.direction": "Movement",
    "actor.facing":      "Movement",
    "actor.facing_auto": "Movement",
    "actor.grounded":  "CollisionShape",
    "actor.box_count": "CollisionShape",
    "ui_element.visible": "Interface",
    "background_layer.visible": "Layer", "background_layer.priority": "Layer",
    "background_layer.scroll": "Layer", "background_layer.map": "Layer",
    "background_layer.scroll_speed": "Layer", "background_layer.pal_bank": "Layer",
    "window_region.visible": "Window",
    "image.state": "Interface", "image.offset": "Interface",
    "textBox.reading": "Interface",
    "collision_shape.tag":    "CollisionShape",
    "collision_shape.active": "CollisionShape",
    "collision_shape.solid":  "CollisionShape",
    "collision_shape.is_grounded": "CollisionShape",
    "collision_shape.offset": "CollisionShape",
    "collision_shape.size":   "CollisionShape",
    "collision_shape.bounds": "CollisionShape",
    "area.tag": "Area", "area.active": "Area", "area.name": "Area", "area.position": "Area", "area.size": "Area", "area.bounds": "Area", "area.parent": "Area",
    "actor.screen_space": "Transform",
    "actor.affine":    "Sprite",
    "camera.position": "Camera",
    "camera.bound":    "Camera",
    "camera.margin":   "Camera",
    "camera.frame":    "Camera",
    "camera.name":     "Camera",
    "scene.size":      "Scene",
    "scene.gravity":   "Physics",
    "scene.frame":     "Scene",
    "scene.scroll_h":  "Scene",
    "scene.scroll_v":  "Scene",
    "scene.collision_layer": "Scene",
    "input.axis":      "Input",
    "blend.mode":      "Blend",
}

# Même chose pour les FONCTIONS `self:*` et celles d'une RÉFÉRENCE
# (`collision_shape:*`) : leur module (`self`, ou aucun) ne dit pas la catégorie,
# donc `_reconcile` ne peut pas déduire où en ranger une nouvelle et la jetterait
# dans « Actor » ou « Other ». Ne figurent ici que celles à ranger ailleurs ; le
# reste est décrit par le JSON.
_FUNC_HOME: dict[str, str] = {
    # Le déplacement contre la carte est un geste de mouvement, au même titre
    # que move et move_to. Sans ce rangement, il retombe dans Instance car les
    # appels actor:* sont volontairement ambigus entre Actor et Instance.
    "actor:move_and_collide": "Movement",
    "actor:follow_path": "Movement",
    # La vélocité est un état de Physics ; l'appliquer est le geste qui le
    # transforme en déplacement, pas une opération générique d'Actor.
    "actor:apply_velocity": "Physics",
    "actor:physics_body": "Physics",
    "physics_body:add_velocity": "Physics",
    "physics_body:apply_velocity": "Physics",
    "physics_body:drop_through": "Physics",
    "actor:collision_shape":     "CollisionShape",
    "actor:collision_shape_by_tag": "CollisionShape",
    "collision_shape:overlaps": "CollisionShape",
    "actor:activate_sprite": "Sprite",
    "layer.get": "Layer", "window.get": "Window",
    "background_layer:show": "Layer", "background_layer:hide": "Layer",

    "background_layer:scroll_by": "Layer",
    "background_layer:set_tile": "Tilemap", "background_layer:get_tile": "Tilemap",
    "background_layer:set_tile_palette": "Tilemap", "background_layer:set_tile_flip": "Tilemap",
    "background_layer:fill": "Tilemap",
    "palette_bank:get_color": "Palette", "palette_bank:set_color": "Palette",
    "palette_bank:replace": "Palette", "palette_bank:reset": "Palette",
    "palette_bank:fade": "Palette", "palette_bank:grayscale": "Palette",
    "palette_bank:invert": "Palette", "palette_bank:rotate": "Palette",
    "palette_pool:fade": "Palette", "palette_pool:grayscale": "Palette",
    "palette_pool:invert": "Palette",
    "window_region:show": "Window", "window_region:hide": "Window", "window_region:set": "Window",
    "window_region:set_layer": "Window", "window_region:get_layer": "Window",
    "window_region:set_obj": "Window", "window_region:set_blend": "Window",
    "collision_shape:activate": "CollisionShape",

    "collision_shape:deactivate": "CollisionShape",
    "image:play": "Interface", "image:pause": "Interface",
    "textBox:draw": "Interface", "textBox:clear": "Interface",
    "textBox:skip": "Interface",
    # Les méthodes d'une grille RAM : « grid » n'est ni un module ni un type de
    # référence (c'est une variable de script), donc `_module_of` ne sait pas les
    # rattacher. On les range à la main sous « Grid », à côté de la déclaration.
    "grid:value_at": "Grid", "grid:contains": "Grid", "grid:fill": "Grid",
    "grid:fill_rect": "Grid", "grid:copy_from": "Grid", "grid:regions": "Grid",
    # Le module `navigation` : nouveau, aucune catégorie du JSON ne dit encore où
    # il vit, donc on le range à la main sous « Navigation » (section Gameplay).
    "navigation.sample_collision": "Navigation", "navigation.line_of_sight": "Navigation",
    "navigation.spread_from": "Navigation", "navigation.path_to": "Navigation",
    "navigation.make_flow": "Navigation", "navigation.flow_to": "Navigation",
    "navigation.direction_at": "Navigation", "navigation.reachable": "Navigation",
    "navigation.cost_at": "Navigation", "navigation.arrived": "Navigation",
    "navigation.approach": "Navigation", "navigation.keep_distance": "Navigation",
    # Lecture de la carte : l'ancienne méthode de boîte reste compatible mais
    # vit avec son équivalent direct `collision:tile_at`.
    "collision_shape:get_collision_tile": "Collision",
    "collision.tile_at": "Collision",
    "collision.set_tile": "Collision",
    "collision.fill_rect": "Collision",
    "area.get": "Area", "area:activate": "Area", "area:deactivate": "Area", "area:overlaps": "Area",
    "path.get": "Path", "path:count": "Path", "path:point": "Path",
    # Le module `signal` : émettre un signal nommé que les acteurs reçoivent par
    # leurs handlers `on_signal_*`. Nouveau, aucune catégorie du JSON ne dit où
    # il vit, donc on le range à la main sous « Signal » (section Script).
    "signal.emit": "Signal",
}

# Dans « Actor » et « Instance », l'ordre du dictionnaire technique ne raconte pas
# une prise en main : les propriétés sont ajoutées après les méthodes, donc `self.name`
# se retrouvait tout au fond. Cette petite carte ne déplace aucune entrée ; elle
# pose seulement les repères fondamentaux avant les gestes plus spécialisés.
# Les futures entrées non listées restent ensuite dans l'ordre du catalogue.
_ACTOR_ENTRY_ORDER: tuple[str, ...] = (
    "actor-get",            # Actor (module) : comment pointer un acteur nommé ?
    "actor-count",
    "actor-spawn",
    "actor-clear",
    "actor-name",           # Instance : qui est-ce ?
    "actor-active",         # son état et son cycle de vie
    "actor-visible",
    "actor-activate",
    "actor-deactivate",
    "actor-show",
    "actor-hide",
    "actor-destroy",
)
_ACTOR_ENTRY_RANK = {anchor: rank for rank, anchor in enumerate(_ACTOR_ENTRY_ORDER)}


# Le catalogue garde une seule catégorie « Audio » : c'est son rangement de
# données, pas celui qu'un auteur doit apprendre. Dans la sidebar, le son se
# lit d'abord comme des gestes : jouer un effet, tenir une référence, piloter
# la musique, puis employer les trois boîtes d'états. Les clés restent celles
# du catalogue ; une future entrée non rangée demeure visible sous « Other
# audio » au lieu de disparaître.
_SOUND_SHELVES: tuple[tuple[str, frozenset[str]], ...] = (
    ("Actor sound", frozenset({"actor:play_sfx"})),
    ("Sound effects", frozenset({
        "sfx.play", "sfx:stop", "sfx:playing", "sfx:set_volume", "sfx:set_pitch",
        "sfx:set_panning",
    })),
    ("Music", frozenset({
        "music.play", "music.stop", "music.pause", "music.resume", "music.is_playing",
        "music.set_volume", "music.fade_to", "music.cut_to",
        "music.set_tempo", "music.set_pitch", "music.fade_in", "music.fade_out",
        "music.set_section", "music.leave_loop",
    })),
    ("Jingles", frozenset({"music.jingle", "music.jingle_playing"})),
    ("SoundBox · contextual effects", frozenset({"sound_box.set_state", "sound_box.set_volume"})),
    ("JingleBox · contextual jingles", frozenset({"jingle_box.set_state", "jingle_box.set_volume"})),
    ("MusicBox · adaptive music", frozenset({"music_box.trigger"})),
)

# L'interface conserve son API typée actuelle. Cette liste ne change donc ni
# les préfixes ni les signatures : elle donne seulement au panneau Scripts un
# ordre de lecture stable, depuis l'accès à l'élément jusqu'à ses capacités
# spécialisées. Un conteneur n'a pas de membre propre : il utilise exactement
# les actions communes ci-dessous.
_INTERFACE_SHELVES: tuple[tuple[str, frozenset[str]], ...] = (
    ("UI", frozenset({
        "interface.get", "ui_element:show", "ui_element:hide", "ui_element.visible",
    })),
    ("Image", frozenset({
        "image:play", "image:pause", "image.state", "image.offset",
    })),
    ("textBox", frozenset({
        "textBox:draw", "textBox:clear", "textBox:skip", "textBox.reading",
    })),
)

# Les boîtes contextuelles existent encore dans le runtime et dans les projets
# qui les emploient. Elles ne sont simplement pas proposées dans la sidebar
# Scripts tant que leur modèle d'auteur n'est pas assez clair. Ce filtre ne
# supprime donc ni l'API, ni les données, ni la compatibilité de build.
_EXTENDED_AUDIO_KEYS: frozenset[str] = frozenset({
    # Raccourci lié à un composant d'acteur, pas une troisième façon de
    # découvrir/structurer les SFX.
    "actor:play_sfx",
    "sound_box.set_state", "sound_box.set_volume",
    "jingle_box.set_state", "jingle_box.set_volume",
    "music_box.trigger",
})


def _sound_shelves(entries: list[dict]) -> list[dict]:
    """Rend l'unique catégorie Audio lisible sans dupliquer le catalogue."""
    pending = {canonical_key(e["label"].split("(")[0].strip()): e for e in entries}
    shelves: list[dict] = []
    for name, keys in _SOUND_SHELVES:
        # L'ordre d'affichage reste celui du catalogue/JSON ; un frozenset est
        # pratique pour l'appartenance, pas pour décider de la leçon lue.
        picked = [entry for key, entry in pending.items() if key in keys]
        for key in [key for key in pending if key in keys]:
            del pending[key]
        if picked:
            shelves.append({"name": name, "entries": picked})
    if pending:
        shelves.append({"name": "Other audio", "entries": list(pending.values())})
    return shelves


def _interface_shelves(entries: list[dict]) -> list[dict]:
    """Présente l'API Interface par accès, commun, puis type spécialisé.

    « Container » n'apparaît pas comme sous-groupe vide : il n'a aucun membre
    propre et relève donc entièrement de « Common actions and properties »."""
    def api_key(entry: dict) -> str:
        """Retrouve aussi la clé complète d'une propriété.

        Son libellé est volontairement court (`state(int)`), contrairement aux
        méthodes (`image:play()`), mais son ancre est dérivée de sa clé API.
        On s'appuie donc sur cette ancre pour ne pas classer `image.state` dans
        « Other interface »."""
        short = canonical_key(entry["label"].split("(")[0].strip())
        if short in RUNTIME_API or short in RUNTIME_PROPS:
            return short
        anchor = entry.get("doc_anchor", "")
        return next((key for key in (*RUNTIME_API, *RUNTIME_PROPS)
                     if key.replace(":", "-").replace(".", "-") == anchor), short)

    pending = {api_key(e): e for e in entries}
    shelves: list[dict] = []
    for name, keys in _INTERFACE_SHELVES:
        picked = [entry for key, entry in pending.items() if key in keys]
        for key in [key for key in pending if key in keys]:
            del pending[key]
        if picked:
            shelves.append({"name": name, "entries": picked})
    if pending:
        shelves.append({"name": "Other interface", "entries": list(pending.values())})
    return shelves


def _module_of(name: str) -> str:
    """`interface.draw_text` → `interface` ; `self:move` → `self` ; `array` → ``."""
    if name.startswith("actor:"):
        return "self"
    return name.split(".")[0] if "." in name else ""


def _label_params(label: str) -> list[str]:
    """Noms de paramètres lus dans un libellé, guillemets retirés :
    `actor:get("name")` → `["name"]`."""
    inner = label[label.find("(") + 1:label.rfind(")")]
    return [a.strip().strip('"').strip() for a in inner.split(",")] if inner.strip() else []


def _fix_permuted(entry: dict, name: str) -> dict:
    """Regénère libellé et snippet quand le JSON décrit les MÊMES paramètres
    dans un AUTRE ORDRE que le catalogue.

    Restreint aux permutations, volontairement. Un réordonnancement rend le
    libellé faux : il enseignerait une signature que le compilateur rejette. Un
    simple renommage de paramètre (`n` devenu `frame`) reste juste sur le fond,
    et écraser à cette occasion un libellé rédigé à la main coûterait ses
    exemples choisis (`self.frame = 0` valant mieux que `self.frame = frame`).

    Description et tableau de paramètres sont conservés : c'est la prose de ce
    fichier, elle n'est pas concernée par l'ordre."""
    f = RUNTIME_API.get(name)
    if f is None:
        return entry
    cat = [p.name for p in f.params] + (["..."] if f.variadic else [])
    lab = _label_params(entry.get("label", ""))
    if lab == cat or sorted(lab) != sorted(cat):
        return entry
    RELABELED.append(name)
    gen = api_snippets.entry_dict(name)
    return {**entry, "label": gen["label"], "snippet": gen["snippet"]}


# `variadic` sert aussi aux signatures à argument optionnel. Le panneau ne
# doit pas confondre ces cas avec une liste arbitraire de valeurs.
_EXTRA_ARGUMENTS: dict[str, tuple[str, str, str] | None] = {
    "signal.emit": ("payload", "values", "Optional signal payload."),
    "actor.spawn": ("options", "table", "Optional initial export values."),
    "actor.get": ("index", "int", "Use instead of a name, or with a prefab name to select an instance (1-based)."),
    "actor.count": ("prefab", "string", "Optional prefab name to count its instances."),
    "actor.clear": ("prefab", "string", "Name of the prefab to clear."),
    "input.held": ("frames", "int", "Optional minimum hold duration."),
    "input.get_axis": ("y", "string", "Optional second axis; returns a vec2 when present."),
    "grid": ("step", "int", "Optional cell step in pixels."),
    "navigation.spread_from": ("blockers", "grid", "Optional blockers grid."),
    "navigation.flow_to": None,  # `budget` figure déjà dans les paramètres.
    "debug.log": ("values", "string | int", "Values to write to the debug log."),
}

def _mark_layer(entry: dict, name: str) -> dict:
    """Pose `engine` sur une entrée : vrai pour la couche moteur (`_ENGINE_KEYS`),
    faux pour l'itération (le défaut). `name` est la clé API : le préfixe du
    libellé pour une fonction, la clé pointée pour une propriété (`blend.mode`)."""
    entry["engine"] = name in _ENGINE_KEYS
    # La présentation et l'insertion lisent le catalogue, y compris si le JSON
    # de rangement garde une ancienne description ou un retour rédigé.
    func = RUNTIME_API.get(name)
    if func is not None:
        entry["return_type"] = func.ret
        entry["arguments"] = [(p.name, p.ptype, p.doc) for p in func.params]
        if func.variadic:
            extra = _EXTRA_ARGUMENTS.get(name)
            if extra is not None:
                entry["arguments"].append(extra)
    elif name in RUNTIME_PROPS:
        entry["return_type"] = RUNTIME_PROPS[name].ptype
        entry["arguments"] = []
    if name in _DISPLAY_LABELS:
        entry["label"] = _DISPLAY_LABELS[name]
    # L'ancre se dérive de la CLÉ du catalogue : le JSON écrit `self:move_to`, le catalogue
    # `actor:move_to`, et l'ancre suit le catalogue.
    entry["doc_anchor"] = name.replace(":", "-").replace(".", "-")

    # Le snippet vient TOUJOURS du catalogue : ce que le JSON en dit (un exemple
    # écrit à la main, `actor:spawn("Bullet", vec2(116, 76))`) n'est plus inséré.
    entry["snippet"] = api_snippets.bare(name)
    return entry


def _reconcile(cats: list[dict]) -> list[dict]:
    STALE.clear()
    RELABELED.clear()
    out: list[dict] = []
    described: set[str] = set()
    # Où vit déjà chaque module : c'est ce qui range une fonction ajoutée sans
    # table de correspondance à maintenir. Un module présent dans plusieurs
    # catégories est ambigu : on ne tranche pas à sa place.
    homes: dict[str, set[str]] = {}

    for cat in cats:
        kept = []
        for entry in cat.get("entries", []):
            # Le libellé montre la forme ÉCRITE (`input:pressed`) ; le catalogue est indexé par
            # sa clé (`input.pressed`).
            name = canonical_key(entry.get("label", "").split("(")[0].strip())
            # Le rangement s'apprend de TOUTES les entrées, y compris périmées :
            # un `scene.frame()` mort dit encore que le module `scene` habite
            # « Scène ». Ne l'apprendre que des survivantes envoyait
            # `scene.switch` dans « Other » le jour où la catégorie ne gardait
            # que des entrées retirées.
            homes.setdefault(_module_of(name), set()).add(cat["name"])
            if name in REMOVED_API or name not in RUNTIME_API:
                STALE.append(name)
                continue
            kept.append(_mark_layer(_fix_permuted(entry, name), name))
            described.add(name)
        # La catégorie garde sa PLACE même vidée : c'est le JSON qui décide de
        # l'ordre, et le filtre ne doit pas réordonner l'écran. Les propriétés
        # la remplissent souvent juste après (« Transform » n'a plus que
        # celles-là) ; celles qui restent vides sont retirées à la toute fin.
        out.append({**cat, "entries": kept})

    by_name = {c["name"]: c for c in out}
    for name in RUNTIME_API:
        if name in described or RUNTIME_API[name].legacy:
            continue
        candidates = homes.get(_module_of(name), set())
        target = (_FUNC_HOME[name] if name in _FUNC_HOME
                  else next(iter(candidates)) if len(candidates) == 1
                  else _ACTOR_FALLBACK if name.startswith("actor:")
                  else _MISC_FALLBACK)
        cat = by_name.get(target)
        if cat is None:
            cat = {"name": target, "group": _FALLBACK_GROUP.get(target, GROUP_GAMEPLAY), "entries": []}
            by_name[target] = cat
            out.append(cat)
        cat["entries"].append(_mark_layer(api_snippets.entry_dict(name), name))

    # Les PROPRIÉTÉS n'ont pas de libellé de fonction : le filtre STALE ne les
    # voit pas, et la boucle ci-dessus ne les voit pas non plus : on les ajoute
    # à part, rangées par `_PROP_HOME`.
    for name in RUNTIME_PROPS:
        if RUNTIME_PROPS[name].legacy:
            continue
        target = _PROP_HOME.get(name, _MISC_FALLBACK)
        cat = by_name.get(target)
        if cat is None:
            cat = {"name": target, "group": _FALLBACK_GROUP.get(target, GROUP_GAMEPLAY), "entries": []}
            by_name[target] = cat
            out.append(cat)
        cat["entries"].append(_mark_layer(api_snippets.prop_entry_dict(name), name))

    for actor in (by_name.get("Actor"), by_name.get("Instance")):
        if actor is not None:
            # Le second terme stabilise l'ordre catalogue des entrées non classées.
            actor["entries"] = sorted(
                enumerate(actor["entries"]),
                key=lambda indexed: (_ACTOR_ENTRY_RANK.get(
                    indexed[1].get("doc_anchor", ""), len(_ACTOR_ENTRY_RANK)), indexed[0]),
            )
            actor["entries"] = [entry for _, entry in actor["entries"]]

    # Un en-tête sans rien dessous n'apprend rien : les catégories que ni le
    # catalogue ni les propriétés n'ont remplies disparaissent : après, pour
    # n'avoir pas coûté leur place à celles qui se remplissent.
    return [c for c in out if c["entries"]]


def get_categories() -> list[dict]:
    """Catégories de la section API, réconciliées avec `RUNTIME_API` (en cache)."""
    global _cache
    if _cache is None:
        raw = json.loads(_JSON_PATH.read_text(encoding="utf-8")).get("categories", [])
        _cache = _reconcile(raw)
    return _cache


def get_sections(show_extended_audio: bool = True) -> list[dict]:
    """`get_categories()`, regroupée en sections : la
    navigation de la sidebar.

    Rend, dans l'ordre de `SECTIONS`, une liste de
    `{"label", "iteration", "engine"}`. `iteration` et `engine` sont chacune une
    liste de sous-groupes `{"name", "entries"}` : le NOM est l'ancienne catégorie
    (un SOUS-TITRE, plus une porte), et une même catégorie peut apparaître des
    deux côtés (le calque a une face simple et une face avancée). `engine` est ce
    qui se replie sous « Aller plus loin » ; `iteration` se montre.

    Une catégorie hors de `SECTIONS` n'est jamais perdue : elle rend sa propre
    section en queue : même garantie que `_reconcile`, rien ne disparaît en
    silence.

    `show_extended_audio=False` ne concerne que la surface de découverte : le
    raccourci d'acteur et les trois boîtes restent dans le catalogue, le
    checker et le générateur, afin que les projets existants continuent à
    compiler."""
    cats = {c["name"]: c for c in get_categories()}

    def split(cat: dict) -> tuple[list[dict], list[dict]]:
        it = [e for e in cat["entries"] if not e.get("engine")]
        en = [e for e in cat["entries"] if e.get("engine")]
        return it, en

    used: set[str] = set()
    out: list[dict] = []
    for label_, cat_names in SECTIONS:
        iteration, engine = [], []
        for cname in cat_names:
            cat = cats.get(cname)
            if cat is None:
                continue
            used.add(cname)
            it, en = split(cat)
            if label_ == "scrsb.sec.sound" and cname == "Audio":
                # Les boîtes ne sont pas une couche « cachée » : leur nom et
                # leur rôle sont la seule façon de comprendre l'API audio.
                if not show_extended_audio:
                    it = [e for e in it if canonical_key(e["label"].split("(")[0].strip())
                          not in _EXTENDED_AUDIO_KEYS]
                    en = [e for e in en if canonical_key(e["label"].split("(")[0].strip())
                          not in _EXTENDED_AUDIO_KEYS]
                iteration.extend(_sound_shelves(it))
                engine.extend(_sound_shelves(en))
                continue
            if label_ == "scrsb.sec.text_ui" and cname == "Interface":
                iteration.extend(_interface_shelves(it))
                engine.extend(_interface_shelves(en))
                continue
            if it:
                iteration.append({"name": cname, "entries": it})
            if en:
                engine.append({"name": cname, "entries": en})
        if iteration or engine:
            out.append({"label": label_, "iteration": iteration, "engine": engine})

    for cname, cat in cats.items():
        if cname in used:
            continue
        it, en = split(cat)
        out.append({
            "label": cname,
            "iteration": [{"name": cname, "entries": it}] if it else [],
            "engine":    [{"name": cname, "entries": en}] if en else [],
        })
    return out


def tooltip_parts(entry: dict) -> dict[str, str]:
    """Les MORCEAUX de l'aide brève d'une entrée API : titre, texte, précision.

    Pas de HTML ici : `scripting` est en dessous de `ui`, et c'est l'interface qui compose l'infobulle :
    `tooltip(**tooltip_parts(entry))` (`ui.common.tooltip`)."""
    sig    = entry.get("label", "")
    desc   = entry.get("description", "")
    ret    = entry.get("returns", "")
    access = entry.get("access", "")  # "Read Only" / "Read and Write" : propriétés seulement
    return {"title": sig, "body": desc, "note": access or ret}
