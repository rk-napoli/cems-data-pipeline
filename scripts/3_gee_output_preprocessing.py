#!/usr/bin/env python3
"""
Script 3: GEE Output Preprocessing — metadata builder

This step builds the dataset catalog. An event missing a CORE layer is
incomplete and is left out of the catalog; it is recorded in the missing-layers
report instead. Missing only a custom (user-added) layer is tolerated: the event
stays in the catalog and the absent custom layer is still noted in the report.

For each completed GEE export event:
  1. Reorganizes the export folder (flatten, merge GEE tiles, canonical names).
  2. Rasterizes the CEMS flood extent shapefile (flood_extent/event.shp)
     to flood_mask.tif aligned to the S1_VV_VH.tif grid (or any reference layer).
  3. Assigns HydroBASINS basin ID from the AOI centroid.
  4. Adds geographic + climate context per event:
       continent          point-in-polygon on a world continents layer
                          (Natural Earth), nearest-coast fallback, two boundary fixes.
       climate            Koppen-Geiger main class (A/B/C/D/E), majority class over
                          the AOI sampled from the Beck et al. (2018) raster.
       aoi_area_km2       total ground area of the flood_mask footprint, summed over
                          all pixels with a per-row cos(latitude) ground area.
       flooded_area_km2   ground area under water, the same per-pixel sum over the
                          flooded pixels (flood_mask == 1).
  5. Merges sensor metadata and writes the dataset catalog.

aoi_area_km2 and flooded_area_km2 come from the same flood_mask.tif and the same
per-pixel area, so flooded_area_km2 <= aoi_area_km2 always holds and both share
one definition.

The world continents layer and the Koppen raster are not in the repository; they
are downloaded on first run, the same way HydroBASINS is fetched. Budget roughly
3.3 GB for HydroBASINS Level-12 and about 235 MB for the other two, cached under data/
and fetched once however many events are processed later.

If one of those three downloads fails the run does NOT abort: the catalog is still
built and the affected column (continent or climate) is left empty for every event,
with a warning. Re-running this step once the download succeeds fills the column in
place. Note that Step 5 balances the split per continent, so re-run before splitting
rather than after.

The set of layers checked comes from config.py (enabled layers only), so a
subset config or a custom temporal length never produces a "failed" event.

Output files:
  data/GEE_exports/{folder}/flood_mask.tif   binary flood mask per event (1=flooded)
  metadata/3_dataset_metadata.csv            events new in this run
  metadata/released_events_metadata.csv      full accumulated catalog (one row per event)
  metadata/3_missing_layers_report.csv       per event, which enabled layers are absent

Usage:
  python scripts/3_gee_output_preprocessing.py
"""

import argparse
import csv
import sys
import zipfile
from contextlib import ExitStack
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

try:
    import rasterio
    from rasterio.features import rasterize as rio_rasterize
    from rasterio.merge import merge as rio_merge
except ImportError:
    print("ERROR: rasterio not found. Install with: pip install rasterio")
    sys.exit(1)

try:
    import geopandas as gpd
except ImportError:
    print("ERROR: geopandas not found. Install with: pip install geopandas")
    sys.exit(1)

try:
    import requests
except ImportError:
    print("ERROR: requests not found. Install with: pip install requests")
    sys.exit(1)

try:
    import pandas as pd
except ImportError:
    print("ERROR: pandas not found. Install with: pip install pandas")
    sys.exit(1)


# ─── PATH SETUP ──────────────────────────────────────────────────────────────

import config
from config import enabled_layers
from add_gee_layers import core_keys

BASE_DIR             = config.BASE_DIR
DATA_DIR             = config.DATA_DIR
META_DIR             = config.META_DIR
GEE_EXPORTS_DIR      = config.GEE_EXPORTS_DIR
ACTIVATIONS_DIR  = config.ACTIVATIONS_DIR
ACTIVATIONS_CSV      = config.CSV_ACTIVATION_CATALOG
GEE_TASKS_CSV        = config.CSV_GEE_EXPORT_STATUS
DATASET_METADATA_CSV = config.CSV_DATASET_METADATA
COMPLETE_METADATA_CSV = config.CSV_COMPLETE_METADATA
MISSING_LAYERS_CSV   = config.CSV_MISSING_LAYERS
HYDROBASINS_DIR      = config.HYDROBASINS_DIR
CONTINENTS_DIR       = config.CONTINENTS_DIR
CLIMATE_DIR          = config.CLIMATE_DIR

# Natural Earth admin-0 countries (carries a CONTINENT field). ~250 KB.
NE_URL = ("https://naciscdn.org/naturalearth/110m/cultural/"
          "ne_110m_admin_0_countries.zip")
NE_SHP = CONTINENTS_DIR / "ne_110m_admin_0_countries.shp"

# Beck et al. (2018) Koppen-Geiger present-day map at 0.0083 deg (~1 km). ~23 MB
# tif inside a small zip on Figshare. Cite Beck et al. (2018) when using it.
# Must be the ndownloader.figshare.com host, NOT figshare.com/ndownloader/...
# The latter now answers automated requests with "HTTP 202 Accepted" and an
# empty body instead of the file, which silently produced a 0-byte zip and an
# empty `climate` column for every event.
KOPPEN_URL = "https://ndownloader.figshare.com/files/12407516"  # Beck_KG_V1.zip
KOPPEN_TIF = CLIMATE_DIR / "Beck_KG_V1_present_0p0083.tif"

# Natural Earth CONTINENT -> our catalog label.
NE_CONTINENT = {
    "Africa": "Africa", "Europe": "Europe", "Asia": "Asia",
    "North America": "North America", "South America": "South America",
    "Oceania": "Australia/Oceania",
}

