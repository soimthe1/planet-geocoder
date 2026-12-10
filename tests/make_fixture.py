#!/usr/bin/env python3
"""Write a small synthetic .osm file used by the test suite.

Real extracts are hundreds of megabytes; this fixture exercises every code path
in the builder (admin relations, closed-way areas, named streets, POIs,
house numbers, Arabic names) in about 60 elements.
"""

from __future__ import annotations

import sys
from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "tests/fixture.osm")

nodes: list[tuple[int, float, float, dict]] = []
ways: list[tuple[int, list[int], dict]] = []
relations: list[tuple[int, list[tuple[str, int, str]], dict]] = []


def rect(nid: int, south: float, west: float, north: float, east: float) -> list[int]:
    corners = [(south, west), (south, east), (north, east), (north, west)]
    ids = []
    for i, (lat, lon) in enumerate(corners):
        nodes.append((nid + i, lat, lon, {}))
        ids.append(nid + i)
    return ids + [ids[0]]


# --- country: admin_level 2, multipolygon relation ---------------------------
country_ring = rect(1000, 28.0905, 27.8584, 32.0905, 33.3584)
ways.append((2000, country_ring, {}))
relations.append((3000, [("way", 2000, "outer")], {
    "type": "boundary",
    "boundary": "administrative",
    "admin_level": "2",
    "name": "Egypt",
    "name:ar": "مصر",
    "name:en": "Egypt",
    "ISO3166-1": "EG",
    "wikidata": "Q79",
}))

# --- governorate: admin_level 4, closed way ---------------------------------------
governorate_ring = rect(1010, 28.5905, 28.8584, 30.7905, 32.1584)
ways.append((2001, governorate_ring, {
    "type": "boundary",
    "boundary": "administrative",
    "admin_level": "4",
    "name": "Cairo",
    "name:ar": "القاهرة",
    "wikidata": "Q30805",
}))

# --- municipality: admin_level 8 ---------------------------------------------
city_ring = rect(1020, 29.8905, 31.1084, 30.1405, 31.4584)
ways.append((2002, city_ring, {
    "type": "boundary",
    "boundary": "administrative",
    "admin_level": "8",
    "name": "Cairo City",
    "name:ar": "مدينة القاهرة",
}))

# --- district: admin_level 10 -------------------------------------------------
district_ring = rect(1030, 30.0305, 31.2084, 30.0705, 31.2584)
ways.append((2003, district_ring, {
    "type": "boundary",
    "boundary": "administrative",
    "admin_level": "10",
    "name": "Zamalek",
    "name:ar": "الزمالك",
}))

# --- place nodes --------------------------------------------------------------
nodes.append((100, 30.0444, 31.2357, {
    "place": "city", "name": "Cairo", "name:ar": "القاهرة",
    "population": "10000000", "capital": "yes", "wikidata": "Q85",
}))
nodes.append((101, 30.7953, 32.1292, {
    "place": "city", "name": "Alexandria", "name:ar": "الإسكندرية", "population": "5200000",
}))
nodes.append((102, 30.0505, 31.2284, {
    "place": "suburb", "name": "Zamalek", "name:ar": "الزمالك",
}))
nodes.append((103, 29.9305, 31.3684, {
    "place": "town", "name": "Shubra", "name:ar": "شبرا",
}))

# --- streets ------------------------------------------------------------------
def street(wid: int, base_node: int, lat: float, lon0: float, lon1: float, tags: dict):
    a, b, c = base_node, base_node + 1, base_node + 2
    nodes.append((a, lat, lon0, {}))
    nodes.append((b, lat, (lon0 + lon1) / 2, {}))
    nodes.append((c, lat, lon1, {}))
    ways.append((wid, [a, b, c], tags))


street(2100, 1200, 30.0555, 31.2184, 31.2484,
       {"highway": "primary", "name": "Corniche Road", "name:ar": "شارع الكورنيش"})
# Same street, three separate OSM segments - must collapse to one result.
street(2101, 1210, 30.0465, 31.2234, 31.2304, {"highway": "residential", "name": "Al Tahrir Street"})
street(2102, 1220, 30.0465, 31.2304, 31.2374, {"highway": "residential", "name": "Al Tahrir Street"})
street(2103, 1230, 30.0465, 31.2374, 31.2444, {"highway": "residential", "name": "Al Tahrir St"})
street(2104, 1240, 30.0605, 31.2084, 31.2134, {"highway": "trunk", "name": "Sheikh Rihan Road"})
street(2105, 1250, 29.9355, 31.3584, 31.3784, {"highway": "secondary", "name": "Shubra Road"})

