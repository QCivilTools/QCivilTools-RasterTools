"""
dialog.py

QCT Raster Tools: one non-modal window. The job depends on how many
input rasters are in the list:

  - 2 or more: merge them in order (row 1 = top, last row = bottom)
  - 1: clip / resample / reproject that one raster

Crop zones and hide zones (zones.py) apply either way. All GDAL work
goes through core.py; this module never talks to GDAL directly.
"""
import os
import tempfile

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsProject,
    QgsRasterLayer,
)

from . import core
from .zones import ROLE_CROP, ROLE_HIDE, ZoneGroup

HELP_HTML = """
<h3>QCT Raster Tools — __VERSION__</h3>
<p>One tool, two jobs, picked by how many rasters are in the list:</p>
<ul>
<li><b>2 or more rasters — Merge.</b> Combined into one GeoTIFF in the
order listed. <b>Row 1 is the top of the stack</b>; each row below it
goes underneath. Where rasters overlap, the higher row in the list
wins. The <b>bottom (last) row</b> sets the output CRS and grid.</li>
<li><b>1 raster — Clip / Resample.</b> Clip it with crop and hide
zones, change its resolution (Custom), and/or reproject it (map canvas
CRS option).</li>
</ul>

<h4>Using it</h4>
<ol>
<li>Add rasters with <b>Add from project…</b> (the rasters selected in
the Layers panel, or all loaded rasters if none are selected) or
<b>Add file(s)…</b>. Each entry shows its CRS.</li>
<li>With several rasters, order them with <b>Move up / Move down</b>
(row 1 = top).</li>
<li>Pick the output resolution in <b>metres</b>: <b>Finest input</b>,
<b>Coarsest input</b> (with one raster, both mean its own resolution),
or <b>Custom</b> to resample.</li>
<li>Optionally add crop zones and/or hide zones (below). Tick
<b>Exact copy</b> to keep every pixel unchanged (no resampling).</li>
<li>Choose an output file, or leave it blank for a temporary file, and
click <b>Merge</b> (or <b>Clip / Resample</b> with one raster).</li>
</ol>

<h4>Crop zones and hide zones</h4>
<p>Both optional, any number of each. Every zone stays on the map as a
<b>red overlay</b> while this window is open.</p>
<ul>
<li><b>Crop zones</b> (light red fill): keep only the area inside them.
Several zones give several separate kept areas.</li>
<li><b>Hide zones</b> (dashed outline, darker red): cut these areas
out. With no crop zones, the full extent is kept apart from them.</li>
<li><b>Draw box</b>: drag a rectangle, or click, move, click.
<b>Draw polygon</b>: left-click vertices, right-click or Enter to
finish, Backspace to undo a vertex, Escape to cancel. Both are drawn
live in red as you move the mouse.</li>
<li><b>Add as zone</b>: use a loaded layer — a polygon layer's actual
features, or any other layer's extent.</li>
<li>Clipping follows the <b>output resolution you set</b>: the crop
edge is grown outward to whole output cells, and each boundary cell is
kept or masked by whether its centre is inside the zones. Cells sit on
the bottom raster's own grid when its CRS and resolution are kept (so
nothing shifts), otherwise on round multiples of the resolution (e.g.
every 5&nbsp;m).</li>
<li>Masked areas become NoData: your value if set, otherwise the
input's own NoData, an alpha band for 8-bit imagery, or -9999.</li>
</ul>

<h4>Exact copy (no resampling)</h4>
<p>For merging several TIFFs, clipping or hiding areas of one TIFF, or
both at once. Pixels are copied <b>unchanged</b> onto the bottom
raster's grid: no resampling, no reprojection.</p>
<ul>
<li>The inputs must share the bottom raster's CRS, pixel size, grid
alignment (no part-pixel offset), band count and data type. If any
doesn't, the run stops and names the raster and the reason.</li>
<li>Crop and hide zones work as usual: the crop edge snaps outward to
whole pixels, and each pixel is kept (exact value) or masked by
whether its centre is inside the zones.</li>
<li>Resolution, resample method and the map canvas CRS option are
switched off while it is ticked.</li>
</ul>

<h4>Why not "keep each raster's own resolution"?</h4>
<p>One output raster has <b>one cell size across its whole extent</b>,
so a merge can't keep every input's own resolution. Finest and
Coarsest input are the two useful extremes.</p>

<h4>CRS options</h4>
<ul>
<li>By default the output CRS is the <b>bottom</b> (last row) raster's;
other inputs are reprojected.</li>
<li><b>Use current map canvas CRS</b> reprojects the output to the
CRS the map is shown in — with one raster, this is how you reproject
it.</li>
<li><b>Assume all inputs share the same CRS</b> skips reprojection and
uses each input's pixel grid as-is. Use it if a run fails with a
GDAL/PROJ "Cannot find coordinate operations" error (an input with a
mislabelled or local/engineering CRS), and only if the coordinates
already line up.</li>
</ul>

<h4>Before running</h4>
<p>A pre-flight check warns you (without stopping you) if the inputs
don't share a CRS, none of them overlap, the output CRS isn't in
metres, the estimated output is over 1&nbsp;GB, or a single raster run
would change nothing.</p>

<h4>Notes</h4>
<ul>
<li>Output is a compressed, tiled GeoTIFF (DEFLATE).</li>
</ul>
"""


