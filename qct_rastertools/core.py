"""
core.py

Business logic for QCT Raster Tools. One routine, merge_rasters(),
handles both jobs: with two or more inputs it merges them in order
(row 1 = top, last row = bottom); with one input it clips / resamples /
reprojects it.

No PyQt / UI imports. Functions take plain data in and return plain
data out, accepting an optional progress_callback(item_id, ok, message)
instead of touching any UI directly.
"""
import math
import os
import uuid

from osgeo import gdal, ogr, osr

gdal.UseExceptions()
try:
    osr.UseExceptions()
except AttributeError:  # pragma: no cover - older GDAL bindings
    pass
try:
    ogr.UseExceptions()
except AttributeError:  # pragma: no cover - older GDAL bindings
    pass

RESAMPLE_METHODS = {
    "Nearest": "near",
    "Bilinear": "bilinear",
    "Cubic": "cubic",
}

RESOLUTION_MODES = ("finest", "coarsest", "custom")

_METRE_NAMES = ("metre", "meter", "metres", "meters")

ONE_GB = 1024 ** 3


class RasterToolsError(Exception):
    """Raised for any recoverable, user-facing error in the Merge or Clip workflow."""


# ----------------------------------------------------------------------
# Raster inspection
# ----------------------------------------------------------------------
def get_raster_info(path):
    """Open one raster and return its key properties, or raise RasterToolsError."""
    ds = gdal.Open(path, gdal.GA_ReadOnly)
    if ds is None:
        raise RasterToolsError(f"Could not open raster: {path}")
    gt = ds.GetGeoTransform()
    proj = ds.GetProjection()
    info = {
        "path": path,
        "geotransform": gt,
        "projection": proj,
        "x_size": ds.RasterXSize,
        "y_size": ds.RasterYSize,
        "band_count": ds.RasterCount,
        "data_type": gdal.GetDataTypeName(ds.GetRasterBand(1).DataType) if ds.RasterCount else None,
        "pixel_width": abs(gt[1]) if gt else None,
        "pixel_height": abs(gt[5]) if gt else None,
    }
    ds = None
    return info


def inspect_rasters(paths, progress_callback=None):
    """Return info dicts for every path, in the same order. Raises on first failure."""
    infos = []
    for path in paths:
        info = get_raster_info(path)
        infos.append(info)
        if progress_callback:
            progress_callback(path, True, "Inspected")
    return infos


def describe_srs(wkt):
    """Short human-readable description of a raster's CRS, for display in the UI."""
    if not wkt:
        return "No CRS defined"
    try:
        srs = _make_srs(wkt)
    except RuntimeError:
        return "Invalid/unreadable CRS"
    name = srs.GetName() or "Unnamed CRS"
    if srs.IsLocal():
        return f"{name} (local/engineering CRS — no real datum)"
    authority = srs.GetAuthorityName(None)
    code = srs.GetAuthorityCode(None)
    if authority and code:
        return f"{authority}:{code} — {name}"
    return f"{name} (no authority code)"


# ----------------------------------------------------------------------
# CRS / geometry helpers (shared)
# ----------------------------------------------------------------------
def _make_srs(wkt):
    srs = osr.SpatialReference()
    srs.ImportFromWkt(wkt)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def _raster_corners(info):
    gt = info["geotransform"]
    cols, rows = info["x_size"], info["y_size"]
    corners = []
    for cx, cy in ((0, 0), (cols, 0), (cols, rows), (0, rows)):
        x = gt[0] + cx * gt[1] + cy * gt[2]
        y = gt[3] + cx * gt[4] + cy * gt[5]
        corners.append((x, y))
    return corners


def raster_extent_wkt(path):
    """WKT polygon of one raster's full extent, in its own CRS."""
    info = get_raster_info(path)
    ring = _raster_corners(info)
    ring = ring + [ring[0]]
    points_str = ", ".join(f"{x} {y}" for x, y in ring)
    return f"POLYGON (({points_str}))"


