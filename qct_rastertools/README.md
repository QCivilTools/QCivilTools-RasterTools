# QCT Raster Tools

Part of the [QCivilTools](https://github.com/QCivilTools) QGIS plugin
suite.

One window whose job follows the number of input rasters:

- **2 or more rasters: Merge.** Combined into one GeoTIFF in the order
  you set. **Row 1 is the top of the stack**; each row below goes
  underneath, and higher rows win where rasters overlap. The bottom
  (last) row sets the output CRS and grid.
- **1 raster: Clip / Resample.** Clip it with crop and hide zones,
  change its resolution (Custom), and/or reproject it (map canvas CRS
  option).

## Inputs and output

- Add rasters with **Add from project…** (the rasters selected in the
  Layers panel, or all loaded rasters if none are selected) or **Add
  file(s)…**. Each entry's CRS is shown in the list.
- Reorder with move up / move down (row 1 = top, last row = bottom).
- Output resolution in metres: finest input, coarsest input, or a
  custom size to resample. A merged raster has one cell size across its
  whole extent, so every input's own resolution can't be kept.
- Resample method: nearest, bilinear, or cubic.
- Optional single NoData value, or each input's own NoData value.
- Output CRS is the bottom raster's CRS (default) or the current map
  canvas CRS.
- "Assume all inputs share the same CRS" skips reprojection for inputs
  with a mislabelled or local/engineering CRS.
- A pre-flight check warns (without blocking) about mismatched CRSs, no
  overlap, non-metric units, outputs over 1 GB, or a single-raster run
  that would change nothing.

## Exact copy (no resampling)

- For merging several TIFFs, clipping or hiding areas of one TIFF, or
  both at once.
- Copies pixels unchanged onto the bottom raster's grid: no resampling,
  no reprojection. Crop and hide zones still apply: the crop edge snaps
  outward to whole pixels, and each pixel is kept (exact value) or
  masked by whether its centre is inside the zones.
- All inputs must share the bottom raster's CRS, pixel size, grid
  alignment (no part-pixel offset), band count and data type. If one
  doesn't, the run stops and names the raster and the reason.
- Resolution, resample method and the map canvas CRS option are
  switched off while it is ticked.

## Crop zones and hide zones

- **Crop zones**: the output keeps only the area inside them. Several
  zones give several separate kept areas.
- **Hide zones**: areas cut out of the output (a lake, a building
  footprint, a no-survey area, and so on).
- Any number of each. Draw a box (drag, or click-move-click) or a
  polygon (left-click vertices, right-click/Enter to finish, Backspace
  to undo a vertex) — both are drawn live in red as you move the mouse.
  Or add a loaded layer (a polygon layer's actual features, or any
  other layer's extent).
- Every zone stays on the map as a **red overlay** while the window is
  open: light red fill for crop zones, dashed outline and darker fill
  for hide zones. Remove zones one at a time or clear them all.
- Clipping follows the **output resolution you set**: the crop edge is
  grown outward to whole output cells, and each boundary cell is kept
  or masked by whether its centre is inside the zones. Cells sit on the
  bottom raster's own grid when its CRS and resolution are kept (so
  nothing shifts), otherwise on round multiples of the resolution (e.g.
  every 5 m). Merges without zones snap the same way.
- Crop zones are unioned and hide zones subtracted into one cutline, so
  cropping and masking happen in a single GDAL pass.
- Masked areas become NoData: your value if set, otherwise the input's
  own NoData, an alpha band for 8-bit imagery, or -9999.

## Output

- Leave the output file blank to save to a temporary file.
- Compressed, tiled GeoTIFF output.
- Loads the result onto the map, and offers to remove the layers it
  added when the window is closed.

## Usage

1. **QCivilTools > Raster Tools** (also on the QCivilTools toolbar).
2. Add one raster (clip / resample) or several (merge), and order them.
3. Set resolution / CRS, and any crop or hide zones.
4. Choose an output file (or leave blank for a temporary file) and
   click **Merge** or **Clip / Resample**.

## Known limitations

- Layers whose `source()` is not a simple local file path (e.g. some
  remote/virtual raster providers) may not open correctly — use
  **Add file(s)…** with a local copy in that case.
- The output CRS defaults to the bottom (last row) raster's CRS; a raster
  with no CRS assigned cannot be the bottom layer unless "Use current
  map canvas CRS" is ticked.
- A merged raster cannot have a per-input resolution (see above).

## Requirements

- QGIS 3.16 to 4.x (one build for both Qt5 and Qt6 QGIS)
- GDAL with `gdal.Warp` support (bundled with QGIS)

## License

GPL-3.0-or-later — see `LICENSE`.