# --- POIs ---------------------------------------------------------------------
nodes.append((200, 30.0235, 31.5095, {
    "aeroway": "aerodrome", "name": "Cairo International Airport",
    "iata": "CAI", "icao": "HECA", "wikidata": "Q461793",
}))
nodes.append((201, 30.0577, 31.2305, {
    "amenity": "hospital", "name": "Kasr Al Ainy Hospital",
    "addr:street": "Kasr Al Ainy Street",
}))
nodes.append((202, 30.0478, 31.2384, {
    "shop": "mall", "name": "Cairo Mall", "name:ar": "القاهرة مول",
}))
nodes.append((203, 30.0525, 31.2254, {
    "amenity": "cafe", "name": "Corniche Cafe",
    "addr:housenumber": "12", "addr:street": "Corniche Road",
    "addr:postcode": "00000",
}))
nodes.append((204, 30.0025, 31.3334, {
    "amenity": "university", "name": "Helwan University",
}))
nodes.append((205, 30.0105, 31.3384, {
    "amenity": "police", "name": "Zamalek Police Station",
}))
nodes.append((206, 30.0455, 31.2344, {
    "addr:housenumber": "44", "addr:street": "Al Tahrir Street",
}))
# Tagged in Arabic only. A Latin query must still reach it.
nodes.append((207, 30.0719, 31.2131, {
    "historic": "castle", "name": "قلعة صلاح الدين",
}))
# Tagged in Latin only. An Arabic query must still reach it.
nodes.append((208, 30.0666, 31.1806, {
    "shop": "mall", "name": "Marina Mall",
}))

# A famous place with many translations next to a short-named neighbourhood whose name merely
# starts with the query: the exact name must win despite BM25's length penalty.
nodes.append((209, 30.0403, 31.2640, {
    "leisure": "park", "name": "حديقة الأزهر", "name:en": "Al Azhar Park", "wikidata": "Q4703363",
    "name:de": "Al-Azhar-Park", "name:es": "Parque Al-Azhar", "name:fr": "Parc Al-Azhar",
    "name:it": "Parco al-Azhar", "name:nl": "Al-Azharpark", "name:pl": "Park Al-Azhar",
    "name:pt": "Parque Al-Azhar", "name:sv": "Al-Azharparken", "name:tr": "Ezher Parkı",
    "name:ru": "Парк Аль-Азхар", "name:uk": "Парк Аль-Азхар", "name:ja": "アズハル公園",
    "name:ko": "알아즈하르 공원", "name:zh": "爱资哈尔公园", "name:fa": "پارک الازهر", "name:he": "פארק אל-אזהר",
    # Famous places carry dozens more; BM25 penalises the long name list this makes.
    **{f"name:x{i}": f"Azhar public garden and green park of old Cairo {i}" for i in range(40)},
}))
nodes.append((210, 30.0300, 31.2100, {
    "place": "neighbourhood", "name": "حدائق الأزهر", "name:en": "Al Azhar Parks",
}))

# Building as a closed way, to exercise area() for non-boundary polygons.
b_ring = rect(1300, 30.0405, 31.2324, 30.0415, 31.2339)
ways.append((2200, b_ring, {
    "building": "commercial", "name": "Nile Towers", "name:ar": "أبراج النيل",
}))


def tags_xml(tags: dict) -> str:
    return "".join(
        f'    <tag k="{escape(k, {chr(34): "&quot;"})}" v="{escape(v, {chr(34): "&quot;"})}"/>\n'
        for k, v in tags.items()
    )


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        fh.write('<osm version="0.6" generator="make_fixture">\n')
        fh.write('  <bounds minlat="28.0905" minlon="27.8584" maxlat="32.0905" maxlon="33.3584"/>\n')
        for nid, lat, lon, tags in sorted(nodes):
            if tags:
                fh.write(f'  <node id="{nid}" version="1" lat="{lat}" lon="{lon}">\n')
                fh.write(tags_xml(tags))
                fh.write("  </node>\n")
            else:
                fh.write(f'  <node id="{nid}" version="1" lat="{lat}" lon="{lon}"/>\n')
        for wid, refs, tags in sorted(ways):
            fh.write(f'  <way id="{wid}" version="1">\n')
            for ref in refs:
                fh.write(f'    <nd ref="{ref}"/>\n')
            fh.write(tags_xml(tags))
            fh.write("  </way>\n")
        for rid, members, tags in sorted(relations):
            fh.write(f'  <relation id="{rid}" version="1">\n')
            for mtype, mref, mrole in members:
                fh.write(f'    <member type="{mtype}" ref="{mref}" role="{mrole}"/>\n')
            fh.write(tags_xml(tags))
            fh.write("  </relation>\n")
        fh.write("</osm>\n")
    print(f"wrote {OUT} ({len(nodes)} nodes, {len(ways)} ways, {len(relations)} relations)")


if __name__ == "__main__":
    main()
