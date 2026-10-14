# FloodPULSEO

**A global, multi-resolution dataset for flood prediction from hydroclimatic variables and pre-event conditions.**

## Introduction

FloodPULSEO is a global satellite remote sensing dataset for deep learning (DL)-based flood extent prediction. It fuses dynamic hydroclimatic variables with static flood conditioning factors, so flood extent is predicted without relying on post-event satellite imagery. Existing flood datasets are designed mainly for segmentation of post-event imagery, which limits them wherever satellite observations of the flood are incomplete. FloodPULSEO is the first dataset developed specifically for flood extent prediction.

The dataset pairs **566,669** co-registered image patches with observed flood extents from **1,565** Copernicus Emergency Management Service (CEMS) flood mapping products, drawn from **190** rapid-mapping activations between April 2017 and December 2025 and spanning **283** river basins, six continents, and all five Köppen climate zones.


![Global distribution of the 1,565 flood mapping products, coloured by train, validation and test split, with insets over Europe, Central America, Madagascar and eastern Australia, and the breakdown by continent and Köppen climate zone](images/data_distributions.png)

Europe holds 128 of the 190 events (67.4 %) and 1,092 of the 1,565 mapping products (69.8 %), because the dataset follows where CEMS was activated; the other events are in Africa (20), Asia (15), Australia/Oceania (11), North America (8) and South America (8). Using one climate class per event, 79 events are temperate, 49 cold, 30 arid, 25 tropical and 7 polar.

