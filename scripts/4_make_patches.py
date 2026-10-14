#!/usr/bin/env python3
"""
Script 4: Make patches

Cuts each cataloged event's co-registered GeoTIFFs into square patches
(STRIDE_M controls the overlap between neighbours; STRIDE_M = PATCH_SIZE_M
means none) and writes them as individual GeoTIFFs, then validates every patch.
The train/val/test split is assigned afterwards in Step 5, which balances by
patch count and so needs the patches to exist first.

A patch covers PATCH_SIZE_M x PATCH_SIZE_M on the ground (2.56 km by default)
and is written at four resolutions plus the label, five files in all:

  patch_NNNN_input_10m.tif    256x256, 5 bands   S1 VV, S1 VH, NDVI, NDBI, permanent water
  patch_NNNN_input_80m.tif     32x32 , 5 bands   MERIT elevation, flowdir sin, flowdir cos, UDA, HAND
  patch_NNNN_input_160m.tif    16x16 , 2 bands   ISRIC SoilGrids v2.0 clay, sand
  patch_NNNN_input_2560m.tif    1x1  , 2N+2 bands Precipitation (N) + SoilMoisture (N), N=30 default,
                                                 then mapping-date Precipitation and SoilMoisture
  patch_NNNN_flood_mask.tif   256x256, 1 band    CEMS flood extent (1 = flooded)

The flood mask is the CEMS delineation only (flood_mask.tif from Step 3). It is
never altered with permanent water. Permanent water is provided as a separate
input band (band 5 of input_10m), so a model can distinguish pre-existing water
from new flooding but the label stays the raw observed inundation.

MERIT flow direction (D8) is encoded as (sin, cos) of its compass angle so the
circular variable has no artificial discontinuity at 0/360 degrees.

All four input grids and the label share one origin and use exact 10 / 80 / 160 /
2560 m pixels, so the five files of a patch are pixel-aligned and each covers the
same PATCH_SIZE_M footprint. See _grid() for why the transform is built from the
nominal resolution rather than from the AOI extent.

Input
  data/GEE_exports/{EMSR}/{folder}/  S1_VV_VH, S2_NDVI_NDBI, MERIT, Soil,
                                     ESA_WorldCover_PermanentWater, Precipitation,
                                     SoilMoisture, flood_mask  (all from Steps 2-3)
  data/metadata/released_events_metadata.csv    the catalog (one row per event)

Output
  data/patches/{EMSR}/{folder}/patch_NNNN_*.tif
  data/metadata/released_patches_metadata.csv    one row per patch (split added in Step 5)
  data/metadata/4_patch_validation_issues.csv    QC findings, if any

Usage
  python scripts/4_make_patches.py
"""

import argparse
import csv
import math
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

try:
    import rasterio
    from rasterio.transform import Affine
    from rasterio.warp import reproject, Resampling, transform_bounds
    from rasterio.coords import BoundingBox
    from rasterio.crs import CRS
except ImportError:
    print("ERROR: rasterio not found. Install with: pip install rasterio")
    sys.exit(1)

import config

# ── PATHS ─────────────────────────────────────────────────────────────────────
BASE_DIR            = config.BASE_DIR
GEE_EXPORTS_DIR     = config.GEE_EXPORTS_DIR
ACTIVATIONS_DIR     = config.ACTIVATIONS_DIR
PATCHES_DIR         = config.PATCHES_DIR
META_DIR            = config.META_DIR
CATALOG_CSV         = config.CSV_COMPLETE_METADATA
PATCH_METADATA_CSV  = config.CSV_PATCH_METADATA
VALIDATION_CSV      = config.CSV_PATCH_VALIDATION

# ── PATCH GEOMETRY (from config) ──────────────────────────────────────────────
PATCH_SIZE_M    = config.PATCH_SIZE_M
STRIDE_M        = config.STRIDE_M
MIN_VALID_RATIO = config.MIN_VALID_RATIO
NODATA          = config.PATCH_NODATA

