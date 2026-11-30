"""ui/sprite_editor/sprite_library_panel.py : panneau gauche : liste des sprites + arbre d'animations."""
from __future__ import annotations
from ui.common.labels import label
from ui.common.tooltip import tooltip
from typing import Any, Optional

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QSizePolicy,
    QMenu, QAbstractItemView,
    QTreeWidget, QTreeWidgetItem,
)
from ui.common.popup import MessageBox as QMessageBox
from PyQt6.QtGui import QFont, QColor, QKeySequence, QShortcut
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QSize

from ui.common import library_fold_state as fold_state
from ui.common.widgets import W, LibrarySection
from ui.common.asset_library import AssetLibrary
from ui.common.asset_kinds import SPRITES
from ui.common.theme import C, T, S, QSS
from ui.common.icons import get as _ico, COLOR_DEFAULT
from core.models.sprite import AnimState, SpriteAsset, StateDirection
from core.project import Project
from core.history import get_history, DeleteResourceCmd, RemoveListItemCmd
from core.command_dispatcher import get_dispatcher

# ── Helpers styles ─────────────────────────────────────────────────────────────

_PANEL_BG   = f"background:{C.BG_BASE};"

_DIR_LABELS = {
    0: 'spritelibrary.all_directions',
    1: 'spritelibrary.north',      2: 'spritelibrary.north_east', 3: 'spritelibrary.east',      4: 'spritelibrary.south_east',
    5: 'spritelibrary.south',      6: 'spritelibrary.south_west', 7: 'spritelibrary.west',      8: 'spritelibrary.north_west',
}

_DIR_ICON_KEYS = {
    0: "dir_omni",
    1: "dir_n",  2: "dir_ne", 3: "dir_e",  4: "dir_se",
    5: "dir_s",  6: "dir_sw", 7: "dir_w",  8: "dir_nw",
}


# Sentinelle : "conserver la sélection courante si elle existe encore après
# rebuild de l'arbre" — distincte de None qui signifie "ne rien sélectionner".
_KEEP_SELECTION = object()


def dir_label(sd: StateDirection) -> str:
    base = label(_DIR_LABELS[sd.dir]) if sd.dir in _DIR_LABELS else str(sd.dir)
    if sd.mirror_of is not None:
        src = label(_DIR_LABELS[sd.mirror_of]) if sd.mirror_of in _DIR_LABELS else str(sd.mirror_of)
        flips = ("H" if sd.flip_h else "") + ("V" if sd.flip_v else "")
        return f"{base}  ↔{src}{'['+flips+']' if flips else ''}"
    return base


# ── Panneau gauche ─────────────────────────────────────────────────────────────


