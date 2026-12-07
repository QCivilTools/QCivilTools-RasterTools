"""
zones.py

Multi-zone boundary widget for QCT Raster Tools (crop zones and hide
zones in dialog.py).

A ZoneGroup holds any number of polygon zones. Each zone is drawn on
the map as a box or polygon, or taken from an existing layer, and
stays visible on the map canvas as a red overlay until it is removed.
Crop zones get a light red fill; hide zones get a dashed outline and a
heavier red fill. Zones are handed back as WKT in whatever CRS the
caller asks for, and core.build_cutline_wkt() combines them into one
GDAL cutline.
"""
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)
from qgis.core import (
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProject,
    QgsVectorLayer,
)
from qgis.gui import QgsRubberBand

from .maptool import POLYGON_GEOMETRY, PolygonMapTool, RectangleMapTool

ROLE_CROP = "crop"
ROLE_HIDE = "hide"

_RED = QColor(220, 0, 0, 230)
_CROP_FILL = QColor(220, 0, 0, 35)
_HIDE_FILL = QColor(220, 0, 0, 110)


def is_polygon_layer(layer):
    """True for a vector layer of polygons, on QGIS 3.16 through 4.x."""
    if not isinstance(layer, QgsVectorLayer):
        return False
    gtype = layer.geometryType()
    try:
        return gtype == POLYGON_GEOMETRY
    except TypeError:
        return int(gtype) == 2  # stable integer value of the polygon type


def layer_boundary_geometry(layer):
    """Boundary of one layer as a QgsGeometry, in the layer's CRS.

    Polygon vector layers give their actual features, unioned together.
    Other layers (rasters, points, lines) give their rectangular extent.
    Returns None if a polygon layer has no usable features.
    """
    if is_polygon_layer(layer):
        geoms = [
            f.geometry() for f in layer.getFeatures()
            if f.hasGeometry() and not f.geometry().isEmpty()
        ]
        if not geoms:
            return None
        return QgsGeometry.unaryUnion(geoms)
    return QgsGeometry.fromRect(layer.extent())


def _transformed(geom, src_crs, dst_crs):
    g = QgsGeometry(geom)
    if src_crs is not None and src_crs.isValid() and dst_crs.isValid() and src_crs != dst_crs:
        g.transform(QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance()))
    return g


