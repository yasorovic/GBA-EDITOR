"""Les sections de la sidebar Script gardent leur état après une recherche."""
from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import QPushButton

from ui.common.theme import C
from scripting.api_reference import get_categories
from ui.script_editor.sidebar_widgets import _Section, _BTN_API, _EntryButton, ApiEntry
from ui.script_editor.sidebar_panel import SidebarPanel


def test_le_filtre_restitue_les_sections_repliees(qapp):
    section = _Section("API", C.ACCENT, expanded=False)
    sub = section.sub_section("Actor")   # une sous-section naît repliée
    sub.add_widget(_EntryButton("  actor:get", _BTN_API, ""))

    section.apply_filter("actor")
    assert section._expanded
    assert sub._expanded

    section.apply_filter("")
    assert not section._expanded
    assert not sub._expanded


def test_entree_api_affiche_retour_et_arguments_sans_tronquer(qapp):
    panel = SidebarPanel()
    entry = next(w for sec in panel._api_sections for sub in sec._body_children()
                 if hasattr(sub, "_body_layout")
                 for w in (sub._body_layout.itemAt(i).widget()
                           for i in range(sub._body_layout.count()))
                 if isinstance(w, ApiEntry) and w.name_label.api_name == "navigation:approach")
    assert entry._details.isHidden()
    assert entry.result_label.text() == "vec2"
    entry.toggle_details()
    assert entry._expanded
    assert [entry._details.layout().itemAt(i).layout().itemAt(0).widget().text()
            for i in range(2)] == ["position", "target"]
    assert entry._details.layout().itemAt(0).layout().itemAt(1).widget().text() == "vec2"
    inserted = []
    panel.snippet_requested.connect(inserted.append)
    entry.name_label.clicked.emit()
    assert inserted == ["navigation:approach()"]
    other = next(w for sec in panel._api_sections for sub in sec._body_children()
                 if hasattr(sub, "_body_layout")
                 for w in (sub._body_layout.itemAt(i).widget()
                           for i in range(sub._body_layout.count()))
                 if isinstance(w, ApiEntry) and w.name_label.api_name == "navigation:keep_distance")
    other.toggle_details()
    assert other._expanded and not entry._expanded
    entry.setParent(None)
    # Largeurs dérivées de la police réelle : la troncature ne dépend pas du
    # jeu de polices de la plateforme (Windows local vs Linux CI).
    full = entry.name_label.fontMetrics().horizontalAdvance("navigation:approach")
    entry.setFixedWidth(full // 2)
    entry.show()
    qapp.processEvents()
    assert "\n" not in entry.name_label.text()
    assert entry.name_label.text() != entry.name_label.api_name
    entry.setFixedWidth(full + 240)
    qapp.processEvents()
    assert entry.name_label.text() == "navigation:approach"


def test_fonctions_et_proprietes_gardent_le_meme_alignement(qapp):
    panel = SidebarPanel()
    entries = {w.name_label.api_name: w for sec in panel._api_sections
               for sub in sec._body_children() if hasattr(sub, "_body_layout")
               for w in (sub._body_layout.itemAt(i).widget()
                         for i in range(sub._body_layout.count())) if isinstance(w, ApiEntry)}
    move = entries["self:move"]
    direction = entries["self.direction"]
    assert move.result_label.text() == ""
    assert direction.result_label.text() == "vec2"
    assert move.layout().contentsMargins().left() == direction.layout().contentsMargins().left()
    assert move._info.isVisibleTo(move) and direction._info.isVisibleTo(direction)
    direction.toggle_details()
    assert direction._expanded and direction._details.layout().count() > 0


def test_details_expliquent_les_arguments_optionnels_et_la_lecture_seule(qapp):
    actor = next(c for c in get_categories() if c["name"] == "Actor")
    get_actor = next(e for e in actor["entries"] if e["doc_anchor"] == "actor-get")
    assert [a[0] for a in get_actor["arguments"]] == ["name", "index"]
    entry = ApiEntry("actor:get", get_actor["return_type"], get_actor["arguments"],
                     "actor:get()", "", description=get_actor["description"])
    assert "transparent" in entry._info.styleSheet()
    entry.toggle_details()
    assert entry._details.layout().itemAt(1).layout().itemAt(0).widget().text() == "index"
    assert "..." not in entry._details.layout().itemAt(2).widget().text()
    assert "transparent" not in entry._info.styleSheet().split(";", 1)[0]
    entry.show()
    qapp.processEvents()
    entry._info.setFocus()
    assert entry._info.hasFocus()
    entry.toggle_details()
    assert not entry._expanded and not entry._info.hasFocus()

    prop = ApiEntry("self.visible", "bool", [], "self.visible", "", property_entry=True,
                    description="Is the sprite displayed?", access="Read Only")
    prop.toggle_details()
    access = prop._details.layout().itemAt(prop._details.layout().count() - 1).widget()
    assert access.text() == "Read Only" and access.font().italic()


def test_filtre_trouve_les_arguments_dune_entree_api(qapp):
    section = _Section("Gameplay", C.ACCENT, expanded=False)
    sub = section.sub_section("Navigation")
    entry = ApiEntry("navigation:approach", "vec2", [("slow_radius", "int", "")],
                     "navigation:approach()", "")
    sub.add_widget(entry)
    section.apply_filter("slow_radius")
    assert not section.isHidden()
    assert not entry.isHidden()


def test_ouvrir_la_sidebar_ne_montre_aucun_chevron_comme_fenetre(qapp):
    class Watch(QObject):
        def __init__(self):
            super().__init__()
            self.orphans = []

        def eventFilter(self, obj, event):
            if (event.type() == QEvent.Type.Show and isinstance(obj, QPushButton)
                    and obj.isWindow() and obj.toolTip()):
                self.orphans.append(obj)
            return False

    watch = Watch()
    qapp.installEventFilter(watch)
    try:
        panel = SidebarPanel()
    finally:
        qapp.removeEventFilter(watch)
    assert not watch.orphans
    assert all(entry.graphicsEffect() is None
               for entry in panel.findChildren(ApiEntry))
