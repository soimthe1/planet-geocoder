-- Geocoder database schema (SQLite 3, no extensions required).
-- Everything the API needs lives in this single file, which is what makes
-- quarterly refresh a one-file copy across the air gap.

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Every searchable / addressable feature.
CREATE TABLE place (
    id            INTEGER PRIMARY KEY,
    osm_type      TEXT    NOT NULL,          -- N | W | R
    osm_id        INTEGER NOT NULL,
    category      TEXT    NOT NULL,          -- place, boundary, highway, amenity, ...
    type          TEXT    NOT NULL,          -- city, residential, restaurant, ...
    rank_address  INTEGER NOT NULL,          -- 4=country .. 30=house (Nominatim-like)
    importance    REAL    NOT NULL DEFAULT 0,
    name          TEXT,
    name_en       TEXT,
    name_ar       TEXT,
    names_json    TEXT,                      -- all name:* variants
    housenumber   TEXT,
    street        TEXT,
    postcode      TEXT,
    country_code  TEXT,
    lat           REAL    NOT NULL,
    lon           REAL    NOT NULL,
    min_lat       REAL    NOT NULL,
    max_lat       REAL    NOT NULL,
    min_lon       REAL    NOT NULL,
    max_lon       REAL    NOT NULL,
    length_m      REAL    DEFAULT 0,         -- for street de-duplication
    parent_id     INTEGER,                   -- smallest containing admin area
    address_json  TEXT,                      -- precomputed hierarchy
    display_name  TEXT,
    address_ar_json TEXT,                    -- the same hierarchy in Arabic
    display_name_ar TEXT,
    extra_json    TEXT
);

-- Simplified administrative polygons, used for exact point-in-polygon at query time.
CREATE TABLE boundary (
    place_id     INTEGER PRIMARY KEY,
    admin_level  INTEGER NOT NULL,
    rank_address INTEGER NOT NULL,
    name         TEXT,
    name_en      TEXT,
    name_ar      TEXT,
    country_code TEXT,
    area_deg2    REAL NOT NULL,
    wkb          BLOB NOT NULL
);

-- Bounding-box index. Used for both reverse lookup and viewbox filtering.
CREATE VIRTUAL TABLE place_rtree USING rtree(
    id, min_lat, max_lat, min_lon, max_lon
);

-- Full-text index. rowid always equals place.id.
-- remove_diacritics 2 folds Latin accents; Arabic is folded by our own
-- normaliser before insert, and the same normaliser runs on the query.
CREATE VIRTUAL TABLE place_fts USING fts5(
    name_norm,          -- all name variants, normalised, both scripts
    addr_norm,          -- housenumber + street + admin hierarchy, normalised
    skel,               -- script-independent consonant keys for all names
    content='',
    tokenize="unicode61 remove_diacritics 2"
);

-- Vocabulary of every token that appears in an indexed name, with the number
-- of features it appears in. Spelling correction resolves against this and
-- nothing else, so a query can only ever be corrected toward a name that is
-- genuinely present in the loaded data.
CREATE TABLE vocab (
    id    INTEGER PRIMARY KEY,
    token TEXT    NOT NULL UNIQUE,
    df    INTEGER NOT NULL DEFAULT 0
);

-- Trigram index over the vocabulary. This is what turns a misspelling into a
-- short list of real candidates in about a millisecond.
CREATE VIRTUAL TABLE vocab_trg USING fts5(
    token,
    content='vocab',
    content_rowid='id',
    tokenize="trigram case_sensitive 0"
);

CREATE INDEX idx_place_osm       ON place(osm_type, osm_id);
CREATE INDEX idx_place_rank      ON place(rank_address);
CREATE INDEX idx_place_parent    ON place(parent_id);
CREATE INDEX idx_place_postcode  ON place(postcode) WHERE postcode IS NOT NULL;
CREATE INDEX idx_boundary_rank   ON boundary(rank_address);
CREATE INDEX idx_vocab_df        ON vocab(df);
