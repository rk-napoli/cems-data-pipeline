# Data catalog and metadata

The release indexes the data in two tables: `released_events_metadata.csv`, one row per mapping product, and `released_patches_metadata.csv`, one row per patch. One CEMS activation (one flood event) contains one or more AOIs, and each AOI an initial delineation plus any monitoring updates; each of those is a mapping product. The `folder_name` of a product keys into the patches, GEE_exports, and activations_reorganized folders.

An activation sometimes maps the same area on the same date more than once, as a delineation, graded, and flood-extent product. Only one of those products is kept, taking the delineation product first, then graded, then flood extent, and within one product type the version with the larger flooded fraction. A pipeline run does not rewrite the catalog; Step 3 writes only the products new in that run to `3_dataset_metadata.csv` and appends them to the released catalog, so prior products and their assigned splits are preserved. Step 3 fills the context, area and `mapping_date` columns, Step 4 writes the patch table, and Step 5 fills `split` and `n_patches`.

## Bands, units and sources

Inputs are float32 GeoTIFFs with nodata `9999`; the label is uint8. Every file of a patch covers the same 2.56 km × 2.56 km footprint in the UTM zone of its product.

| File | Band | Content | Unit or values | Source (Earth Engine asset) | Native resolution | Resampling |
|---|---:|---|---|---|---|---|
| `input_10m` | 1 | Sentinel-1 VV backscatter, pre-event median | dB | `COPERNICUS/S1_GRD` | 10 m | cubic convolution |
| | 2 | Sentinel-1 VH backscatter, pre-event median | dB | `COPERNICUS/S1_GRD` | 10 m | cubic convolution |
| | 3 | Sentinel-2 NDVI, (B8 − B4) / (B8 + B4) | −1 to 1 | `COPERNICUS/S2_SR_HARMONIZED` | 10 m | cubic convolution |
| | 4 | Sentinel-2 NDBI, (B11 − B8) / (B11 + B8) | −1 to 1 | `COPERNICUS/S2_SR_HARMONIZED` | 10–20 m | cubic convolution |
| | 5 | permanent water, WorldCover 2021 class 80 | 0 or 1 | `ESA/WorldCover/v200` | 10 m | nearest neighbour |
| `input_80m` | 1 | elevation | m | `MERIT/Hydro/v1_0_1` `elv` | ~90 m | cubic convolution |
| | 2–3 | sine and cosine of the D8 flow angle | −1 to 1 | `MERIT/Hydro/v1_0_1` `dir` | ~90 m | nearest neighbour |
| | 4 | upstream drainage area (UDA) | km² | `MERIT/Hydro/v1_0_1` `upa` | ~90 m | nearest neighbour |
| | 5 | height above nearest drainage (HAND) | m | `MERIT/Hydro/v1_0_1` `hnd` | ~90 m | nearest neighbour |
| `input_160m` | 1–2 | clay and sand content of the topsoil (0–5 cm) | % | `projects/soilgrids-isric` | 250 m | cubic convolution |
| `input_2560m` | 1–30, 61 | daily precipitation | mm/day | `NASA/GPM_L3/IMERG_V07` | ~11 km | area-weighted mean |
| | 31–60, 62 | daily surface soil moisture | m³/m³ | `NASA/SMAP/SPL4SMGP/008` | ~9 km | area-weighted mean |
| `flood_mask` | 1 | CEMS flood delineation, rasterised | 0 or 1 | CEMS Rapid Mapping | 0.2–15 m reference imagery | nearest neighbour |

Every patch belongs to one mapping product, and its **mapping date** *t* is the CEMS "Situation as of" date: the acquisition date of the image the flood was delineated from. `input_2560m` holds one value per UTC day:

| `input_2560m` bands | Content |
|---|---|
| 1–30 | daily precipitation (mm/day), days *t*−30 … *t*−1, oldest first |
| 31–60 | daily surface soil moisture (m³/m³), days *t*−30 … *t*−1, oldest first |
| 61 | precipitation on the mapping date *t* |
| 62 | soil moisture on the mapping date *t* |

Bands 61–62 cover the whole mapping day, so they can include rain that fell after the reference image was acquired; leave them out for strictly pre-event prediction. Precipitation is the daily total of the 48 half-hourly IMERG values; soil moisture is the daily mean of the eight 3-hourly SMAP L4 values. SoilGrids stores g/kg, which the pipeline divides by 10 to give percent; SoilGrids masks water, so soil cells over water are nodata. MERIT flow-direction cells that are not one of the eight D8 codes (ocean, river mouths, inland depressions) are nodata in both encoded bands.

