#!/usr/bin/env bash
# Rebuild the hash-locked Python requirements of the workflows. Needs uv.
# Workflows install these files with --require-hashes, so a replaced or newly released package cannot enter a run
# unnoticed. To update a package, change its version here (or in the requirements file named below) and run the script.
# CUTOFF skips younger releases: a hijacked release is usually withdrawn within days.
set -euo pipefail
cd "$(dirname "$0")"
CUTOFF=${CUTOFF:-2026-12-16}
lock() {
  local out=$1; shift
  uv pip compile -q --upgrade --generate-hashes --python-version 3.12 --python-platform x86_64-manylinux_2_28 \
    --exclude-newer "$CUTOFF" --no-emit-index-url --no-annotate --custom-compile-command .github/requirements/lock.sh \
    "$@" - -o "$out"
}
lock map-tools.txt ../../tools/requirements.txt </dev/null
printf '%s\n' pyshp==3.2.0 Pillow==13.0.0 shapely numpy contourpy | lock sea.txt -c ../../tools/requirements.txt
printf '%s\n' eccodes==2.50.0 | lock cosmo.txt
printf '%s\n' h5py==3.12.1 | lock weather-radar.txt
printf '%s\n' pmtiles==3.8.2 boto3==1.45.1 | lock maps-r2.txt
printf '%s\n' boto3==1.45.1 | lock opera.txt ../../radar/opera/requirements.txt
printf '%s\n' boto3==1.45.1 eumdac==4.0.0 | lock lightning.txt ../../radar/lightning/requirements.txt
# Argos Translate alone goes without its dependencies: they pull in torch and CUDA (about 5 GB), and wiki_texts.py
# needs only CTranslate2 and the tokenizers.
printf '%s\n' argostranslate==1.11.0 | lock argostranslate.txt --no-deps
printf '%s\n' ctranslate2==4.9.2 sentencepiece==0.2.3 sacremoses==0.1.1 minisbd==0.9.5 packaging==26.4 | lock wiki-texts.txt