class ZoneGroup(QGroupBox):
    """A list of crop or hide zones, with draw-on-map and from-layer inputs."""

    zones_changed = pyqtSignal()  # emitted whenever a zone is added or removed

    def __init__(self, iface, title, role, parent=None):
        super().__init__(title, parent)
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.role = role

        self._zones = []  # dicts: geom, crs, label, band
        self._counter = 0
        self._overlays_visible = True
        self._active_maptool = None
        self._previous_maptool = None

        self._build_ui()
        self.canvas.destinationCrsChanged.connect(self._redraw_all)

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self):
        layout = QVBoxLayout(self)

        self.list_zones = QListWidget(self)
        self.list_zones.setMaximumHeight(90)
        layout.addWidget(self.list_zones)

        draw_row = QHBoxLayout()
        self.btn_draw_box = QPushButton("Draw box", self)
        self.btn_draw_box.clicked.connect(lambda: self._start_draw("box"))
        self.btn_draw_polygon = QPushButton("Draw polygon", self)
        self.btn_draw_polygon.clicked.connect(lambda: self._start_draw("polygon"))
        self.btn_remove = QPushButton("Remove selected", self)
        self.btn_remove.clicked.connect(self._remove_selected)
        self.btn_clear = QPushButton("Clear all", self)
        self.btn_clear.clicked.connect(self.clear_all)
        for b in (self.btn_draw_box, self.btn_draw_polygon, self.btn_remove, self.btn_clear):
            draw_row.addWidget(b)
        layout.addLayout(draw_row)

        layer_row = QHBoxLayout()
        layer_row.addWidget(QLabel("From layer:", self))
        self.combo_layer = QComboBox(self)
        self.combo_layer.setMinimumWidth(160)
        layer_row.addWidget(self.combo_layer, 1)
        self.btn_refresh_layers = QPushButton("Refresh", self)
        self.btn_refresh_layers.clicked.connect(self.refresh_layers)
        layer_row.addWidget(self.btn_refresh_layers)
        self.btn_add_layer = QPushButton("Add as zone", self)
        self.btn_add_layer.clicked.connect(self._add_from_layer)
        layer_row.addWidget(self.btn_add_layer)
        layout.addLayout(layer_row)

        self.refresh_layers()
        self._refresh_list()

    def refresh_layers(self):
        current = self.combo_layer.currentData()
        self.combo_layer.clear()
        for lyr in QgsProject.instance().mapLayers().values():
            self.combo_layer.addItem(lyr.name(), lyr.id())
        if current:
            idx = self.combo_layer.findData(current)
            if idx >= 0:
                self.combo_layer.setCurrentIndex(idx)

    def _refresh_list(self):
        self.list_zones.clear()
        if not self._zones:
            self.list_zones.addItem("(none)")
        for zone in self._zones:
            self.list_zones.addItem(zone["label"])
        self.zones_changed.emit()

    # ------------------------------------------------------------------
    # Drawing on the map
    # ------------------------------------------------------------------
    def _start_draw(self, kind):
        self.cancel_active_maptool()
        self._previous_maptool = self.canvas.mapTool()
        if kind == "box":
            tool = RectangleMapTool(self.canvas)
            hint = "Drag a rectangle (or click, move, click). Right-click or Escape to cancel."
        else:
            tool = PolygonMapTool(self.canvas)
            hint = ("Left-click to add vertices; right-click or Enter to finish, "
                    "Backspace to undo a vertex, Escape to cancel.")

        tool.finished.connect(lambda geom, k=kind: self._on_drawn(geom, k))
        tool.cancelled.connect(self._restore)
        tool.deactivated.connect(self._on_tool_deactivated)
        self._active_maptool = tool
        self.canvas.setMapTool(tool)
        self.window().hide()
        what = "crop" if self.role == ROLE_CROP else "hide"
        self.iface.messageBar().pushInfo(f"QCT Raster Tools — draw {what} zone", hint)

    def _on_drawn(self, geom, kind):
        crs = self.canvas.mapSettings().destinationCrs()
        self._restore()
        self._counter += 1
        label = f"{'Box' if kind == 'box' else 'Polygon'} {self._counter} ({crs.authid()})"
        self._add_zone(geom, crs, label)

    def _restore(self):
        """Put the previous map tool back and bring the dialog back up."""
        tool = self._active_maptool
        self._active_maptool = None  # set first so _on_tool_deactivated ignores this switch
        if tool is not None:
            if self._previous_maptool is not None:
                self.canvas.setMapTool(self._previous_maptool)
            else:
                self.canvas.unsetMapTool(tool)
        self._show_window()

    def _on_tool_deactivated(self):
        # The user picked another map tool (e.g. Pan) mid-draw: don't
        # leave the dialog hidden.
        if self._active_maptool is None:
            return
        self._active_maptool = None
        self._show_window()

    def _show_window(self):
        win = self.window()
        win.show()
        win.raise_()
        win.activateWindow()

    def cancel_active_maptool(self):
        if self._active_maptool is not None:
            tool = self._active_maptool
            self._active_maptool = None
            if self._previous_maptool is not None:
                self.canvas.setMapTool(self._previous_maptool)
            else:
                self.canvas.unsetMapTool(tool)

    # ------------------------------------------------------------------
    # Adding from a layer
    # ------------------------------------------------------------------
    def _add_from_layer(self):
        layer_id = self.combo_layer.currentData()
        layer = QgsProject.instance().mapLayer(layer_id) if layer_id else None
        if layer is None:
            QMessageBox.warning(
                self, "QCT Raster Tools", "Select a layer first (click Refresh if it is missing)."
            )
            return
        geom = layer_boundary_geometry(layer)
        if geom is None or geom.isEmpty():
            QMessageBox.warning(
                self, "QCT Raster Tools", f"Layer '{layer.name()}' has no usable polygon geometry."
            )
            return
        shape = "features" if is_polygon_layer(layer) else "extent"
        self._add_zone(geom, layer.crs(), f"Layer: {layer.name()} ({shape})")

    # ------------------------------------------------------------------
    # Zone list and overlays
    # ------------------------------------------------------------------
    def _new_band(self):
        band = QgsRubberBand(self.canvas, POLYGON_GEOMETRY)
        band.setStrokeColor(_RED)
        band.setWidth(2)
        if self.role == ROLE_HIDE:
            band.setFillColor(_HIDE_FILL)
            band.setLineStyle(Qt.PenStyle.DashLine)
        else:
            band.setFillColor(_CROP_FILL)
        return band

    def _add_zone(self, geom, crs, label):
        geom = QgsGeometry(geom)
        if not geom.isGeosValid():
            geom = geom.makeValid()
        if geom.isEmpty():
            QMessageBox.warning(
                self, "QCT Raster Tools", "That shape is empty or invalid, so it was not added."
            )
            return
        zone = {"geom": geom, "crs": crs, "label": label, "band": self._new_band()}
        self._zones.append(zone)
        self._draw_band(zone)
        self._refresh_list()

    def _draw_band(self, zone):
        canvas_crs = self.canvas.mapSettings().destinationCrs()
        g = _transformed(zone["geom"], zone["crs"], canvas_crs)
        band = zone["band"]
        band.reset(POLYGON_GEOMETRY)
        band.setToGeometry(g)
        band.setVisible(self._overlays_visible)

    def _redraw_all(self):
        for zone in self._zones:
            self._draw_band(zone)

    def _remove_band(self, band):
        band.reset(POLYGON_GEOMETRY)
        self.canvas.scene().removeItem(band)

    def _remove_selected(self):
        row = self.list_zones.currentRow()
        if row < 0 or row >= len(self._zones):
            return
        zone = self._zones.pop(row)
        self._remove_band(zone["band"])
        self._refresh_list()

    def clear_all(self):
        for zone in self._zones:
            self._remove_band(zone["band"])
        self._zones = []
        self._refresh_list()

    def set_overlays_visible(self, visible):
        self._overlays_visible = visible
        for zone in self._zones:
            zone["band"].setVisible(visible)

    def dispose(self):
        """Remove every overlay from the canvas and disconnect signals (plugin unload)."""
        self.cancel_active_maptool()
        self.clear_all()
        try:
            self.canvas.destinationCrsChanged.disconnect(self._redraw_all)
        except TypeError:
            pass  # already disconnected

    # ------------------------------------------------------------------
    # Output for core.py
    # ------------------------------------------------------------------
    def has_zones(self):
        return bool(self._zones)

    def wkts_in_crs(self, target_crs):
        """Every zone's geometry as WKT, reprojected to target_crs."""
        return [_transformed(z["geom"], z["crs"], target_crs).asWkt() for z in self._zones]