# Resolution (m) of each stack and the per-patch pixel grid it produces.
RES_10M, RES_80M, RES_160M, RES_2560M = 10.0, 80.0, 160.0, 2560.0
PX_10M   = int(PATCH_SIZE_M / RES_10M)     # 256
PX_80M   = int(PATCH_SIZE_M / RES_80M)     # 32
PX_160M  = int(PATCH_SIZE_M / RES_160M)    # 16
PX_2560M = int(PATCH_SIZE_M / RES_2560M)   # 1

# Canonical per-event layer filenames (post Step 3 rename).
F_S1    = "S1_VV_VH.tif"
F_S2    = "S2_NDVI_NDBI.tif"
F_MERIT = "MERIT.tif"
F_SOIL  = "Soil.tif"
F_PW    = "ESA_WorldCover_PermanentWater.tif"
F_MASK  = "flood_mask.tif"
# Temporal layers are date-stamped per event (Precipitation_YYYYMMDD_YYYYMMDD.tif),
# so they are located by glob, not a fixed name.
G_PRE   = "Precipitation_*.tif"
G_SM    = "SoilMoisture_*.tif"

# Antecedent days per temporal layer. Each export holds those days plus the
# mapping date as its last band. input_2560m keeps the antecedent days first,
# so bands 1-2N mean the same as before, and appends the two mapping-date
# values: 2N+1 precipitation, 2N+2 soil moisture (61 and 62 for N = 30).
PRECIP_DAYS = config.N_DAYS_OVERRIDE.get("Precipitation", 30)
SOIL_MOISTURE_DAYS = config.N_DAYS_OVERRIDE.get("SoilMoisture", 30)
N_EVENT_DAY = 2
N_2560M = PRECIP_DAYS + SOIL_MOISTURE_DAYS + N_EVENT_DAY

# D8 flow direction code -> compass angle (degrees clockwise from East).
D8_ANGLE = {1: 0, 2: 45, 4: 90, 8: 135, 16: 180, 32: 225, 64: 270, 128: 315}

# Per-patch file -> (expected bands, expected H, W) for validation.
EXPECTED = {
    "input_10m":   (5, PX_10M,   PX_10M),
    "input_80m":   (5, PX_80M,   PX_80M),
    "input_160m":  (2, PX_160M,  PX_160M),
    "input_2560m": (N_2560M, PX_2560M, PX_2560M),
    "flood_mask":  (1, PX_10M,   PX_10M),
}


def _find_one(folder: Path, pattern: str, expected_bands: int) -> Optional[Path]:
    """Return a readable match with the expected band count, or None."""
    for path in sorted(folder.glob(pattern), reverse=True):
        try:
            with rasterio.open(path) as src:
                if src.count == expected_bands and src.crs is not None:
                    return path
        except Exception:
            continue
    return None


# ─── STACK BUILDERS ───────────────────────────────────────────────────────────

def _reproject_band(src, band_idx, dst, transform, crs, resampling):
    """Reproject one source band into dst (in place), normalising nodata to NODATA."""
    arr = src.read(band_idx).astype(np.float32)
    arr[~np.isfinite(arr)] = NODATA
    if src.nodata is not None:
        arr[arr == src.nodata] = NODATA
    reproject(
        source=arr, destination=dst,
        src_transform=src.transform, src_crs=src.crs,
        dst_transform=transform, dst_crs=crs,
        resampling=resampling, src_nodata=NODATA, dst_nodata=NODATA,
    )


def _grid(ref_bounds, res) -> Tuple[int, int, Affine]:
    """
    Pixel grid for one resolution, anchored to the event's top-left corner.

    The transform is built from the NOMINAL resolution, not from the AOI span.
    Deriving it with from_bounds(...) instead stretches the pixels to fill the
    extent exactly, so a 2560 m cell became e.g. 2576.25 m and an 80 m cell
    80.19 m. Because every stack was stretched by a different amount, the
    coarse stacks drifted away from the 10 m grid as the patch index grew:
    measured offsets reached ~2 km, i.e. the precipitation / soil-moisture cell
    of the last patches described a NEIGHBOURING tile's ground.

    Anchoring each grid at (minx, maxy) with exact `res`-sized pixels makes all
    four resolutions share one origin, and because 10, 80, 160 and 2560 all
    divide PATCH_SIZE_M the sub-grids nest exactly. The grid may now extend a
    fraction of a cell past the AOI's bottom-right; those cells read as nodata
    and fall outside the patch tiling, which is bounded by the 10 m grid.

    At least one cell in each direction: an AOI narrower than one cell of the
    coarsest stack (2560 m) would otherwise floor to 0. Such an event yields no
    full patch anyway and is dropped by the caller, but the grid must still be
    constructible to get there.
    """
    minx, miny, maxx, maxy = ref_bounds
    width  = max(1, int(round((maxx - minx) / res)))
    height = max(1, int(round((maxy - miny) / res)))
    # Anchored at the top-left corner, exact `res` pixels: Affine(a, b, c, d, e, f)
    # = (x-size, 0, x-origin, 0, -y-size, y-origin).
    return width, height, Affine(res, 0.0, minx, 0.0, -res, maxy)