class SpriteLibraryPanel(QWidget):
    """
    Panneau gauche : liste des sprites (arbre fichiers) + arbre d'animations.
    Sélectionner un sprite charge ses animations dans l'arbre du dessous.
    Sélectionner une animation (StateDirection) notifie l'éditeur centre.
    """

    sprite_selected   = pyqtSignal(object)   # SpriteAsset
    direction_selected = pyqtSignal(object, object)  # AnimState, StateDirection

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(180)
        self.setMaximumWidth(420)
        self.setStyleSheet(_PANEL_BG)
        self._project: Optional[Project] = None
        self._current_sprite: Optional[SpriteAsset] = None
        self._blocking = False
        self._build()

    # ── Construction ──────────────────────────────────────────────

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Sprites : le composant partagé (il porte aussi le bandeau
        #    d'identité du panneau) ──────────────────────────────────
        self._sprites = AssetLibrary(label('spritelibrary.sprite_library'), [SPRITES],
                                    min_width=180, max_width=420)
        self._sprites.selected.connect(lambda _kind, sp: self._on_sprite_chosen(sp))
        self._sprites.add_requested.connect(lambda _label: self._show_sprite_add_menu())
        self._sprites.add_action(SPRITES.label, label("common.extract_palette"), self._extract_palette)
        self._sprites.emptied.connect(lambda _label: self._on_sprite_chosen(None))
        root.addWidget(self._sprites, 1)

        # ── Animations ────────────────────────────────────────────
        # PAS une asset library : l'arbre montre la structure INTERNE du sprite
        # choisi (états × directions), pas des assets du projet.
        sec_anim = LibrarySection(label('spritelibrary.animation_states'))
        sec_anim.remember_fold("section/sprite_animation_states")
        sec_anim._btn_add.setToolTip(tooltip(
            title=label('spritelibrary.add_state'), body=label('spritelibrary.add_state_tip')
        ))
        sec_anim.add_clicked.connect(self._on_add_state)
        self._sprites.add_section(sec_anim)

        self._anim_tree = QTreeWidget()
        self._anim_tree.setHeaderHidden(True)
        self._anim_tree.setStyleSheet(QSS.tree_widget)
        self._anim_tree.setIndentation(14)
        self._anim_tree.setIconSize(QSize(14, 14))
        # Hauteur réglée sur le contenu (cf. `_fit_anim_tree`), comme les listes
        # d'assets : la colonne du panneau défile, l'arbre ne défile pas lui-même.
        self._anim_tree.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._anim_tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._anim_tree.itemExpanded.connect(self._fit_anim_tree)
        self._anim_tree.itemCollapsed.connect(self._fit_anim_tree)
        # `_refresh_anim_tree` tourne sous blockSignals : seuls les clics de l'auteur sont retenus.
        self._anim_tree.itemExpanded.connect(lambda it: fold_state.set_expanded(self._state_fold_key(it), True))
        self._anim_tree.itemCollapsed.connect(lambda it: fold_state.set_expanded(self._state_fold_key(it), False))
        self._anim_tree.currentItemChanged.connect(self._on_anim_item_changed)
        self._anim_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._anim_tree.customContextMenuRequested.connect(self._on_anim_context_menu)
        self._anim_tree.setEditTriggers(QAbstractItemView.EditTrigger.SelectedClicked)
        # Réordonnancement des états par glisser-déposer, limité aux états : les
        # directions n'ont pas le flag draggable (posé au peuplement). Le drop
        # réécrit `sprite.states` puis persiste ; l'arbre est reconstruit depuis le
        # modèle, seule source de vérité de l'ordre.
        self._anim_tree.setDragEnabled(True)
        self._anim_tree.setAcceptDrops(True)
        self._anim_tree.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._anim_tree.setDropIndicatorShown(True)
        self._anim_tree.dropEvent = self._on_state_drop
        self._anim_tree.setToolTip(tooltip(
            title=label('spritelibrary.animation_states'), body=label('spritelibrary.animation_tree_tip')
        ))
        self._anim_tree.itemChanged.connect(self._on_anim_item_text_changed)
        QShortcut(QKeySequence(Qt.Key.Key_F2), self._anim_tree,
                  activated=self._rename_current_state,
                  context=Qt.ShortcutContext.WidgetShortcut)
        sec_anim.set_widget(self._anim_tree)



    # ── API publique ──────────────────────────────────────────────

    def set_folder_store(self, store) -> None:
        """Raccorde la bibliothèque au rangement partagé de la session."""
        if self._project is not None:
            store.prune("sprites", {sprite.id for sprite in self._project.sprites})
        self._sprites.set_folder_store(store)
        self._sprites._sections[SPRITES.label].set_add_menu(True)

    def load_project(self, project: Project):
        self._project = project
        self._sprites.load_project(project)

    def refresh_anim_tree(self):
        """Recharge l'arbre d'animations depuis le sprite courant (conserve la sélection)."""
        self._refresh_anim_tree(self._current_sprite)

    def select_sprite(self, name: str):
        """Sélectionne le sprite `name` — point d'entrée d'une navigation venue
        d'un autre écran, ex. la carte « Utilisations » du Palette Editor."""
        sprite = self._project.sprites.get(name) if self._project else None
        if sprite is not None:
            self._sprites.select(SPRITES.label, sprite)

    def select_default(self, remembered_name: str = ""):
        """À l'ouverture de l'écran, un sprite est toujours sélectionné : celui retenu d'une session à l'autre s'il existe
        encore, sinon le premier de la library. Ne touche à rien quand un sprite est déjà ouvert."""
        if self._current_sprite is not None or not self._project:
            return
        sprite = self._project.sprites.get(remembered_name) if remembered_name else None
        if sprite is None:
            sprite = self._sprites.first(SPRITES.label)
        if sprite is not None:
            self._sprites.select(SPRITES.label, sprite)

    def select_direction(self, state: AnimState, sd: StateDirection):
        """Sélectionne explicitement (state, sd) dans l'arbre — ex: après ajout
        d'une direction depuis le panneau droit, pour que le canvas central
        bascule immédiatement dessus au lieu de rester sur l'ancienne sélection."""
        self._refresh_anim_tree(self._current_sprite, select=(state, sd))

    # ── Peuplement anim tree ──────────────────────────────────────

    def _state_fold_key(self, state_item: QTreeWidgetItem) -> str:
        state = state_item.data(0, Qt.ItemDataRole.UserRole)[0]
        return f"anim_state/{self._current_sprite.name}/{state.name}"

    def _fit_anim_tree(self, *_):
        rows, stack = 0, [self._anim_tree.topLevelItem(i)
                          for i in range(self._anim_tree.topLevelItemCount())]
        while stack:
            item = stack.pop()
            rows += 1
            if item.isExpanded():
                stack.extend(item.child(n) for n in range(item.childCount()))
        # S.ROW = hauteur d'une ligne dans QSS.tree_widget (même règle que
        # asset_library._KindTree._fit).
        self._anim_tree.setFixedHeight(max(rows * S.ROW, 4))

    def _refresh_anim_tree(self, sprite: Optional[SpriteAsset], select: Any = _KEEP_SELECTION):
        if select is _KEEP_SELECTION:
            current = self._anim_tree.currentItem()
            data = current.data(0, Qt.ItemDataRole.UserRole) if current else None
            target = data if isinstance(data, tuple) else None
        else:
            target = select

        self._blocking = True
        self._anim_tree.blockSignals(True)
        self._anim_tree.clear()

        if not sprite:
            self._blocking = False
            self._anim_tree.blockSignals(False)
            self._fit_anim_tree()
            return

        for state in sprite.states:
            state_item = QTreeWidgetItem([state.name])
            state_item.setFont(0, QFont(T.UI, T.SM, QFont.Weight.Bold))
            state_item.setForeground(0, QColor(C.TEXT_HI))
            state_item.setIcon(0, _ico("anim_state", COLOR_DEFAULT))
            state_item.setData(0, Qt.ItemDataRole.UserRole, (state, None))
            state_item.setFlags(state_item.flags()
                                | Qt.ItemFlag.ItemIsEditable | Qt.ItemFlag.ItemIsDragEnabled)
            self._anim_tree.addTopLevelItem(state_item)
            state_item.setExpanded(fold_state.is_expanded(self._state_fold_key(state_item)))

            # Les directions editables ouvrent l'etat avant leurs miroirs.
            # Garder l'ordre du modele intact pour le runtime et la sauvegarde.
            for sd in sorted(state.directions, key=lambda direction: direction.mirror_of is not None):
                lbl = dir_label(sd)
                sd_item = QTreeWidgetItem([f"    {lbl}"])
                sd_item.setFont(0, QFont(T.UI, T.SM))
                mirrored = sd.mirror_of is not None
                fg = C.TEXT_DIM if mirrored else C.TEXT_NORM
                sd_item.setForeground(0, QColor(fg))
                # Mirror signalé par le texte grisé (fg) ; icône neutre.
                sd_item.setIcon(0, _ico(_DIR_ICON_KEYS.get(sd.dir, "dir_omni"), COLOR_DEFAULT))
                sd_item.setData(0, Qt.ItemDataRole.UserRole, (state, sd))
                # Une direction ne se déplace pas et n'est pas cible de drop : le
                # réordonnancement ne concerne que les états.
                sd_item.setFlags(sd_item.flags()
                                 & ~Qt.ItemFlag.ItemIsDragEnabled & ~Qt.ItemFlag.ItemIsDropEnabled)
                state_item.addChild(sd_item)

        self._blocking = False
        self._anim_tree.blockSignals(False)
        self._fit_anim_tree()

        # Sélectionner la cible demandée si elle existe encore, sinon la
        # première direction du premier état.
        target_item = None
        if target:
            t_state, t_sd = target
            for i in range(self._anim_tree.topLevelItemCount()):
                state_item = self._anim_tree.topLevelItem(i)
                data = state_item.data(0, Qt.ItemDataRole.UserRole)
                if not data or data[0] is not t_state:
                    continue
                if t_sd is None:
                    target_item = state_item.child(0) if state_item.childCount() else state_item
                else:
                    for j in range(state_item.childCount()):
                        child = state_item.child(j)
                        cdata = child.data(0, Qt.ItemDataRole.UserRole)
                        if cdata and cdata[1] is t_sd:
                            target_item = child
                            break
                break
        if target_item is None:
            first = self._anim_tree.topLevelItem(0)
            if first and first.childCount():
                target_item = first.child(0)
        if target_item is not None:
            # Une direction choisie ne reste pas cachée dans un état replié.
            if target_item.parent() is not None:
                target_item.parent().setExpanded(True)
            self._anim_tree.setCurrentItem(target_item)

    # ── Slots ─────────────────────────────────────────────────────

    def _on_sprite_chosen(self, sp):
        """Sprite choisi dans la library partagé."""
        self._current_sprite = sp
        # Le sprite actif doit être propagé AVANT que l'arbre d'animations ne
        # sélectionne sa première direction, sinon le panneau central résout
        # encore l'ancien sprite/PNG.
        self.sprite_selected.emit(sp)
        self._refresh_anim_tree(sp)


    def _on_anim_item_changed(self, current, _prev):
        if self._blocking or not current:
            return
        data = current.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple):
            return
        state, sd = data
        if sd is None:
            sd = next((direction for direction in state.directions
                       if direction.mirror_of is None), None)
            if sd is None and state.directions:
                sd = state.directions[0]
        if sd is not None:
            self.direction_selected.emit(state, sd)

    def _on_add_state(self):
        if not self._current_sprite:
            return
        name = f"State{len(self._current_sprite.states) + 1}"
        new_state = AnimState(name=name)
        self._current_sprite.states.append(new_state)
        if self._project:
            get_dispatcher().save_sprite(self._current_sprite)
        self._refresh_anim_tree(self._current_sprite, select=(new_state, None))
        # Un état naît nommé d'office et s'ouvre en renommage en place, comme un asset.
        QTimer.singleShot(0, lambda: self._rename_current_state())

    def _on_state_drop(self, event):
        """Lâcher d'un état glissé : réécrit l'ordre de `sprite.states` puis persiste.
        Le drop est marqué IgnoreAction pour que Qt ne retire pas lui-même la ligne
        source (cf. QAbstractItemView.startDrag) ; c'est nous qui réordonnons le
        modèle, et l'arbre se reconstruit depuis lui."""
        sprite = self._current_sprite
        dragged = self._anim_tree.currentItem()
        if sprite is None or dragged is None or dragged.parent() is not None:
            event.ignore()
            return
        data = dragged.data(0, Qt.ItemDataRole.UserRole)
        moved = data[0] if isinstance(data, tuple) else None
        if moved is None or moved not in sprite.states:
            event.ignore()
            return

        target = self._anim_tree.itemAt(event.position().toPoint())
        if target is not None and target.parent() is not None:
            target = target.parent()          # lâché sur une direction : vise son état
        tdata = target.data(0, Qt.ItemDataRole.UserRole) if target is not None else None
        anchor = tdata[0] if isinstance(tdata, tuple) else None

        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()
        if anchor is moved:
            return                            # lâché sur lui-même

        order = [s for s in sprite.states if s is not moved]
        if anchor is None or anchor not in order:
            order.append(moved)               # lâché sous le dernier état / dans le vide
        else:
            insert = order.index(anchor)
            if (self._anim_tree.dropIndicatorPosition()
                    == QAbstractItemView.DropIndicatorPosition.BelowItem):
                insert += 1
            order.insert(insert, moved)

        if all(a is b for a, b in zip(order, sprite.states)):
            return                            # ordre inchangé
        sprite.states[:] = order
        if self._project:
            get_dispatcher().save_sprite(sprite)
        QTimer.singleShot(0, lambda: self._refresh_anim_tree(sprite, select=(moved, None)))

    # ── Sprites : import (le reste est porté par AssetLibrary/SPRITES) ──

    def _show_sprite_add_menu(self):
        scheme = self._sprites.folder_scheme(SPRITES.label)
        if scheme is None:
            self._import_sprite()
            return
        menu = QMenu(self)
        menu.setStyleSheet(QSS.menu)
        menu.addAction(label(SPRITES.add_tooltip_key), self._import_sprite)
        menu.addAction(label("assetlibrary.new_folder"),
                       lambda: self._sprites._trees[SPRITES.label]._create_folder(scheme, None))
        menu.exec(self._sprites._sections[SPRITES.label]._btn_add.mapToGlobal(
            self._sprites._sections[SPRITES.label]._btn_add.rect().bottomLeft()))

    def _extract_palette(self, sprite: SpriteAsset):
        """Clic droit « Extraire la palette » : crée (ou met à jour) la banque
        `pal_<sprite>` du catalogue avec les couleurs du PNG du sprite."""
        if not self._project or not sprite.asset:
            return
        ap = self._project.root / sprite.asset
        if not ap.exists():
            get_dispatcher().status(label("sprpanel.extract_no_image"))
            return
        from core.models.gba_color import extract_palette_from_image
        from core.models.palette import PaletteBank
        colors = extract_palette_from_image(ap)
        name = f"pal_{sprite.name}"
        existing = self._project.palettes.get(name)
        if existing:
            # Ré-extraction d'une palette déjà générée : on écrase ses couleurs
            # (action explicite "extraire", régénération attendue).
            existing.colors = colors
            bank = existing
        else:
            bank = PaletteBank(name=name, colors=colors)
        # Passe par le dispatcher : persistance (watcher suspendu) + événement
        # "palettes_changed" pour que le Palette Library se rafraîchisse.
        get_dispatcher().save_palette(bank)
        # Le geste n'a pas d'autre retour visible : on dit ce qui s'est passé et où le retrouver.
        get_dispatcher().status(label("sprpanel.extract_updated" if existing else "sprpanel.extract_created", name=bank.name))

    def _import_sprite(self):
        """Le « + » de la library délègue ici : le dialogue d'import a besoin d'un
        widget parent, que le composant partagé n'a pas à connaître."""
        from .import_png_dialog import import_new_sprite
        sprite = import_new_sprite(self._project, self)
        if sprite is None:
            return
        self._sprites.refresh()
        self._sprites.select(SPRITES.label, sprite)


    # ── Animations : renommage / suppression d'un état ──────────────

    def _on_anim_context_menu(self, pos):
        item = self._anim_tree.itemAt(pos)
        if not item:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple):
            return
        state, sd = data
        if sd is not None:
            return  # pas de menu sur une direction (gérée via le panneau DIRECTIONS)
        menu = QMenu(self)
        menu.setStyleSheet(QSS.menu)
        rename_a = menu.addAction(label('spritelibrary.rename_state'))
        rename_a.setShortcut("F2")                  # affiché ; géré par le QShortcut de l'arbre
        delete_a = menu.addAction(label('spritelibrary.delete_state'))
        can_delete = bool(self._current_sprite) and len(self._current_sprite.states) > 1
        delete_a.setEnabled(can_delete)
        act = menu.exec(self._anim_tree.viewport().mapToGlobal(pos))
        if act == rename_a:
            self._anim_tree.editItem(item, 0)
        elif act == delete_a:
            self._delete_state(state)

    def _rename_current_state(self):
        """F2 : renomme l'état de la ligne courante. Sur une direction, c'est son état qui s'édite (seuls les états ont un nom)."""
        item = self._anim_tree.currentItem()
        if item is not None:
            self._anim_tree.editItem(item.parent() or item, 0)

    def _on_anim_item_text_changed(self, item: QTreeWidgetItem, _col: int):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple) or data[1] is not None:
            return  # seuls les états (pas les directions) sont renommables
        state: AnimState = data[0]
        new_name = item.text(0).strip()
        if not new_name or new_name == state.name:
            self._anim_tree.blockSignals(True)
            item.setText(0, state.name)
            self._anim_tree.blockSignals(False)
            return
        old_name = state.name
        if self._project:
            # self:play_anim("…") dans les scripts suit le renommage.
            from scripting.api import DOMAIN_ANIM
            refs = self._project.rename_lua_refs(DOMAIN_ANIM, old_name, new_name)
            state.name = new_name
            if self._current_sprite:
                get_dispatcher().save_sprite(self._current_sprite)
            self._project._notify_renamed("Animation", old_name, new_name, refs)
        else:
            state.name = new_name
        self._anim_tree.blockSignals(True)
        item.setText(0, state.name)
        self._anim_tree.blockSignals(False)

    def _delete_state(self, state: AnimState):
        if not self._current_sprite or len(self._current_sprite.states) <= 1:
            return
        if QMessageBox.question(
            self, label('common.delete'),
            label('spritelibrary.delete_confirm', name=state.name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        sprite = self._current_sprite
        project = self._project
        get_history().push(RemoveListItemCmd(
            sprite.states, state,
            persist_fn=(lambda: get_dispatcher().save_sprite(sprite)) if project else None,
            label=f"Delete state {state.name}",
        ))
        self._refresh_anim_tree(self._current_sprite)
