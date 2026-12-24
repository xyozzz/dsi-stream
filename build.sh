#!/bin/sh
# Builds the DSi app (in Docker) and the PC encoder library.
set -e
cd "$(dirname "$0")"
python3 server/dsistream.py --build
mkdir -p sdcard
docker run --rm --cpus 2 -u "$(id -u):$(id -g)" -v "$PWD/client:/work" -w /work \
    --entrypoint make skylyrac/blocksds:slim-latest
cp client/dsistream.nds sdcard/
echo "Built sdcard/dsistream.nds"
