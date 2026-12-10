#!/bin/sh
# Every endpoint, against a local Planet Geocoder.
BASE=${BASE:-http://localhost:8080}

curl -s "$BASE/search?q=Cairo+Tower&limit=1"; echo
curl -s "$BASE/search?q=%D8%A8%D8%B1%D8%AC+%D8%A7%D9%84%D9%82%D8%A7%D9%87%D8%B1%D8%A9&limit=1"; echo   # برج القاهرة
curl -s "$BASE/search?street=Tahrir+Street&city=Cairo&countrycodes=eg&limit=1"; echo                   # structured
curl -s -D - -o /dev/null "$BASE/search?q=caiiro+towre" | grep -i '^x-'                               # what was corrected
curl -s "$BASE/reverse?lat=30.0459&lon=31.2243&zoom=18&lang=ar"; echo
curl -s "$BASE/search?q=Cairo&format=geojson&limit=1"; echo
curl -s "$BASE/status"; echo