# Koppen raster value -> main class. A: 1-3, B: 4-7, C: 8-16, D: 17-28, E: 29-30.
KOPPEN_LABEL = {"A": "A Tropical", "B": "B Arid", "C": "C Temperate",
                "D": "D Cold", "E": "E Polar"}

# Layer file → expected band count, derived from the ENABLED registry. Used only
# to REPORT missing layers, never to drop an activation. flood_mask is added
# because Script 3 produces it locally (it is not a GEE export).
def _expected_layers():
    layers = {spec.key: {"file": spec.filename, "bands": spec.band_count(),
                         "temporal": spec.kind == "temporal"}
              for spec in enabled_layers()}
    layers["flood_mask"] = {
        "file": "flood_mask.tif", "bands": 1, "temporal": False
    }
    return layers

# Legacy GEE export name → canonical filename (kept for older exports on disk).
LAYER_RENAME = {
    "S1.tif":         "S1_VV_VH.tif",
    "S2_indices.tif": "S2_NDVI_NDBI.tif",
    "land_cover.tif": "S2_NDVI_NDBI.tif",
    "ESA_PW.tif":     "ESA_WorldCover_PermanentWater.tif",
}


# ─── EXPORT REORGANIZATION ───────────────────────────────────────────────────

def reorganize_export(export_root: Path) -> bool:
    """
    Bring a downloaded GEE export folder into the canonical flat structure:

      data/GEE_exports/{folder_name}/
        S1_VV_VH.tif        2 bands
        land_cover.tif      2 bands
        MERIT.tif           4 bands
        Soil.tif            2 bands
        ESA_WorldCover_PermanentWater.tif  1 band  permanent water (ESA WorldCover)
        Precipitation.tif  10 bands
        SoilMoisture.tif   10 bands

    Three things are handled:
      1. Flatten nested subfolder — older exports written with a slash in the
         file prefix landed at export_root/{folder_name}/ rather than
         export_root/, so that nesting is flattened here.
      2. Merge spatial tiles — when an export exceeds GEE's per-file limit it is
         split into tiles named {Layer}-XXXXXXXXXX-XXXXXXXXXX.tif.  Any number of
         tiles is supported; they are mosaicked and the originals deleted.
      3. Rename to canonical names (S1.tif → S1_VV_VH.tif, S2_indices.tif → land_cover.tif).

    Idempotent: already-reorganized folders are skipped at each sub-step.
    Returns True if the folder looks complete after reorganization.
    """
    # ── Step 1: flatten nested subfolder ─────────────────────────────────────
    for sub in list(export_root.iterdir()):
        if not sub.is_dir():
            continue
        tifs = list(sub.glob("*.tif"))
        if not tifs:
            continue
        for f in list(sub.iterdir()):
            dest = export_root / f.name
            if not dest.exists():
                f.rename(dest)
        # remove subfolder only if now empty
        remaining = list(sub.iterdir())
        if not remaining:
            sub.rmdir()

    # ── Step 2: merge spatial tiles → canonical single files ─────────────────
    # For each enabled layer, find its tiles "{stem}-XXXX-YYYY.tif" and mosaic
    # them. Temporal layers are date-stamped (Precipitation_YYYYMMDD_YYYYMMDD),
    # so their stem is discovered from disk and the merged file keeps that name.
    merge_specs = []  # (tile_prefix, out_name, expected_bands)
    for spec in enabled_layers():
        stem = spec.filename[:-4]
        if spec.kind == "temporal":
            # Discover the dated stem(s) present (one per temporal layer per event).
            dated = {t.name.split("-")[0] for t in export_root.glob(f"{stem}_*-*.tif")}
            dated |= {p.stem for p in export_root.glob(f"{stem}_*.tif") if "-" not in p.stem}
            for d in sorted(dated):
                merge_specs.append((d, f"{d}.tif", spec.band_count()))
        else:
            merge_specs.append((stem, spec.filename, spec.band_count()))

    for prefix, out_name, expected_bands in merge_specs:
        out_path = export_root / out_name
        tiles    = sorted(export_root.glob(f"{prefix}-*.tif"))

        if not tiles:
            continue  # no tiles; single file or already merged

        if out_path.exists():
            if is_valid_tif(out_path, expected_bands):
                # A valid merged file already exists; leftover tiles are stale.
                for t in tiles:
                    t.unlink(missing_ok=True)
                continue
            print(f"    ! replacing corrupt merged file: {out_path.name}")
            out_path.unlink()

        # Validate tiles (skip 0-byte/corrupt files — they were incomplete downloads)
        valid_tiles = [t for t in tiles if t.stat().st_size > 0]
        if not valid_tiles:
            print(f"    ! all tiles for {prefix} are 0-byte — re-run script 2 to re-download")
            continue
        if len(valid_tiles) < len(tiles):
            bad = [t.name for t in tiles if t.stat().st_size == 0]
            print(f"    ! skipping corrupt (0-byte) tiles for {prefix}: {bad}")
            print("      Delete them and re-run script 2, then script 3 again")
            continue

        tmp_path = out_path.with_suffix(".tmp.tif")
        try:
            with ExitStack() as stack:
                datasets = [stack.enter_context(rasterio.open(t)) for t in valid_tiles]
                mosaic, transform = rio_merge(datasets)
                profile = datasets[0].profile.copy()
                profile.update(height=mosaic.shape[1], width=mosaic.shape[2],
                               transform=transform)
                with rasterio.open(tmp_path, "w", **profile) as dst:
                    dst.write(mosaic)
            if not is_valid_tif(tmp_path, expected_bands):
                tmp_path.unlink(missing_ok=True)
                raise ValueError("merged output failed GeoTIFF validation")
            tmp_path.replace(out_path)
            for t in valid_tiles:
                t.unlink(missing_ok=True)
            print(f"    merged {len(valid_tiles)} {prefix} tiles → {out_path.name}")
        except Exception as e:
            tmp_path.unlink(missing_ok=True)
            print(f"    ! tile merge failed for {prefix}: {e}")

    # ── Step 3: rename to canonical filenames ─────────────────────────────────
    for old_name, new_name in LAYER_RENAME.items():
        src = export_root / old_name
        dst = export_root / new_name
        if src.exists():
            if not dst.exists():
                src.rename(dst)
            else:
                # Never discard the only readable copy merely because a corrupt
                # canonical path happens to exist.
                try:
                    with rasterio.open(src) as src_ds:
                        expected = src_ds.count
                    if is_valid_tif(dst, expected):
                        src.unlink()
                    else:
                        dst.unlink()
                        src.rename(dst)
                except Exception:
                    # Keep both for inspection; missing_layers_for will reject a
                    # corrupt canonical file instead of hiding the problem.
                    pass

    return True