def _extent_bbox_in_target(info, target_wkt):
    """Return (minx, miny, maxx, maxy) of one raster's extent, reprojected to target_wkt."""
    src_wkt = info["projection"]
    if not src_wkt:
        raise RasterToolsError(f"No CRS defined for {info['path']}")
    corners = _raster_corners(info)
    if src_wkt == target_wkt:
        pts = corners
    else:
        transform = osr.CoordinateTransformation(_make_srs(src_wkt), _make_srs(target_wkt))
        pts = [transform.TransformPoint(x, y)[:2] for x, y in corners]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _boxes_overlap(a, b):
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def check_any_overlap(infos, target_wkt):
    """True/False if any pair of inputs overlap once reprojected to target_wkt, or
    None if that could not be determined (e.g. a coordinate transform failed)."""
    boxes = []
    for info in infos:
        try:
            boxes.append(_extent_bbox_in_target(info, target_wkt))
        except (RasterToolsError, RuntimeError):
            return None
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if _boxes_overlap(boxes[i], boxes[j]):
                return True
    return False


def target_unit_warning(target_wkt):
    """Warning string if the target CRS's units aren't metres, else None."""
    try:
        srs = _make_srs(target_wkt)
    except RuntimeError:
        return None
    if srs.IsGeographic():
        return (
            "The output CRS is geographic (degrees) — the resolution values are in "
            "degrees, not metres."
        )
    unit_name = (srs.GetLinearUnitsName() or "").lower()
    if unit_name not in _METRE_NAMES:
        return (
            f"The output CRS's linear unit is '{srs.GetLinearUnitsName()}', not "
            "metres — the resolution values are in that unit."
        )
    return None


def estimate_output_bytes(infos, px_w, px_h, target_wkt, output_bounds=None):
    """Rough, uncompressed upper-bound size estimate for a merged output."""
    if output_bounds:
        minx, miny, maxx, maxy = output_bounds
    else:
        boxes = [_extent_bbox_in_target(i, target_wkt) for i in infos]
        minx = min(b[0] for b in boxes)
        miny = min(b[1] for b in boxes)
        maxx = max(b[2] for b in boxes)
        maxy = max(b[3] for b in boxes)
    width = max(1, round((maxx - minx) / px_w))
    height = max(1, round((maxy - miny) / px_h))
    band_count = max((i["band_count"] for i in infos), default=1) or 1
    bytes_per_pixel = 4  # conservative (Float32); good enough for a size warning
    return width * height * band_count * bytes_per_pixel


# ----------------------------------------------------------------------
# Resolution
# ----------------------------------------------------------------------
def _finest_resolution(infos):
    widths = [i["pixel_width"] for i in infos if i["pixel_width"]]
    heights = [i["pixel_height"] for i in infos if i["pixel_height"]]
    if not widths or not heights:
        raise RasterToolsError("Could not determine pixel size from the input rasters.")
    return min(widths), min(heights)


def _coarsest_resolution(infos):
    widths = [i["pixel_width"] for i in infos if i["pixel_width"]]
    heights = [i["pixel_height"] for i in infos if i["pixel_height"]]
    if not widths or not heights:
        raise RasterToolsError("Could not determine pixel size from the input rasters.")
    return max(widths), max(heights)


def _resolve_resolution(infos, resolution_mode, custom_pixel_size):
    if resolution_mode == "custom" and custom_pixel_size:
        return custom_pixel_size
    if resolution_mode == "coarsest":
        return _coarsest_resolution(infos)
    return _finest_resolution(infos)


