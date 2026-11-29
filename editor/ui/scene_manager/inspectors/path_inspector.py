"""Inspecteur d'un itinéraire fixe de scène."""
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QComboBox, QFormLayout, QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget

from core.command_dispatcher import get_dispatcher
from core.history import SetFieldCmd, get_history
from core.models.waypoint_path import PATH_MODES
from ui.common.labels import label


class PathInspector(QWidget):
    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._path = None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self._x = self._spin()
        self._y = self._spin()
        self._x.valueChanged.connect(lambda value: self._set_field("x", value))
        self._y.valueChanged.connect(lambda value: self._set_field("y", value))
        form.addRow(label("pathinsp.origin_x"), self._x)
        form.addRow(label("pathinsp.origin_y"), self._y)
        self._mode = QComboBox()
        for mode in PATH_MODES:
            self._mode.addItem(label(f"pathinsp.{mode}"), mode)
        self._mode.currentIndexChanged.connect(
            lambda index: self._set_field("mode", self._mode.itemData(index)))
        form.addRow(label("pathinsp.mode"), self._mode)
        layout.addLayout(form)
        layout.addWidget(QLabel(label("pathinsp.points")))
        self._rows = QVBoxLayout()
        layout.addLayout(self._rows)
        add = QPushButton(label("pathinsp.add_point"))
        add.clicked.connect(self._add_point)
        layout.addWidget(add)
        layout.addStretch()

    @staticmethod
    def _spin():
        spin = QSpinBox()
        spin.setRange(-32767, 32767)
        return spin

    def load(self, path):
        self._path = path
        self.refresh()

    def refresh(self):
        if self._path is None:
            return
        for spin, value in ((self._x, self._path.x), (self._y, self._path.y)):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)
        self._mode.blockSignals(True)
        self._mode.setCurrentIndex(self._mode.findData(self._path.mode))
        self._mode.blockSignals(False)
        while self._rows.count():
            row = self._rows.takeAt(0)
            row.widget().deleteLater()
        for index, (x, y) in enumerate(self._path.points):
            widget = QWidget()
            line = QHBoxLayout(widget)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(QLabel(str(index + 1)))
            for axis, value in enumerate((x, y)):
                spin = self._spin()
                spin.setValue(value)
                spin.valueChanged.connect(lambda v, i=index, a=axis: self._set_point(i, a, v))
                line.addWidget(spin)
            remove = QPushButton(label("common.delete"))
            remove.clicked.connect(lambda _, i=index: self._remove_point(i))
            line.addWidget(remove)
            self._rows.addWidget(widget)

    def _set_field(self, field, value):
        if self._path is None or value == getattr(self._path, field):
            return
        get_history().push(SetFieldCmd(self._path, field, getattr(self._path, field), value,
                                       persist_fn=get_dispatcher().persist_paths))
        self.changed.emit()

    def _set_point(self, index, axis, value):
        points = list(self._path.points)
        point = list(points[index])
        point[axis] = value
        points[index] = tuple(point)
        self._set_field("points", points)

    def _add_point(self):
        if len(self._path.points) >= 255:
            return
        points = list(self._path.points)
        points.append((points[-1][0] + 16, points[-1][1]) if points else (0, 0))
        self._set_field("points", points)
        self.refresh()

    def _remove_point(self, index):
        points = list(self._path.points)
        points.pop(index)
        self._set_field("points", points)
        self.refresh()
