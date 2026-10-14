# Pipeline details

The seven geospatial layers are configurable in `scripts/config.py`. `LAYER_TOGGLES` enables or disables each layer, and `N_DAYS_OVERRIDE` sets the daily-series length N for the temporal layers (default 30); precipitation and soil moisture also export the mapping date as one more band. New GEE layers can be added by copying a template in `scripts/add_gee_layers.py`. The full-scene files keep their own names: `S1_VV_VH.tif`, `S2_NDVI_NDBI.tif`, `MERIT.tif`, `Soil.tif`, `ESA_WorldCover_PermanentWater.tif`, and the temporal layers carry their antecedent window in the filename, for example `Precipitation_20240714_20240813.tif`, which ends on the mapping date. `flood_mask.tif` is produced in Step 3 by rasterizing the CEMS delineation.

Each activation supplies two CEMS vector components: the AOI boundary (`aoi/aoi.shp`) and the flood extent (`flood_extent/event.shp`). Permanent water comes from ESA WorldCover, which covers every event.

Two files configure a run, and five numbered scripts execute it in order.

| File | What it does |
|---|---|
| `config.py` | **Edit first.** Enable or disable layers, set the daily-series length N, set the patch size |
| `add_gee_layers.py` | Layer registry. Copy a template here to add a custom GEE layer |
| **1** `_download_activations.py` | Download EMSR flood activations from Copernicus, reorganize into standardized folders. `--start` / `--end` set the date range |
| **2** `_submit_gee_tasks.py` | Download the enabled layers per activation straight into `data/GEE_exports/`. `--limit N` stops after N activations |
| **3** `_gee_output_preprocessing.py` | Rasterize flood masks, add basin, continent, climate, area and mapping-date columns, build the catalog |
| **4** `_make_patches.py` | Cut events into model-ready 2.56 km patch tiles and record each patch's AOI fraction |
| **5** `_make_splits.py` | Assign the basin-, product- and activation-exclusive train/val/test split |

