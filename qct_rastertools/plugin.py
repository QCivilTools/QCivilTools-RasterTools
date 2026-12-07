"""
plugin.py

Plugin class for QCT Raster Tools: initGui/unload lifecycle, shared
QCivilTools menu + toolbar registration, and non-modal dialog reuse.
"""
import configparser
import os

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

from .qct_menu_helper import get_or_create_qct_menu, remove_action_from_qct_menu

PLUGIN_DIR = os.path.dirname(__file__)


def _read_version():
    cfg = configparser.ConfigParser()
    cfg.read(os.path.join(PLUGIN_DIR, "metadata.txt"))
    try:
        return cfg.get("general", "version")
    except (configparser.NoSectionError, configparser.NoOptionError):
        return "unknown"


class RasterToolsPlugin:

    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.dialog = None
        self.icon_path = os.path.join(PLUGIN_DIR, "icon.png")
        self.version_str = _read_version()

    def initGui(self):
        self.action = QAction(
            QIcon(self.icon_path), "Raster Tools", self.iface.mainWindow()
        )
        self.action.setStatusTip(
            "Merge rasters in a chosen order, or clip / resample a single raster"
        )
        self.action.triggered.connect(self.run)

        menu = get_or_create_qct_menu(self.iface)
        menu.addAction(self.action)
        self.iface.addPluginToRasterMenu("QCivilTools", self.action)
        self.iface.addRasterToolBarIcon(self.action)

    def unload(self):
        if self.dialog is not None:
            self.dialog.close()
            self.dialog.dispose()  # remove red zone overlays from the canvas
            self.dialog.deleteLater()
            self.dialog = None
        if self.action is not None:
            remove_action_from_qct_menu(self.iface, self.action)
            self.iface.removePluginRasterMenu("QCivilTools", self.action)
            self.iface.removeRasterToolBarIcon(self.action)
            self.action = None

    def run(self):
        # Non-modal dialog re-use: re-clicking the menu action raises the
        # existing window instead of opening duplicates.
        from .dialog import RasterToolsDialog

        if self.dialog is None:
            self.dialog = RasterToolsDialog(
                self.iface, self.version_str, icon_path=self.icon_path
            )
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
