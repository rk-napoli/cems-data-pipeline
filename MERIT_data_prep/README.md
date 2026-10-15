# MERIT Hydro data preparation

MERIT Hydro is released under CC BY-NC 4.0 / ODbL 1.0, and a resampled, cropped
or re-encoded copy of it is still a derivative, so `input_80m` cannot be
redistributed under FloodPULSEO's CC BY 4.0 licence. Instead, `MERIT_data_prep/`
lets each user obtain MERIT Hydro (Yamazaki et al., 2019) from Earth Engine
under its own terms and rebuild every `input_80m` file locally. This is only for
the Dataverse release: a dataset built with the [pipeline](../docs/pipeline.md) already contains
`input_80m`.

You need the Python environment from [Setup](../README.md#setup), an Earth Engine
account with a Cloud project, about 3 GiB for the MERIT downloads and about
6.5 GiB for the 566,669 `input_80m` files.

Run the commands below from the repository root.

**1. Extract the patch archives** into one folder, so that it contains
`<EMSR>/<folder_name>/patch_NNNN_input_10m.tif` (see [Downloading](../docs/dataverse.md#downloading)).
The commands below call that folder `FloodPULSEO/patches`; give its full path if
it is elsewhere.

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

## Troubleshooting

| Symptom | What to check |
|---|---|
| "no patch directory" | The product's patches are not extracted under `--patches`. Extract its archive, or pass `--only` with the products you have. |
| "does not cover the patch footprint" | The `MERIT.tif` of that product is incomplete. Delete it and rerun `1_download_merit.py`. |
| `ee.Initialize()` fails | Earth Engine needs a login and a registered Cloud project; see [Setup](../README.md#setup), and pass `--project YOUR_PROJECT_ID`. |