Step 2 fetches each layer straight into `data/GEE_exports/` in tiled requests, so Step 3 can run as soon as Step 2 finishes. The download runs locally, so the machine stays busy for the length of the batch. Step 3 downloads HydroBASINS, a continents layer and a Köppen raster on its first run (see **Disk space** under [Setup](../README.md#setup)). Step 5 balances by patch count, so it runs after patching.

```bash
conda activate floodpulseo
python scripts/1_download_activations.py
python scripts/2_submit_gee_tasks.py
python scripts/3_gee_output_preprocessing.py
python scripts/4_make_patches.py
python scripts/5_make_splits.py
```

## Choosing what to build

Step 1 fetches every CEMS flood activation in a date range, which defaults to the
full record the release was built from, **2017-01-01 to 2025-12-31**. Narrow it with
`--start` / `--end` instead of editing the script:

```bash
python scripts/1_download_activations.py --start 2024-01-01 --end 2024-12-31
```

Step 2 is the long step: it downloads seven layers per activation, and a large AOI
can take several minutes per layer. `--limit N` stops after N activations so the
whole pipeline can be exercised before committing to a full batch.

## Try it first on a few events

Every step is resumable — already-downloaded layers and already-written patches are
skipped — so a trial run is not wasted work. Re-running Step 2 without `--limit`
later simply continues from where the trial stopped.

```bash
conda activate floodpulseo
python scripts/1_download_activations.py --start 2026-02-18 --end 2026-02-22 --yes
python scripts/2_submit_gee_tasks.py --limit 3
python scripts/3_gee_output_preprocessing.py
python scripts/4_make_patches.py
python scripts/4_make_patches.py --verify
python scripts/5_make_splits.py
```

That takes roughly 30-60 minutes, most of it the one-off HydroBASINS download in
Step 3, and produces a complete miniature of the dataset: patches on disk, a
populated `released_events_metadata.csv`, and the three split files. Check
`data/metadata/4_patch_validation_issues.csv` afterwards; an empty file (header
only) means every patch passed its geometry and band checks.

A split computed over a handful of events will not be 70/15/15. The split is
exclusive by basin, by product and by whole activation, so with only a few events the
constraints leave nothing to balance and everything may land in `train`. That is expected on a
trial run, not a failure.

## Pipeline stages

| Stage | Script | Main input | Main output |
|---:|---|---|---|
| 1 | `1_download_activations.py` | CEMS activation API and product archives | standardized AOI/flood shapefiles and activation metadata |
| 2 | `2_submit_gee_tasks.py` | Step 1 events and Earth Engine | seven event-level GeoTIFF layers and export/composite status |
| 3 | `3_gee_output_preprocessing.py` | GEE layers and CEMS vectors | flood masks, context fields, event catalog, missing-layer report |
| 4 | `4_make_patches.py` | complete event layers | five aligned files per patch, patch index, raster QC report |
| 5 | `5_make_splits.py` | event and patch metadata | basin/event-exclusive split CSVs and balance plots |

### Step 1 — CEMS acquisition

The downloader accepts only flood activations, reads the mapping date and the
reference sensor from each map PDF, and standardizes two required vector layers.
The mapping date is the "Situation as of" date of the map title. The map's
"Relevant date records" table lists the CEMS Event date (when the flood began)
before the situation date, so only its second date is used, and only to correct
a title that contradicts both the table and the post-event image acquisition
dates. Without a title date, the table's situation date is used, then the latest
post-event image date. The date ends the product's folder name:

```text
activations_reorganized/{EMSR}/{folder_name}/
  aoi/aoi.shp
  flood_extent/event.shp
```

A product is marked complete only when both its vectors and PDF are present.
Downloads use partial files and atomic replacement, so a truncated request is
retried instead of becoming a false resume marker.

### Step 2 — Earth Engine layers

Seven core layers are written directly to `data/GEE_exports/` with tiled
requests. Tiles are streamed to disk to bound RAM use on large AOIs.

| Layer | Earth Engine source | Native scale | Event-level bands |
|---|---|---:|---:|
| Sentinel-1 SAR | `COPERNICUS/S1_GRD` | 10 m | VV, VH |
| Sentinel-2 indices | `COPERNICUS/S2_SR_HARMONIZED` | 10 m | NDVI, NDBI |
| MERIT Hydro | `MERIT/Hydro/v1_0_1` | ~90 m | elevation, direction, UDA, HAND |
| SoilGrids v2.0 | `projects/soilgrids-isric` | 250 m | clay %, sand % |
| Permanent water | `ESA/WorldCover/v200` | 10 m | class-80 binary mask |
| Precipitation | `NASA/GPM_L3/IMERG_V07` | ~11 km | 31 daily totals: 30 antecedent days, then the mapping date |
| Soil moisture | `NASA/SMAP/SPL4SMGP/008` | ~9.5 km | 31 daily means: 30 antecedent days, then the mapping date |

The two temporal layers are written as `Precipitation_<first>_<last>.tif` and
`SoilMoisture_<first>_<last>.tif`, where `<first>` is the mapping date minus 30
days and `<last>` the mapping date, which every product's folder name ends with.

`2_gee_export_status.csv` uses `yes`, `no`, and `NA`: `yes` means a readable
file with the expected band count, `no` means pending, and `NA` means the source
had no usable imagery. An `NA` core layer excludes the event; a missing custom
layer is reported but does not.

### Step 3 — preprocessing and catalog

Step 3 merges any tiled exports, normalizes legacy filenames, rasterizes the
CEMS flood polygon against the Sentinel-1 grid, and derives basin, continent,
climate, AOI area, flooded area and the mapping date. An event missing its flood
mask or another
enabled core layer is excluded and explained in
`3_missing_layers_report.csv`—a missing label is never converted to an all-zero
target.

Rerunning Step 3 refreshes base metadata when source context becomes available,
while preserving downstream fields such as `split` and `n_patches`.

### Step 4 — patches and raster QC

The patcher enforces grid alignment across 10, 80, 160, and 2,560 m outputs.
`PATCH_SIZE_M` and `STRIDE_M` must be divisible by all four resolutions. A
normal run validates band counts, shapes, CRS, resolution, common footprint,
finite values, and binary labels as it writes. A read-only full check is:

```bash
python scripts/4_make_patches.py --verify
```

`data/metadata/4_patch_validation_issues.csv` always exists; a header-only file
means no problem was found.

For every patch, Step 4 also records `aoi_fraction`, the share of its footprint
inside the product's AOI polygon (`aoi/aoi.shp` from Step 1).

### Step 5 — leakage-safe splits

Events sharing any Level-5 basin, and all events of the same CEMS activation,
are joined into a connected component and that whole component is assigned to
one split. Activation exclusivity is the third hard constraint: one storm reaches
several basins and CEMS maps them under a single activation, so basin
disjointness alone lets the same physical flood appear on both sides of the
split. Patch share, continent, resolution class, and event size are balancing
objectives, not hard constraints. On an extension run, existing valid component
assignments are preserved; new events that share a known basin inherit its
split. The script stops if existing metadata already assigns one connected
component to multiple splits, and the leakage report counts basins, events, and
activations spanning more than one split — all three must be zero.

## Configuration

Edit `scripts/config.py` for temporal lengths, patch geometry, validity
threshold, and the temporal AOI buffer. The defaults reproduce the published
schema. `N_DAYS_OVERRIDE` sets the antecedent days N of precipitation and soil
moisture; the mapping date is always added, so `input_2560m` has 2N + 2 bands.

`LAYER_TOGGLES` controls acquisition and reporting in Steps 2–3. Step 4 requires
all seven built-in layers because its five-file model schema is fixed. A custom
layer registered in `scripts/add_gee_layers.py` can be downloaded and tracked,
but it becomes a patch input only after adding its stack logic to Step 4.

For machine-specific storage, create the gitignored `scripts/config_local.py`:

```python
from pathlib import Path

DATA_DIR = Path("/mnt/large-disk/floodpulseo")
```

All derived data paths move under that root. Individual cache or export paths
can also be overridden explicitly; see the commented examples in `config.py`.

## Adding your own Earth Engine layers

`scripts/add_gee_layers.py` is the single registry of what the pipeline exports.
Adding a new Earth Engine dataset means appending one `LayerSpec` to
`CUSTOM_LAYERS` — no other file needs editing. Steps 2 and 3 pick it up
automatically: Step 2 exports one GeoTIFF per enabled layer, and Step 3 tracks
its arrival per event.

There are three layer kinds. A **static** layer is one image with a fixed band
count and a `builder(region)`; a **temporal** layer produces one band per
antecedent day from a `builder(region, event_date, n_days)`; a **composite**
layer is a pre-event median with adaptive coverage logic, whose builder lives in
Step 2 and is referenced by name (this is how S1 and S2 work, and it is the one
kind you cannot add from the registry alone).

A static layer, for example JRC Global Surface Water:

```python
def build_gsw(region):
    import ee
    return (ee.Image("JRC/GSW1_4/GlobalSurfaceWater")
            .select(["occurrence"]).toFloat()
            .rename(["Occurrence"]).unmask(-9999))

GSW = LayerSpec(
    key="GSW", filename="GSW.tif", kind="static",
    bands=1, resolution_m=30.0, builder=build_gsw,
    description="JRC surface-water occurrence.",
)

CUSTOM_LAYERS: List[LayerSpec] = [GSW]
```

A temporal layer follows `build_precipitation` in the same file: loop over the
antecedent days, name each band, and return an `n_days`-band image. Set
`buffered=True` so the export covers the AOI expanded by `TEMPORAL_BUFFER_DEG`,
which coarse global products need to avoid edge nodata. To also export the
mapping date as a last band, as precipitation and soil moisture do, set
`include_event_day=True` and give the builder an `include_event_day` parameter.

Once registered, a layer is enabled by default. Turn it off with
`LAYER_TOGGLES["GSW"] = False` in `config.py`, and change a temporal layer's
window with `N_DAYS_OVERRIDE["GSW"] = 10`; the exported band count follows
automatically. Configuration validation rejects a toggle naming a layer that is
not registered, so a typo fails at import rather than mid-run.

**Where custom layers stop: after the Earth Engine export.** A custom layer is
exported per event by Step 2 and tracked per event by Step 3, so you get one
GeoTIFF per event on that event's AOI, with the pipeline's pre-event date logic
already applied. Step 4 does **not** read the registry, so a custom layer is
never cut into patches — the five-file patch schema is fixed so that published
patches stay consistent. Turning a new layer into a model input means adding its
stack logic to `scripts/4_make_patches.py` yourself.

The core/custom distinction is deliberate: an event missing a **core** layer is
excluded from the catalogue, whereas an event missing only a custom layer is
still catalogued, so adding an experimental layer can never shrink the dataset.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Step 2: `ee.Initialize()` fails | Earth Engine needs both a login and a registered Cloud project. See [Setup](../README.md#setup). |
| Step 3: `Could not load Koppen raster` / `Could not load continents` | The upstream download failed. The run continues and the catalog is still built, but the `climate` (or `continent`) column is left empty for every event; Step 5 balances the split per continent. Re-run Step 3 once the download succeeds and it fills the column in place. |
| Step 3: an event is missing from the catalog | An event missing a *core* layer is excluded by design and listed in `3_missing_layers_report.csv`. The usual cause is `S2_indices` marked `NA` in `2_gee_export_status.csv`, meaning Earth Engine held no Sentinel-2 scene for that AOI and window. |
| Step 4: `no GEE export, skipped` | Step 2 has not completed for that event, or Step 3 has not yet catalogued it. |
| Step 4: an event yields 0 patches | The AOI is smaller than one 2.56 km patch in some direction. Reported per event and safe to ignore. |
| A step stops partway | Re-run the same command. Steps 1, 2 and 4 resume from what is already on disk. |
| Step 2 appears idle | Large tiled Sentinel-1/2 downloads can take minutes. A `.tmp.tif` means the atomic download is still in progress. |
