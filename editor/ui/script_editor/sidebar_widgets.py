"""ui/script_editor/sidebar_widgets.py : briques réutilisables de la sidebar (section, sous-section, bouton d'entrée)."""
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QPushButton, QSizePolicy
from PyQt6.QtGui import QFont, QIcon
from PyQt6.QtCore import Qt, QSize, pyqtSignal

from ui.common.theme import C, T
from ui.common.labels import label
from ui.common.tooltip import tooltip
from .colors import _BG, _BG_HDR, _BG_HOVER, _BORDER, _TEXT_DIM, _TEXT_HI, _TEXT_NORM, _C_API, _C_REF, _C_SUB, _C_EVENT, _C_BEHAVIOR, _BG_SEL_REF

_BTN_BASE = (
    f"QPushButton{{color:{_TEXT_DIM};background:none;border:none;"
    f"text-align:left;padding:2px 8px 2px 16px;"
    f"font-family:{T.CODE},{T.MONO};font-size:{T.LG}px;}}"
    f"QPushButton:hover{{color:{_TEXT_HI};background:{_BG_HOVER};}}"
)
_BTN_FILE = (
    f"QPushButton{{color:{_TEXT_DIM};background:none;border:none;"
    f"text-align:left;padding:2px 8px 2px 16px;"
    f"font-family:{T.CODE},{T.MONO};font-size:{T.MD}px;}}"
    f"QPushButton:hover{{color:{_TEXT_HI};background:{_BG_HOVER};}}"
)
_BTN_FILE_SEL = (
    f"QPushButton{{color:{_C_REF};background:{_BG_SEL_REF};border:none;"
    f"text-align:left;padding:2px 8px 2px 16px;"
    f"font-family:{T.CODE},{T.MONO};font-size:{T.MD}px;}}"
    f"QPushButton:hover{{color:{_C_REF};background:{_BG_SEL_REF};}}"
)
_BTN_EVENT_DEFINED = (
    f"QPushButton{{color:{_C_EVENT};background:none;border:none;"
    f"text-align:left;padding:2px 8px 2px 16px;"
    f"font-family:{T.CODE},{T.MONO};font-size:{T.LG}px;font-weight:bold;}}"
    f"QPushButton:hover{{background:{_BG_HOVER};}}"
)
_BTN_API = (
    f"QPushButton{{color:{_C_API};background:none;border:none;"
    f"text-align:left;padding:2px 8px 2px 16px;"
    f"font-family:{T.CODE},{T.MONO};font-size:{T.LG}px;}}"
    f"QPushButton:hover{{color:{_TEXT_HI};background:{_BG_HOVER};}}"
)
_BTN_REF = (
    f"QPushButton{{color:{_C_REF};background:none;border:none;"
    f"text-align:left;padding:2px 8px 2px 16px;"
    f"font-family:{T.CODE},{T.MONO};font-size:{T.LG}px;}}"
    f"QPushButton:hover{{color:{_TEXT_HI};background:{_BG_HOVER};}}"
)
_BTN_BEHAVIOR = (
    f"QPushButton{{color:{_C_BEHAVIOR};background:none;border:none;"
    f"text-align:left;padding:2px 8px 2px 16px;"
    f"font-family:{T.CODE},{T.MONO};font-size:{T.LG}px;}}"
    f"QPushButton:hover{{color:{_TEXT_HI};background:{_BG_HOVER};}}"
)


from scripting.api import EVENT_REGISTRY as _EVENT_META


def _event_tooltip(name: str) -> str:
    meta = _EVENT_META.get(name, {})
    desc = meta.get("desc", "")
    params = meta.get("params", [])
    stub_sig = f"function {name}(" + ", ".join(p["name"] for p in params) + ")"

    return tooltip(title=stub_sig, body=desc, note=label("scrsb.event_tip_note"))