# ─── RESOLUTION MAPPING ──────────────────────────────────────────────────────
# Actual resolutions extracted from 930 Europe activation PDFs (not theoretical specs).
# Flood mapping uses wide-swath modes — values reflect real usage.

SENSOR_RESOLUTION = {
    'Aerial': 0.2, 'Plane imagery': 0.2, 'UAS/UAV': 0.5,
    'Pléiades Neo': 0.3,
    'Pléiades-1A': 0.5, 'Pléiades-1B': 0.5, 'Pléiades-1A/B': 0.5, 'Pléiades': 0.5,
    'WorldView-1': 0.5, 'WorldView-2': 0.5, 'WorldView-3': 0.5, 'WorldView-4': 0.5,
    'WorldView': 0.5,   # unqualified in some PDFs; every WorldView is 0.5 m here
    'GeoEye-1': 0.5, 'SkySat': 0.5, 'Legion': 0.5, 'Deimos-2': 0.75,
    'SPOT-6': 1.5, 'SPOT-7': 1.5, 'SPOT-6/7': 1.5, 'SPOT': 1.5,
    'ICEYE': 2.5,
    'TerraSAR-X': 3.0, 'COSMO-SkyMed SG': 3.0, 'PlanetScope': 3.0,
    'ALOS-2': 3.0, 'RADARSAT Constellation': 3.0, 'orthoimages': 3.9,
    'RADARSAT-2': 4.0, 'COSMO-SkyMed': 5.0, 'RapidEye': 5.0,
    'Sentinel-1A': 10.0, 'Sentinel-1B': 10.0, 'Sentinel-1A/B': 10.0, 'Sentinel-1': 10.0,
    'Sentinel-2A': 10.0, 'Sentinel-2B': 10.0, 'Sentinel-2A/B': 10.0,
    'Sentinel-2': 10.0, 'Sentinel': 10.0, 'SAOCOM': 10.0,
    'PAZ': 15.0, 'Landsat-8': 15.0, 'Landsat-9': 15.0,
    'ESRI World Imagery': 30.0,
}


def get_post_sensor_resolution(post_sensor_string: str) -> Optional[float]:
    """Return best (minimum) resolution from a comma/semicolon-separated sensor string."""
    import re as _re
    if not post_sensor_string or not post_sensor_string.strip():
        return None
    resolutions = [
        SENSOR_RESOLUTION[s.strip()]
        for s in _re.split('[,;]', post_sensor_string)
        if s.strip() in SENSOR_RESOLUTION
    ]
    return min(resolutions) if resolutions else None


def mapping_date(folder_name: str) -> str:
    """
    YYYY-MM-DD from the folder name's YYYYMMDD suffix: the CEMS "Situation as
    of" date that Step 1 read from the map, i.e. the acquisition date of the
    image the flood was delineated from. Step 2's antecedent windows end here.
    """
    import re
    m = re.search(r"_(\d{4})(\d{2})(\d{2})$", folder_name)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def classify_resolution(resolution_m: Optional[float]) -> str:
    if resolution_m is None:
        return 'unknown'
    if resolution_m < 3.0:
        return 'very-high'
    if resolution_m < 10.0:
        return 'high'
    return 'medium'


# ─── VALIDATION FUNCTIONS ────────────────────────────────────────────────────

def is_valid_tif(file_path: Path, expected_bands: int) -> bool:
    """
    Check if a TIF file is valid (non-zero size, readable, correct band count).
    Returns False for corrupted files (0-byte files, wrong band count, etc.).
    """
    if not file_path.exists():
        return False

    # Check file size (0-byte files are corrupted)
    if file_path.stat().st_size == 0:
        return False

    try:
        with rasterio.open(file_path) as src:
            # Check band count
            if src.count != expected_bands:
                return False
            # Try to read metadata (validates file structure)
            _ = src.bounds
            _ = src.transform
            return True
    except Exception:
        return False


def is_valid_flood_mask(folder: Path) -> bool:
    """The binary label must share the exact Sentinel-1 reference grid."""
    mask_path = folder / "flood_mask.tif"
    ref_path = folder / "S1_VV_VH.tif"
    if not is_valid_tif(mask_path, 1) or not is_valid_tif(ref_path, 2):
        return False
    try:
        with rasterio.open(mask_path) as mask, rasterio.open(ref_path) as ref:
            return (
                mask.crs == ref.crs
                and (mask.width, mask.height) == (ref.width, ref.height)
                and mask.transform.almost_equals(ref.transform)
            )
    except Exception:
        return False


