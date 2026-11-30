"""ui/sprite_editor/sprite_right_panel.py : panneau droit : propriétés, collision, anim settings."""
from __future__ import annotations

from typing import Optional

from PyQt6.QtWidgets import QWidget, QVBoxLayout, QFrame, QLabel, QScrollArea
from PyQt6.QtGui import QFont
from PyQt6.QtCore import Qt, QSize, pyqtSignal

from ui.common.deferred_writes import schedule_save
from ui.common.theme import C, T
from ui.common.responsive import InspectorScrollArea
from ui.common.widgets import W, CollapsibleCard, HoverIconButton, BTN_ICON
from ui.common.labels import label
from ui.common.tooltip import tooltip
from core.models.sprite import AnimFrame, AnimState, SpriteAsset, StateDirection
from core.project import Project
from core.models.sprite import (
    FRAME_SIZE_MIN, FRAME_SIZE_MAX, snap_frame_size, resolve_direction_mirrors,
)
from core.command_dispatcher import get_dispatcher
from .direction_widget import DirectionWidget

class SpriteRightPanel(QWidget):
    """
    Panneau droit : header (nom éditable) + paramètres sprite + widget directionnel.
    """

    sprite_changed   = pyqtSignal()
    direction_added  = pyqtSignal(object, object)  # AnimState, StateDirection nouvellement ajoutée
    image_changed    = pyqtSignal()                # source du sprite changée — recharger le centre
    palettes_changed = pyqtSignal()                # PAL_BANK mutée (grille) — rafraîchir la bande de preview

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(220)
        self.setMaximumWidth(440)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"{type(self).__name__}{{background:{C.BG_PANEL}; border-left:1px solid {C.BORDER_DARK};}}"
        )
        self._project: Optional[Project] = None
        self._sprite:  Optional[SpriteAsset] = None
        self._state:   Optional[AnimState] = None
        self._blocking = False
        self._build()

    # ── Construction ──────────────────────────────────────────────

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Header : nom du sprite — composant partagé (voir ui/widgets.py),
        # même template/couleurs/renommage que Scene Manager, Sound Mixer, Script Editor.
        from ui.common.widgets import AssetHeaderBar
        self._header = AssetHeaderBar()
        self._header.renamed.connect(self._on_name_changed)
        root.addWidget(self._header)

        # ── Contenu scrollable ────────────────────────────────────
        scroll = InspectorScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(
            f"QScrollArea{{background:{C.BG_PANEL}; border:none;}}"
        )

        content = QWidget()
        content.setStyleSheet(f"background:{C.BG_PANEL};")
        self._content_layout = QVBoxLayout(content)
        # Même gabarit que le SceneInspector et l'inspecteur de fonds : des CollapsibleCard espacées de 6 px.
        self._content_layout.setContentsMargins(8, 8, 8, 8)
        self._content_layout.setSpacing(6)

        self._build_params()
        self._build_direction()
        self._build_palette()

        self._content_layout.addStretch()
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

    def _card(self, title: str) -> CollapsibleCard:
        card = CollapsibleCard(title)
        self._content_layout.addWidget(card)
        return card

    def _build_params(self):
        lay = self._card(label("sprpanel.canvas_size")).body_layout

        # Frame W / H : taille DESSINÉE libre, multiple de 8 de 8 à 64. Le
        # matériel, lui, voit la forme OAM qui la contient (affichée en dessous).
        self._sp_w = W.spinbox(16, min_v=FRAME_SIZE_MIN, max_v=FRAME_SIZE_MAX, step=8)
        self._sp_h = W.spinbox(16, min_v=FRAME_SIZE_MIN, max_v=FRAME_SIZE_MAX, step=8)
        self._sp_w.valueChanged.connect(self._on_frame_w_changed)
        self._sp_h.valueChanged.connect(self._on_frame_h_changed)
        self._sp_w.setToolTip(tooltip(
            title=label("sprpanel.frame_width"), body=label("sprpanel.frame_size_tip")
        ))
        self._sp_h.setToolTip(tooltip(
            title=label("sprpanel.frame_height"), body=label("sprpanel.frame_size_tip")
        ))
        W.pair(label("common.frame"), "W", C.AXIS_X, self._sp_w, "H", C.AXIS_Y, self._sp_h, lay)

        # Forme OAM retenue : ce que le matériel lit réellement (un OBJ). La frame
        # est complétée de transparent jusqu'à cette forme au build.
        self._lbl_oam = QLabel("")
        self._lbl_oam.setFont(QFont(T.MONO, T.SM))
        self._lbl_oam.setStyleSheet(f"color:{C.TEXT_DIM}; background:transparent;")
        self._lbl_oam.setToolTip(tooltip(
            title=label("sprpanel.oam_form"), body=label("sprpanel.oam_form_tip")
        ))
        W.row(label("sprpanel.oam_form"), self._lbl_oam, lay)

        lay = self._card(label("sprpanel.animation")).body_layout

        self._sp_speed = W.spinbox(8, min_v=1, max_v=120)
        self._sp_speed.setToolTip(tooltip(
            title=label("common.speed"), body=label("sprpanel.speed_tip")
        ))
        self._sp_speed.valueChanged.connect(self._on_speed_changed)

        # Vitesse + boucle sur UNE ligne : la boucle est une icône cochable (allumée = boucle).
        self._chk_loop = HoverIconButton("loop", C.TEXT_DIM, C.ACCENT, checked=C.ACCENT)
        self._chk_loop.setCheckable(True)
        self._chk_loop.setStyleSheet(BTN_ICON)
        self._chk_loop.setFixedSize(26, 26)
        self._chk_loop.setIconSize(QSize(18, 18))
        self._chk_loop.setToolTip(tooltip(
            title=label("common.loop"), body=label("sprpanel.loop_tip")
        ))
        self._chk_loop.setChecked(True)
        speed_row = W.row(label("common.speed"), self._sp_speed, lay)
        speed_row.parentWidget().layout().addWidget(self._chk_loop)
        self._chk_loop.toggled.connect(self._on_loop_changed)

    def _build_direction(self):
        lay = self._card(label("sprpanel.directions")).body_layout
        self._dir_widget = DirectionWidget()
        self._dir_widget.directions_changed.connect(self._on_directions_changed)
        lay.addWidget(self._dir_widget)

    def _build_palette(self):
        from ui.common.palette_slot_grid import PaletteSlotGridAsset
        lay = self._card(label("sprpanel.palette")).body_layout

        # Grille unifiée (modèle scène/background) : les sous-palettes de la
        # PAL_BANK du sprite — dérivées du PNG grisées + overridables, « + » pour
        # ajouter une banque du catalogue. La palette active de PEINTURE/preview se
        # choisit dans la bande en tête du canvas.
        self._pal_grid = PaletteSlotGridAsset(C.ACCENT_WARM)
        self._pal_grid.scene_add.connect(self._on_pal_add)
        self._pal_grid.scene_replace.connect(self._on_pal_replace)
        self._pal_grid.scene_remove.connect(self._on_pal_remove)
        self._pal_grid.asset_override.connect(self._on_pal_override)
        self._pal_grid.asset_restore.connect(self._on_pal_restore)
        lay.addWidget(self._pal_grid)

        self._btn_import = W.btn_accent(label("sprpanel.import_replace"))
        self._btn_import.setToolTip(tooltip(
            title=label("sprpanel.import_replace_title"), body=label("sprpanel.import_replace_tip")
        ))
        self._btn_import.clicked.connect(self._on_replace_image)
        lay.addWidget(self._btn_import)

    def refresh_palette_catalog(self):
        """Re-lit le catalogue de palettes du projet dans la grille — appelé
        quand l'écran redevient visible, une palette ayant pu changer dans
        l'écran Palettes entre-temps."""
        self._reload_palettes()

    # ── Grille de palettes (sous-palettes de la PAL_BANK) ─────────
    def _reload_palettes(self):
        from ui.common.asset_palette_view import sprite_palette_view
        view = sprite_palette_view(self._sprite)
        catalog = list(self._project.palettes) if self._project else []
        self._pal_grid.load(view, catalog)

    def _pal_mutated(self):
        """Persiste + rafraîchit la grille et le centre (bande de preview)."""
        get_dispatcher().save_sprite(self._sprite)
        self._reload_palettes()
        self.palettes_changed.emit()

    def _on_pal_add(self, name: str):
        if not self._sprite or not self._project:
            return
        bank = self._project.get_palette(name)
        if bank and self._sprite.add_palette_colors(bank.colors) >= 0:
            self._pal_mutated()

    def _on_pal_replace(self, idx: int, name: str):
        if not self._sprite or not self._project or not (0 <= idx < len(self._sprite.palettes)):
            return
        bank = self._project.get_palette(name)
        if bank:
            self._sprite.replace_palette(idx, bank.colors)
            self._pal_mutated()

    def _on_pal_override(self, entry, name: str):
        if not self._sprite or not self._project:
            return
        bank = self._project.get_palette(name)
        if bank:
            self._sprite.override_palette(entry.idx, name, bank.colors)
            self._pal_mutated()

    def _on_pal_restore(self, entry):
        if self._sprite:
            self._sprite.restore_palette(entry.idx)
            self._pal_mutated()

    def _on_pal_remove(self, idx: int):
        if (self._sprite and 0 <= idx < len(self._sprite.palettes)
                and len(self._sprite.palettes) > 1):
            self._sprite.remove_palette(idx)
            self._pal_mutated()

    def _on_replace_image(self):
        """Remplace le fichier image du sprite courant (ré-encodage non-destructif)."""
        if not self._sprite or not self._project:
            return
        from .import_png_dialog import replace_sprite_image
        if replace_sprite_image(self._project, self._sprite, self):
            self._after_image_change()

    def _after_image_change(self):
        get_dispatcher().save_sprite(self._sprite)
        self._reload_palettes()
        self.image_changed.emit()

    # ── API publique ──────────────────────────────────────────────

    def load_sprite(self, sprite: SpriteAsset, project: Project):
        self._project = project
        self._sprite  = sprite
        if sprite is None:                  # sélection vidée : les gestionnaires testent déjà `_sprite`
            self._state = None
            return
        self._state   = sprite.states[0] if sprite.states else None
        self._blocking = True

        self._header.set_header("sprite", label("common.sprite"), sprite.name)

        # Frame size (taille dessinée) + forme OAM retenue
        self._sp_w.setValue(sprite.frame_w)
        self._sp_h.setValue(sprite.frame_h)
        self._refresh_oam_label()

        # Animation (premier state)
        if self._state:
            self._sp_speed.setValue(self._state.speed)
            self._chk_loop.setChecked(self._state.loop)
            self._dir_widget.load(self._state)

        # Grille des sous-palettes (PAL_BANK du sprite)
        self._reload_palettes()

        self._blocking = False

    def load_state(self, state: AnimState):
        """Met à jour les paramètres d'animation pour l'état sélectionné."""
        self._state = state
        self._blocking = True
        self._sp_speed.setValue(state.speed)
        self._chk_loop.setChecked(state.loop)
        self._dir_widget.load(state)
        self._blocking = False

    # ── Helpers ───────────────────────────────────────────────────

    def _refresh_oam_label(self):
        """Affiche la forme OAM (padded) que le matériel lira pour la taille
        dessinée courante. Égale la frame quand celle-ci est déjà une forme OAM."""
        if not self._sprite:
            return
        ow, oh = self._sprite.oam_dims
        self._lbl_oam.setText(f"{ow}×{oh}")

    def _save(self):
        # Un champ qu'on tourne (vitesse d'animation…) passe ici à chaque cran : le sidecar s'écrit après un silence (cf.
        # `ui/common/deferred_writes.py`) ; les canvas de scène, eux, sont prévenus tout de suite (rien ne relit le disque).
        if self._sprite and self._project:
            schedule_save(self._project.sprites, self._sprite)
            get_dispatcher()._emit("scene_sprites_changed")
            self.sprite_changed.emit()

    # ── Slots ─────────────────────────────────────────────────────

    def _on_name_changed(self, new_name: str):
        if self._blocking or not self._sprite or not self._project:
            return
        new_name = new_name.strip()
        if new_name and new_name != self._sprite.name:
            get_dispatcher().rename_sprite(self._sprite, new_name)
            self.sprite_changed.emit()

    def _on_frame_w_changed(self, value: int):
        self._apply_frame_size(self._sp_w, value, is_width=True)

    def _on_frame_h_changed(self, value: int):
        self._apply_frame_size(self._sp_h, value, is_width=False)

    def _apply_frame_size(self, spin, value: int, is_width: bool):
        if self._blocking or not self._sprite:
            return
        snapped = snap_frame_size(value)
        if snapped != value:
            # Une saisie hors multiple de 8 est ramenée à la grille sans
            # redéclencher le slot (cf. blocage ci-dessous).
            self._blocking = True
            spin.setValue(snapped)
            self._blocking = False
        if is_width:
            self._sprite.frame_w = snapped
        else:
            self._sprite.frame_h = snapped
        self._refresh_oam_label()
        self._save()

    def _on_speed_changed(self, value: int):
        if self._blocking or not self._state:
            return
        self._state.speed = value
        self._save()

    def _on_loop_changed(self, checked: bool):
        if self._blocking or not self._state:
            return
        self._state.loop = checked
        self._save()

    def _on_directions_changed(self, active_dirs: list, h_mirror: bool, v_mirror: bool):
        if self._blocking or not self._state or not self._sprite:
            return
        # Reconstruire les StateDirection depuis la sélection
        dir_map = {sd.dir: sd for sd in self._state.directions}
        added_dirs = [d for d in active_dirs if d not in dir_map]
        mirrors = resolve_direction_mirrors(active_dirs, h_mirror, v_mirror)

        new_dirs = []
        for d in active_dirs:
            existing = dir_map.get(d)
            if d in mirrors:
                src, fh, fv = mirrors[d]
                new_dirs.append(StateDirection(
                    dir=d,
                    frames=existing.frames if existing else [AnimFrame()],
                    flip_h=fh, flip_v=fv,
                    mirror_of=src,
                ))
            else:
                new_dirs.append(existing or StateDirection(
                    dir=d, frames=[AnimFrame()],
                ))

        self._state.directions = new_dirs or [StateDirection()]
        self._save()

        # Une direction tout juste creee devient visible immediatement. Si
        # c'est un miroir, ouvrir sa source pour garder le canvas editable.
        if added_dirs:
            selected_dir = mirrors[added_dirs[0]][0] if added_dirs[0] in mirrors else added_dirs[0]
            added_sd = next((d for d in self._state.directions if d.dir == selected_dir), None)
            if added_sd is not None:
                self.direction_added.emit(self._state, added_sd)