def _group_label(text: str) -> QLabel:
    """Intertitre non cliquable À L'INTÉRIEUR d'une sous-section.

    Distinct de `_Section.sub_label` (qui coiffe une sous-section) : sert à
    séparer des paquets dans une liste déjà repliable — les dossiers de textes,
    par exemple — sans ajouter un troisième niveau de dépliage dans une colonne
    de 200 px."""
    lbl = QLabel(text)
    f = QFont(T.UI, T.XS)
    # Italique et non gras, indenté au-delà du header de sous-section : un
    # intertitre doit se lire comme une ANNOTATION, pas comme un contrôle. En
    # gras et aligné sur le header, un dossier de textes passait pour une
    # sous-section frère de « Textes » au lieu d'une subdivision.
    f.setItalic(True)
    lbl.setFont(f)
    lbl.setStyleSheet(f"color:{_C_SUB};background:{_BG};padding:4px 0 1px 22px;")
    lbl.setFixedHeight(18)
    return lbl


class _Section(QWidget):
    """Section collapsible avec header cliquable."""

    def __init__(self, title: str, color: str, expanded: bool = True, parent=None):
        super().__init__(parent)
        self._expanded = True
        self._pre_filter_expanded: bool | None = None   # état d'avant la recherche
        self.setStyleSheet(f"background:{_BG};")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        hdr = QFrame()
        hdr.setFixedHeight(26)
        hdr.setStyleSheet(
            f"background:{_BG_HDR};border-top:1px solid {_BORDER};"
            f"border-bottom:1px solid {_BORDER};"
        )
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(0, 0, 0, 0)

        self._toggle = QPushButton()
        self._toggle.setStyleSheet(
            f"QPushButton{{color:{color};border:none;background:transparent;"
            f"font-family:{T.UI_STACK};font-size:{T.SM}pt;font-weight:bold;"
            f"text-align:left;padding:0 4px 0 4px;}}"
            f"QPushButton:hover{{background:{_BG_HOVER};}}"
        )
        self._toggle.setIconSize(QSize(T.MD, T.MD))
        self._toggle.setText(f"  {title}")
        self._toggle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle.clicked.connect(self._do_toggle)
        self._color = color
        self._title = title
        self._set_arrow("down")
        hl.addWidget(self._toggle)
        root.addWidget(hdr)

        self._body = QWidget()
        self._body.setStyleSheet(f"background:{_BG};")
        root.addWidget(self._body)
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(0, 2, 0, 4)
        self._body_layout.setSpacing(0)

        if not expanded:
            self._do_toggle()

    def _set_arrow(self, direction: str):
        """direction: "down" (dépliée) ou "right" (repliée) — même triangle
        vectoriel partagé que LibrarySection/QTreeWidget (cf. icons.arrow_icon)."""
        from ui.common import icons
        self._toggle.setIcon(icons.arrow_icon(direction, self._color))

    def _do_toggle(self):
        self._expanded = not self._expanded
        self._body.setVisible(self._expanded)
        self._set_arrow("down" if self._expanded else "right")

    def set_title_and_color(self, title: str, color: str):
        """Change le titre et la couleur d'accent du header (ex: EVENTS ↔
        MODULE selon le contexte du script). Passe par le même chemin que
        __init__ pour que titre, couleur et flèche restent toujours cohérents
        — pas de poke direct sur `_toggle` depuis l'extérieur."""
        self._title = title
        self._color = color
        self._toggle.setStyleSheet(
            f"QPushButton{{color:{color};border:none;background:transparent;"
            f"font-family:{T.UI_STACK};font-size:{T.SM}pt;font-weight:bold;"
            f"text-align:left;padding:0 4px 0 4px;}}"
            f"QPushButton:hover{{background:{_BG_HOVER};}}"
        )
        self._toggle.setText(f"  {title}")
        self._set_arrow("down" if self._expanded else "right")

    def add_widget(self, w: QWidget):
        self._body_layout.addWidget(w)

    def clear_body(self):
        while self._body_layout.count():
            item = self._body_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def sub_label(self, text: str) -> QLabel:
        """Sous-label statique (utilisé pour RÉFÉRENCES)."""
        lbl = QLabel(f"  {text}")
        lbl.setFont(QFont(T.UI, T.XS, QFont.Weight.DemiBold))
        lbl.setStyleSheet(
            f"color:{_C_SUB};background:{_BG_HDR};"
            f"border-bottom:1px solid {_BORDER};padding:3px 0;"
        )
        lbl.setFixedHeight(18)
        self._body_layout.addWidget(lbl)
        return lbl

    def sub_section(self, text: str) -> "_SubSection":
        """Sous-section collapsible (utilisé pour les catégories API)."""
        ss = _SubSection(text)
        self._body_layout.addWidget(ss)
        return ss

    def apply_filter(self, query: str):
        """Filtre par nom : le titre de la section, celui d'une sous-section ou
        le libellé d'une entrée. Un titre qui correspond montre TOUT son
        contenu (« actor » rend la catégorie entière) ; sinon seules les
        entrées qui correspondent restent. Requête vide : tout revient, replié
        ou déplié comme avant la recherche."""
        if not query:
            if self._pre_filter_expanded is not None:
                self._set_expanded(self._pre_filter_expanded)
                self._pre_filter_expanded = None
            self.setVisible(True)
            for w in self._body_children():
                if isinstance(w, _SubSection):
                    w.apply_filter("", False)
                else:
                    w.setVisible(True)
            return
        if self._pre_filter_expanded is None:
            self._pre_filter_expanded = self._expanded
        section_hit = query in self._title.lower()
        any_hit = section_hit
        for w in self._body_children():
            if isinstance(w, _SubSection):
                hit = w.apply_filter(query, section_hit)
            elif isinstance(w, (_EntryButton, ApiEntry)):
                hit = section_hit or query in w.search_text
                w.setVisible(hit)
            else:                       # intertitre : suit le titre seul
                hit = False
                w.setVisible(section_hit)
            any_hit = any_hit or hit
        self.setVisible(any_hit)
        if any_hit:
            self._set_expanded(True)

    def _body_children(self):
        return [self._body_layout.itemAt(i).widget()
                for i in range(self._body_layout.count())
                if self._body_layout.itemAt(i).widget()]

    def _set_expanded(self, expanded: bool):
        if self._expanded != expanded:
            self._do_toggle()