def _resolve_layer_files(folder: Path, fname: str, temporal: bool = False) -> List[Path]:
    """
    Locate a layer file in an event folder. Temporal layers are date-stamped
    (e.g. Precipitation_YYYYMMDD_YYYYMMDD.tif), so they are matched by glob on
    the filename stem; everything else is an exact name.
    """
    stem = fname[:-4]
    if temporal:
        return sorted(folder.glob(f"{stem}_*.tif"))
    p = folder / fname
    return [p] if p.exists() else []


def missing_layers_for(folder: Path) -> List[str]:
    """
    Return the list of ENABLED layers absent (or wrong band count) for one
    event folder. The caller decides gating: an absent CORE layer excludes the
    event from the catalog, an absent custom layer does not.
    """
    missing = []
    for key, spec in _expected_layers().items():
        if key == "flood_mask":
            if not is_valid_flood_mask(folder):
                missing.append(key)
            continue
        paths = _resolve_layer_files(folder, spec["file"], spec["temporal"])
        if not any(is_valid_tif(path, spec["bands"]) for path in paths):
            missing.append(key)
    return missing


# ─── HYDROBASINS FUNCTIONS ───────────────────────────────────────────────────

def download_hydrobasins_level12():
    """
    Download HydroSHEDS HydroBASINS level 12 global dataset.
    Downloads regional shapefiles and merges them.
    """
    HYDROBASINS_DIR.mkdir(parents=True, exist_ok=True)
    merged_file = HYDROBASINS_DIR / "hybas_lev12_global.shp"

    if merged_file.exists():
        print(f"  HydroBASINS level 12 already downloaded: {merged_file}")
        return merged_file

    print("\n  Downloading HydroBASINS level 12 data...")
    print("  This will download regional datasets from HydroSHEDS...")

    # HydroSHEDS regional downloads for level 12
    # URL pattern: https://data.hydrosheds.org/file/hydrobasins/standard/hybas_[region]_lev12_v1c.zip
    regions = [
        "af",  # Africa
        "ar",  # Arctic
        "as",  # Asia
        "au",  # Australia
        "eu",  # Europe
        "na",  # North America
        "sa",  # South America
        "si",  # Siberia
    ]

    gdfs = []

    for region in regions:
        zip_file = HYDROBASINS_DIR / f"hybas_{region}_lev12_v1c.zip"
        url = f"https://data.hydrosheds.org/file/hydrobasins/standard/hybas_{region}_lev12_v1c.zip"

        # Download if not exists
        if not zip_file.exists():
            print(f"    Downloading {region.upper()}...", end=" ", flush=True)
            try:
                response = requests.get(url, stream=True, timeout=60)
                response.raise_for_status()

                with open(zip_file, 'wb') as f:
                    for chunk in response.iter_content(chunk_size=8192):
                        f.write(chunk)
                print("✓")
            except Exception as e:
                print(f"✗ Failed: {e}")
                continue

        # Extract and read shapefile
        try:
            with zipfile.ZipFile(zip_file, 'r') as zip_ref:
                zip_ref.extractall(HYDROBASINS_DIR / region)

            # Find the .shp file
            shp_files = list((HYDROBASINS_DIR / region).glob("*.shp"))
            if shp_files:
                gdf = gpd.read_file(shp_files[0])
                gdfs.append(gdf)
        except Exception as e:
            print(f"    ! Failed to extract {region}: {e}")
            continue

    if not gdfs:
        print("  ! Failed to download any HydroBASINS regions")
        return None

    # Merge all regions
    print("  Merging regional datasets...")
    global_basins = gpd.GeoDataFrame(pd.concat(gdfs, ignore_index=True))

    # Save merged file
    global_basins.to_file(merged_file)
    print(f"  ✓ Saved merged HydroBASINS to {merged_file}")

    return merged_file


def get_basin_id(aoi_shp_path: Path, basins_gdf: gpd.GeoDataFrame) -> Optional[str]:
    """
    HydroBASINS Pfafstetter Level-5 code(s) for an activation: EVERY Level-5
    basin whose Level-12 cell intersects the AOI's BOUNDING BOX, '-'-joined.

    The bounding box, not the AOI polygon and not its centroid. That is the rule
    the released catalog was built with, verified against the stored basin_id on
    a 25-event sample: bbox matched 24/25, polygon 19/25, centroid 14/25. The
    bbox reaches basins the AOI outline itself does not touch, and the released
    data includes them — 34% of released events carry more than one basin.

    An earlier version of this function used the centroid and returned a single
    code. That silently REPLACED the richer values whenever an existing event was
    re-processed, and basin_id drives the split's basin-exclusivity constraint,
    so a weaker basin set means a weaker leakage guarantee. Do not "simplify"
    this back to a centroid lookup.

    Args:
        aoi_shp_path: Path to AOI shapefile
        basins_gdf: GeoDataFrame of HydroBASINS level 12 (must include PFAF_ID)

    Returns:
        '-'-joined Level-5 codes, ascending (e.g. "18170-18180-18191"), or None.
    """
    from shapely.geometry import box

    def _l5(pfaf_id) -> str:
        return str(int(pfaf_id))[:5]

    try:
        aoi_gdf = gpd.read_file(aoi_shp_path)
        if aoi_gdf.crs is not None and aoi_gdf.crs.to_epsg() != 4326:
            aoi_gdf = aoi_gdf.to_crs(epsg=4326)
        if basins_gdf.crs is not None and basins_gdf.crs.to_epsg() != 4326:
            basins_gdf = basins_gdf.to_crs(epsg=4326)

        bbox = box(*aoi_gdf.total_bounds)
        hit = basins_gdf[basins_gdf.intersects(bbox)]

        if len(hit):
            codes = sorted({_l5(v) for v in hit["PFAF_ID"]})
            return "-".join(codes)

        # No intersection at all — an AOI wholly offshore. Fall back to the
        # nearest basin so the event still gets a code rather than None.
        centroid = aoi_gdf.union_all().centroid
        dist = basins_gdf.geometry.distance(centroid)
        nearest = dist.idxmin()
        if dist.loc[nearest] < 0.5:          # ~50 km
            return _l5(basins_gdf.loc[nearest, "PFAF_ID"])

        return None

    except Exception:
        return None


