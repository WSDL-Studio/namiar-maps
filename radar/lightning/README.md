# EUMETSAT LI Lightning Flashes · offline preview

This tool reads a trusted original Data Store ZIP for [EO:EUM:DAT:0691](https://data.eumetsat.int/product/EO:EUM:DAT:0691). It supports the operational ten-minute full-disk LFL archive with one body and one trailer. It does not implement a public endpoint, subscription, automatic download, alerting or map layer. No credentials are needed for decoding.

## Replay

Run from `radar/lightning` with Python 3.12 in a virtual environment. Keep real inputs and outputs outside the repository.

```sh
python -m pip install --only-binary=:all: -r requirements.txt
python -m unittest -v test_decode
python decode.py /path/to/product.zip
python decode.py /path/to/product.zip --bbox -10 35 35 65
```

The output is one JSON document on stdout. Coordinates use degrees, bounding boxes use west, south, east, north with inclusive edges. The default 11°E–25°E, 47°N–56°N rectangle includes PL/CZ/SK and adjacent territory. It is not a country boundary or coverage mask. The larger example is a positive control for the December sample.

## Semantics

- Preserve `previewOnly` and `coverageVerified=false`. A usable product with an empty selection reports `no_detections`. A flagged product is `degraded`, even when empty. An invalid archive exits with an error. Never replace a previously verified snapshot with an error or interpret missing observations as safe weather. This decoder does not decide freshness. The input may be historical.
- Check the ZIP manifest, NetCDF member lengths and integrity, platform, window and trailer reference. The declared MD5 is only a corruption check. Use original provider downloads, never arbitrary user uploads to a public service. The size and time limits are local preview guards. Additional chunk layouts, changed clocks and fill values fail closed.
- The [LI L2 data guide](https://user.eumetsat.int/s3/eup-strapi-media/MTG_LI_Level_2_data_guide_Appendices_5967c5a472.pdf#page=39) defines the inverted filter scale. A `filterScore` of 0 means high confidence, 1 means low. Keep the score for evaluation. This is not a probability or a distance error. No threshold was calibrated from this sample.
- `observedAt` uses each flash's UTC time since 2000, rounded to milliseconds. The first contributing event may precede the nominal interval. Sorting uses the output timestamp, then ID. IDs must be unique within the input. Preserve distinct IDs at one time. Test consecutive cycles before deciding cross-file deduplication. Never use an ID as a permanent global key.
- LI detects optical lightning activity. It [cannot distinguish in-cloud from ground strikes](https://user.eumetsat.int/s3/ope-eup-strapi-media/OSS_Operational_Services_Specification_f6c35af66a.pdf#page=47). Use an approximate area and timestamp, separate from radar reflectivity and precipitation. Coordinate packing is not measurement accuracy. A [comparison with independent observations](https://amt.copernicus.org/articles/19/6625/2026/amt-19-6625-2026.html) is needed to assess location performance.
- Retain the output attribution, source URL, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) and change description. No API credentials, real ZIP, derived records or scheduled jobs belong in this change.

## Manual validation · 2026-12-18 UTC

The original 177,795-byte archive covered 22:30:03–22:40:03. Trailer creation was 22:40:17. The [Data Store catalog](https://api.eumetsat.int/data/search-products/2.0.0/os?pi=EO:EUM:DAT:0691&format=json&dtstart=2026-12-18T22:30:04Z&dtend=2026-12-18T22:40:02Z) reported an update at 22:40:41.113. That is 38.113 seconds after the window ended. Individual detections were approximately 39–638 seconds old at that timestamp. Download availability and delivery to a phone were not timed.

| Check | Result |
| --- | --- |
| Full disk | 7,574 records and 7,574 distinct IDs, matching the trailer flash duration histogram total |
| Quality | No L1b warning flags, 6,791 scores of 0, 457 of 0.052 and 326 of 1 |
| Time | Five records start up to 273 ms before the window, all retained |
| PL/CZ/SK rectangle | 0 detections, also 0 in the larger 10,46,26,57 rectangle |
| Wider European rectangle | 4 detections, all with score 0 |

Before any rollout, replay multiple neighbouring products with a known storm over PL/CZ/SK. Validate latency, quality flags, empty windows, dropped cycles and duplicates. Compare against an independent reference before considering any proximity feature. No safety alerts from this preview.

## Investigating a rejected cycle

The regular dispatch leaves the last verified R2 manifest and its timestamps unchanged on a quality failure.
The failed step identifies the UTC window end and lists only known flags. The run stays red when publication fails.
A gap is missing data, including when a previous frame contained zero regional detections.

In **EUMETSAT lightning DEV**, select **Run workflow** on **main**. To inspect one historical product, enter
the full Data Store LI LFL product identifier without the ZIP extension in **inspect_product**.
Use the sensing window in UTC, not the creation time. The inspection step reads one product, runs the same
decoder and quality checks, and reports a warning for rejected input. A successful inspection only confirms
the check ran. It does not publish or backfill history. This step receives no R2 keys.
Leave the field empty for the normal live publisher. The scheduled dispatcher needs no changes.

- `l1b_missing_warning`, `l1b_geolocation_warning` and `l1b_radiometric_warning` describe upstream inputs.
- `truncated_flashes` is a list of individual flash indices whose duration reached the product limit
  ([EUMETSAT LI L2 guide, page 39](https://user.eumetsat.int/s3/eup-strapi-media/MTG_LI_Level_2_data_guide_Appendices_5967c5a472.pdf#page=39)).
  The default gate conservatively rejects even one such flag anywhere on the full disk.
- Unexpected flags, invalid archives, invalid preview scope and incorrect time windows must not replace the live index.

## Regional truncation check (DEV, disabled by default)

Inspection always uses the strict full-disk gate. For a truncated cycle it also reports a scope.
The product guide documents indices, but does not state their base. Check both row i and row i−1
in the original full-disk order, before geographic filtering or sorting. The check concerns recorded
flash coordinates only. It cannot certify storm extent, sensor coverage or safety.

- `possible_regional` means at least one candidate row is inside the inclusive region.
- `unknown` includes ambiguous endpoints, duplicate indices and unsupported encoding.
- `outside` means neither interpretation selects a regional row for any flagged index.

Replay the 2026-12-20 16:20:03 UTC product and neighbouring windows with `inspect_product` before rollout.
Only after review, set the Actions variable `LI_REGIONAL_TRUNCATION_DEV` to exactly `true` for the live DEV job
to accept `outside` as the sole exception. No L1b warning can be waived. The publisher logs the exception,
retains the original selected rows and timestamps, and keeps `coverageVerified=false`. The offline decoder
continues to report the original warning. Unset the variable or set it to `false` to restore the full-disk gate
on the next dispatch. No historical observation is written by inspection or backfilled by this switch.

## One-off FCI cloud mask measurement

On **main** in **EUMETSAT lightning DEV**, enter exactly `FCI-2-CLM` in **inspect_product**.
An empty input runs normal LI publication and, if enabled, the subsequent cloud step. The special value selects the existing read-only
inspection step under `LI_DEV` and `eumetsat-dev` and gives it no R2 credentials. The inspection never publishes. Do not enter credentials or URLs.

The probe chooses the latest completed [0678](https://data.eumetsat.int/product/EO:EUM:DAT:0678)
window up to 32 minutes old, checks the ZIP, XML and NetCDF, then converts the regional mask
to a 400 × 400 grayscale PNG in memory. Quality 1 and class 1 mean clear, quality 1 and classes
2–3 mean cloud. Other recognized combinations mean unknown. The image is discarded.
The output contains UTC window end, catalogue lag, scan age, sizes, counts and timings only.
`milliseconds.total` covers discovery through encoding, including EUMDAC authentication and transfer.
It excludes job setup, tests, module startup and any downstream delivery. The Ubuntu command times
out after 60 seconds. A failed probe must not trigger a retry as a blank dispatch.

## Optional DEV cloud publication

Set the repository Actions variable `FCI_CLM_DEV` to exactly `true` to enable the cloud step
after successful LI publication in the protected main workflow. To stop it, remove that variable
or set it to `false` before the next dispatch. Leave `LI_DEV` unchanged. The existing clock
drives both observations. No additional scheduler or production path is used.

The optional step skips late starts after 300 seconds, runs for at most 60 seconds and reports
failures independently of LI. Check its step outcome and the `CLM verified` log line, even on a
green run. The job checks the latest complete scan once. Duplicates and older scans are skipped.
A new regional PNG is read back before conditionally replacing and verifying
`dev/weather/clouds/fci/manifest.json` in the weather bucket. Only the manifest defines the rolling
three-hour history. Unreferenced PNGs are not removed by this publisher.
No source archive is published. Freshness is evaluated at publication and must be recalculated
from the observation time by readers. Access through the DEV Worker requires a separate rollout.

Run `python -m unittest test_decode test_publish_li test_publish_clm` offline before changes.