class _SubSection(QWidget):
    """Sous-section collapsible (catégories API, ou dossiers du file tree si icon_key donné)."""

    def __init__(self, title: str, expanded: bool = False, icon_key: str | None = None, parent=None):
        super().__init__(parent)
        self._expanded = True
        self._pre_filter_expanded: bool | None = None   # état d'avant la recherche
        self.setStyleSheet(f"background:{_BG};")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # En-tête cliquable en une pièce (arrow + icône + titre) — même
        # grammaire que LibrarySection (widgets.py) : un conteneur qui porte le
        # survol/le clic, pas un QPushButton dont l'icône serait disputée
        # entre le dossier et la flèche.
        hdr = QWidget()
        hdr.setObjectName("subToggle")
        hdr.setFixedHeight(20)
        hdr.setCursor(Qt.CursorShape.PointingHandCursor)
        hdr.setStyleSheet(
            f"QWidget#subToggle{{background:{_BG_HDR};}}"
            f"QWidget#subToggle:hover{{background:{_BG_HOVER};}}"
        )
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(4, 0, 4, 0)
        hl.setSpacing(4)

        self._arrow_lbl = QLabel()
        self._arrow_lbl.setFixedWidth(T.MD)
        self._arrow_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hl.addWidget(self._arrow_lbl)

        if icon_key:
            from ui.common.icons import get as _ico, COLOR_FOLDER
            icon_lbl = QLabel()
            icon_lbl.setPixmap(_ico(icon_key, COLOR_FOLDER).pixmap(QSize(13, 13)))
            hl.addWidget(icon_lbl)

        title_lbl = QLabel(title)
        title_lbl.setStyleSheet(
            f"color:{_TEXT_NORM};background:transparent;"
            f"font-family:{T.UI_STACK};font-size:{T.SM}pt;font-weight:bold;"
        )
        hl.addWidget(title_lbl, 1)

        # Sans ça, survoler l'icône/le titre enverrait un Leave au conteneur :
        # survol clignotant (cf. LibrarySection, même remarque).
        for lbl in (self._arrow_lbl, title_lbl):
            lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        hdr.mousePressEvent = lambda e: self._do_toggle()

        self._title = title
        self._set_arrow("down")
        root.addWidget(hdr)

        self._body = QWidget()
        self._body.setStyleSheet(f"background:{_BG};")
        root.addWidget(self._body)
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(0, 0, 0, 0)
        self._body_layout.setSpacing(0)

        if not expanded:
            self._do_toggle()

    def _set_arrow(self, direction: str):
        """direction: "down" (dépliée) ou "right" (repliée) — même triangle
        vectoriel partagé que LibrarySection/QTreeWidget (cf. icons.arrow_icon)."""
        from ui.common import icons
        icon = icons.arrow_icon(direction, _C_SUB)
        self._arrow_lbl.setPixmap(icon.pixmap(QSize(T.MD, T.MD)))

    def _do_toggle(self):
        self._expanded = not self._expanded
        self._body.setVisible(self._expanded)
        self._set_arrow("down" if self._expanded else "right")

    def add_widget(self, w: QWidget):
        self._body_layout.addWidget(w)

    def apply_filter(self, query: str, parent_hit: bool) -> bool:
        """Cf. `_Section.apply_filter`. Rend True si la sous-section reste visible."""
        children = [self._body_layout.itemAt(i).widget()
                    for i in range(self._body_layout.count())
                    if self._body_layout.itemAt(i).widget()]
        if not query:
            for w in children:
                w.setVisible(True)
            self.setVisible(True)
            if self._pre_filter_expanded is not None:
                self._set_expanded(self._pre_filter_expanded)
                self._pre_filter_expanded = None
            return True
        if self._pre_filter_expanded is None:
            self._pre_filter_expanded = self._expanded
        all_hit = parent_hit or query in self._title.lower()
        any_hit = all_hit
        for w in children:
            hit = all_hit or (isinstance(w, (_EntryButton, ApiEntry)) and query in w.search_text)
            w.setVisible(hit)
            any_hit = any_hit or hit
        self.setVisible(any_hit)
        if any_hit:
            self._set_expanded(True)
        return any_hit

    def _set_expanded(self, expanded: bool):
        if self._expanded != expanded:
            self._do_toggle()