# ─── FLOOD MASK RASTERIZATION ────────────────────────────────────────────────

def rasterize_flood_mask(export_folder: Path, act_folder: Path) -> bool:
    """
    Rasterize flood_extent/event.shp to flood_mask.tif aligned to S1_VV_VH.tif.
    Binary output: 1 = flooded, 0 = not flooded. Skips if already exists.
    Assumes reorganize_export() has already been called on export_folder.
    Returns True on success or if already exists, False on failure.
    """
    out_tif   = export_folder / "flood_mask.tif"
    flood_shp = act_folder / "flood_extent" / "event.shp"
    s1_tif    = export_folder / "S1_VV_VH.tif"

    if out_tif.exists():
        if is_valid_flood_mask(export_folder):
            return True
        print(f"      ! replacing corrupt flood mask: {out_tif.name}")
        out_tif.unlink()

    if not flood_shp.exists():
        return False

    if not s1_tif.exists():
        return False

    try:
        with rasterio.open(s1_tif) as ref:
            crs       = ref.crs
            transform = ref.transform
            height    = ref.height
            width     = ref.width

        flood_gdf = gpd.read_file(flood_shp)
        if crs is None or flood_gdf.crs is None:
            return False
        if flood_gdf.crs != crs:
            flood_gdf = flood_gdf.to_crs(crs)

        shapes = [(geom, 1) for geom in flood_gdf.geometry if geom is not None and not geom.is_empty]

        if shapes:
            mask = rio_rasterize(
                shapes,
                out_shape=(height, width),
                transform=transform,
                fill=0,
                dtype='uint8',
            )
        else:
            mask = np.zeros((height, width), dtype='uint8')

        profile = {
            'driver': 'GTiff',
            'dtype': 'uint8',
            'width': width,
            'height': height,
            'count': 1,
            'crs': crs,
            'transform': transform,
            'compress': 'lzw',
        }
        tmp_tif = out_tif.with_suffix('.tmp.tif')
        with rasterio.open(tmp_tif, 'w', **profile) as dst:
            dst.write(mask, 1)
        if not is_valid_tif(tmp_tif, 1):
            tmp_tif.unlink(missing_ok=True)
            return False
        tmp_tif.replace(out_tif)

        return True

    except Exception as e:
        out_tif.with_suffix('.tmp.tif').unlink(missing_ok=True)
        print(f"      ! flood_mask rasterization failed: {e}")
        return False


# ─── GEOGRAPHIC + CLIMATE CONTEXT ────────────────────────────────────────────

def koppen_main_class(value):
    v = int(value)
    if v <= 0:
        return None
    if v <= 3:
        return "A"
    if v <= 7:
        return "B"
    if v <= 16:
        return "C"
    if v <= 28:
        return "D"
    if v <= 30:
        return "E"
    return None