class RasterToolsDialog(QDialog):

    def __init__(self, iface, version_str, icon_path=None, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.iface = iface
        self.setWindowTitle("QCT Raster Tools")
        if icon_path and os.path.isfile(icon_path):
            self.setWindowIcon(QIcon(icon_path))
        self.resize(1000, 780)

        self.session_layer_ids = []
        self._entries = []  # list of dicts: {"path": str, "label": str}

        self._build_ui(version_str)
        self._update_mode()
        self._update_exact_copy_state()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self, version_str):
        outer = QHBoxLayout(self)
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        outer.addWidget(splitter)

        left = QWidget(self)
        left_layout = QVBoxLayout(left)

        self.crop_zones = ZoneGroup(
            self.iface, "Crop zones (optional — keep only inside these)", ROLE_CROP, left
        )
        self.hide_zones = ZoneGroup(
            self.iface, "Hide zones (optional — cut these out)", ROLE_HIDE, left
        )

        left_layout.addWidget(self._build_stack_group())
        left_layout.addWidget(self._build_output_group())
        left_layout.addWidget(self.crop_zones)
        left_layout.addWidget(self.hide_zones)
        left_layout.addWidget(self._build_progress_group())

        run_row = QHBoxLayout()
        self.btn_run = QPushButton("Merge", left)
        self.btn_run.setMinimumWidth(140)
        self.btn_run.clicked.connect(self._run)
        run_row.addStretch()
        run_row.addWidget(self.btn_run)
        left_layout.addLayout(run_row)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(left)
        splitter.addWidget(scroll)

        help_browser = QTextBrowser(self)
        help_browser.setOpenExternalLinks(True)
        help_browser.setHtml(HELP_HTML.replace("__VERSION__", version_str))
        splitter.addWidget(help_browser)

        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

    def _build_stack_group(self):
        stack_group = QGroupBox("Input rasters (row 1 = top, last row = bottom)", self)
        stack_layout = QVBoxLayout(stack_group)

        self.list_widget = QListWidget(stack_group)
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        stack_layout.addWidget(self.list_widget)

        self.label_mode = QLabel(stack_group)
        self.label_mode.setWordWrap(True)
        stack_layout.addWidget(self.label_mode)

        btn_row = QHBoxLayout()
        self.btn_add_project = QPushButton("Add from project…", stack_group)
        self.btn_add_project.setToolTip(
            "Adds the raster layers selected in the Layers panel, or every loaded "
            "raster layer if none are selected."
        )
        self.btn_add_files = QPushButton("Add file(s)…", stack_group)
        self.btn_remove = QPushButton("Remove", stack_group)
        self.btn_up = QPushButton("Move up", stack_group)
        self.btn_down = QPushButton("Move down", stack_group)
        for b in (self.btn_add_project, self.btn_add_files, self.btn_remove,
                  self.btn_up, self.btn_down):
            btn_row.addWidget(b)
        stack_layout.addLayout(btn_row)

        self.btn_add_project.clicked.connect(self._add_from_project)
        self.btn_add_files.clicked.connect(self._add_files)
        self.btn_remove.clicked.connect(self._remove_selected)
        self.btn_up.clicked.connect(self._move_up)
        self.btn_down.clicked.connect(self._move_down)

        return stack_group

    def _build_output_group(self):
        output_group = QGroupBox("Output settings", self)
        output_form = QVBoxLayout(output_group)

        self.check_exact_copy = QCheckBox(
            "Exact copy — no resampling (inputs must share CRS, pixel size and grid)", output_group
        )
        self.check_exact_copy.setToolTip(
            "Copy every pixel unchanged onto the bottom raster's grid. All inputs must "
            "share its CRS, pixel size, grid alignment, band count and data type."
        )
        self.check_exact_copy.toggled.connect(self._update_exact_copy_state)
        output_form.addWidget(self.check_exact_copy)

        res_row = QHBoxLayout()
        res_row.addWidget(QLabel("Resolution:"))
        self.combo_resolution = QComboBox(output_group)
        self.combo_resolution.addItems(["Finest input", "Coarsest input", "Custom"])
        self.combo_resolution.setToolTip(
            "A merged raster has one cell size across its whole extent — there is no "
            "way to keep each input's own native resolution in a single output file."
        )
        self.combo_resolution.currentIndexChanged.connect(self._on_resolution_mode_changed)
        res_row.addWidget(self.combo_resolution)
        self.spin_pixel_size = QDoubleSpinBox(output_group)
        self.spin_pixel_size.setDecimals(4)
        self.spin_pixel_size.setRange(0.0001, 100000.0)
        self.spin_pixel_size.setValue(1.0)
        self.spin_pixel_size.setSuffix(" m")
        self.spin_pixel_size.setEnabled(False)
        res_row.addWidget(self.spin_pixel_size)
        output_form.addLayout(res_row)

        resample_row = QHBoxLayout()
        resample_row.addWidget(QLabel("Resample method:"))
        self.combo_resample = QComboBox(output_group)
        self.combo_resample.addItems(list(core.RESAMPLE_METHODS.keys()))
        resample_row.addWidget(self.combo_resample)
        output_form.addLayout(resample_row)

        nodata_row = QHBoxLayout()
        nodata_row.addWidget(QLabel("NoData value (optional):"))
        self.edit_nodata = QLineEdit(output_group)
        self.edit_nodata.setPlaceholderText("leave blank to use each input's own NoData")
        nodata_row.addWidget(self.edit_nodata)
        output_form.addLayout(nodata_row)

        self.check_assume_same_crs = QCheckBox(
            "Assume all inputs share the same CRS (skip coordinate transformation)",
            output_group,
        )
        self.check_assume_same_crs.setToolTip(
            "Use this if a merge fails with a GDAL/PROJ 'Cannot find coordinate "
            "operations' error — usually caused by an input with a mislabelled or "
            "local/engineering CRS. Only enable this if you're confident the pixel "
            "coordinates already line up with the rest of the stack."
        )
        output_form.addWidget(self.check_assume_same_crs)

        self.check_use_canvas_crs = QCheckBox(
            "Use current map canvas CRS as output CRS (instead of the bottom raster's)",
            output_group,
        )
        self.check_use_canvas_crs.setToolTip(
            "Reproject the output to the CRS the map is currently displayed in, rather "
            "than the bottom raster's CRS. With one raster, this is how to reproject it."
        )
        output_form.addWidget(self.check_use_canvas_crs)

        out_path_row = QHBoxLayout()
        out_path_row.addWidget(QLabel("Output file:"))
        self.edit_output = QLineEdit(output_group)
        self.edit_output.setPlaceholderText("[save to temporary file]")
        out_path_row.addWidget(self.edit_output)
        self.btn_browse_output = QPushButton("Browse…", output_group)
        self.btn_browse_output.clicked.connect(self._browse_output)
        out_path_row.addWidget(self.btn_browse_output)
        output_form.addLayout(out_path_row)

        output_form.addWidget(QLabel(
            "The result is added to the map on success.", output_group
        ))

        return output_group

    def _build_progress_group(self):
        progress_group = QGroupBox("Progress", self)
        progress_layout = QVBoxLayout(progress_group)
        self.progress_bar = QProgressBar(progress_group)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(False)
        progress_layout.addWidget(self.progress_bar)
        self.status_list = QListWidget(progress_group)
        self.status_list.setMaximumHeight(120)
        progress_layout.addWidget(self.status_list)
        return progress_group

    # ------------------------------------------------------------------
    # Stack list management
    # ------------------------------------------------------------------
    def _refresh_list(self):
        self.list_widget.clear()
        for entry in self._entries:
            item = QListWidgetItem(entry["label"])
            item.setToolTip(entry["path"])
            self.list_widget.addItem(item)
        self._update_mode()

    def _update_exact_copy_state(self, *args):
        """While Exact copy is ticked, the resampling and reprojection controls are off."""
        exact = self.check_exact_copy.isChecked()
        self.combo_resolution.setEnabled(not exact)
        self.spin_pixel_size.setEnabled(not exact and self.combo_resolution.currentText() == "Custom")
        self.combo_resample.setEnabled(not exact)
        if exact:
            self.check_use_canvas_crs.setChecked(False)
        self.check_use_canvas_crs.setEnabled(not exact)

    def _update_mode(self):
        """Button text and hint follow the number of inputs: 1 = clip/resample, 2+ = merge."""
        n = len(self._entries)
        if n == 0:
            self.btn_run.setText("Merge")
            self.btn_run.setEnabled(False)
            self.label_mode.setText(
                "Add one raster to clip / resample it, or two or more to merge them."
            )
        elif n == 1:
            self.btn_run.setText("Clip / Resample")
            self.btn_run.setEnabled(True)
            self.label_mode.setText(
                "<b>1 raster: Clip / Resample.</b> Use crop/hide zones to clip, Custom "
                "resolution to resample, or the map canvas CRS option to reproject."
            )
        else:
            self.btn_run.setText("Merge")
            self.btn_run.setEnabled(True)
            self.label_mode.setText(
                f"<b>{n} rasters: Merge.</b> Row 1 = top: higher rows cover lower rows "
                "where they overlap. The bottom row sets the output CRS and grid."
            )

    def _add_from_project(self):
        # Raster layers selected in the Layers panel; all loaded rasters if none are selected
        selected = [
            lyr for lyr in self.iface.layerTreeView().selectedLayers()
            if isinstance(lyr, QgsRasterLayer)
        ]
        layers = selected or [
            lyr for lyr in QgsProject.instance().mapLayers().values()
            if isinstance(lyr, QgsRasterLayer)
        ]
        if not layers:
            QMessageBox.information(self, "QCT Raster Tools", "No raster layers are loaded in the project.")
            return
        existing_paths = {e["path"] for e in self._entries}
        added = 0
        for lyr in layers:
            path = lyr.source()
            if path in existing_paths:
                continue
            crs_label = lyr.crs().authid() or lyr.crs().description() or "No CRS"
            self._entries.append({"path": path, "label": f"{lyr.name()}  —  {crs_label}"})
            added += 1
        if added:
            self._refresh_list()
        else:
            QMessageBox.information(
                self, "QCT Raster Tools", "All loaded raster layers are already in the list."
            )

    def _add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add raster(s)", "", "Raster files (*.tif *.tiff *.img *.vrt);;All files (*)"
        )
        if not paths:
            return
        existing_paths = {e["path"] for e in self._entries}
        for path in paths:
            if path in existing_paths:
                continue
            try:
                info = core.get_raster_info(path)
                crs_label = core.describe_srs(info["projection"])
            except core.RasterToolsError:
                crs_label = "SRS unknown (unreadable)"
            self._entries.append({"path": path, "label": f"{os.path.basename(path)}  —  {crs_label}"})
        self._refresh_list()

    def _remove_selected(self):
        row = self.list_widget.currentRow()
        if row < 0:
            return
        del self._entries[row]
        self._refresh_list()
        self.list_widget.setCurrentRow(min(row, len(self._entries) - 1))

    def _move_up(self):
        row = self.list_widget.currentRow()
        if row <= 0:
            return
        self._entries[row - 1], self._entries[row] = self._entries[row], self._entries[row - 1]
        self._refresh_list()
        self.list_widget.setCurrentRow(row - 1)

    def _move_down(self):
        row = self.list_widget.currentRow()
        if row < 0 or row >= len(self._entries) - 1:
            return
        self._entries[row + 1], self._entries[row] = self._entries[row], self._entries[row + 1]
        self._refresh_list()
        self.list_widget.setCurrentRow(row + 1)

    # ------------------------------------------------------------------
    # Output settings
    # ------------------------------------------------------------------
    def _on_resolution_mode_changed(self, index):
        self.spin_pixel_size.setEnabled(self.combo_resolution.currentText() == "Custom")

    def _browse_output(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Output GeoTIFF", self.edit_output.text() or "output.tif", "GeoTIFF (*.tif)"
        )
        if path:
            if not path.lower().endswith(".tif"):
                path += ".tif"
            self.edit_output.setText(path)

    def _resolve_output_path(self):
        """Return (path, is_temporary)."""
        text = self.edit_output.text().strip()
        if text:
            return text, False
        fd, path = tempfile.mkstemp(suffix=".tif", prefix="qct_rastertools_")
        os.close(fd)
        return path, True

    # ------------------------------------------------------------------
    # Progress reporting (core.py never touches Qt directly)
    # ------------------------------------------------------------------
    def _progress_callback(self, item_id, ok, message):
        self.status_list.addItem(f"{'OK' if ok else 'FAIL'} — {message}")
        self.status_list.scrollToBottom()
        QApplication.processEvents()

    # ------------------------------------------------------------------
    # Run
    # ------------------------------------------------------------------
    def _confirm_warnings(self, warnings):
        if not warnings:
            return True
        text = (
            "The following issues were detected:\n\n"
            + "\n\n".join(f"• {w}" for w in warnings)
            + "\n\nContinue anyway?"
        )
        reply = QMessageBox.warning(
            self, "QCT Raster Tools — Warnings", text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _run(self):
        if not self._entries:
            QMessageBox.warning(self, "QCT Raster Tools", "Add at least one raster.")
            return
        job = "Clip / Resample" if len(self._entries) == 1 else "Merge"

        nodata_text = self.edit_nodata.text().strip()
        nodata_value = None
        if nodata_text:
            try:
                nodata_value = float(nodata_text)
            except ValueError:
                QMessageBox.warning(self, job, "NoData value must be a number.")
                return

        if self.combo_resolution.currentText() == "Custom":
            resolution_mode = "custom"
        elif self.combo_resolution.currentText() == "Coarsest input":
            resolution_mode = "coarsest"
        else:
            resolution_mode = "finest"
        custom_pixel_size = (
            (self.spin_pixel_size.value(), self.spin_pixel_size.value())
            if resolution_mode == "custom" else None
        )
        resample_method = self.combo_resample.currentText()
        assume_same_crs = self.check_assume_same_crs.isChecked()
        exact_copy = self.check_exact_copy.isChecked()

        target_wkt_override = None
        if self.check_use_canvas_crs.isChecked():
            target_wkt_override = self.iface.mapCanvas().mapSettings().destinationCrs().toWkt()

        ordered_paths = [e["path"] for e in self._entries]

        try:
            preflight = core.preflight_check(
                ordered_paths,
                resolution_mode=resolution_mode,
                custom_pixel_size=custom_pixel_size,
                assume_same_crs=assume_same_crs,
                target_wkt_override=target_wkt_override,
                has_zones=self.crop_zones.has_zones() or self.hide_zones.has_zones(),
                exact_copy=exact_copy,
            )
        except core.RasterToolsError as e:
            QMessageBox.critical(self, job, str(e))
            return

        if not self._confirm_warnings(preflight["warnings"]):
            return

        target_crs = QgsCoordinateReferenceSystem.fromWkt(preflight["target_wkt"])
        crop_wkts = self.crop_zones.wkts_in_crs(target_crs)
        hide_wkts = self.hide_zones.wkts_in_crs(target_crs)

        output_path, is_temp = self._resolve_output_path()

        self.status_list.clear()
        if is_temp:
            self.status_list.addItem(f"No output file given — saving to a temporary file: {output_path}")
        self.progress_bar.setVisible(True)
        self.btn_run.setEnabled(False)
        QApplication.processEvents()

        try:
            core.merge_rasters(
                ordered_paths=ordered_paths,
                output_path=output_path,
                resolution_mode=resolution_mode,
                custom_pixel_size=custom_pixel_size,
                nodata_value=nodata_value,
                resample_method=resample_method,
                assume_same_crs=assume_same_crs,
                target_wkt_override=target_wkt_override,
                crop_wkts=crop_wkts,
                hide_wkts=hide_wkts,
                exact_copy=exact_copy,
                progress_callback=self._progress_callback,
            )
        except core.RasterToolsError as e:
            QMessageBox.critical(self, job, str(e))
            return
        finally:
            self.progress_bar.setVisible(False)
            self.btn_run.setEnabled(True)

        layer = QgsRasterLayer(output_path, os.path.basename(output_path))
        if layer.isValid():
            QgsProject.instance().addMapLayer(layer)
            self.session_layer_ids.append(layer.id())
        else:
            QMessageBox.warning(
                self, job,
                f"{job} finished, but the output could not be loaded as a layer:\n{output_path}"
            )

        message = f"{job} complete:\n{output_path}"
        if is_temp:
            message += (
                "\n\nThis is a temporary file — use Save As on the layer if you "
                "want to keep it permanently."
            )
        QMessageBox.information(self, job, message)

    # ------------------------------------------------------------------
    # Window lifecycle: zone overlays are shown only while the window is
    # open; closing offers to unload layers this session added
    # ------------------------------------------------------------------
    def showEvent(self, event):
        self.crop_zones.set_overlays_visible(True)
        self.hide_zones.set_overlays_visible(True)
        super().showEvent(event)

    def closeEvent(self, event):
        self.crop_zones.cancel_active_maptool()
        self.hide_zones.cancel_active_maptool()
        self.crop_zones.set_overlays_visible(False)
        self.hide_zones.set_overlays_visible(False)

        live_ids = [
            lid for lid in self.session_layer_ids
            if QgsProject.instance().mapLayer(lid) is not None
        ]
        if live_ids:
            reply = QMessageBox.question(
                self, "QCT Raster Tools",
                "Remove the layer(s) this session added to the map?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                QgsProject.instance().removeMapLayers(live_ids)
        self.session_layer_ids = []
        super().closeEvent(event)

    def dispose(self):
        """Remove every zone overlay from the map canvas (called on plugin unload)."""
        self.crop_zones.dispose()
        self.hide_zones.dispose()
