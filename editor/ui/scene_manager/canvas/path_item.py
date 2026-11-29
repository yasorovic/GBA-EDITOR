"""Tracé et poignées d'un chemin de scène, dans le même repère que la ROM."""
from PyQt6.QtCore import QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QPainterPath, QPainterPathStroker, QPen
from PyQt6.QtWidgets import QGraphicsItem

from core.command_dispatcher import get_dispatcher
from core.history import SetFieldCmd, get_history

_MULTI = Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier


class PathItem(QGraphicsItem):
    def __init__(self, path, snap: bool = False):
        super().__init__()
        self.path = path
        self.snap = snap
        self._preview = None
        self._drag_index = None
        self._selected_points: set[int] = set()  # points visés par Suppr ; vide = la chaîne entière
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setZValue(159)
        self.setPos(path.x, path.y)
        self.setToolTip(path.name)

    def set_snap(self, snap: bool):
        self.snap = snap

    # ── Sélection de points ───────────────────────────────────────
    @property
    def has_selected_points(self) -> bool:
        return bool(self._selected_points)

    def _set_point_selection(self, index: int, additive: bool):
        """Un clic simple isole le point ; Shift/Ctrl l'ajoute ou le retire."""
        if additive:
            self._selected_points ^= {index}
        else:
            self._selected_points = {index}

    def _points_after_delete(self) -> list:
        return [p for i, p in enumerate(self.path.points) if i not in self._selected_points]

    def delete_selected_points(self) -> int:
        """Retire les points visés (un seul edit annulable). Rend leur nombre."""
        if not self._selected_points:
            return 0
        removed = len(self._selected_points)
        self._commit_points(self._points_after_delete())
        self._selected_points = set()
        self._drag_index = None
        return removed

    def _snap_local(self, lx, ly) -> tuple[int, int]:
        """Point en coordonnées LOCALES aimanté, ou simplement arrondi au pixel.

        L'aimantation porte sur la position MONDE (origine + local) : une
        poignée tombe sur la grille 8 px visible, quelle que soit l'origine du
        chemin, qui peut elle-même être hors grille."""
        if not self.snap:
            return round(lx), round(ly)
        ox, oy = self.path.x, self.path.y
        return round((ox + lx) / 8) * 8 - ox, round((oy + ly) / 8) * 8 - oy

    def _points(self):
        return self._preview if self._preview is not None else self.path.points

    def _handle_at(self, pos):
        """Index de la poignée sous `pos`, ou None."""
        for index, (x, y) in enumerate(self.path.points):
            if abs(pos.x() - x) <= 5 and abs(pos.y() - y) <= 5:
                return index
        return None

    def _trace(self):
        trace = QPainterPath()
        points = self._points()
        if points:
            trace.moveTo(*points[0])
            for x, y in points[1:]:
                trace.lineTo(x, y)
        return trace

    def boundingRect(self):
        points = self._points() or [(0, 0)]
        xs, ys = zip(*points)
        return QRectF(min(xs) - 7, min(ys) - 7,
                      max(xs) - min(xs) + 14, max(ys) - min(ys) + 14)

    def shape(self):
        shape = QPainterPathStroker()
        shape.setWidth(8)
        trace = shape.createStroke(self._trace())
        for x, y in self._points():
            trace.addEllipse(x - 5, y - 5, 10, 10)
        if not self._points():
            trace.addEllipse(-5, -5, 10, 10)
        return trace

    def paint(self, painter, option, widget=None):
        color = QColor("#ffffff" if self.isSelected() else "#68c9ff")
        pen = QPen(color, 2)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self._trace())
        if not self._points():
            painter.drawEllipse(-3, -3, 6, 6)
        # Le contour (le pen de la ligne) reste sur TOUS les points, comme à
        # l'origine ; un point visé se distingue par son remplissage vif.
        for index, (x, y) in enumerate(self._points()):
            hit = index == self._drag_index or index in self._selected_points
            painter.setBrush(color if hit else QColor("#26334a"))
            painter.drawEllipse(x - 3, y - 3, 6, 6)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            index = self._handle_at(event.pos())
            if index is not None:
                # Clic sur une poignée : on gère la sélection du point nous-mêmes
                # (Qt ne connaît que l'item entier) et on amorce le glisser.
                self._set_point_selection(index, bool(event.modifiers() & _MULTI))
                self._drag_index = index
                self._preview = list(self.path.points)
                self.setSelected(True)
                self.update()
                event.accept()
                return
            # Clic sur le tracé, pas une poignée : c'est la chaîne qui est visée.
            self._selected_points.clear()
            self.update()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            points = list(self.path.points)
            index = self._handle_at(event.pos())
            if index is not None:
                points.pop(index)
            else:
                if len(points) >= 255:
                    event.accept()
                    return
                points.append(self._snap_local(event.pos().x(), event.pos().y()))
            self._commit_points(points)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _commit_points(self, points):
        path = self.path
        old = list(path.points)
        QTimer.singleShot(0, lambda: get_history().push(
            SetFieldCmd(path, "points", old, points, persist_fn=get_dispatcher().persist_paths)))

    def mouseMoveEvent(self, event):
        if self._drag_index is None:
            super().mouseMoveEvent(event)
            return
        self.prepareGeometryChange()
        self._preview[self._drag_index] = self._snap_local(event.pos().x(), event.pos().y())
        self.update()

    def mouseReleaseEvent(self, event):
        edit = None
        if self._drag_index is not None:
            points = self._preview
            self._preview = None
            self._drag_index = None
            if points != self.path.points:
                edit = (self.path, list(self.path.points), points)
            self.prepareGeometryChange()
            self.update()
        super().mouseReleaseEvent(event)
        if edit is not None:
            self._commit_points(edit[2])