def build_stack_10m(gee: Path, ref_bounds, ref_crs):
    """S1 VV, S1 VH, NDVI, NDBI, permanent_water -> (5, H, W) at 10 m."""
    w, h, transform = _grid(ref_bounds, RES_10M)
    stack = np.full((5, h, w), NODATA, dtype=np.float32)
    s1 = gee / F_S1
    if s1.exists():
        with rasterio.open(s1) as src:
            for i, b in enumerate((1, 2)):
                _reproject_band(src, b, stack[i], transform, ref_crs, Resampling.cubic)
    s2 = gee / F_S2
    if s2.exists():
        with rasterio.open(s2) as src:
            for i, b in enumerate((1, 2)):
                _reproject_band(src, b, stack[2 + i], transform, ref_crs, Resampling.cubic)
    pw = gee / F_PW
    if pw.exists():
        with rasterio.open(pw) as src:
            # permanent water is a 0/1 mask: nearest, keep binary, no nodata fill
            arr = src.read(1).astype(np.float32)
            dst = np.zeros((h, w), dtype=np.float32)
            reproject(
                source=arr, destination=dst,
                src_transform=src.transform, src_crs=src.crs,
                dst_transform=transform, dst_crs=ref_crs,
                resampling=Resampling.nearest,
            )
            stack[4] = (dst > 0).astype(np.float32)
    else:
        stack[4] = 0.0
    return stack, transform


def build_stack_80m(gee: Path, ref_bounds, ref_crs):
    """MERIT elevation, flowdir sin, flowdir cos, UDA, HAND -> (5, H, W) at 80 m."""
    w, h, transform = _grid(ref_bounds, RES_80M)
    stack = np.full((5, h, w), NODATA, dtype=np.float32)
    merit = gee / F_MERIT
    if merit.exists():
        with rasterio.open(merit) as src:
            _reproject_band(src, 1, stack[0], transform, ref_crs, Resampling.cubic)  # elev
            # flow direction -> sin/cos (nearest; discrete codes)
            d8 = src.read(2).astype(np.float32)
            sin_a = np.full(d8.shape, NODATA, dtype=np.float32)
            cos_a = np.full(d8.shape, NODATA, dtype=np.float32)
            for code, ang in D8_ANGLE.items():
                m = d8 == code
                sin_a[m] = math.sin(math.radians(ang))
                cos_a[m] = math.cos(math.radians(ang))
            for arr, slot in ((sin_a, 1), (cos_a, 2)):
                reproject(
                    source=arr, destination=stack[slot],
                    src_transform=src.transform, src_crs=src.crs,
                    dst_transform=transform, dst_crs=ref_crs,
                    resampling=Resampling.nearest, src_nodata=NODATA, dst_nodata=NODATA,
                )
            # UDA and HAND jump at channels and drainage divides, where cubic
            # overshoots into negative areas and heights: nearest, like flow dir.
            _reproject_band(src, 3, stack[3], transform, ref_crs, Resampling.nearest)  # UDA
            _reproject_band(src, 4, stack[4], transform, ref_crs, Resampling.nearest)  # HAND
    return stack, transform


def build_stack_160m(gee: Path, ref_bounds, ref_crs):
    """ISRIC SoilGrids v2.0 clay, sand -> (2, H, W) at 160 m."""
    w, h, transform = _grid(ref_bounds, RES_160M)
    stack = np.full((2, h, w), NODATA, dtype=np.float32)
    soil = gee / F_SOIL
    if soil.exists():
        with rasterio.open(soil) as src:
            for i, b in enumerate((1, 2)):
                _reproject_band(src, b, stack[i], transform, ref_crs, Resampling.cubic)
    return stack, transform