def _download(url, dest, what):
    """
    Stream a download to a temp file and move it into place only when complete.

    A partial download (interrupted connection, server truncation) otherwise
    leaves a corrupt file on disk that later poisons every run. We download to
    {dest}.part, check the byte count against Content-Length when the server
    sends it, and rename to the final path only on success.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    print(f"    downloading {what} ...", end=" ", flush=True)
    r = requests.get(url, stream=True, timeout=120)
    r.raise_for_status()
    expected = int(r.headers.get("Content-Length", 0))
    got = 0
    with open(part, "wb") as f:
        for chunk in r.iter_content(chunk_size=8192):
            f.write(chunk)
            got += len(chunk)
    if expected and got != expected:
        part.unlink(missing_ok=True)
        raise IOError(f"truncated download: got {got} of {expected} bytes")
    # An empty body passes the Content-Length check above whenever the server
    # omits the header (e.g. a "202 Accepted" throttling response sends
    # Content-Length: 0), so zero bytes has to be rejected on its own.
    if got == 0:
        part.unlink(missing_ok=True)
        raise IOError(f"empty download: server returned 0 bytes "
                      f"(HTTP {r.status_code}) - the source URL may be "
                      f"throttling or may have moved")
    part.replace(dest)
    print("done")


def _download_zip(url, zp, dest_dir, what, attempts=3):
    """Download a zip and extract it, validating and retrying on a corrupt file."""
    for attempt in range(1, attempts + 1):
        try:
            if zp.exists():
                # leftover from a prior bad run — re-fetch
                zp.unlink()
            _download(url, zp, what)
            with zipfile.ZipFile(zp) as z:  # raises BadZipFile if truncated
                z.extractall(dest_dir)
            return
        except (zipfile.BadZipFile, IOError) as e:
            zp.unlink(missing_ok=True)
            if attempt == attempts:
                raise
            print(f"    ! {what} download bad ({e}); retry {attempt + 1}/{attempts}")


def ensure_continents():
    if NE_SHP.exists():
        return
    zp = CONTINENTS_DIR / "ne_110m_admin_0_countries.zip"
    _download_zip(NE_URL, zp, CONTINENTS_DIR, "world continents (Natural Earth)")


def ensure_koppen():
    if KOPPEN_TIF.exists():
        return
    zp = CLIMATE_DIR / "Beck_KG_V1.zip"
    _download_zip(KOPPEN_URL, zp, CLIMATE_DIR, "Koppen-Geiger raster (Beck et al. 2018)")
    if not KOPPEN_TIF.exists():
        cand = list(CLIMATE_DIR.glob("*present*0p0083*.tif"))
        if cand:
            cand[0].rename(KOPPEN_TIF)


def assign_continent(centroid_lonlat, ne) -> Optional[str]:
    """Point-in-polygon continent, nearest-coast fallback, boundary fixes."""
    lon, lat = centroid_lonlat
    pt = gpd.GeoSeries([gpd.points_from_xy([lon], [lat])[0]], crs=4326)
    hit = gpd.sjoin(gpd.GeoDataFrame(geometry=pt, crs=4326),
                    ne[["CONTINENT", "geometry"]], how="left", predicate="within")
    ne_cont = hit["CONTINENT"].iloc[0] if len(hit) else None
    if pd.isna(ne_cont):
        # coastal/ocean centroid: nearest country
        proj = ne.to_crs(3857)
        p = pt.to_crs(3857).iloc[0]
        ne_cont = proj.loc[proj.geometry.distance(p).idxmin(), "CONTINENT"]
    label = NE_CONTINENT.get(ne_cont, ne_cont)
    # Wallacea / SE-Asian islands south of the equator read as Oceania.
    if label == "Asia" and lat < -1 and lon >= 120:
        label = "Australia/Oceania"
    # European Turkey / Thrace (west of ~30 E, north of 40 N) reads as Europe.
    if label == "Asia" and lon <= 30 and lat >= 40:
        label = "Europe"
    return label


def assign_climate(aoi_gdf_4326, koppen) -> Optional[str]:
    """Majority Koppen main class over the AOI footprint."""
    from rasterio.mask import mask as rio_mask
    try:
        out, _ = rio_mask(koppen, [aoi_gdf_4326.union_all()], crop=True)
    except Exception:
        return None
    vals = out[0][out[0] > 0]
    if vals.size == 0:
        return None
    classes = pd.Series([koppen_main_class(v) for v in vals]).dropna()
    if classes.empty:
        return None
    return KOPPEN_LABEL.get(classes.mode().iat[0])


def mask_areas(flood_mask_tif: Path) -> Tuple[Optional[float], Optional[float]]:
    """
    Ground area of the flood_mask footprint and of the flooded part, in km2.

    The mask is on a geographic (EPSG:4326) grid, so a pixel's ground size shrinks
    toward the poles. Each row's pixel area is (res_x * 111320 * cos(lat)) by
    (res_y * 110540) metres, using that row's latitude. Summing this per-pixel area
    over all pixels gives aoi_area_km2; summing it over the flooded pixels
    (mask == 1) gives flooded_area_km2. One source, one formula, so
    flooded_area_km2 <= aoi_area_km2 always.
    """
    try:
        with rasterio.open(flood_mask_tif) as ds:
            a = ds.read(1)
            res_x, res_y = ds.res
            b = ds.bounds
            height, width = a.shape
        # latitude at the centre of each pixel row, top row first
        lats = np.linspace(b.top - res_y / 2.0, b.bottom + res_y / 2.0, height)
        dx = res_x * 111320.0 * np.cos(np.radians(lats))  # metres, per row
        dy = res_y * 110540.0                              # metres
        px_km2 = dx * dy / 1e6                             # km2 per pixel, per row
        aoi = float((px_km2 * width).sum())
        flooded = float(((a == 1).sum(axis=1) * px_km2).sum())
        return round(aoi, 2), round(flooded, 2)
    except Exception:
        return None, None


# ─── MAIN ────────────────────────────────────────────────────────────────────

def find_activation_in_exports(folder_name: str) -> Optional[Path]:
    """Return path to GEE_exports/{EMSR_code}/{folder_name}/ or None if not found."""
    emsr_code = folder_name.split("_")[0]
    p = GEE_EXPORTS_DIR / emsr_code / folder_name
    return p if p.exists() else None


def _write_csv_atomic(path: Path, fieldnames: List[str], rows: List[Dict]) -> None:
    """Write a CSV via a sibling temporary file, then replace it atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.parse_args(argv)
    try:
        config.validate_config()
    except ValueError as exc:
        parser.error(str(exc))

    print("=" * 72)
    print("  GEE Output Preprocessing  (Script 3)")
    print(f"  BASE_DIR        : {BASE_DIR}")
    print(f"  GEE_EXPORTS_DIR : {GEE_EXPORTS_DIR}")
    print(f"  GEE_TASKS_CSV   : {GEE_TASKS_CSV}")
    print("=" * 72)

    config.migrate_csv_names()  # rename any old-named metadata files in place

    if not GEE_TASKS_CSV.exists():
        print(f"\n! {GEE_TASKS_CSV.name} not found: {GEE_TASKS_CSV}")
        print("  Run Script 2 first (--update-tracking) to generate it.")
        sys.exit(1)

    if not GEE_EXPORTS_DIR.exists():
        print(f"\n! GEE_EXPORTS_DIR not found: {GEE_EXPORTS_DIR}")
        print("  Run Script 2 first to download GEE exports.")
        sys.exit(1)

    META_DIR.mkdir(parents=True, exist_ok=True)

    # ── Step 1: Reorganize all export folders into canonical flat structure ────
    print("\n[1/6] Reorganizing GEE export folders (flatten + merge tiles + rename)...")
    # Structure: GEE_exports/{EMSR_code}/{activation_folder}/
    all_export_dirs = sorted(
        act for emsr_dir in GEE_EXPORTS_DIR.iterdir() if emsr_dir.is_dir()
        for act in emsr_dir.iterdir() if act.is_dir()
    )
    for export_root in all_export_dirs:
        reorganize_export(export_root)
    print(f"  Done ({len(all_export_dirs)} folders)")

    # Load HydroBASINS
    print("\n[2/6] Loading HydroBASINS level-12 data...")
    try:
        basins_file = download_hydrobasins_level12()
        if basins_file is None:
            print("  ! Failed to download HydroBASINS, basin_id will be 'unknown'")
            basins_gdf = None
        else:
            basins_gdf = gpd.read_file(basins_file)
            print(f"  ✓ Loaded {len(basins_gdf)} basins")
    except Exception as e:
        print(f"  ! Error loading HydroBASINS: {e}")
        basins_gdf = None

    # Load world continents (Natural Earth) + Koppen-Geiger raster for context
    print("\n  Loading continents (Natural Earth) + Koppen-Geiger raster...")
    ne = None
    koppen = None
    try:
        ensure_continents()
        ne = gpd.read_file(NE_SHP)
        if ne.crs is None or ne.crs.to_epsg() != 4326:
            ne = ne.to_crs(4326)
        print(f"  ✓ Loaded {len(ne)} country polygons")
    except Exception as e:
        print(f"  ! Could not load continents: {e}")
        print("  ! WARNING: the `continent` column will be EMPTY for every event")
        print("  !          in this run. Step 5 balances the split per continent,")
        print("  !          so re-run this step before splitting.")
    try:
        ensure_koppen()
        koppen = rasterio.open(KOPPEN_TIF)
        print("  ✓ Loaded Koppen-Geiger raster")
    except Exception as e:
        print(f"  ! Could not load Koppen raster: {e}")
        print("  ! WARNING: the `climate` column will be EMPTY for every event")
        print("  !          in this run. The catalog is otherwise complete, so")
        print("  !          Steps 4 and 5 still work; re-run this step once the")
        print("  !          download succeeds to fill the column in place.")

    # Load gee_tasks_record.csv
    print("\n[3/6] Loading gee_tasks_record.csv...")
    try:
        tracking_df = pd.read_csv(GEE_TASKS_CSV)
        print(f"  ✓ Loaded {len(tracking_df)} activations")
    except Exception as e:
        print(f"  ! Error: {e}")
        sys.exit(1)

    # Load activations.csv (sensor info from Script 1)
    print("\n[4/6] Loading activations.csv (sensor info)...")
    sensor_lookup: Dict[str, Dict] = {}
    if ACTIVATIONS_CSV.exists():
        try:
            act_df = pd.read_csv(ACTIVATIONS_CSV)
            for _, r in act_df.iterrows():
                sensor_lookup[r['folder_name']] = {
                    'pre_event_sensor': r.get('pre_event_sensor', ''),
                    'post_event_sensors': r.get('post_event_sensors', ''),
                }
            print(f"  ✓ Loaded sensor info for {len(sensor_lookup)} activations")
        except Exception as e:
            print(f"  ! Could not load activations.csv: {e} -- sensor columns will be empty")
    else:
        print(f"  ! activations.csv not found at {ACTIVATIONS_CSV} -- sensor columns will be empty")

    # Rasterize flood masks
    print("\n[5/6] Rasterizing flood masks from CEMS shapefiles...")
    mask_ok = mask_fail = mask_skip = 0
    for row in tracking_df.itertuples():
        folder_name   = row.folder_name
        emsr_code     = folder_name.split("_")[0]
        export_folder = find_activation_in_exports(folder_name)
        if export_folder is None:
            continue
        act_folder = ACTIVATIONS_DIR / emsr_code / folder_name
        if is_valid_flood_mask(export_folder):
            mask_skip += 1
            continue
        ok = rasterize_flood_mask(export_folder, act_folder)
        if ok:
            mask_ok += 1
            print(f"  ✓ {folder_name}")
        else:
            mask_fail += 1
            print(f"  ✗ {folder_name} -- missing flood_extent/event.shp or S1_VV_VH.tif")
    print(f"  Done: {mask_ok} rasterized, {mask_skip} already existed, {mask_fail} failed")

    # Build the catalog. An event missing a CORE layer is incomplete: it is
    # written to the missing-layers report and left out of the catalog. Missing
    # only a custom (user-added) layer is tolerated, so the event stays in the
    # catalog and the absent custom layer is still recorded in the report.
    print("\n[6/6] Building catalog + missing-layers report...")
    catalog_records = []
    missing_records = []
    total = len(tracking_df)
    complete_count = 0
    gated_count = 0
    not_downloaded_count = 0   # excluded only because Step 2 has not fetched them yet
    # The locally generated flood label is as fundamental as a core input.
    # Admitting an event without it caused Step 4 to emit an all-zero label.
    CORE_KEYS = set(core_keys()) | {"flood_mask"}

    for idx, row in tracking_df.iterrows():
        folder_name = row['folder_name']
        emsr_code   = folder_name.split("_")[0]

        export_folder = find_activation_in_exports(folder_name)

        # Enabled layers absent for this event.
        if export_folder is None:
            missing = list(_expected_layers().keys())  # nothing downloaded yet
        else:
            missing = missing_layers_for(export_folder)
        core_missing = [k for k in missing if k in CORE_KEYS]

        if not missing:
            complete_count += 1
        else:
            missing_records.append({
                'folder_name': folder_name,
                'n_missing': len(missing),
                'missing_layers': ','.join(missing),
                'core_missing': ','.join(core_missing),
            })

        # Gate on core layers: an event missing any core layer is excluded from
        # the catalog (it lives in the missing-layers report instead).
        if core_missing:
            gated_count += 1
            if export_folder is None:
                not_downloaded_count += 1
            if (idx + 1) % 100 == 0:
                print(f"  Processed {idx + 1}/{total} events...")
            continue

        aoi_shp = ACTIVATIONS_DIR / emsr_code / folder_name / "aoi" / "aoi.shp"

        # Get basin ID
        basin_id = 'unknown'
        if basins_gdf is not None and aoi_shp.exists():
            result = get_basin_id(aoi_shp, basins_gdf)
            if result:
                basin_id = result

        # Continent + climate from the AOI footprint
        continent = climate = None
        if aoi_shp.exists():
            try:
                g = gpd.read_file(aoi_shp)
                g4 = g.to_crs(4326) if (g.crs and g.crs.to_epsg() != 4326) else g
                c = g4.union_all().centroid
                if ne is not None:
                    continent = assign_continent((c.x, c.y), ne)
                if koppen is not None:
                    climate = assign_climate(g4, koppen)
            except Exception:
                pass

        # aoi_area_km2 + flooded_area_km2 from the flood_mask raster (one source)
        aoi_area_km2 = flooded_area_km2 = None
        mask_tif = export_folder / "flood_mask.tif"
        if mask_tif.exists():
            aoi_area_km2, flooded_area_km2 = mask_areas(mask_tif)

        # Sensor + resolution info
        sensors = sensor_lookup.get(folder_name, {})
        post_sensors = sensors.get('post_event_sensors', '')
        res_m = get_post_sensor_resolution(post_sensors)

        catalog_records.append({
            'folder_name': folder_name,
            'basin_id': basin_id,
            # One sensor column in the released schema: the POST-event sensor,
            # i.e. the imagery the CEMS flood delineation was drawn from. That
            # is what resolution_class is derived from, so it is the one that
            # describes label quality. The pre-event sensor is not carried.
            'event_sensor': post_sensors,
            'sensor_resolution_m': res_m if res_m is not None else '',
            'resolution_class': classify_resolution(res_m),
            'continent': continent if continent is not None else '',
            'climate': climate if climate is not None else '',
            'aoi_area_km2': aoi_area_km2 if aoi_area_km2 is not None else '',
            'flooded_area_km2': flooded_area_km2 if flooded_area_km2 is not None else '',
            'mapping_date': mapping_date(folder_name),
        })

        if (idx + 1) % 100 == 0:
            print(f"  Processed {idx + 1}/{total} events...")

    fieldnames = [
        'folder_name', 'basin_id', 'event_sensor',
        'sensor_resolution_m', 'resolution_class',
        'continent', 'climate', 'aoi_area_km2', 'flooded_area_km2',
        'mapping_date',
    ]

    # The complete catalog is the accumulated record of every event ever
    # cataloged. Diff this run against it: an event whose folder_name is not yet
    # in the complete catalog is new and goes to 3_dataset_metadata.csv; the
    # complete catalog is then refreshed to old rows plus this run's events.
    DATASET_METADATA_CSV.parent.mkdir(parents=True, exist_ok=True)
    existing = {}
    if COMPLETE_METADATA_CSV.exists():
        with open(COMPLETE_METADATA_CSV, newline='', encoding='utf-8') as f:
            for row in csv.DictReader(f):
                existing[row['folder_name']] = row

    new_records = [r for r in catalog_records if r['folder_name'] not in existing]

    # New events from this run.
    _write_csv_atomic(DATASET_METADATA_CSV, fieldnames, new_records)

    # Refresh base metadata for events seen again while preserving downstream
    # fields such as split/n_patches.  Blank values caused by an unavailable
    # optional context raster do not erase a previously populated value.  This
    # makes the documented "re-run Step 3 to fill context" workflow effective.
    merged = dict(existing)
    updated_count = 0
    for record in catalog_records:
        name = record['folder_name']
        combined = dict(merged.get(name, {}))
        before = {key: combined.get(key, '') for key in fieldnames}
        for key in fieldnames:
            value = record.get(key, '')
            missing_value = value in ('', None) or (
                key in {'basin_id', 'resolution_class'} and value == 'unknown'
            )
            if not missing_value or key not in combined:
                combined[key] = value
        merged[name] = combined
        if name in existing and any(
                str(before.get(key, '')) != str(combined.get(key, ''))
                for key in fieldnames):
            updated_count += 1

    # Keep every extra column found in prior rows, not only those on the first.
    extra = []
    for row in merged.values():
        for key in row:
            if key not in fieldnames and key not in extra:
                extra.append(key)
    complete_fields = fieldnames + extra
    complete_rows = [
        {key: row.get(key, '') for key in complete_fields}
        for row in merged.values()
    ]
    _write_csv_atomic(COMPLETE_METADATA_CSV, complete_fields, complete_rows)

    # Write the missing-layers report (only events with absences).
    _write_csv_atomic(
        MISSING_LAYERS_CSV,
        ['folder_name', 'n_missing', 'missing_layers', 'core_missing'],
        missing_records,
    )

    print()
    print("=" * 72)
    print("  SUMMARY")
    print("=" * 72)
    print(f"  Events cataloged this run    : {len(catalog_records)}")
    print(f"  New this run                 : {len(new_records)}")
    print(f"  Existing rows refreshed      : {updated_count}")
    print(f"  Complete catalog total       : {len(merged)}")
    print(f"  Flood masks rasterized       : {mask_ok}  (skipped: {mask_skip}, failed: {mask_fail})")
    print(f"  Complete (all enabled layers): {complete_count}")
    print(f"  With missing layers          : {len(missing_records)}")
    print(f"  Excluded, not downloaded yet : {not_downloaded_count}")
    print(f"  Excluded, missing core layer : {gated_count - not_downloaded_count}")
    print()
    print(f"  new this run  -> {DATASET_METADATA_CSV}")
    print(f"  full catalog  -> {COMPLETE_METADATA_CSV}")
    print(f"  missing report-> {MISSING_LAYERS_CSV}")
    print("=" * 72)


if __name__ == "__main__":
    main()
