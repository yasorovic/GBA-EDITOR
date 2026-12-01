"""codegen/runtime_codegen/gen_sprite.py : l'émetteur du domaine sprite/animation.

Extrait de `main_gen` (A3), au-dessus de la couche de requêtes (il n'en a pas
besoin : il ne dépend que de `grit_conversion`/`c_names`, vers le bas). Deux
familles :
  - `frame_action_ids`/`frame_sfx_syms` rendent la DONNÉE par frame (action de
    SoundBox, Sfx direct) ;
  - `anim_tables_for`/`anim_tick_lines`/`actor_frame_event_lines` ÉMETTENT le C
    des tables d'animation et du bloc de tick.

`_actor_script_functions` (et son cache) restent privés : seul
`actor_frame_event_lines` les consomme, ils ne traversent pas ce module.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from core.models.sprite import SpriteAsset
from core.models.scene import Actor
from core.project import Project
from codegen.c_names import sym as c_sym
from codegen.sprite_frames import sprite_unique_frames, seq_key
from codegen.runtime_codegen.gen_affine import affine_oam_lines, oam_window_open, oam_window_close, pool_affine
from codegen.runtime_codegen.shared_pool_gen import owners, shared_models
from codegen.actor_appearance import initial_appearance, owner_appearances


def frame_action_ids(p: Project, sprite: SpriteAsset) -> list[int]:
    """L'ACTION de chaque frame du sprite, dans l'ordre ABSOLU des frames.

    Source de vérité unique pour la table émise et pour le test du stepper : les
    deux doivent voir exactement la même liste, sinon on émet un test qui lit
    une table absente.

    Une frame nomme une action (« pas »), jamais un effet : c'est l'état
    courant de la SoundBox qui dit vers quel échantillon elle pointe. L'index
    vient de `Project.sound_action_names()`, COMMUN au projet — une frame ne
    sait pas quelle SoundBox sera active quand elle se jouera.

    Un nom qu'aucun graphe ne déclare rend -1. C'est le cas le plus courant
    aujourd'hui (aucun graphe n'existe encore) et c'est volontairement le
    comportement le plus inoffensif : silencieux plutôt que faux. Le validateur,
    lui, le signale — pour que « silencieux » ne veuille pas dire « invisible ».
    """
    actions = p.sound_action_names("sound_box")
    index = {name: i for i, name in enumerate(actions)}
    _, ordered = sprite_unique_frames(sprite)
    return [index.get(getattr(fr, "action_name", "") or "", -1)
            for fr, _fh, _fv in ordered]


def frame_sfx_syms(p: Project, sprite: SpriteAsset) -> list[tuple[str, int]]:
    """Le Sfx DIRECT de chaque frame du sprite, dans l'ordre
    ABSOLU des frames — même patron que `frame_action_ids`, mais résolu au
    nom du Sfx lui-même : pas d'indirection par un espace de noms d'actions,
    `AnimFrame.direct_sfx_name` VISE déjà un Sfx du projet. La constante `SFX_*`
    existe forcément (cf. `referenced_sound_names`, source ⑤) puisque
    `resolve_sound_assets` garde tout Sfx cité par une frame.

    Retourne (symbole C du volume, ou "-1") — le volume vient de la ressource
    Sfx elle-même, même lecture que `self:play_sfx()`/`sfx:play()`
    (`Sfx.volume` → `volume_to_effect`), pas d'un réglage propre à la frame.

    Un nom qui ne correspond à aucun Sfx du projet rend ("-1", 0) — signalé
    par le validateur (`_check_sound_boxes`), silencieux ici plutôt que faux.
    """
    from codegen.c_names import c_ident
    from core.models.audio import volume_to_effect
    by_name = {s.name: s for s in getattr(p, "sfx", [])}
    _, ordered = sprite_unique_frames(sprite)
    out = []
    for fr, _fh, _fv in ordered:
        name = getattr(fr, "direct_sfx_name", "") or ""
        sfx = by_name.get(name)
        if sfx is not None:
            out.append((f"SFX_{c_ident(name)}", volume_to_effect(sfx.volume)))
        else:
            out.append(("-1", 0))
    return out


_actor_fn_cache: dict = {}


def _actor_script_functions(p: Project, actor: Actor) -> set[str]:
    """Les noms de fonctions top-level déclarées dans le script Lua de cet
    actor — même lecture que `ValidationContext.script_functions`
    (core/validator.py), mais indépendante : le build n'a pas de
    ValidationContext sous la main ici. Cache module-level : plusieurs actors
    de la même scène partagent parfois le même fichier de script."""
    comp = actor.get_component("script")
    if not comp or not comp.active or not comp.script:
        return set()
    sp = p.script_path(comp.script)
    if not sp or not sp.exists():
        return set()
    key = str(sp)
    if key not in _actor_fn_cache:
        from scripting.parser import parse as lua_parse, LuaParseError
        try:
            script = lua_parse(sp.read_text(encoding="utf-8"))
            _actor_fn_cache[key] = {fn.name for fn in script.functions}
        except (LuaParseError, OSError):  # tolerated: a syntax error is reported by the script validator
            _actor_fn_cache[key] = set()
    return _actor_fn_cache[key]


def actor_frame_event_lines(p: Project, actor: Actor, sprite: SpriteAsset,
                            owner_sym: str) -> tuple[list[str], bool]:
    """Table de pointeurs de fonction EventCall pour CET actor — PAS pour son sprite : contrairement à `frame_action_ids`/
    `frame_sfx_syms`, la cible d'un EventCall est une fonction du script de
    l'actor, donc deux actors qui partagent le même sprite peuvent résoudre
    le même `event_name` vers deux fonctions différentes (ou aucune). La
    table est donc nommée par ACTOR (`{actor_sym}_frame_event`), pas par
    sprite, et régénérée pour chaque actor qui en a besoin.

    Un event qui ne correspond à aucune fonction déclarée dans le script
    résout vers NULL — averti par le validateur (`_check_frame_events`),
    silencieux ici comme les deux autres emplacements plutôt que de casser
    le lien.

    `owner_sym` : le préfixe C des fonctions de son script (`<Scène>_<Acteur>`), celui que le tick de
    `anim_tick_lines` relit sous `actor_sym`."""
    declared = _actor_script_functions(p, actor)
    if not declared:
        return [], False
    asym = owner_sym
    _, ordered = sprite_unique_frames(sprite)
    entries: list[str] = []
    used: set[str] = set()
    for fr, _fh, _fv in ordered:
        name = getattr(fr, "event_name", "") or ""
        if name and name in declared:
            entries.append(f"&{asym}_{name}")
            used.add(name)
        else:
            entries.append("0")
    if not used:
        return [], False
    L = [f"extern void {asym}_{name}(Actor*);" for name in sorted(used)]
    L.append(f"static void (* const {asym}_frame_event[])(Actor*) = {{{','.join(entries)}}};")
    return L, True


def anim_tables_for(p: Project, sprite: SpriteAsset) -> list[str]:
    """Génère les tables C d'animation pour un SpriteAsset.

    Produit :
      {sym}_anim_dirs[]   — {dir, frame_start, frame_count} par état+direction
      {sym}_state_start[] — index dans anim_dirs où commence chaque état
      {sym}_state_speed[] — speed (ticks) par état
      {sym}_state_loop[]  — loop (0/1) par état
    """
    sym = f"sprite_{c_sym(sprite.name)}"
    entries: list[str] = []          # "{dir,start,count}"
    state_starts: list[int] = []
    state_speeds: list[int] = []
    state_loops: list[int] = []

    # seq_starts fait autorité sur le layout du sheet : chaque direction occupe
    # un bloc contigu [start, start+count) — le runtime joue frame=start+k.
    seq_starts, _ = sprite_unique_frames(sprite)

    for state in sprite.states:
        state_starts.append(len(entries))
        state_speeds.append(state.speed)
        state_loops.append(1 if state.loop else 0)
        dir_map = {sd.dir: sd for sd in state.directions}
        for sd in state.directions:
            src_sd = dir_map.get(sd.mirror_of, sd) if sd.mirror_of is not None else sd
            start = seq_starts[seq_key(src_sd, sd.flip_h, sd.flip_v)]
            count = len(src_sd.frames)
            entries.append(f"{{{sd.dir},{start},{count}}}")
        entries.append("{255,0,0}")   # sentinel de fin d'état

    # Effets posés sur les frames. `ordered` fait autorité sur l'index absolu de
    # frame — le même layout que le sheet reconstruit — donc la table s'indexe
    # directement par `Actor.frame`.
    #
    # Conséquence ASSUMÉE de la déduplication par séquence : une source et son
    # miroir partagent leur bloc, donc leur effet. C'est voulu (le pas est le
    # même à gauche et à droite) ; deux états identiques le partagent aussi, et
    # qui veut les différencier renonce au miroir.
    frame_actions = frame_action_ids(p, sprite)

    L: list[str] = [
        f"static const u8 __attribute__((unused)) {sym}_anim_dirs[][3] = {{",
        "    " + ",".join(entries),
        "};",
        f"static const u8 __attribute__((unused)) {sym}_state_start[] = {{{','.join(str(x) for x in state_starts)}}};",
        f"static const u8 __attribute__((unused)) {sym}_state_speed[] = {{{','.join(str(x) for x in state_speeds)}}};",
        f"static const u8 __attribute__((unused)) {sym}_state_loop[]  = {{{','.join(str(x) for x in state_loops)}}};",
    ]
    # Émise SEULEMENT si au moins une frame porte un emplacement : une table de
    # -1 serait de la ROM dépensée pour rien, et un test par frame pour rien.
    #
    # Ce qui est émis est un id d'EMPLACEMENT, pas un effet : c'est l'état
    # courant de la machine SFX qui dit vers quel échantillon il pointe, et le
    # runtime le lit dans `g_sound_box_action[]`. C'est ce qui permet au même cycle de
    # marche de sonner « sable » ou « cailloux » sans être authoré deux fois.
    if any(a >= 0 for a in frame_actions):
        L += [
            "/* Slot played on arriving at the frame — -1 = none. */",
            f"static const s16 {sym}_frame_action[] = {{{','.join(str(a) for a in frame_actions)}}};",
        ]
    # Sfx DIRECT par frame — même garde qu'au-dessus : une
    # table de -1 ne vaut pas la ROM qu'elle coûterait.
    frame_sfx = frame_sfx_syms(p, sprite)
    if any(s != "-1" for s, _v in frame_sfx):
        L += [
            "/* Sfx played directly on arriving at the frame — -1 = none. */",
            f"static const s16 {sym}_frame_sfx[] = {{{','.join(s for s, _v in frame_sfx)}}};",
            f"static const u8  {sym}_frame_sfxv[] = {{{','.join(str(v) for _s, v in frame_sfx)}}};",
        ]
    return L


def direction_lines(idx: int, e: int) -> list[str]:
    """Le recalcul de la direction d'un acteur (`idx`) pour son entrée OAM `e` : commun à
    toutes ses apparences, émis UNE fois.

    Deux notions : `dir_x/dir_y` est la TRAJECTOIRE (recalculée depuis vx/vy chaque frame, 0 à
    l'arrêt, pour tout acteur) ; `facing_x/facing_y` est le REGARD (la dernière direction non
    nulle, gardée à l'arrêt), suivi seulement si `facing_auto`. C'est le regard, pas la
    trajectoire, qui choisit la direction de l'animation (le rendu)."""
    return follow_facing_lines(f"g_actors[{idx}]", f"g_oam_entries[{e}].facing_auto") + [
        # Le côté regardé en X survit à un regard vertical (saut droit) : c'est lui que retient le
        # repli de direction du tick. Une mémoire par axe, à part du vecteur ci-dessus ; un
        # regard écrit par le script compte aussi.
        f"    if(g_actors[{idx}].facing_x) g_oam_entries[{e}].face_x=g_actors[{idx}].facing_x;",
    ]


def follow_facing_lines(a: str, gate: str = "") -> list[str]:
    """La règle du regard, écrite une seule fois : la trajectoire `dir_x/dir_y` depuis la vitesse de
    l'acteur `a` (une valeur C : `g_actors[3]`, `(*_a)`), puis le regard = la dernière trajectoire
    non nulle, si `gate` (une condition C, vide = toujours) est vraie. C'est le VECTEUR entier :
    après un pas à droite puis un pas vers le haut, il vaut (0,-1) et non (1,-1). Partagée par le
    tick d'animation et par un interacteur sans sprite (`interact_gen`)."""
    cond = f"{gate}&&" if gate else ""
    return [
        f"    {a}.dir_x=({a}.vx>0)-({a}.vx<0);",
        f"    {a}.dir_y=({a}.vy>0)-({a}.vy<0);",
        f"    if({cond}({a}.dir_x||{a}.dir_y)){{",
        f"        {a}.facing_x={a}.dir_x;",
        f"        {a}.facing_y={a}.dir_y;",
        f"    }}",
    ]


def anim_tick_lines(idx: int, sym: str, has_frame_sfx: bool = False,
                    has_frame_direct_sfx: bool = False,
                    event_lines: Optional[list[str]] = None,
                    has_frame_events: bool = False,
                    actor_sym: str = "",
                    entry: int | None = None,
                    with_direction: bool = True) -> list[str]:
    """Génère le bloc C de tick d'animation pour un acteur (dans scene_tick).

    `has_frame_sfx` dit si le sprite porte des ACTIONS de SoundBox sur ses
    frames (`{sym}_frame_action[]`), `has_frame_direct_sfx` s'il porte des Sfx
    DIRECTS (`{sym}_frame_sfx[]`) — deux tables indépendantes,
    chacune son propre test, pour ne pas payer une comparaison par frame et
    par acteur sur les sprites qui n'en portent aucune.

    `event_lines`/`has_frame_events`/`actor_sym` : EventCall.
    Contrairement aux deux précédents, la table (`{actor_sym}_frame_event`,
    cf. `actor_frame_event_lines`) est par ACTOR et non par sprite — deux
    actors qui partagent un sprite peuvent résoudre le même `event_name` vers
    deux fonctions différentes. Elle est donc déclarée `static` ICI, en
    portée LOCALE à ce bloc (un `static` de fonction est légal en C, même
    patron que `_dlut` juste en dessous), plutôt qu'au niveau fichier.

    `with_direction` : le recalcul de la direction est PARTAGÉ entre les apparences,
    il n'a pas à être émis dans chacune.
    """
    e = idx if entry is None else entry   # entrée OAM ; `idx` reste l'acteur (vx, vy, dir, événements)
    advance = [
        # facing_x/facing_y → indice 1-8 (NW=8,N=1,NE=2,W=7,0=0,E=3,SW=6,S=5,SE=4)
        f"    {{",
        *([f"        {line}" for line in event_lines] if has_frame_events and event_lines else []),
        f"        static const s8 _dlut[3][3]={{{{8,1,2}},{{7,0,3}},{{6,5,4}}}};",
        f"        int _ad=_dlut[g_actors[{idx}].facing_y+1][g_actors[{idx}].facing_x+1];",
        f"        int _st=g_oam_entries[{e}].anim_state;",
        f"        int _b={sym}_state_start[_st];",
        # La direction demandée, sinon — dans CET état, jamais ailleurs dans le sheet —
        # l'omni (0), puis le côté regardé (E/W), puis la première direction de l'état.
        # Une direction que l'état ne dessine pas (un saut droit sur un sprite E/W) ne
        # tombe donc plus sur la frame 0 du sheet, celle d'un AUTRE état.
        f"        int _hd=g_oam_entries[{e}].face_x?_dlut[1][g_oam_entries[{e}].face_x+1]:-1;",
        f"        int _fs=-1,_fc=1,_hs=-1,_hc=1,_fb=-1,_fbc=1;",
        f"        for(int _e=_b;{sym}_anim_dirs[_e][0]!=255;_e++){{",
        f"            int _d={sym}_anim_dirs[_e][0];",
        f"            if(_d==_ad){{_fs={sym}_anim_dirs[_e][1];_fc={sym}_anim_dirs[_e][2];break;}}",
        f"            if(_d==0){{_fb={sym}_anim_dirs[_e][1];_fbc={sym}_anim_dirs[_e][2];}}",
        f"            if(_d==_hd){{_hs={sym}_anim_dirs[_e][1];_hc={sym}_anim_dirs[_e][2];}}",
        f"        }}",
        f"        if(_fs<0){{",
        f"            if(_fb>=0){{_fs=_fb;_fc=_fbc;}}",
        f"            else if(_hs>=0){{_fs=_hs;_fc=_hc;}}",
        f"            else if({sym}_anim_dirs[_b][0]!=255){{_fs={sym}_anim_dirs[_b][1];_fc={sym}_anim_dirs[_b][2];}}",
        f"            else{{_fs=0;_fc=1;}}",
        f"        }}",
        # RESYNC : `frame` peut être hors de [_fs, _fs+_fc) — self:play_anim
        # le remet à 0 (frame ABSOLUE dans le sheet dédupliqué du sprite en
        # entier), qui ne tombe dans le bloc du nouvel état que si celui-ci
        # commence pile à 0 ; il en va de même en tournant vers une direction
        # dont le bloc de frames diffère. Sans ce recalage, `_fi` ci-dessous
        # part négatif et l'animation affiche des frames d'un AUTRE état le
        # temps de quelques ticks de vitesse, avant de reconverger par hasard.
        f"        if(g_oam_entries[{e}].frame<_fs||g_oam_entries[{e}].frame>=_fs+_fc){{",
        f"            g_oam_entries[{e}].frame=_fs; g_oam_entries[{e}].timer=0;",
        f"        }}",
        f"        g_oam_entries[{e}].timer++;",
        # self.anim_speed surcharge la vitesse de l'état : -1 = celle du sprite
        # (source de vérité), 0 = animation figée, >0 = ticks entre deux frames.
        # Le champ naît à -1 (cf. gen_actor_init) ; seul un script y pose 0.
        f"        int _ov=g_oam_entries[{e}].anim_speed;",
        f"        int _asp=_ov<0?{sym}_state_speed[_st]:_ov;",
        f"        if(_asp>0 && g_oam_entries[{e}].timer>=_asp){{",
        f"            g_oam_entries[{e}].timer=0;",
        f"            int _fi=g_oam_entries[{e}].frame-_fs;",
        f"            int _fprev=g_oam_entries[{e}].frame;",
        f"            if({sym}_state_loop[_st]) g_oam_entries[{e}].frame=_fs+(_fc>1?(_fi+1)%_fc:0);",
        f"            else if(_fi<_fc-1) g_oam_entries[{e}].frame=_fs+_fi+1;",
        # L'effet se déclenche en ARRIVANT sur la frame, donc seulement quand
        # elle change — sinon une animation d'une seule frame, ou arrêtée sur
        # sa dernière, rejouerait le son à chaque tick de vitesse.
        *(([f"            if(g_oam_entries[{e}].frame!=_fprev){{"]
           + ([f"                int _ac={sym}_frame_action[g_oam_entries[{e}].frame];",
               # L'indirection : l'emplacement, puis ce vers quoi l'état courant le
               # résout. Un emplacement non réglé dans cet état vaut -1 et ne joue
               # rien — « pas de bruit de pas en vol » se dit sans réglage dédié.
               f"                if(_ac>=0&&g_sound_box_action[_ac]>=0)",
               f"                    sfx_play(g_sound_box_action[_ac],g_sound_box_action_vol[_ac],0);"]
              if has_frame_sfx else [])
           + ([f"                int _as={sym}_frame_sfx[g_oam_entries[{e}].frame];",
               f"                if(_as>=0) sfx_play(_as,{sym}_frame_sfxv[g_oam_entries[{e}].frame],0);"]
              if has_frame_direct_sfx else [])
           + ([f"                void (*_ev)(Actor*)={actor_sym}_frame_event[g_oam_entries[{e}].frame];",
               f"                if(_ev) _ev(&g_actors[{idx}]);"]
              if has_frame_events else [])
           + [f"            }}"]) if (has_frame_sfx or has_frame_direct_sfx or has_frame_events)
          else [f"            (void)_fprev;"]),
        f"        }}",
        # self.anim_length / anim_loop / anim_finished (recopiés à CHAQUE
        # tick, pas seulement quand la frame avance) : {sym}_state_loop[] est
        # `static` dans ce fichier, invisible d'un script — c'est ce qui force
        # à recopier sur l'Actor plutôt que d'exposer les tables telles
        # quelles. Le recalage ci-dessus garantit `frame` dans [_fs,_fs+_fc) :
        # « finished » se lit donc directement dessus — vrai dès que la
        # position dans la séquence (frame-_fs, 0-based) a atteint la
        # DERNIÈRE case de sa longueur (anim_length), et reste vrai tant que
        # l'état ne change pas, comme `grounded` reste vrai tant qu'on ne
        # quitte pas le sol. Toujours faux pour un état qui boucle : il n'a
        # pas de dernière frame, il n'a qu'une case suivante.
        f"        g_oam_entries[{e}].anim_length = _fc;",
        f"        g_oam_entries[{e}].anim_loop = {sym}_state_loop[_st];",
        f"        g_oam_entries[{e}].anim_finished = !{sym}_state_loop[_st] "
        f"&& (g_oam_entries[{e}].frame - _fs) >= _fc - 1;",
        # L'upload de la frame en VRAM ne se fait PLUS ici : il a lieu au rendu OAM, quand
        # l'acteur est à l'écran (garde g_last_frame, cf. _oam_body_lines) — un acteur qui
        # anime hors champ ne recopie rien.
        f"    }}",
    ]
    return direction_lines(idx, e) + advance if with_direction else advance


# ── Apparences ────────────────────────────────────────────────────────
# Un acteur affiche UN sprite (une entrée OAM), mais ce sprite peut être l'un de
# plusieurs : `OamEntry.appearance` dit lequel. Chaque
# apparence garde ses constantes de build (base de tuiles, forme, taille,
# origine, tables d'animation) — le C reste déroulé par entrée, il l'est
# désormais aussi par apparence. Un acteur à UNE apparence émet exactement le C
# d'avant : pas de `switch`, pas de lecture de `appearance`.

@dataclass(frozen=True)
class Appearance:
    """Ce qui distingue une apparence d'une autre au moment de l'émission."""
    sprite: SpriteAsset
    origin_x: int = 0       # SpriteComponent.origin_x/y
    origin_y: int = 0


def _signed_offset(v: int) -> str:
    return (f"-{v}" if v > 0 else f"+{-v}") if v else ""


def _oam_body_lines(idx, e, ap: Appearance, affine: bool, screen_space: bool) -> list[str]:
    """Le corps d'écriture OAM d'UNE apparence (l'intérieur du `if` actif).

    `affine` : un acteur de ce type PEUT être affine. Le drapeau est par emplacement (`OamEntry.affine_slot` >= 0, posé
    à l'init d'un posé comme au spawn d'un né), car `affine_transform` peut différer entre deux copies d'un même type.
    Tant qu'il reste une matrice, le sprite affine en prend une à la frame ; sinon il s'affiche SANS rotation ni
    échelle, et le tick le dit une fois par seconde."""
    if affine:
        return [f"        if(g_oam_entries[{e}].affine_slot>=0&&_affn<32) {{",
                # Affine : son test « à l'écran » vit dans le runtime (oam_write_affine), pas
                # dans le C émis ; l'upload reste donc INCONDITIONNEL (recopie même hors champ),
                # mais passe par la même garde g_last_frame — exception documentée au streaming.
                f"            if(g_last_frame[{e}]!=g_oam_entries[{e}].frame && obj_frame_upload(g_vram_base[{e}], "
                f"sprite_{c_sym(ap.sprite.name)}Tiles, g_oam_entries[{e}].frame, {ap.sprite.tiles_per_frame})) "
                f"g_last_frame[{e}]=g_oam_entries[{e}].frame;",
                *affine_oam_lines(idx, ap.sprite, screen_space=screen_space, entry=e),
                "        } else {",
                f"            if(g_oam_entries[{e}].affine_slot>=0) g_affine_dropped++;",
                *_oam_body_lines(idx, e, ap, False, screen_space),
                "        }"]
    cx = "" if screen_space else "-cam_x"
    cy = "" if screen_space else "-cam_y"
    ox_s, oy_s = _signed_offset(ap.origin_x), _signed_offset(ap.origin_y)
    sp = ap.sprite
    return [
        f"        int sx=(g_actors[{idx}].x>>8){cx}{ox_s}; int sy=(g_actors[{idx}].y>>8){cy}{oy_s};",
        # Streaming : la fenêtre VRAM ne contient que la frame courante, donc l'index de
        # tuile est la base CONSTANTE de la fenêtre (`g_vram_base[e]`, table de scène) — le
        # terme `frame*tiles_per_frame` est passé dans l'offset ROM du DMA, pas ici.
        f"        u16 ti=(u16)g_vram_base[{e}];",
        f"        int fh=g_oam_entries[{e}].flip_h; int fv=g_oam_entries[{e}].flip_v;",
        *oam_window_open(sp.frame_w, sp.frame_h),
        # Streaming : l'acteur est à l'écran et affiché. Si la fenêtre VRAM ne tient pas sa
        # frame courante (g_last_frame), on l'empile (vidée au VBlank). Un acteur hors champ
        # n'arrive jamais ici, donc ne recopie rien tant qu'il n'est pas vu. g_last_frame
        # n'est posé que si obj_frame_upload a bien empilé (retour vrai) : file pleine ->
        # fenêtre laissée périmée, réessayée à l'image suivante, pas crue fraîche.
        f"            if(g_last_frame[{e}]!=g_oam_entries[{e}].frame && obj_frame_upload(g_vram_base[{e}], "
        f"sprite_{c_sym(sp.name)}Tiles, g_oam_entries[{e}].frame, {sp.tiles_per_frame})) "
        f"g_last_frame[{e}]=g_oam_entries[{e}].frame;",
        f"            shadow_oam[_o].attr0=(sy&0xFF)|(g_oam_entries[{e}].obj_mode<<10)|({sp.oam_shape}<<14);",
        f"            shadow_oam[_o].attr1=(sx&0x1FF)|(fh<<12)|(fv<<13)|({sp.oam_size}<<14);",
        f"            shadow_oam[_o].attr2=(ti&0x3FF)|(g_oam_entries[{e}].priority<<10)|(g_oam_entries[{e}].pal_bank<<12);",
        *oam_window_close(),
    ]


def oam_write_lines(idx, e, appearances: list[Appearance], affine: bool = False,
                    screen_space: bool = False) -> list[str]:
    """L'écriture OAM de l'acteur `idx`, une apparence par cas.

    `idx` = l'acteur (`g_actors[idx]`, sa position), `e` = son ÉTAT d'affichage
    (`g_oam_entries[e]`). L'emplacement OAM n'est PAS `e` : le sprite prend le prochain libre de
    la frame (`_oamn`) s'il est actif, visible et à l'écran. Un acteur qui n'écrit rien ne laisse
    rien : `oam_hide_from` éteint en fin de frame ce que la précédente avait allumé. L'affine
    appartient à l'ENTRÉE : `affine` vaut pour toutes les apparences, chacune n'apportant que sa géométrie."""
    head = f"    if(g_actors[{idx}].active && g_oam_entries[{e}].visible){{"
    tail = "    }"
    if len(appearances) == 1:
        return [head, *_oam_body_lines(idx, e, appearances[0], affine, screen_space), tail]
    cases: list[str] = [f"        switch(g_oam_entries[{e}].appearance){{"]
    for n, ap in enumerate(appearances):
        cases += [f"        case {n}: {{",
                  *_oam_body_lines(idx, e, ap, affine, screen_space),
                  f"        }} break;"]
    # Une apparence inconnue ne dessine rien plutôt que n'importe quoi.
    cases += ["        default: break;", "        }"]
    return [head, *cases, tail]


def anim_tick_variants(idx: int, e: int, variants: list) -> list[str]:
    """Le tick d'animation d'un acteur : le bloc de chaque apparence, choisi par
    `OamEntry.appearance`. `variants` : les arguments de `anim_tick_lines` de
    chaque apparence (`sym`, `has_frame_sfx`, …), ou None pour une apparence FIXE
    (sans état d'animation : rien à animer). Une seule = le bloc d'avant."""
    if len(variants) == 1:
        return anim_tick_lines(idx, entry=e, **variants[0])
    first = next(v for v in variants if v is not None)
    L = direction_lines(idx, e)                       # recalcul de la direction, commun
    L.append(f"    switch(g_oam_entries[{e}].appearance){{")
    for n, kw in enumerate(variants):
        if kw is None:
            L += [f"    case {n}: break;"]
            continue
        L += [f"    case {n}:",
              *anim_tick_lines(idx, entry=e, with_direction=False, **kw),
              "    break;"]
    L.append("    }")
    return L


def appearances(p, owner) -> list:
    """Les `Appearance` d'un porteur, pour l'émission du writer OAM."""
    return [Appearance(sp, getattr(c, "origin_x", 0), getattr(c, "origin_y", 0))
            for c, sp in owner_appearances(p, owner)]


def anim_variants(p, owner, owner_sym: str) -> list:
    """Les arguments de `anim_tick_lines` de chaque apparence d'un porteur (None : une apparence fixe,
    rien à animer). `owner_sym` est le préfixe C de ses fonctions de script (`<Scène>_<Acteur>`, ou
    `<Scène>_<Prefab>` pour un prefab né), que les événements de frame appellent."""
    variants = []
    for _c, sprite in owner_appearances(p, owner):
        if not sprite.states:
            variants.append(None)
            continue
        # Le test d'effet par frame n'est émis que si le sprite en porte :
        # même source de vérité que la table, `sprite_unique_frames`.
        _has_fx = any(a >= 0 for a in frame_action_ids(p, sprite))
        _has_dfx = any(s != "-1" for s, _v in frame_sfx_syms(p, sprite))
        _evt_lines, _has_evt = actor_frame_event_lines(p, owner, sprite, owner_sym)
        variants.append(dict(
            sym=f"sprite_{c_sym(sprite.name)}", has_frame_sfx=_has_fx,
            has_frame_direct_sfx=_has_dfx, event_lines=_evt_lines,
            has_frame_events=_has_evt, actor_sym=owner_sym))
    return variants


def resolve_initial_appearance(p, owner):
    """(composant, sprite) de l'apparence dont les constantes d'INITIALISATION
    valent pour l'entrée : l'apparence affichée au départ, à défaut la première.
    (None, None) sans apparence. Les autres apparences reposent leurs propres
    constantes à leur activation (3c)."""
    apps = owner_appearances(p, owner)
    if not apps:
        return None, None
    n = initial_appearance(p, owner)
    return apps[max(n, 0)]


def initial_state_rank(comp, sprite) -> int:
    """Rang de `comp.initial_state` dans les états de `sprite` (0 par défaut)."""
    name = getattr(comp, "initial_state", None)
    for i, st in enumerate(getattr(sprite, "states", None) or []):
        if st.name == name:
            return i
    return 0


def anim_oam_pass_lines(p, scene_actors, actor_offset: int, pi, layout, placed_syms, placed_affine: set) -> list[str]:
    """L'animation puis l'écriture OAM de chaque emplacement actif de la scène, posé ou né : UNE boucle sur
    `[actor_offset, fin)` (les posés, puis le pool partagé qui les suit dans `g_actors`), et dans le cas du TYPE de
    l'emplacement (`Actor.type_id`) le tick d'animation de son porteur puis ses constantes de sprite. `_pk` est
    l'acteur, `_pe` son état d'affichage (`Actor.oam_entry`). L'ordre des sprites dans `shadow_oam` est celui des
    emplacements, posés d'abord.

    Le code d'un type s'écrit une fois, d'après un de ses porteurs : une copie posée identique au prefab porte le
    `root_type_id` du modèle né (`pool_model.placed_types`), les membres d'une variante ont le même sprite et le même
    code. Ce qui peut différer d'une copie à l'autre se lit dans l'emplacement : la visibilité, l'état d'animation,
    l'affine (`OamEntry.affine_slot` >= 0). Un type est émis avec la branche affine si l'un de ses porteurs l'est.

    `placed_syms` : le symbole du code de chaque posé (celui de son modèle pour un membre), que les événements de
    frame appellent ; `placed_affine` : les indices des posés affines (`compute_affine_info`)."""
    types: dict = {}

    def add(kind, owner, sym, affine):
        if kind in types:
            types[kind][2] |= affine
            return
        types[kind] = [anim_variants(p, owner, sym), appearances(p, owner), affine,
                       bool(getattr(owner, "screen_space", False))]

    shared = shared_models(pi)
    for m in shared:
        for k, owner in enumerate(owners(m)):
            if m["member_entries"][k] >= 0:            # un porteur sans entrée n'anime ni n'affiche rien
                add(m["root_type_id"] + k, owner, m["sym"], pool_affine(p, owner) is not None)
    for j, ((actor, _sprite), kind, entry, sym) in enumerate(
            zip(scene_actors, layout.placed_type_ids, layout.placed_entry, placed_syms)):
        if entry >= 0:
            add(kind, actor, sym, actor_offset + j in placed_affine)

    # Des types distincts peuvent avoir le même code (des singletons posés au même sprite) : un seul corps, plusieurs
    # étiquettes. Le corps est en IWRAM, une copie par type y coûterait environ 1 Ko.
    bodies: dict[tuple[str, ...], list[int]] = {}
    for kind in sorted(types):
        variants, apps, affine, screen_space = types[kind]
        body: list[str] = []
        if any(v is not None for v in variants):
            body += ["        {", *anim_tick_variants("_pk", "_pe", variants), "        }"]
        if apps:
            body += ["        {", *oam_write_lines("_pk", "_pe", apps, affine=affine, screen_space=screen_space),
                     "        }"]
        if body:
            bodies.setdefault(tuple(body), []).append(kind)
    cases: list[str] = []
    for body, kinds in bodies.items():
        cases += [*(f"        case {kind}:" for kind in kinds[:-1]), f"        case {kinds[-1]}: {{", *body,
                  "        } break;"]
    if not cases:
        return []
    return [*(["    int _affn = 0;"] if any(t[2] for t in types.values()) else []),
            "    SLOT_EACH(_pk){",
            "        Actor* _a=&g_actors[_pk];",
            "        if(!_a->active) continue;",
            "        int _pe=_a->oam_entry;",
            "        switch(_a->type_id){", *cases, "        default: break;", "        }", "    }"]