def build_stack_2560m(gee: Path, ref_bounds, ref_crs):
    """
    Precipitation + SoilMoisture -> (N_PRE + N_SOIL + 2, H, W) at 2560 m.
    Each dated temporal file must hold the configured antecedent days plus the
    mapping date as its last band. The antecedent days fill the first N_PRE +
    N_SOIL bands; the two mapping-date bands go last.
    """
    w, h, transform = _grid(ref_bounds, RES_2560M)
    stack = np.full((N_2560M, h, w), NODATA, dtype=np.float32)
    for k, (pattern, base, n_days) in enumerate((
        (G_PRE, 0, PRECIP_DAYS),
        (G_SM, PRECIP_DAYS, SOIL_MOISTURE_DAYS),
    )):
        p = _find_one(gee, pattern, n_days + 1)
        if p is None:
            continue
        with rasterio.open(p) as src:
            for i in range(n_days):
                _reproject_band(src, i + 1, stack[base + i], transform, ref_crs, Resampling.average)
            _reproject_band(src, n_days + 1, stack[PRECIP_DAYS + SOIL_MOISTURE_DAYS + k],
                            transform, ref_crs, Resampling.average)
    return stack, transform


def build_flood_mask(gee: Path, ref_bounds, ref_crs):
    """
    Flood mask at 10 m, CEMS delineation only. It must have been produced by
    Step 3; a missing label is a hard error, never an all-zero substitute.
    """
    w, h, transform = _grid(ref_bounds, RES_10M)
    mask_tif = gee / F_MASK
    if mask_tif.exists():
        out = np.zeros((h, w), dtype=np.float32)
        with rasterio.open(mask_tif) as src:
            arr = src.read(1).astype(np.float32)
            reproject(
                source=arr, destination=out,
                src_transform=src.transform, src_crs=src.crs,
                dst_transform=transform, dst_crs=ref_crs,
                resampling=Resampling.nearest,
            )
        return (out > 0).astype(np.uint8), transform
    raise FileNotFoundError(f"required flood label is missing: {mask_tif}")


# ─── PATCH EXTRACTION ─────────────────────────────────────────────────────────

def patch_grid(width, height) -> List[Tuple[int, int]]:
    """(row, col) origins in 10 m pixel space for a full tiling of the event."""
    size = PX_10M
    step = int(STRIDE_M / RES_10M)
    out = []
    r = 0
    while r + size <= height:
        c = 0
        while c + size <= width:
            out.append((r, c))
            c += step
        r += step
    return out


def has_valid_data(patch) -> bool:
    # Judge validity on the 4 data bands only (S1 VV/VH, NDVI, NDBI): the
    # permanent-water band is always written 0/1, never nodata, so including
    # it would make every patch look >=20% valid and the filter never fire.
    data = patch[:4]
    return (np.sum(data != NODATA) / data.size) >= MIN_VALID_RATIO