# ----------------------------------------------------------------------
# Pre-flight check
# ----------------------------------------------------------------------
def preflight_check(
    ordered_paths,
    resolution_mode="finest",
    custom_pixel_size=None,
    assume_same_crs=False,
    target_wkt_override=None,
    has_zones=False,
    exact_copy=False,
):
    """
    Inspect the inputs and resolve the target CRS/resolution without
    writing anything, returning a dict with the resolved values and a
    list of human-readable warning strings (CRS mismatch, no overlap,
    non-metric units, oversized output, nothing to do). Raises
    RasterToolsError for hard failures (bad file, no usable CRS at all,
    or inputs that can't be exact-copied when exact_copy is set).

    ordered_paths is in list order: row 1 = top, last row = bottom. The
    bottom raster sets the output CRS and grid.

    With one input the run is a clip/resample/reproject of that raster,
    so the CRS-mismatch and overlap checks don't apply.
    """
    if not ordered_paths:
        raise RasterToolsError("No input rasters supplied.")
    for path in ordered_paths:
        if not os.path.isfile(path):
            raise RasterToolsError(f"Input raster not found: {path}")

    infos = inspect_rasters(_bottom_first(ordered_paths))  # infos[0] = bottom raster

    if exact_copy:
        check_exact_copy(infos, assume_same_crs)
        target_wkt_override = None
        resolution_mode, custom_pixel_size = "finest", None

    target_wkt = target_wkt_override or infos[0]["projection"]
    if not target_wkt:
        raise RasterToolsError(
            "No target CRS available — the bottom (last) raster has no CRS defined "
            "and no override CRS was supplied."
        )

    px_w, px_h = _resolve_resolution(infos, resolution_mode, custom_pixel_size)

    warnings = []

    missing_crs = [i["path"] for i in infos if not i["projection"]]
    if missing_crs:
        warnings.append(
            "These inputs have no CRS defined and will be assumed to already match "
            "the output CRS: " + ", ".join(os.path.basename(p) for p in missing_crs)
        )

    single = len(infos) == 1

    distinct_crs = {i["projection"] for i in infos if i["projection"]}
    if len(distinct_crs) > 1 and not assume_same_crs and not exact_copy:
        warnings.append(
            "Inputs use different coordinate reference systems — they will be "
            "reprojected to the output CRS. Double-check the result lines up correctly."
        )

    if not assume_same_crs and not single:
        overlap = check_any_overlap(infos, target_wkt)
        if overlap is False:
            warnings.append(
                "None of the input rasters overlap each other — the output will just "
                "be a side-by-side mosaic, not a stack with overwritten overlaps."
            )
        elif overlap is None:
            warnings.append(
                "Could not verify whether the inputs overlap because reprojecting an "
                "input's extent failed — this usually means a CRS problem that will "
                "also affect the merge itself."
            )

    if single and not has_zones and resolution_mode != "custom" and (
        target_wkt == infos[0]["projection"]
    ):
        warnings.append(
            "Only one raster, with no zones, no custom resolution and no CRS change — "
            "the output will just be a compressed copy of the input."
        )

    unit_warning = target_unit_warning(target_wkt)
    if unit_warning:
        warnings.append(unit_warning)

    try:
        size_bytes = estimate_output_bytes(infos, px_w, px_h, target_wkt)
        if size_bytes > ONE_GB:
            warnings.append(
                f"Estimated output size is approximately {size_bytes / ONE_GB:.1f} GB "
                "(uncompressed estimate, before any crop boundary) — this may take a "
                "long time and a lot of disk space. Consider a coarser resolution or "
                "a smaller crop boundary."
            )
    except RasterToolsError:
        pass

    return {
        "infos": infos,
        "target_wkt": target_wkt,
        "pixel_width": px_w,
        "pixel_height": px_h,
        "warnings": warnings,
    }


# ----------------------------------------------------------------------
# Zones -> cutline
# ----------------------------------------------------------------------
def build_cutline_wkt(crop_wkts, hide_wkts=None):
    """
    Combine zones into one cutline polygon, using GDAL's OGR geometry
    engine (GEOS) so this stays QGIS/Qt-free:

        cutline = union(crop zones) - union(hide zones)

    Several crop zones give a multi-part output area; hide zones become
    holes. The result is written to a temporary cutline dataset for gdal.Warp.
    """
    if not crop_wkts:
        raise RasterToolsError("At least one crop zone (or the full raster extent) is required.")

    def _union(wkts, what):
        geoms = [ogr.CreateGeometryFromWkt(w) for w in wkts]
        if any(g is None for g in geoms):
            raise RasterToolsError(f"Could not read one of the {what} zones.")
        result = geoms[0]
        for g in geoms[1:]:
            result = result.Union(g)
        return result

    try:
        cutline = _union(crop_wkts, "crop")
        if hide_wkts:
            cutline = cutline.Difference(_union(hide_wkts, "hide"))
    except RuntimeError as e:
        raise RasterToolsError(f"Could not combine the zones: {e}") from e

    if cutline is None or cutline.IsEmpty():
        raise RasterToolsError(
            "Nothing is left to keep: the hide zones fully cover the crop zones."
        )
    return cutline.ExportToWkt()