**Pre-event composites.** Sentinel-1 is the median of all IW scenes with VV and VH, from either orbit direction, acquired in the 15 days before the mapping date. Where that leaves less than 99 % of the AOI covered, the window is extended to 30, 45 and then 60 days, each longer window only filling the remaining gaps. Sentinel-2 is the median of the surface-reflectance scenes of the 30 days before the mapping date with less than 30 % cloudy pixels; the indices are computed from the median bands. The cloud limit, which applies per scene since there is no pixel-level cloud mask, is relaxed to 40, 50, 60 and 70 % until 98 % of the AOI is covered. Where gaps remain, the window is extended in 30-day steps to at most 90 days, and gaps that still remain are filled from the same window of an adjacent year; the pipeline uses the previous year, so no image comes from after the event. A product whose Sentinel-1 or Sentinel-2 composite still falls short of these coverages is excluded. The pipeline records the window, cloud limit, image count and any adjacent-year fill of every composite in `2_composite_registry.csv`.

## Band statistics

Statistics of every input band over the train split (381,694 patches), for normalising the inputs. Nodata cells (`9999`) are left out of the mean, standard deviation and percentiles; the last column is their share of all cells. The 30 daily bands of precipitation and of soil moisture are pooled, since each holds the same variable. `input_80m` is as built by `MERIT_data_prep`.

| File | Band | Content | Unit | Mean | Std | 1st percentile | 99th percentile | Nodata |
|---|---:|---|---|---:|---:|---:|---:|---:|
| `input_10m` | 1 | Sentinel-1 VV | dB | −10.41 | 3.85 | −22.90 | −2.24 | 1.92 % |
| | 2 | Sentinel-1 VH | dB | −17.43 | 5.13 | −37.01 | −9.56 | 1.92 % |
| | 3 | NDVI | – | 0.480 | 0.325 | −0.506 | 0.910 | 1.80 % |
| | 4 | NDBI | – | −0.203 | 0.210 | −0.791 | 0.239 | 1.80 % |
| | 5 | permanent water | 0 or 1 | 0.068 | 0.251 | 0 | 1 | 0 % |
| `input_80m` | 1 | elevation | m | 279 | 452 | 0 | 1,997 | 0.01 % |
| | 2 | flow direction, sine | – | −0.032 | 0.714 | −1.000 | 1.000 | 3.50 % |
| | 3 | flow direction, cosine | – | 0.036 | 0.698 | −1.000 | 1.000 | 3.50 % |
| | 4 | upstream drainage area (UDA) | km² | 101.5 | 5,883.4 | 0.0 | 52.4 | 0.01 % |
| | 5 | height above nearest drainage (HAND) | m | 22.5 | 54.0 | 0.0 | 269.2 | 0.01 % |
| `input_160m` | 1 | clay | % | 23.4 | 8.9 | 5.9 | 43.9 | 11.51 % |
| | 2 | sand | % | 40.6 | 16.6 | 10.6 | 78.3 | 11.51 % |
| `input_2560m` | 1–30 | precipitation, days *t*−30 … *t*−1 | mm/day | 8.08 | 20.95 | 0.00 | 103.40 | 0 % |
| | 31–60 | soil moisture, days *t*−30 … *t*−1 | m³/m³ | 0.284 | 0.117 | 0.052 | 0.720 | 1.76 % |
| | 61 | precipitation on *t* | mm/day | 6.39 | 18.95 | 0.00 | 94.57 | 0 % |
| | 62 | soil moisture on *t* | m³/m³ | 0.312 | 0.105 | 0.090 | 0.742 | 1.76 % |

## Event metadata

`released_events_metadata.csv`, 1,565 rows, one per mapping product.

