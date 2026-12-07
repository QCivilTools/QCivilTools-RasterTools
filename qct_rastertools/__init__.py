def classFactory(iface):
    import sys
    # Evict this plugin's own submodules from sys.modules so a reinstalled
    # ZIP never runs stale bytecode without a full QGIS restart (clearing
    # __pycache__ on disk alone is not sufficient — see the QCT Plugin
    # Structure Standard §3). Derive the prefix from our own package name
    # so this works regardless of the installed folder name.
    pkg_name = __name__.rsplit(".", 1)[0] if "." in __name__ else __name__
    for mod_name in [
        m for m in sys.modules
        if m == pkg_name or m.startswith(pkg_name + ".")
    ]:
        del sys.modules[mod_name]
    from .plugin import RasterToolsPlugin
    return RasterToolsPlugin(iface)
