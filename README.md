# FloodPULSEO

**A global, multi-resolution dataset for flood inundation prediction from hydroclimatic variables and pre-event conditions.**

## Introduction

FloodPULSEO is a global satellite remote sensing dataset for deep learning (DL)-based flood inundation prediction. It fuses dynamic hydroclimatic variables with static flood conditioning factors, so flood inundation is predicted without relying on post-event satellite imagery. Existing flood datasets are designed mainly for segmentation of post-event imagery, which limits them wherever satellite observations of the flood are incomplete, while datasets that integrate hydroclimatic variables, flood conditioning factors and high-resolution flood labels for flood inundation prediction have been unavailable.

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

† Not redistributed; see [MERIT data preparation](#merit-data-preparation).

Bands are stored in the order listed. The released GeoTIFFs carry no band names, so a band is identified by its position; the full band order of every file is in [Data catalog and metadata](docs/dataset_catalog.md).

Only the 10 m layers are kept at their native resolution, as a 256×256 grid. The other layers are resampled so they integrate into a single multi-modal stack: each file covers exactly the same 2.56 km × 2.56 km footprint, sampled to the grid that matches its resolution. All four grids share one origin and use exact 10 m, 80 m, 160 m and 2560 m pixels, so the four stacks and the label are pixel-aligned: a given position in `input_10m` maps to the containing cell of every coarser file. Precipitation and soil moisture reduce to one cell per tile, one value per day: 30 days of precipitation and 30 of soil moisture before the mapping date (the CEMS "Situation as of" date), then both on the mapping date itself, 62 bands in all. The number of days N is configurable in the pipeline, so a newly prepared dataset has 2N + 2 bands.

The permanent-water band lets a model tell pre-existing water from new flooding, while the label stays the observed CEMS inundation alone. MERIT flow direction is encoded as the sine and cosine of its flow angle. Band order and units, the mapping date, the `aoi_fraction` mask for areas CEMS did not map, and how the Sentinel composites are built are in [Data catalog and metadata](docs/dataset_catalog.md).

---

## Setup

```bash
git clone https://github.com/ravi-kumar-eo/FloodPULSEO-pipeline.git
cd FloodPULSEO-pipeline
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

### Download from Harvard Dataverse

The release is on Harvard Dataverse at [doi:10.7910/DVN/A7X9JD](https://doi.org/10.7910/DVN/A7X9JD), packed into `.tar` archives together with the original CEMS shapefiles and the metadata CSVs. How the archives are organised, and how to find, download, verify and extract a product, is described in [Data on Harvard Dataverse](docs/dataverse.md).

### MERIT data preparation

`input_80m.tif` is not in the deposit and has to be prepared by each user. MERIT Hydro is licensed CC BY-NC 4.0 / ODbL 1.0, and its resampled derivatives cannot be redistributed under FloodPULSEO's CC BY 4.0 licence, so the two scripts in `MERIT_data_prep/` download MERIT Hydro from Earth Engine under its own terms and rebuild `input_80m` beside every released patch. See [MERIT data preparation](MERIT_data_prep/README.md).

### Building the dataset with the pipeline

![How FloodPULSEO is built: CEMS flood labels and Earth Engine layers are collected per event, then resampled and stacked into 2.56 km patches](images/pipeline.png)

This section documents the open pipeline that builds the dataset from scratch. Use it to reproduce the release or to extend it to newer activations. The pipeline produces the eight per-event layers of the overview table (the seven geospatial layers plus the flood mask) as full-scene GeoTIFFs, Step 4 tiles them into the patches described above, and Step 5 assigns the train, validation, and test split.

For layer configuration, the script-by-script walkthrough, a trial run on a few events, and troubleshooting, see [Pipeline details](docs/pipeline.md).

---

## Data catalog, metadata, and data layout

- [Data catalog and metadata](docs/dataset_catalog.md): band units and sources, the columns of `released_events_metadata.csv` (one row per mapping product) and `released_patches_metadata.csv` (one row per patch), and how the train/val/test splits are built.
- [Data layout](docs/data_layout.md): the folder structure of `data/` produced by the pipeline, including every metadata and split file.


---

## Data sources and credits

Flood labels and event metadata come from the [Copernicus Emergency Management Service Rapid Mapping](https://emergency.copernicus.eu/) service. The satellite and geospatial layers are accessed through [Google Earth Engine](https://earthengine.google.com/): Sentinel-1 and Sentinel-2 (ESA/Copernicus), MERIT Hydro, ISRIC SoilGrids v2.0, ESA WorldCover, GPM IMERG and SMAP (NASA). MERIT Hydro is CC BY-NC 4.0 / ODbL 1.0 and is not redistributed with the dataset; every other layer is redistributed under CC BY 4.0. Basin boundaries are HydroBASINS Pfafstetter Level-5, and climate zones follow the Köppen-Geiger classification.

## License

The FloodPULSEO dataset is released under CC BY 4.0, except the MERIT Hydro-derived layers, which remain under MERIT Hydro's CC BY-NC 4.0 / ODbL 1.0 and are not redistributed (see [MERIT data preparation](MERIT_data_prep/README.md)).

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
