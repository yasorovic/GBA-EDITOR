"""F2 renomme l'état d'animation de la ligne courante, même quand c'est une de ses directions qui est choisie."""
from __future__ import annotations

from PyQt6.QtGui import QShortcut
from PyQt6.QtWidgets import QLineEdit


def _panel(qapp, tmp_path):
    from core.models.sprite import AnimState, SpriteAsset, StateDirection
    from core.project import Project
    from ui.sprite_editor.sprite_library_panel import SpriteLibraryPanel

    project = Project(tmp_path / "jeu")
    sprite = SpriteAsset(name="Hero", asset="hero.png", states=[
        AnimState(name="Idle", directions=[StateDirection(dir=1), StateDirection(dir=3)])])
    project.sprites.append(sprite)
    panel = SpriteLibraryPanel()
    panel.resize(300, 400)
    panel.load_project(project)
    panel.show()
    panel._current_sprite = sprite
    panel.refresh_anim_tree()
    qapp.processEvents()
    return panel


def test_renommer_depuis_une_direction_edite_le_nom_de_son_etat(qapp, tmp_path):
    panel = _panel(qapp, tmp_path)
    tree = panel._anim_tree
    tree.setCurrentItem(tree.topLevelItem(0).child(1))      # une direction est choisie

    panel._rename_current_state()                            # ce que déclenche F2

    editor = tree.viewport().findChild(QLineEdit)
    assert editor is not None and editor.text() == "Idle"


def test_f2_est_branche_sur_l_arbre_des_etats(qapp, tmp_path):
    panel = _panel(qapp, tmp_path)
    keys = [s.key().toString() for s in panel._anim_tree.findChildren(QShortcut)]
    assert "F2" in keys


def test_un_etat_miroir_ouvre_dabord_sa_direction_editable(qapp, tmp_path):
    from PyQt6.QtCore import Qt
    from core.models.sprite import StateDirection

    panel = _panel(qapp, tmp_path)
    state = panel._current_sprite.states[0]
    mirror = StateDirection(dir=7, mirror_of=3, flip_h=True)
    source = StateDirection(dir=3)
    state.directions = [mirror, source]
    panel._refresh_anim_tree(panel._current_sprite, select=None)

    tree = panel._anim_tree
    parent = tree.topLevelItem(0)
    role = Qt.ItemDataRole.UserRole
    assert parent.child(0).data(0, role)[1] is source
    assert parent.child(1).data(0, role)[1] is mirror
    assert tree.currentItem().data(0, role)[1] is source
    assert state.directions == [mirror, source]

    selected = []
    panel.direction_selected.connect(lambda _state, direction: selected.append(direction))
    tree.setCurrentItem(parent)
    assert selected[-1] is source


def test_ajouter_un_miroir_selectionne_sa_source(qapp):
    from core.models.sprite import AnimState, SpriteAsset, StateDirection
    from ui.sprite_editor.sprite_right_panel import SpriteRightPanel

    source = StateDirection(dir=3)
    state = AnimState(name="Idle", directions=[source])
    panel = SpriteRightPanel()
    panel._sprite = SpriteAsset(name="Hero", asset="hero.png", states=[state])
    panel._state = state
    selected = []
    panel.direction_added.connect(lambda _state, direction: selected.append(direction))

    panel._on_directions_changed([7, 3], True, False)

    assert state.directions[0].mirror_of == 3
    assert selected == [source]


def _sprite_a_b_c():
    from core.models.sprite import AnimState, SpriteAsset, StateDirection
    return SpriteAsset(name="Hero", asset="hero.png", states=[
        AnimState(name="A", directions=[StateDirection(dir=1)]),
        AnimState(name="B", directions=[StateDirection(dir=1)]),
        AnimState(name="C", directions=[StateDirection(dir=1)]),
    ])


class _Drop:
    """Faux QDropEvent : position stubée (la cible vient de `itemAt` monkeypatché)."""
    def position(self):
        from PyQt6.QtCore import QPoint
        self._pt = QPoint(0, 0)
        return self
    def toPoint(self):
        return self._pt
    def setDropAction(self, _a):
        pass
    def accept(self):
        self.accepted = True
    def ignore(self):
        self.accepted = False


def test_glisser_un_etat_le_reordonne_et_persiste(qapp, tmp_path):
    from PyQt6.QtWidgets import QAbstractItemView
    from core.command_dispatcher import get_dispatcher
    from core.project import Project
    from ui.sprite_editor.sprite_library_panel import SpriteLibraryPanel

    project = Project(tmp_path / "jeu")
    sprite = _sprite_a_b_c()
    project.sprites.append(sprite)
    panel = SpriteLibraryPanel()
    panel.load_project(project)
    panel._current_sprite = sprite
    panel.refresh_anim_tree()

    disp = get_dispatcher()
    saved = []
    orig_save = disp.save_sprite
    disp.save_sprite = lambda sp: saved.append(sp)   # aucun dispatcher branché en test
    try:
        tree = panel._anim_tree
        tree.setCurrentItem(tree.topLevelItem(0))    # on glisse A
        tree.itemAt = lambda _pt: tree.topLevelItem(2)  # lâché sur C…
        tree.dropIndicatorPosition = (
            lambda: QAbstractItemView.DropIndicatorPosition.BelowItem)  # …juste en dessous
        panel._on_state_drop(_Drop())
        qapp.processEvents()                         # le refresh différé (singleShot)
    finally:
        disp.save_sprite = orig_save

    # Le modèle a été réordonné et la persistance a bien été déclenchée.
    assert [s.name for s in sprite.states] == ["B", "C", "A"]
    assert saved == [sprite]
    # L'arbre reconstruit reflète le nouvel ordre.
    rebuilt = [panel._anim_tree.topLevelItem(i).text(0) for i in range(3)]
    assert rebuilt == ["B", "C", "A"]


def test_l_ordre_reordonne_survit_au_rechargement(qapp, tmp_path):
    from core.models.sprite import SpriteAsset
    from core.project import Project
    from core.resources.resource_store import ResourceStore

    project = Project(tmp_path / "jeu")
    sprite = _sprite_a_b_c()
    project.sprites.append(sprite)
    sprite.states[:] = [sprite.states[1], sprite.states[2], sprite.states[0]]  # B, C, A
    project.sprites.save(sprite)

    # Relecture à froid depuis le disque : l'ordre des états est conservé.
    fresh = ResourceStore(project.user_library_dir, SpriteAsset)
    fresh.load()
    again = fresh.get("Hero")
    assert again is not None
    assert [s.name for s in again.states] == ["B", "C", "A"]


def test_une_direction_n_est_pas_glissable(qapp, tmp_path):
    from PyQt6.QtCore import Qt
    panel = _panel(qapp, tmp_path)   # un état « Idle », deux directions
    tree = panel._anim_tree
    state_item = tree.topLevelItem(0)
    dir_item = state_item.child(0)
    assert state_item.flags() & Qt.ItemFlag.ItemIsDragEnabled
    assert not (dir_item.flags() & Qt.ItemFlag.ItemIsDragEnabled)
    assert not (dir_item.flags() & Qt.ItemFlag.ItemIsDropEnabled)