def write_patch(stacks, transforms, ref_crs, idx, r10, c10, out_dir) -> Optional[Dict]:
    """
    Extract + write one patch across all resolutions. Returns a metadata dict on
    success, or None if the patch is mostly nodata (skipped).
    """
    s10, s80, s160, s2560, mask = stacks
    t10, t80, t160, t2560, tmask = transforms
    name = f"patch_{idx:04d}"

    p10 = s10[:, r10:r10 + PX_10M, c10:c10 + PX_10M]
    if not has_valid_data(p10):
        return None

    r80, c80     = r10 // 8,   c10 // 8
    r160, c160   = r10 // 16,  c10 // 16
    r2560, c2560 = r10 // 256, c10 // 256

    p80   = s80[:, r80:r80 + PX_80M, c80:c80 + PX_80M]
    p160  = s160[:, r160:r160 + PX_160M, c160:c160 + PX_160M]
    p2560 = s2560[:, r2560:r2560 + PX_2560M, c2560:c2560 + PX_2560M]
    pmask = mask[r10:r10 + PX_10M, c10:c10 + PX_10M][np.newaxis]

    out_dir.mkdir(parents=True, exist_ok=True)
    items = [
        (p10, f"{name}_input_10m.tif", t10, c10, r10, "float32",
         ("S1_VV", "S1_VH", "NDVI", "NDBI", "PermanentWater")),
        (p80, f"{name}_input_80m.tif", t80, c80, r80, "float32",
         ("Elevation", "FlowDir_sin", "FlowDir_cos", "UDA", "HAND")),
        (p160, f"{name}_input_160m.tif", t160, c160, r160, "float32",
         ("Clay_pct", "Sand_pct")),
        (p2560, f"{name}_input_2560m.tif", t2560, c2560, r2560, "float32",
         tuple([f"Precipitation_day_{i + 1}" for i in range(PRECIP_DAYS)]
               + [f"SoilMoisture_day_{i + 1}" for i in range(SOIL_MOISTURE_DAYS)]
               + ["Precipitation_mapping_date", "SoilMoisture_mapping_date"])),
        (pmask, f"{name}_flood_mask.tif", tmask, c10, r10, "uint8",
         ("FloodMask",)),
    ]
    for data, fname, base_t, coff, roff, dtype, descriptions in items:
        t = base_t * Affine.translation(coff, roff)
        profile = {
            "driver": "GTiff", "height": data.shape[1], "width": data.shape[2],
            "count": data.shape[0], "dtype": dtype, "crs": ref_crs,
            "transform": t, "compress": "lzw",
            "nodata": None if dtype == "uint8" else NODATA,
        }
        with rasterio.open(out_dir / fname, "w", **profile) as dst:
            dst.write(data.astype(dtype))
            dst.descriptions = descriptions

    # Patch bounds from its 10 m transform.
    t = t10 * Affine.translation(c10, r10)
    minx, maxy = t * (0, 0)
    maxx, miny = t * (PX_10M, PX_10M)
    return {
        "patch_number": idx,
        "crs": str(ref_crs),
        "bounds_minx": minx, "bounds_miny": miny,
        "bounds_maxx": maxx, "bounds_maxy": maxy,
        "flood_pixels": int((pmask == 1).sum()),
        # Share of the patch under water. Kept alongside the raw count so
        # consumers can filter by flood density without knowing the grid size.
        "flood_fraction": float((pmask == 1).sum()) / float(PX_10M * PX_10M),
    }


# ─── VALIDATION ───────────────────────────────────────────────────────────────

def validate_patch(out_dir: Path, idx: int, repair: bool = True) -> List[Dict]:
    """Check one patch's five files and optionally repair NaN/Inf values."""
    issues = []
    name = f"patch_{idx:04d}"
    footprints = {}
    crs_values = {}
    expected_res = {
        "input_10m": RES_10M,
        "input_80m": RES_80M,
        "input_160m": RES_160M,
        "input_2560m": RES_2560M,
        "flood_mask": RES_10M,
    }
    for key, (bands, H, W) in EXPECTED.items():
        fpath = out_dir / f"{name}_{key}.tif"
        is_mask = key == "flood_mask"
        if not fpath.exists():
            issues.append({"patch": idx, "file": key, "check": "missing", "detail": "absent"})
            continue
        with rasterio.open(fpath) as src:
            data = src.read().astype(np.float32)
            profile = src.profile.copy()
            descriptions = src.descriptions
            footprints[key] = tuple(src.bounds)
            crs_values[key] = src.crs
            xres, yres = src.res
        if data.shape[0] != bands:
            issues.append({"patch": idx, "file": key, "check": "band_count",
                           "detail": f"expected {bands}, got {data.shape[0]}"})
        if data.shape[1:] != (H, W):
            issues.append({"patch": idx, "file": key, "check": "shape",
                           "detail": f"expected {(H, W)}, got {tuple(data.shape[1:])}"})
        if not (math.isclose(xres, expected_res[key], abs_tol=1e-6)
                and math.isclose(yres, expected_res[key], abs_tol=1e-6)):
            issues.append({"patch": idx, "file": key, "check": "resolution",
                           "detail": f"expected {expected_res[key]} m, got {xres}x{yres}"})
        bad = ~np.isfinite(data)
        if bad.any():
            issues.append({"patch": idx, "file": key, "check": "nan_inf",
                           "detail": (f"{int(bad.sum())} non-finite"
                                      + (f" -> {'0' if is_mask else NODATA}" if repair else ""))})
            if repair:
                data[bad] = 0.0 if is_mask else NODATA
                with rasterio.open(fpath, "w", **profile) as dst:
                    dst.write(data.astype("uint8" if is_mask else "float32"))
                    dst.descriptions = descriptions
        if is_mask:
            uniq = set(np.unique(data).tolist())
            if not uniq <= {0.0, 1.0}:
                issues.append({"patch": idx, "file": key, "check": "mask_not_binary",
                               "detail": f"values {sorted(uniq)[:5]}"})

    reference_bounds = footprints.get("input_10m")
    reference_crs = crs_values.get("input_10m")
    if reference_bounds is not None:
        for key, bounds in footprints.items():
            if not all(math.isclose(a, b, abs_tol=1e-4)
                       for a, b in zip(bounds, reference_bounds)):
                issues.append({"patch": idx, "file": key, "check": "footprint",
                               "detail": "does not match input_10m bounds"})
            if crs_values[key] != reference_crs:
                issues.append({"patch": idx, "file": key, "check": "crs",
                               "detail": f"expected {reference_crs}, got {crs_values[key]}"})
    return issues