def _merged_extent_wkt(infos, target_wkt, assume_same_crs):
    """Rectangle covering every input, in target_wkt (used when only hide zones are set)."""
    boxes = []
    for info in infos:
        if assume_same_crs or not info["projection"] or info["projection"] == target_wkt:
            corners = _raster_corners(info)
            xs = [p[0] for p in corners]
            ys = [p[1] for p in corners]
            boxes.append((min(xs), min(ys), max(xs), max(ys)))
        else:
            boxes.append(_extent_bbox_in_target(info, target_wkt))
    minx = min(b[0] for b in boxes)
    miny = min(b[1] for b in boxes)
    maxx = max(b[2] for b in boxes)
    maxy = max(b[3] for b in boxes)
    return (
        f"POLYGON (({minx} {miny}, {maxx} {miny}, {maxx} {maxy}, "
        f"{minx} {maxy}, {minx} {miny}))"
    )


def _mask_nodata_kwargs(path):
    """
    Warp options so masked-out areas (outside crop zones, inside hide
    zones) come out transparent rather than as black/zero pixels, when
    the user did not give a NoData value:
      - input already has a NoData value -> reuse it
      - 8-bit input (e.g. aerial imagery) -> add an alpha band
      - anything else (e.g. a DEM)        -> NoData = -9999
    """
    ds = gdal.Open(path, gdal.GA_ReadOnly)
    if ds is None or ds.RasterCount == 0:
        return {"dstNodata": -9999}
    band = ds.GetRasterBand(1)
    nodata = band.GetNoDataValue()
    dtype = band.DataType
    ds = None
    if nodata is not None:
        return {"dstNodata": nodata}
    if dtype == gdal.GDT_Byte:
        return {"dstAlpha": True}
    return {"dstNodata": -9999}


def _write_cutline_dataset(cutline_wkt, srs_wkt):
    """
    Write the cutline polygon, with its CRS, to an in-memory GeoPackage
    and return its /vsimem/ path. gdal.WarpOptions only accepts a
    cutline as a dataset name (cutlineDSName), not as raw WKT, so the
    geometry has to live in a readable vector dataset. /vsimem/ keeps it
    off disk; the caller must gdal.Unlink() the path afterwards.
    """
    path = f"/vsimem/qct_rastertools_cutline_{uuid.uuid4().hex}.gpkg"
    driver = ogr.GetDriverByName("GPKG")
    ds = driver.CreateDataSource(path)
    if ds is None:
        raise RasterToolsError("Could not create the temporary cutline dataset.")
    srs = _make_srs(srs_wkt)
    layer = ds.CreateLayer("cutline", srs, ogr.wkbMultiPolygon)
    feature = ogr.Feature(layer.GetLayerDefn())
    geom = ogr.CreateGeometryFromWkt(cutline_wkt)
    feature.SetGeometry(ogr.ForceToMultiPolygon(geom))
    layer.CreateFeature(feature)
    feature = None
    ds = None  # flush
    return path


def _snapped_bounds(area_wkt, grid):
    """
    Envelope of area_wkt (the cutline, or the merged input extent),
    grown outward to whole cells of grid = (origin_x, origin_y, cell_w,
    cell_h). The output grid then sits on that grid instead of starting
    at the zone's corner, which would give odd cell positions and could
    shift the data by a fraction of a cell.
    """
    ox, oy, pw, ph = grid
    minx, maxx, miny, maxy = ogr.CreateGeometryFromWkt(area_wkt).GetEnvelope()
    eps = 1e-9
    minx = ox + math.floor((minx - ox) / pw + eps) * pw
    maxx = ox + math.ceil((maxx - ox) / pw - eps) * pw
    maxy = oy - math.floor((oy - maxy) / ph + eps) * ph
    miny = oy - math.ceil((oy - miny) / ph - eps) * ph
    return (minx, miny, maxx, maxy)