| Column | Description |
|---|---|
| `folder_name` | mapping product: activation code, AOI, product type and mapping date, e.g. `EMSR712_AOI08_Fuhse_River_DEL_PRODUCT_20231224` |
| `basin_id` | HydroBASINS Pfafstetter Level-5 code; a product spanning several basins lists all of them joined by `-` (529 products) |
| `event_sensor` | sensor of the reference image the flood was delineated from, as written on the CEMS map, e.g. `Sentinel-1A`, `Pléiades-1A/B` |
| `sensor_resolution_m` | spatial resolution of that sensor in metres (0.2–15) |
| `resolution_class` | label confidence from `sensor_resolution_m`: `very-high` (< 3 m, 402 products), `high` (3–10 m, 482), `medium` (≥ 10 m, 681) |
| `continent` | continent of the AOI centroid: `Africa`, `Asia`, `Australia/Oceania`, `Europe`, `North America`, `South America` |
| `climate` | Köppen–Geiger main class of the AOI: `A Tropical`, `B Arid`, `C Temperate`, `D Cold`, `E Polar` |
| `split` | `train`, `val` or `test` |
| `aoi_area_km2` | ground area of the AOI bounding box, which the patches tile (km²) |
| `flooded_area_km2` | ground area of the flooded pixels of the rasterised CEMS delineation (km²) |
| `n_patches` | number of patches of the product |
| `mapping_date` | CEMS "Situation as of" date, `YYYY-MM-DD`: the acquisition date of the reference image |

The resolution class uses the spatial resolution of the reference image only. It does not account for the sensor type, the time between the image and the flood peak, or differences between analysts; `event_sensor` lets you group by sensor instead. Resolution is recorded per product because the reference sensor can change between products of the same AOI.

## Patch metadata

`released_patches_metadata.csv`, 566,669 rows, one per patch. A patch is addressed by `(emsr_code, folder_name, patch_number)`, and its files are `<emsr_code>/<folder_name>/patch_<NNNN>_*.tif`, with `NNNN` the zero-padded `patch_number`, so the CSV references patches relationally rather than by absolute path.

| Column | Description |
|---|---|
| `patch_index` | global running index over all patches, from 0 |
| `emsr_code` | CEMS activation code, e.g. `EMSR203` |
| `folder_name` | mapping product, as in the event metadata |
| `patch_number` | number of the patch within its product, the `NNNN` of the filenames; numbers have gaps where a tile was mostly nodata and dropped |
| `crs` | CRS of the patch: the UTM zone of its product, e.g. `EPSG:32632` |
| `bounds_minx`, `bounds_miny`, `bounds_maxx`, `bounds_maxy` | patch footprint in `crs` units (m); always 2,560 m square |
| `flood_pixels` | number of flooded 10 m pixels in the label |
| `flood_fraction` | `flood_pixels / 65,536` |
| `basin_id`, `continent`, `climate`, `sensor_resolution_m`, `resolution_class` | copied from the product's event metadata |
| `split` | `train`, `val` or `test` |
| `aoi_fraction` | share of the patch footprint inside the product's CEMS AOI polygon, 0–1, four decimals; 0 means the label was never mapped there |

CEMS maps flood only inside each product's AOI polygon, but the patches tile the polygon's whole bounding box, so a label of 0 outside the polygon means *not mapped*, not *dry*. Overall 52.3 % of patch area lies outside the AOIs: 45.8 % of patches are entirely outside their AOI and 39.6 % entirely inside. Use `aoi_fraction`, or the AOI polygons in the annotation archives, to restrict training and evaluation to the mapped area.

## Splits

The three split files, `train_patches.csv`, `val_patches.csv` and `test_patches.csv` (in `splits/` in the deposit, `split_global/` when built by the pipeline), are the patch table filtered by `split`, with the same columns. The split is exclusive by HydroBASINS Pfafstetter Level-5 basin, by mapping product, and by whole CEMS activation: no basin, no product and no activation appears in more than one subset. Activation exclusivity matters because one storm reaches several basins, so basin exclusivity alone does not stop a single flood from appearing on both sides.

| Split | Patches | Events (activations) | Mapping products | Patches with flood |
|---|---:|---:|---:|---:|
| Train | 381,694 (67.4 %) | 119 | 1,131 | 18.2 % |
| Validation | 100,223 (17.7 %) | 33 | 194 | 8.2 % |
| Test | 84,752 (15.0 %) | 38 | 240 | 26.1 % |

The joint constraints limit how closely the subsets can be balanced toward the 70/15/15 target. Flood prevalence differs by split, and validation is regionally narrow, 95.1 % of its patches being in Europe, while test is the globally distributed subset. Use validation to select checkpoints and report results on test.
