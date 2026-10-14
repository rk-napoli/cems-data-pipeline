# Data on Harvard Dataverse

The release is deposited at
[doi:10.7910/DVN/A7X9JD](https://doi.org/10.7910/DVN/A7X9JD), about 653 GiB in
445 files. Downloading it and rebuilding `input_80m` is all that is needed to
use the data as published; the pipeline is only needed to extend the dataset.

```text
patches/<EMSR>/…tar     442 archives   ~649 GiB   the image patches, four GeoTIFFs per patch
annotations/…tar          2 archives   ~3.5 GiB   the original CEMS shapefiles
metadata/metadata.tar     1 archive    ~194 MiB   metadata, split and archive-index CSVs
```

## Patch archives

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
[Rebuild input_80m from MERIT Hydro](../MERIT_data_prep/README.md).

## Annotation archives

`annotations/cems_annotations.part01of02.tar` and `part02of02.tar` hold the
original CEMS vectors of all 1,565 mapping products, split on an activation
boundary so that no activation spans both. They extract to:

```text
<EMSR>/<folder_name>/aoi/aoi.shp                  AOI boundary polygon (all products)
<EMSR>/<folder_name>/flood_extent/event.shp       delineated flood polygons (all products)
<EMSR>/<folder_name>/permanent_water/hydroA.shp   CEMS permanent water, where published (950 products)
```

## metadata.tar

| File | Rows | Content |
|---|---:|---|
| `released_events_metadata.csv` | 1,565 | one row per mapping product ([columns](dataset_catalog.md#event-metadata)) |
| `released_patches_metadata.csv` | 566,669 | one row per patch ([columns](dataset_catalog.md#patch-metadata)) |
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

## Downloading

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