def _native_grid(info, target_wkt, px_w, px_h):
    """(origin_x, origin_y, pw, ph) of a raster when the output uses its CRS and
    resolution and it is north-up; otherwise None (no snapping possible)."""
    gt = info["geotransform"]
    if not gt or gt[2] != 0 or gt[4] != 0:
        return None
    if info["projection"] and info["projection"] != target_wkt:
        return None
    if not (math.isclose(px_w, abs(gt[1])) and math.isclose(px_h, abs(gt[5]))):
        return None
    return (gt[0], gt[3], abs(gt[1]), abs(gt[5]))


def output_grid(info, target_wkt, px_w, px_h):
    """
    The grid the output cells sit on, as (origin_x, origin_y, cell_w,
    cell_h), at the resolution the user set:

      - same CRS and same resolution as the bottom raster: the bottom
        raster's own pixel grid, so its data is copied without shifting;
      - otherwise (custom resolution, or reprojected): a grid at round
        multiples of the output resolution (e.g. every 5 m: 1010, 1015…),
        the same as gdalwarp -tap.
    """
    native = _native_grid(info, target_wkt, px_w, px_h)
    if native is not None:
        return native
    return (0.0, 0.0, px_w, px_h)


def _apply_cutline(warp_kwargs, cutline_wkt, cutline_srs_wkt, nodata_value, first_path):
    """Add cutline options to warp_kwargs; returns the /vsimem/ path to unlink afterwards.

    The crop extent itself is set separately (outputBounds snapped to the
    output grid), so GDAL's cropToCutline is not used: it would start
    the grid at the zone's corner.
    """
    cutline_path = _write_cutline_dataset(cutline_wkt, cutline_srs_wkt)
    warp_kwargs["cutlineDSName"] = cutline_path
    warp_kwargs["cutlineLayer"] = "cutline"
    if nodata_value is None:
        warp_kwargs.update(_mask_nodata_kwargs(first_path))
    return cutline_path


# ----------------------------------------------------------------------
# Order and exact copy
# ----------------------------------------------------------------------
def _bottom_first(ordered_paths):
    """The list is shown top-first (row 1 = top). GDAL writes sources in
    order with later ones on top, so it needs them bottom-first."""
    return list(reversed(ordered_paths))


def _same_crs(wkt_a, wkt_b):
    if not wkt_a or not wkt_b:
        return True  # a raster with no CRS is assumed to match
    if wkt_a == wkt_b:
        return True
    try:
        return bool(_make_srs(wkt_a).IsSame(_make_srs(wkt_b)))
    except RuntimeError:
        return False