**Dataset:** [doi:10.7910/DVN/A7X9JD](https://doi.org/10.7910/DVN/A7X9JD) (Harvard Dataverse) \
**Paper:** [Paper DOI link to be added]


## Data description

The dataset is delivered as patches. Each flood event is cut into square, non-overlapping tiles that each cover a 2.56 km × 2.56 km ground footprint. **One patch is five GeoTIFFs: four input files and one flood-label file.** The four input files hold the layers above, grouped by resolution, and the label file holds the CEMS flood mask. Four of the five are in the published download; `input_80m.tif` is rebuilt locally from MERIT Hydro.

| File | Bands | Size | Contents |
|---|---|---|---|
| `input_10m.tif` | 5 | 256×256 | S1 VV, S1 VH, NDVI, NDBI, permanent water |
| `input_80m.tif` † | 5 | 32×32 | MERIT elevation, flow-dir sin, flow-dir cos, UDA, HAND |
| `input_160m.tif` | 2 | 16×16 | ISRIC SoilGrids v2.0 clay %, sand % |
| `input_2560m.tif` | 62 | 1×1 | precipitation (30 days), soil moisture (30 days), then precipitation and soil moisture on the mapping date |
| `flood_mask.tif` | 1 | 256×256 | flood label (1 = flooded, 0 = not flooded) |

† Not redistributed; rebuild it from MERIT Hydro with the included scripts, see [Rebuild input_80m from MERIT Hydro](#rebuild-input_80m-from-merit-hydro).

Only the 10 m layers are kept at their native resolution, as a 256×256 grid. The other layers are resampled so they integrate into a single multi-modal stack: each file covers exactly the same 2.56 km × 2.56 km footprint, sampled to the grid that matches its resolution. All four grids share one origin and use exact 10 m, 80 m, 160 m and 2560 m pixels, so the four stacks and the label are pixel-aligned: a given position in `input_10m` maps to the containing cell of every coarser file. Inputs are float32 with nodata `9999`; the label is uint8.

Every patch belongs to one mapping product, and its **mapping date** *t* is the CEMS "Situation as of" date: the acquisition date of the image the flood was delineated from. Precipitation and soil moisture reduce to one cell per tile, one value per UTC day:

| `input_2560m` bands | Content |
|---|---|
| 1–30 | daily precipitation (mm/day), days *t*−30 … *t*−1, oldest first |
| 31–60 | daily surface soil moisture (m³/m³), days *t*−30 … *t*−1, oldest first |
| 61 | precipitation on the mapping date *t* |
| 62 | soil moisture on the mapping date *t* |

Bands 61–62 cover the whole mapping day, so they can include rain that fell after the reference image was acquired; leave them out for strictly pre-event prediction. The number of antecedent days N is configurable in the pipeline, so a newly prepared dataset has 2N + 2 bands.

The permanent-water band lets a model tell pre-existing water from new flooding, while the label stays the observed CEMS inundation alone. MERIT stores flow direction as D8 codes whose numeric differences do not reflect angles, so it is encoded as the sine and cosine of the flow angle.

CEMS maps flood only inside each product's AOI polygon, but the patches tile the polygon's whole bounding box, so a label of 0 outside the polygon means *not mapped*, not *dry*: 45.8 % of patches lie entirely outside their AOI. Use the `aoi_fraction` column of the patch metadata, or the AOI polygons, to restrict training and evaluation to the mapped area. Band units, resampling and how the Sentinel composites are built are in [Data catalog and metadata](docs/dataset_catalog.md).

---

## Data on Harvard Dataverse

The release is deposited at
[doi:10.7910/DVN/A7X9JD](https://doi.org/10.7910/DVN/A7X9JD), about 653 GiB in
445 files. Downloading it and rebuilding `input_80m` is all that is needed to
use the data as published; the pipeline is only needed to extend the dataset.

```text
patches/<EMSR>/…tar     442 archives   ~649 GiB   the image patches, four GeoTIFFs per patch
annotations/…tar          2 archives   ~3.5 GiB   the original CEMS shapefiles
metadata/metadata.tar     1 archive    ~194 MiB   metadata, split and archive-index CSVs
```

### Patch archives

Harvard limits a file to 2.5 GiB and a dataset to 1,000 files, while the release
has 2,266,676 GeoTIFFs. The patches are therefore packed into uncompressed
`.tar` archives under three rules, applied per activation:

| Rule | Applies when | Archive name | Archives |
|---|---|---|---:|
| One archive per activation | the whole activation fits in 2.5 GiB | `patches/EMSR215/EMSR215.tar` | 144 |
| Whole mapping products packed into numbered bins | the activation is larger | `patches/EMSR712/EMSR712.group28of29.tar` | 189 |
| One mapping product split by patch range | a single product exceeds 2.5 GiB (46 products) | `patches/EMSR203/EMSR203_06CARBONDALE_01DELINEATION_MAP_20170503.part01of02.tar` | 109 |

A product is split across archives only under the third rule, and one activation
can have both bins and parts. Bins are filled largest product first, so an
archive's name does not tell you which products it holds; `tar_index.csv` does.
Every archive extracts to the same layout, so all of them can be extracted into
one folder:

```text
<EMSR>/<folder_name>/patch_NNNN_input_10m.tif
<EMSR>/<folder_name>/patch_NNNN_input_160m.tif
<EMSR>/<folder_name>/patch_NNNN_input_2560m.tif
<EMSR>/<folder_name>/patch_NNNN_flood_mask.tif
```

`input_80m.tif` is not in any archive; see
[Rebuild input_80m from MERIT Hydro](#rebuild-input_80m-from-merit-hydro).

### Annotation archives

`annotations/cems_annotations.part01of02.tar` and `part02of02.tar` hold the
original CEMS vectors of all 1,565 mapping products, split on an activation
boundary so that no activation spans both. They extract to:

```text
<EMSR>/<folder_name>/aoi/aoi.shp                  AOI boundary polygon (all products)
<EMSR>/<folder_name>/flood_extent/event.shp       delineated flood polygons (all products)
<EMSR>/<folder_name>/permanent_water/hydroA.shp   CEMS permanent water, where published (950 products)
```

### metadata.tar

| File | Rows | Content |
|---|---:|---|
| `released_events_metadata.csv` | 1,565 | one row per mapping product ([columns](docs/dataset_catalog.md#event-metadata)) |
| `released_patches_metadata.csv` | 566,669 | one row per patch ([columns](docs/dataset_catalog.md#patch-metadata)) |
| `splits/train_patches.csv` | 381,694 | patch rows of the training split |
| `splits/val_patches.csv` | 100,223 | patch rows of the validation split |
| `splits/test_patches.csv` | 84,752 | patch rows of the test split |
| `tar_index.csv` | 1,628 | which patch archive holds which mapping product and patch range |
| `tar_checksums.csv` | one per patch archive | MD5 and size of every patch archive |
| `cems_annotations_index.csv` | 2 | which activations each annotation archive holds, with its MD5 |

| Index file | Columns |
|---|---|
| `tar_index.csv` | `tar_file`, `activation`, `aoi`, `mapping_product`, `patch_first`, `patch_last`, `n_patches`, `bytes`, `n_files` |
| `tar_checksums.csv` | `tar_file`, `bytes`, `md5`, `n_members` |
| `cems_annotations_index.csv` | `tar_file`, `activation_first`, `activation_last`, `n_activations`, `n_mapping_products`, `bytes`, `md5` |

`tar_index.csv` has one row per archive and product; a product split into parts
has one row per part, with the `patch_number` range of that part. Because patch
numbers have gaps, `n_patches` is the count actually in the archive. The CSVs are
shipped inside a tar because Dataverse converts any uploaded `.csv` into its own
archival copy ("tabular ingest"), which would no longer match the published
files.

### Downloading

Get `metadata/metadata.tar` first and look up the archive of a product:

```bash
tar -xf metadata/metadata.tar -C metadata/
grep EMSR712_AOI08_Fuhse_River_DEL_PRODUCT_20231224 metadata/tar_index.csv
# patches/EMSR712/EMSR712.group28of29.tar,EMSR712,AOI08,EMSR712_AOI08_Fuhse_River_DEL_PRODUCT_20231224,0,179,180,...
```

Single archives can be downloaded from the dataset page. For many archives, use
the Dataverse API; the file listing gives each file's id and folder:

```bash
curl -s "https://dataverse.harvard.edu/api/datasets/:persistentId/?persistentId=doi:10.7910/DVN/A7X9JD" \
  | python3 -c "import json,sys
for f in json.load(sys.stdin)['data']['latestVersion']['files']:
    d=f['dataFile']; print(d['id'], (f.get('directoryLabel') or '.') + '/' + d['filename'])" \
  > files.txt

# download everything listed (or filter files.txt first), keeping the folders
while read -r id path; do
  mkdir -p "$(dirname "$path")"
  [ -s "$path" ] || curl -sSL -o "$path" "https://dataverse.harvard.edu/api/access/datafile/$id"
done < files.txt
```

Verify each archive against `tar_checksums.csv` (patches) or
`cems_annotations_index.csv` (annotations), then extract the patch archives into
one folder:

```bash
md5sum patches/EMSR712/EMSR712.group28of29.tar     # compare with the md5 column
tar -xf patches/EMSR712/EMSR712.group28of29.tar -C FloodPULSEO/patches/
```

The full release needs about 650 GiB, plus about 9 GiB for the rebuilt
`input_80m` files.

---

## Setup

```bash
conda create -n floodpulseo python=3.11
conda activate floodpulseo
pip install -r requirements.txt
```

**GEE authentication (once):**
```bash
earthengine authenticate
```

Earth Engine ties API access to a Google Cloud project, so a project registered for
Earth Engine is needed as well as the login above. If `ee.Initialize()` reports that
no project is set, register one at
[earthengine.google.com/signup](https://earthengine.google.com/signup) and select it:

```bash
earthengine set_project YOUR_PROJECT_ID
```

**Disk space.** Step 3 downloads HydroBASINS Level-12 on its first run, which is
**about 3.3 GB** and dominates the footprint of a small run; the Natural Earth
continents layer and the Köppen raster add roughly 25 MB. These are cached under
`data/` and fetched once, however many events are processed afterwards. Budget for
the event data on top: the three-event trial below comes to about 3.8 GB in total,
of which 0.5 GB is the events themselves.

---

## Download and building the dataset

![How FloodPULSEO is built: CEMS flood labels and Earth Engine layers are collected per event, then resampled and stacked into 2.56 km patches](images/pipeline.png)

This section documents the open pipeline that builds the dataset from scratch. Use it to reproduce the release or to extend it to newer activations. The pipeline produces the eight per-event layers of the overview table (the seven geospatial layers plus the flood mask) as full-scene GeoTIFFs, Step 4 tiles them into the patches described above, and Step 5 assigns the train, validation, and test split.

For layer configuration, the script-by-script walkthrough, a trial run on a few events, and troubleshooting, see [Pipeline details](docs/pipeline.md).

### Rebuild input_80m from MERIT Hydro

MERIT Hydro is released under CC BY-NC 4.0 / ODbL 1.0, and a resampled, cropped
or re-encoded copy of it is still a derivative, so `input_80m` cannot be
redistributed under FloodPULSEO's CC BY 4.0 licence. Instead, `MERIT_data_prep/`
lets each user obtain MERIT Hydro (Yamazaki et al., 2019) from Earth Engine
under its own terms and rebuild every `input_80m` file locally. This is only for
the Dataverse release: a dataset built with the [pipeline](docs/pipeline.md) already contains
`input_80m`.

You need the Python environment from [Setup](#setup), an Earth Engine
account with a Cloud project, about 3 GiB for the MERIT downloads and about
9 GiB for the 566,669 `input_80m` files.

**1. Extract the patch archives** into one folder, so that it contains
`<EMSR>/<folder_name>/patch_NNNN_input_10m.tif` (see [Downloading](#downloading)).

**2. Download MERIT Hydro**, one Earth Engine request per mapping product:

```bash
python MERIT_data_prep/1_download_merit.py --out merit_raw --project YOUR_PROJECT_ID
```

This writes `merit_raw/<folder_name>/MERIT.tif` with elevation, D8 flow
direction, upstream drainage area and HAND at MERIT's native resolution of
about 90 m. The
footprint and grid of every request come from
`MERIT_data_prep/merit_event_grid.csv`, which holds FloodPULSEO's own grid
coordinates and no MERIT data, so every user receives the same source pixels
that the dataset was built from. AOIs too large for one request are tiled and
merged. Valid downloads are skipped on a rerun, so rerunning the same command
resumes after an interruption and retries only the failures.

**3. Write `input_80m`** beside every `input_10m`, offline:

```bash
python MERIT_data_prep/2_make_merit_patches.py --merit merit_raw --patches FloodPULSEO/patches
```

**4. Check** the result without writing anything:

```bash
python MERIT_data_prep/2_make_merit_patches.py --merit merit_raw --patches FloodPULSEO/patches --verify
```

`--verify` regenerates every expected tile from `merit_raw` and compares it with
the file on disk. Both commands exit non-zero if any product has a problem.

**Only part of the release.** Both scripts accept `--only folder_name …`.
Without it, `1_download_merit.py` downloads all 1,565 products, and
`2_make_merit_patches.py` reports every downloaded product whose patches are not
on disk as having no patch directory. To rebuild only the products you
extracted:

```bash
ONLY=$(ls -d FloodPULSEO/patches/EMSR*/EMSR* | xargs -n1 basename)
python MERIT_data_prep/1_download_merit.py --out merit_raw --project YOUR_PROJECT_ID --only $ONLY
python MERIT_data_prep/2_make_merit_patches.py --merit merit_raw --patches FloodPULSEO/patches --only $ONLY
```

Each `patch_NNNN_input_80m.tif` is float32, 32 × 32 pixels at 80 m,
LZW-compressed, nodata `9999`, with the same footprint and origin as its
`input_10m` partner:

| Band | Content | MERIT Hydro band | Resampling to 80 m |
|---:|---|---|---|
| 1 | elevation (m) | `elv` | cubic convolution |
| 2 | flow-direction sine | `dir` | nearest neighbour |
| 3 | flow-direction cosine | `dir` | nearest neighbour |
| 4 | upstream drainage area, UDA (km²) | `upa` | nearest neighbour |
| 5 | height above nearest drainage, HAND (m) | `hnd` | nearest neighbour |

The D8 codes are converted to the sine and cosine of the flow angle, measured
clockwise from east, before resampling. Cells that are not one of the eight D8
codes (ocean, no data, river mouths, inland depressions) are `9999` in both
bands. Each file is written under a temporary name, checked for band count,
shape, dtype, nodata, CRS, grid and values, and only then moved into place.

**Troubleshooting**

| Symptom | What to check |
|---|---|
| "no patch directory" | The product's patches are not extracted under `--patches`. Extract its archive, or pass `--only` with the products you have. |
| "does not cover the patch footprint" | The `MERIT.tif` of that product is incomplete. Delete it and rerun `1_download_merit.py`. |
| `ee.Initialize()` fails | Earth Engine needs a login and a registered Cloud project; see [Setup](#setup), and pass `--project YOUR_PROJECT_ID`. |

---

## Data catalog, metadata, and data layout

- [Data catalog and metadata](docs/dataset_catalog.md): band units and sources, the columns of `released_events_metadata.csv` (one row per mapping product) and `released_patches_metadata.csv` (one row per patch), and how the train/val/test splits are built.
- [Data layout](docs/data_layout.md): the folder structure of `data/` produced by the pipeline, including every metadata and split file.


---

## Data sources and credits

Flood labels and event metadata come from the [Copernicus Emergency Management Service Rapid Mapping](https://emergency.copernicus.eu/) service. The satellite and geospatial layers are accessed through [Google Earth Engine](https://earthengine.google.com/): Sentinel-1 and Sentinel-2 (ESA/Copernicus), MERIT Hydro, ISRIC SoilGrids v2.0, ESA WorldCover, GPM IMERG and SMAP (NASA). MERIT Hydro is CC BY-NC 4.0 / ODbL 1.0 and is not redistributed with the dataset; every other layer is redistributed under CC BY 4.0. Basin boundaries are HydroBASINS Pfafstetter Level-5, and climate zones follow the Köppen-Geiger classification.

## License

The FloodPULSEO dataset is released under CC BY 4.0, except the MERIT Hydro-derived layers, which remain under MERIT Hydro's CC BY-NC 4.0 / ODbL 1.0 and are not redistributed (see [Rebuild input_80m from MERIT Hydro](#rebuild-input_80m-from-merit-hydro)).

The pipeline code is released under the [MIT License](LICENSE).

## Citation

A data paper describing FloodPULSEO is in preparation. Until it appears, please cite the Harvard Dataverse record.

```
Kumar, R., Surojaya, A., and Dasgupta, A. (2026). FloodPULSEO: A Global Satellite-Hydrology
Dataset for Deep Learning-based Flood Inundation Prediction. Harvard Dataverse.
https://doi.org/10.7910/DVN/A7X9JD
```

## Authors and contact

- **Ravi Kumar** — Department of Civil, Environmental and Building Engineering, Sapienza University of Rome, Italy; Latitudo 40, Naples, Italy
- **Ali Surojaya** — Data-driven Computing in Civil Engineering, RWTH Aachen University, Germany
- **Antara Dasgupta** — Data-driven Computing in Civil Engineering, RWTH Aachen University, Germany

Correspondence: Antara Dasgupta (dasgupta@dcc.rwth-aachen.de). For questions about the pipeline code, open an issue in this repository.
