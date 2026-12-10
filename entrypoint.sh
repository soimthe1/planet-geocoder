#!/usr/bin/env bash
# One image, several jobs: serve, build one extract, or download and build the planet.
# Only `planet` uses the network (Geofabrik downloads). Settings (database location, port,
# workers) come from config/config.yaml; planet_geocoder/config.py finds the database
# and says where it looked when there is none.
set -euo pipefail

case "${1:-serve}" in
  serve)
    shift || true
    exec python -m planet_geocoder "$@"
    ;;
  build)
    shift
    exec python -m builder.build "$@"
    ;;
  planet)
    shift
    mkdir -p /data/tmp
    exec python -m builder.planet "$@"
    ;;
  selftest)
    shift
    exec python -m tests.selftest "$@"
    ;;
  shell)
    exec /bin/bash
    ;;
  *)
    exec "$@"
    ;;
esac
