"""
maptool.py

Map tools used by QCT Raster Tools' crop / hide zones: drag (or
click-move-click) a rectangle, or click out a polygon, directly on the
map canvas. The shape is drawn live in red as the mouse moves. Both
tools emit finished(QgsGeometry) in the canvas CRS when done, or
cancelled() if the user backs out.

The preview is redrawn with QgsRubberBand.setToGeometry() on every
mouse move, which always repaints the band (adding points one at a time
with doUpdate=False does not, so nothing showed until the end).
"""
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.core import Qgis, QgsGeometry, QgsPointXY, QgsWkbTypes
from qgis.gui import QgsMapTool, QgsRubberBand


def _polygon_geometry_type():
    """Scoped polygon geometry type for this QGIS version.

    QGIS 3.30+ (and every 4.x) moved the enum to Qgis.GeometryType;
    3.16-3.28 only have QgsWkbTypes.GeometryType. Both are scoped, so the
    Qt6 upload scanner accepts either; this just picks the one that exists.
    """
    try:
        return Qgis.GeometryType.Polygon
    except AttributeError:
        return QgsWkbTypes.GeometryType.PolygonGeometry


POLYGON_GEOMETRY = _polygon_geometry_type()

# Red, to match the persistent zone overlays in zones.py
_FILL_COLOR = QColor(220, 0, 0, 50)
_STROKE_COLOR = QColor(220, 0, 0, 230)


def _new_rubber_band(canvas):
    band = QgsRubberBand(canvas, POLYGON_GEOMETRY)
    band.setFillColor(_FILL_COLOR)
    band.setStrokeColor(_STROKE_COLOR)
    band.setWidth(2)
    return band


def _clear_band(band):
    band.reset(POLYGON_GEOMETRY)


def _rectangle_geometry(p1, p2):
    if p1 is None or p2 is None or p1.x() == p2.x() or p1.y() == p2.y():
        return None
    ring = [
        QgsPointXY(p1.x(), p1.y()),
        QgsPointXY(p2.x(), p1.y()),
        QgsPointXY(p2.x(), p2.y()),
        QgsPointXY(p1.x(), p2.y()),
        QgsPointXY(p1.x(), p1.y()),
    ]
    return QgsGeometry.fromPolygonXY([ring])


class RectangleMapTool(QgsMapTool):
    """Rectangle, drawn live.

    Either press-drag-release, or click once, move, and click again.
    Right-click or Escape cancels.
    """

    finished = pyqtSignal(object)  # QgsGeometry, in canvas CRS
    cancelled = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self.rubber_band = _new_rubber_band(canvas)
        self.start_point = None
        self.setCursor(Qt.CursorShape.CrossCursor)

    def canvasPressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self._cancel()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point = event.mapPoint()
        if self.start_point is None:
            self.start_point = QgsPointXY(point)
            _clear_band(self.rubber_band)
        else:
            # Second click of click-move-click mode
            self._finish(point)

    def canvasMoveEvent(self, event):
        if self.start_point is None:
            return
        geom = _rectangle_geometry(self.start_point, event.mapPoint())
        if geom is not None:
            self.rubber_band.setToGeometry(geom)
            self.rubber_band.show()

    def canvasReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.start_point is None:
            return
        point = event.mapPoint()
        if _rectangle_geometry(self.start_point, point) is None:
            # Released where it was pressed: stay in click-move-click mode
            return
        self._finish(point)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()

    def deactivate(self):
        _clear_band(self.rubber_band)
        super().deactivate()

    def _finish(self, end_point):
        geom = _rectangle_geometry(self.start_point, end_point)
        self.start_point = None
        _clear_band(self.rubber_band)
        if geom is not None and not geom.isEmpty():
            self.finished.emit(geom)
        else:
            self.cancelled.emit()

    def _cancel(self):
        self.start_point = None
        _clear_band(self.rubber_band)
        self.cancelled.emit()


class PolygonMapTool(QgsMapTool):
    """Polygon, drawn live, with a moving edge to the cursor.

    Left-click adds a vertex; right-click or Enter finishes (3+
    vertices); Backspace removes the last vertex; Escape cancels.
    """

    finished = pyqtSignal(object)  # QgsGeometry, in canvas CRS
    cancelled = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self.rubber_band = _new_rubber_band(canvas)
        self.points = []
        self.cursor_point = None
        self.setCursor(Qt.CursorShape.CrossCursor)

    def canvasPressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pt = event.mapPoint()
            self.points.append(QgsPointXY(pt.x(), pt.y()))
            self._redraw()
        elif event.button() == Qt.MouseButton.RightButton:
            self._finish()

    def canvasMoveEvent(self, event):
        pt = event.mapPoint()
        self.cursor_point = QgsPointXY(pt.x(), pt.y())
        self._redraw()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._finish()
        elif event.key() == Qt.Key.Key_Backspace and self.points:
            self.points.pop()
            self._redraw()

    def deactivate(self):
        _clear_band(self.rubber_band)
        super().deactivate()

    def _redraw(self):
        preview = list(self.points)
        if self.cursor_point is not None and self.points:
            preview.append(self.cursor_point)
        if len(preview) >= 3:
            geom = QgsGeometry.fromPolygonXY([preview + [preview[0]]])
        elif len(preview) == 2:
            geom = QgsGeometry.fromPolylineXY(preview)
        else:
            _clear_band(self.rubber_band)
            return
        self.rubber_band.setToGeometry(geom)
        self.rubber_band.show()

    def _finish(self):
        if len(self.points) < 3:
            self._cancel()
            return
        ring = list(self.points) + [self.points[0]]
        geom = QgsGeometry.fromPolygonXY([ring])
        self.points = []
        self.cursor_point = None
        _clear_band(self.rubber_band)
        if geom and not geom.isEmpty():
            self.finished.emit(geom)
        else:
            self.cancelled.emit()

    def _cancel(self):
        self.points = []
        self.cursor_point = None
        _clear_band(self.rubber_band)
        self.cancelled.emit()