# ─── MAIN ─────────────────────────────────────────────────────────────────────

def find_gee_folder(folder_name: str) -> Optional[Path]:
    p = GEE_EXPORTS_DIR / folder_name.split("_")[0] / folder_name
    return p if p.exists() else None


def load_aoi(folder_name: str, crs):
    """
    The product's CEMS AOI polygon in the patch CRS, or None if it is missing.

    CEMS maps flood only inside this polygon, while the patches tile its whole
    bounding box, so label 0 outside it means "not mapped", not "dry".
    """
    aoi_shp = ACTIVATIONS_DIR / folder_name.split("_")[0] / folder_name / "aoi" / "aoi.shp"
    if not aoi_shp.exists():
        return None
    try:
        import geopandas as gpd
        g = gpd.read_file(aoi_shp).to_crs(crs)
        geom = g.union_all() if hasattr(g, "union_all") else g.unary_union
        return geom if geom.is_valid else geom.buffer(0)
    except Exception as exc:                          # noqa: BLE001
        print(f"    ! AOI unreadable, aoi_fraction left blank: {exc}")
        return None


def aoi_fraction(aoi, minx, miny, maxx, maxy):
    """Share of the patch footprint inside the AOI polygon, 0-1, 4 decimals."""
    if aoi is None:
        return ""
    from shapely.geometry import box
    patch = box(minx, miny, maxx, maxy)
    return round(patch.intersection(aoi).area / patch.area, 4)


META_FIELDS  = ["patch_index", "emsr_code", "folder_name", "patch_number",
                "crs", "bounds_minx", "bounds_miny", "bounds_maxx", "bounds_maxy",
                "flood_pixels", "flood_fraction", "basin_id", "continent", "climate",
                "sensor_resolution_m", "resolution_class", "aoi_fraction"]
ISSUE_FIELDS = ["emsr_code", "folder_name", "patch", "file", "check", "detail"]