class _EntryButton(QPushButton):
    """Bouton d'entrée sidebar avec tooltip riche, icône optionnelle (ui/icons.py)."""

    def __init__(self, label: str, style: str, tooltip_html: str,
                 icon_key: str | None = None, icon_color: str | None = None, parent=None):
        super().__init__(label, parent)
        self.search_text = label.strip().lower()    # ce que la recherche compare
        self.setFont(QFont(T.CODE, T.MD))
        self.setFixedHeight(22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(style)
        self.setToolTip(tooltip_html)
        self._icon_key = icon_key
        if icon_key:
            self.setIconSize(QSize(15, 15))
            self.set_icon_color(icon_color or _TEXT_DIM)

    def set_icon_color(self, color: str):
        """Recolore l'icône — QSS ne peut pas teinter un QIcon, contrairement au texte."""
        if self._icon_key:
            from ui.common.icons import get as _ico
            self.setIcon(_ico(self._icon_key, color))


class _ApiName(QLabel):
    """Nom compact, avec forme intégrale dans le détail et l'infobulle."""

    clicked = pyqtSignal()

    def __init__(self, name: str):
        super().__init__(name)
        self.api_name = name
        self.setWordWrap(False)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        font = QFont(T.CODE)
        font.setPixelSize(T.MD)
        self.setFont(font)
        self.setStyleSheet(
            f"QLabel{{color:{_C_API};background:transparent;}}"
            f"QLabel:hover{{color:{_TEXT_HI};}}"
        )

    def resizeEvent(self, event):
        name = self.fontMetrics().elidedText(
            self.api_name, Qt.TextElideMode.ElideRight, self.width())
        if self.text() != name:
            self.setText(name)
        super().resizeEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
        else:
            super().keyPressEvent(event)


class ApiEntry(QWidget):
    """Ligne compacte ; le bouton d'information ouvre le détail de l'API."""

    snippet_requested = pyqtSignal(str)
    expanded = pyqtSignal(object)

    def __init__(self, name: str, return_type: str, arguments: list[tuple[str, str, str]],
                 snippet: str, tooltip_html: str, parent=None, property_entry: bool = False,
                 description: str = "", access: str = ""):
        super().__init__(parent)
        self.search_text = (name + " " + " ".join(arg[0] for arg in arguments)).lower()
        self._snippet = snippet
        self._arguments = arguments
        self._property_entry = property_entry
        self._description = description
        self._access = access
        self._expanded = False
        self._hovered = False
        self.setObjectName("apiEntry")
        self.setStyleSheet(
            f"QWidget#apiEntry{{background:{_BG};border:none;}}"
            f"QWidget#apiEntry:hover{{background:{_BG_HOVER};}}"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 1, 7, 1)
        root.setSpacing(0)
        head = QHBoxLayout()
        head.setSpacing(5)
        self.name_label = _ApiName(name)
        self.name_label.setToolTip(tooltip_html)
        self.name_label.clicked.connect(lambda: self.snippet_requested.emit(self._snippet))
        head.addWidget(self.name_label, 1)
        self.result_label = QLabel(return_type if return_type != "void" else "")
        result_font = QFont(T.CODE)
        result_font.setPixelSize(T.SM)
        self.result_label.setFont(result_font)
        self.result_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.result_label.setStyleSheet(f"color:{_TEXT_DIM};background:transparent;border:none;")
        self.result_label.setToolTip(tooltip_html)
        head.addWidget(self.result_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self._info = QPushButton("?")
        self._info.setFixedSize(20, 22)
        info_font = QFont(T.UI)
        info_font.setPixelSize(T.LG)
        info_font.setBold(True)
        self._info.setFont(info_font)
        self._info.setCursor(Qt.CursorShape.PointingHandCursor)
        self._info.setToolTip(tooltip_html)
        self._info.clicked.connect(self.toggle_details)
        head.addWidget(self._info)
        root.addLayout(head)
        self._details = QWidget()
        self._details.setStyleSheet(
            f"background:{_BG_HDR};border:none;border-left:2px solid {_C_API};"
        )
        body = QVBoxLayout(self._details)
        body.setContentsMargins(9, 7, 7, 8)
        body.setSpacing(3)
        root.addWidget(self._details)
        self._details.hide()
        self._update_info_style()

    def _update_info_style(self):
        color = _C_API if self._expanded else _TEXT_DIM if self._hovered else "transparent"
        self._info.setStyleSheet(
            f"QPushButton{{color:{color};border:none;background:transparent;}}"
            f"QPushButton:hover,QPushButton:focus{{color:{_C_API};background:{_BG_HOVER};}}"
        )

    def enterEvent(self, event):
        self._hovered = True
        self._update_info_style()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._update_info_style()
        super().leaveEvent(event)

    def _populate_details(self):
        layout = self._details.layout()
        for arg_name, arg_type, explanation in self._arguments:
            row = QHBoxLayout()
            name = QLabel(arg_name)
            name.setFont(QFont(T.CODE, T.XS))
            name.setStyleSheet(f"color:{_TEXT_NORM};background:transparent;border:none;")
            name.setToolTip(explanation)
            row.addWidget(name, 1)
            if arg_type:
                typ = QLabel(arg_type)
                typ.setFont(QFont(T.CODE, T.XS))
                typ.setStyleSheet(f"color:{_TEXT_DIM};background:transparent;border:none;")
                typ.setToolTip(explanation)
                row.addWidget(typ)
            layout.addLayout(row)
        if self._description:
            summary = self._description.split(". ", 1)[0].strip()
            description = QLabel(summary)
            description.setWordWrap(True)
            font = QFont(T.UI)
            font.setPixelSize(T.MD)
            description.setFont(font)
            description.setStyleSheet(f"color:{_TEXT_DIM};background:transparent;border:none;")
            description.setToolTip(self._description)
            layout.addWidget(description)
        if self._access:
            access = QLabel(self._access)
            access_font = QFont(T.UI, T.SM)
            access_font.setItalic(True)
            access.setFont(access_font)
            access.setStyleSheet(f"color:{_C_REF};background:transparent;border:none;")
            layout.addWidget(access)

    def toggle_details(self):
        self._expanded = not self._expanded
        if self._expanded and self._details.layout().count() == 0:
            self._populate_details()
        self._details.setVisible(self._expanded)
        self._update_info_style()
        if self._expanded:
            self.expanded.emit(self)
        else:
            self._info.clearFocus()

    def collapse(self):
        if self._expanded:
            self.toggle_details()
