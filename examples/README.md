# Examples

Each one assumes the service at `http://localhost:8080` with at least one region built
(`REGIONS=egypt docker compose up -d` gives you both Arabic and English names to play with).

| File | Shows |
|---|---|
| [curl.sh](curl.sh) | Every endpoint from the command line |
| [geocode.py](geocode.py) | A Python client with the standard library only: geocode a CSV of addresses |
| [map.html](map.html) | A map page: search a place, click anywhere for its address |

```bash
sh examples/curl.sh
python examples/geocode.py examples/addresses.csv
# map.html: open the file in a browser (server.cors_origins in config.yaml controls this)
```