def _append_csv(path: Path, fields: List[str], rows: List[Dict]) -> None:
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--verify", action="store_true",
        help="validate every patch already listed in the metadata; write no rasters",
    )
    args = parser.parse_args(argv)
    try:
        config.validate_config()
    except ValueError as exc:
        parser.error(str(exc))

    # The published five-file patch schema has fixed bands from every built-in
    # source. Layer toggles remain useful for running only the download and
    # preprocessing stages, but Step 4 must not silently manufacture nodata
    # placeholders for a disabled source.
    required = ("S1", "S2_indices", "MERIT", "Soil", "ESA_PW",
                "Precipitation", "SoilMoisture")
    disabled = [key for key in required if not config.is_enabled(key)]
    if disabled:
        parser.error(
            "Step 4 requires every built-in layer for the fixed patch schema; "
            f"enable: {', '.join(disabled)}"
        )

    print("=" * 80)
    print("  Script 4: Make patches")
    print(f"  Patch size : {PATCH_SIZE_M} m  ({PX_10M}x{PX_10M} @ 10 m), stride {STRIDE_M} m")
    print(f"  Output     : {PATCHES_DIR}")
    print("=" * 80)

    config.migrate_csv_names()

    if not CATALOG_CSV.exists():
        print(f"\nERROR: catalog not found: {CATALOG_CSV}\n  Run Step 3 first.")
        sys.exit(1)

    with open(CATALOG_CSV, newline="", encoding="utf-8") as f:
        catalog = list(csv.DictReader(f))
    print(f"\nCataloged events: {len(catalog)}")

    META_DIR.mkdir(parents=True, exist_ok=True)
    PATCH_METADATA_CSV.parent.mkdir(parents=True, exist_ok=True)

    # Resume from the metadata CSV: an event counts as done only once its rows
    # are recorded there (appended after all its patches are written), so a
    # crash mid-event redoes that event instead of leaving it half-patched.
    done_events = set()
    indexed_patches: Dict[str, List[int]] = {}
    next_index = 0
    if PATCH_METADATA_CSV.exists():
        with open(PATCH_METADATA_CSV, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                done_events.add(r["folder_name"])
                indexed_patches.setdefault(r["folder_name"], []).append(
                    int(r["patch_number"])
                )
                next_index = max(next_index, int(r["patch_index"]) + 1)
    if done_events:
        print(f"Resuming: {len(done_events)} events already in {PATCH_METADATA_CSV.name}")

    # The documented QC file always exists, even when it contains only a header.
    # A full --verify run replaces stale findings with the current state.
    if args.verify or not VALIDATION_CSV.exists():
        with open(VALIDATION_CSV, "w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=ISSUE_FIELDS).writeheader()

    n_events = n_patches = n_issues = 0

    for i, row in enumerate(catalog, 1):
        folder_name = row["folder_name"]
        emsr = folder_name.split("_")[0]
        out_dir = PATCHES_DIR / emsr / folder_name
        if folder_name in done_events:
            if not args.verify:
                print(f"[{i}/{len(catalog)}] {folder_name}  -- already done, skipped")
                continue
            event_issues = []
            patch_numbers = indexed_patches.get(folder_name, [])
            for patch_number in patch_numbers:
                for issue in validate_patch(out_dir, patch_number, repair=False):
                    issue.update({"emsr_code": emsr, "folder_name": folder_name})
                    event_issues.append(issue)
            if event_issues:
                _append_csv(VALIDATION_CSV, ISSUE_FIELDS, event_issues)
            n_events += 1
            n_patches += len(patch_numbers)
            n_issues += len(event_issues)
            print(f"[{i}/{len(catalog)}] {folder_name}  -- verified "
                  f"{len(patch_numbers)} patches, {len(event_issues)} issue(s)")
            continue

        if args.verify:
            print(f"[{i}/{len(catalog)}] {folder_name}  -- not in patch metadata, skipped")
            continue

        gee = find_gee_folder(folder_name)
        if gee is None:
            print(f"[{i}/{len(catalog)}] {folder_name}  -- no GEE export, skipped")
            continue

        merit = gee / F_MERIT
        if not merit.exists():
            print(f"[{i}/{len(catalog)}] {folder_name}  -- no MERIT.tif, skipped")
            continue
        with rasterio.open(merit) as src:
            ref_crs, ref_bounds = src.crs, src.bounds
        if ref_crs is None:
            print(f"[{i}/{len(catalog)}] {folder_name}  -- MERIT.tif has no CRS, skipped")
            continue
        # The patch grid is defined in METRES (PATCH_SIZE_M, RES_10M...), so the
        # reference must be a projected CRS. MERIT is normally exported in the
        # event's local UTM zone, but older exports are geographic (EPSG:4326):
        # dividing a span in degrees by 10 m then floors to 0 and the grid
        # collapses. Reproject those to the local UTM zone of the AOI centre.
        if ref_crs is not None and ref_crs.is_geographic:
            lon = (ref_bounds.left + ref_bounds.right) / 2.0
            lat = (ref_bounds.bottom + ref_bounds.top) / 2.0
            zone = min(60, max(1, int((lon + 180) // 6) + 1))
            utm = CRS.from_epsg((32600 if lat >= 0 else 32700) + zone)
            b = transform_bounds(ref_crs, utm, *ref_bounds)
            # Snap the reprojected extent DOWN to a whole number of 10 m cells.
            # _grid() floors width to int(span / res), so a span that is not an
            # exact multiple of the resolution leaves a remainder that
            # from_bounds() spreads over the pixels, making them slightly larger
            # than 10 m (observed up to 10.03 m) and every patch footprint
            # correspondingly wider than PATCH_SIZE_M. Trimming the extent keeps
            # the pixel size exact; at most one cell of ground is dropped.
            w = (b[2] - b[0]) // RES_10M * RES_10M
            h = (b[3] - b[1]) // RES_10M * RES_10M
            ref_bounds = BoundingBox(b[0], b[1], b[0] + w, b[1] + h)
            ref_crs = utm

        # An AOI smaller than one patch in either direction yields no full patch.
        # Skip it up front rather than building five stacks to tile nothing.
        span_x = ref_bounds[2] - ref_bounds[0]
        span_y = ref_bounds[3] - ref_bounds[1]
        if span_x < PATCH_SIZE_M or span_y < PATCH_SIZE_M:
            print(f"[{i}/{len(catalog)}] {folder_name}  -- AOI {span_x:.0f}x{span_y:.0f} m "
                  f"< {PATCH_SIZE_M} m patch, no full patch fits, skipped")
            continue

        t0 = time.time()
        s10,   t10   = build_stack_10m(gee, ref_bounds, ref_crs)
        s80,   t80   = build_stack_80m(gee, ref_bounds, ref_crs)
        s160,  t160  = build_stack_160m(gee, ref_bounds, ref_crs)
        s2560, t2560 = build_stack_2560m(gee, ref_bounds, ref_crs)
        mask,  tmask = build_flood_mask(gee, ref_bounds, ref_crs)
        stacks     = (s10, s80, s160, s2560, mask)
        transforms = (t10, t80, t160, t2560, tmask)
        aoi = load_aoi(folder_name, ref_crs)

        grid = patch_grid(s10.shape[2], s10.shape[1])
        event_rows: List[Dict] = []
        event_issues: List[Dict] = []
        for idx, (r10, c10) in enumerate(grid):
            meta = write_patch(stacks, transforms, ref_crs, idx, r10, c10, out_dir)
            if meta is None:
                continue
            meta.update({
                "emsr_code": emsr, "folder_name": folder_name,
                "basin_id": row.get("basin_id", ""),
                "continent": row.get("continent", ""),
                "climate": row.get("climate", ""),
                "resolution_class": row.get("resolution_class", ""),
                "sensor_resolution_m": row.get("sensor_resolution_m", ""),
                "aoi_fraction": aoi_fraction(aoi, meta["bounds_minx"], meta["bounds_miny"],
                                             meta["bounds_maxx"], meta["bounds_maxy"]),
            })
            for iss in validate_patch(out_dir, idx):
                iss.update({"emsr_code": emsr, "folder_name": folder_name})
                event_issues.append(iss)
            meta["patch_index"] = next_index
            next_index += 1
            event_rows.append(meta)

        # Append this event's rows only after every patch is on disk: the CSV
        # is the resume marker, so a crash before this line redoes the event.
        _append_csv(PATCH_METADATA_CSV, META_FIELDS, event_rows)
        if event_issues:
            _append_csv(VALIDATION_CSV, ISSUE_FIELDS, event_issues)

        n_events += 1
        n_patches += len(event_rows)
        n_issues += len(event_issues)
        print(f"[{i}/{len(catalog)}] {folder_name}  -- {len(event_rows)}/{len(grid)} patches "
              f"[{time.time() - t0:.0f}s]", flush=True)

    print("\n" + "=" * 80)
    verb = "VERIFIED" if args.verify else "DONE"
    print(f"{verb}  events={n_events}  patches={n_patches}  "
          f"validation_issues={n_issues}")
    print(f"  metadata: {PATCH_METADATA_CSV} ({next_index} patches total)")
    print("=" * 80)


if __name__ == "__main__":
    main()