def check_exact_copy(infos, assume_same_crs=False):
    """
    Raise RasterToolsError unless every input can be stacked with each
    pixel copied unchanged onto the bottom raster's grid: same CRS, same
    pixel size, pixels on the same grid (no sub-pixel offset), same band
    count and data type, north-up. infos[0] is the bottom raster.
    """
    ref = infos[0]
    gt = ref["geotransform"]
    if not gt or gt[2] != 0 or gt[4] != 0:
        raise RasterToolsError(
            f"Exact copy needs north-up rasters; {os.path.basename(ref['path'])} is rotated."
        )
    pw, ph = abs(gt[1]), abs(gt[5])
    for info in infos[1:]:
        name = os.path.basename(info["path"])
        g = info["geotransform"]
        if not assume_same_crs and not _same_crs(info["projection"], ref["projection"]):
            raise RasterToolsError(
                f"Exact copy not possible: {name} uses a different CRS from the bottom "
                "raster. Untick Exact copy to reproject and resample it."
            )
        if not g or g[2] != 0 or g[4] != 0:
            raise RasterToolsError(f"Exact copy needs north-up rasters; {name} is rotated.")
        if not (math.isclose(abs(g[1]), pw, rel_tol=1e-9) and math.isclose(abs(g[5]), ph, rel_tol=1e-9)):
            raise RasterToolsError(
                f"Exact copy not possible: {name} has {abs(g[1]):g} x {abs(g[5]):g} pixels, "
                f"the bottom raster has {pw:g} x {ph:g}. Untick Exact copy to resample."
            )
        for offset, size, axis in ((g[0] - gt[0], pw, "x"), (g[3] - gt[3], ph, "y")):
            cells = offset / size
            frac = abs(cells - round(cells)) * size
            if frac > 1e-6 * size:
                raise RasterToolsError(
                    f"Exact copy not possible: {name}'s pixels are offset {frac:.4g} in {axis} "
                    "from the bottom raster's grid. Untick Exact copy to resample."
                )
        if info["band_count"] != ref["band_count"] or info["data_type"] != ref["data_type"]:
            raise RasterToolsError(
                f"Exact copy not possible: {name} has {info['band_count']} band(s) of "
                f"{info['data_type']}, the bottom raster has {ref['band_count']} of "
                f"{ref['data_type']}."
            )


# ----------------------------------------------------------------------
# Run: merge (2+ inputs) or clip/resample/reproject (1 input)
# ----------------------------------------------------------------------
def merge_rasters(
    ordered_paths,
    output_path,
    resolution_mode="finest",
    custom_pixel_size=None,
    nodata_value=None,
    resample_method="Nearest",
    assume_same_crs=False,
    target_wkt_override=None,
    crop_wkts=None,
    hide_wkts=None,
    exact_copy=False,
    progress_callback=None,
):
    """
    Stack ordered_paths into a single GeoTIFF at output_path. List order:
    index 0 = top, last = bottom. Upper rasters cover lower ones where
    they overlap. The bottom raster sets the output CRS and grid.

    resolution_mode: "finest" (smallest pixel size across all inputs,
        the default), "coarsest" (largest pixel size), or "custom"
        (uses custom_pixel_size = (x, y)). A merged raster always has
        one uniform cell size, so every input's own resolution cannot
        be kept in one output file.
    nodata_value: if given, used as both the source and destination
        NoData value for every input; if None, each source's own
        NoData value (if any) is respected.
    resample_method: one of the keys in RESAMPLE_METHODS.
    assume_same_crs: if True, every input's embedded CRS is ignored and
        its pixel grid is used as-is in the output CRS (for inputs with
        a mislabelled or local/engineering CRS).
    target_wkt_override: output CRS to use instead of the bottom
        raster's CRS (e.g. the map canvas CRS).
    crop_wkts: optional list of polygon WKTs, in the output CRS; the
        output is cropped to their union.
    hide_wkts: optional list of polygon WKTs, in the output CRS, cut
        out of the output (set to NoData/transparent). With no crop
        zones, the full merged extent is kept apart from these holes.
    exact_copy: copy every pixel unchanged onto the bottom raster's grid
        (no resampling), for merging and/or clipping. Needs inputs with
        the same CRS, pixel size, grid, band count and data type (see
        check_exact_copy); resolution, resampling and the CRS override
        are ignored. Crop and hide zones still apply: the crop edge is
        snapped to whole pixels of that grid, each pixel is kept or
        masked by whether its centre is inside the zones, and kept
        pixels keep their exact values.
    progress_callback: optional callable(item_id, ok, message).

    Returns output_path on success. Raises RasterToolsError on any
    recoverable failure.
    """
    if not ordered_paths:
        raise RasterToolsError("No input rasters supplied.")

    for path in ordered_paths:
        if not os.path.isfile(path):
            raise RasterToolsError(f"Input raster not found: {path}")

    if resample_method not in RESAMPLE_METHODS:
        raise RasterToolsError(f"Unknown resample method: {resample_method}")

    if progress_callback:
        progress_callback(output_path, True, "Inspecting inputs")

    paths = _bottom_first(ordered_paths)  # GDAL writes in order: bottom first, top last
    infos = inspect_rasters(paths, progress_callback=None)  # infos[0] = bottom raster

    if exact_copy:
        check_exact_copy(infos, assume_same_crs)
        target_wkt_override = None
        resolution_mode, custom_pixel_size = "finest", None
        resample_method = "Nearest"

    target_wkt = target_wkt_override or infos[0]["projection"]
    if not target_wkt:
        raise RasterToolsError(
            "No target CRS available — the bottom (last) raster has no CRS defined "
            "and no override CRS was supplied."
        )

    px_w, px_h = _resolve_resolution(infos, resolution_mode, custom_pixel_size)

    if not px_w or not px_h or px_w <= 0 or px_h <= 0:
        raise RasterToolsError("Resolved pixel size must be greater than zero.")

    out_dir = os.path.dirname(output_path)
    if out_dir and not os.path.isdir(out_dir):
        raise RasterToolsError(f"Output folder does not exist: {out_dir}")

    def _gdal_progress(complete, message, user_data):
        if progress_callback:
            progress_callback(output_path, True, f"Merging… {int(complete * 100)}%")
        return 1

    warp_kwargs = dict(
        format="GTiff",
        dstSRS=target_wkt,
        xRes=px_w,
        yRes=px_h,
        resampleAlg=RESAMPLE_METHODS[resample_method],
        multithread=True,
        srcNodata=nodata_value,
        dstNodata=nodata_value,
        creationOptions=["COMPRESS=DEFLATE", "TILED=YES", "BIGTIFF=IF_SAFER"],
        callback=_gdal_progress if progress_callback else None,
    )
    if assume_same_crs:
        # Force every source's SRS to equal the destination SRS so GDAL
        # never looks up a coordinate operation between them; the pixel
        # grid is taken as-is.
        warp_kwargs["srcSRS"] = target_wkt

    # Output extent: the zones (or all inputs), grown to whole cells of
    # the output resolution on the output grid (see output_grid).
    grid = output_grid(infos[0], target_wkt, px_w, px_h)
    full_extent_wkt = _merged_extent_wkt(infos, target_wkt, assume_same_crs)

    if crop_wkts or hide_wkts:
        outer = list(crop_wkts) if crop_wkts else [full_extent_wkt]
        cutline_wkt = build_cutline_wkt(outer, hide_wkts)
        warp_kwargs["outputBounds"] = _snapped_bounds(cutline_wkt, grid)
        cutline_path = _apply_cutline(
            warp_kwargs, cutline_wkt, target_wkt, nodata_value, paths[0]
        )
    else:
        warp_kwargs["outputBounds"] = _snapped_bounds(full_extent_wkt, grid)
        cutline_path = None

    # gdal.Warp writes the sources into the destination in list order:
    # later sources overwrite earlier ones where their pixels are valid
    # and the extents overlap. paths is bottom-first, so the top row of
    # the list is written last and wins.
    try:
        warp_options = gdal.WarpOptions(**warp_kwargs)
        result_ds = gdal.Warp(output_path, paths, options=warp_options)
    except RuntimeError as e:  # GDAL raises RuntimeError via UseExceptions()
        message = str(e)
        if "Cannot find coordinate operations" in message or "EngineeringCRS" in message:
            raise RasterToolsError(
                "GDAL could not find a coordinate transformation between one of the "
                "inputs and the output CRS — this usually means that input carries a "
                "mislabelled or local/engineering CRS rather than a real one. If "
                "you're confident the pixel coordinates already line up with the rest "
                "of the stack, enable 'Assume all inputs share the same CRS' and try "
                f"again.\n\nGDAL detail: {message}"
            ) from e
        raise RasterToolsError(f"GDAL warp failed: {message}") from e
    finally:
        if cutline_path:
            gdal.Unlink(cutline_path)

    if result_ds is None:
        raise RasterToolsError(
            "GDAL warp returned no result — check that all inputs are readable and have a CRS."
        )

    result_ds = None  # flush and close the output dataset

    if progress_callback:
        progress_callback(output_path, True, "Merge complete")

    return output_path
