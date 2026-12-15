-- Semantic catalog: the "meaning" layer over the ITSM tables.
-- Lives in the same SQLite file as the data (db/itsm.db) so the agent can read it
-- with ordinary queries. Populated by `python semantics/build_semantics.py`.
-- Safe to re-run: every meta_* table is dropped and recreated.

DROP TABLE IF EXISTS meta_joins;
DROP TABLE IF EXISTS meta_metrics;
DROP TABLE IF EXISTS meta_glossary;
DROP TABLE IF EXISTS meta_columns;
DROP TABLE IF EXISTS meta_tables;

-- One row per business table.
CREATE TABLE meta_tables (
    table_name   TEXT PRIMARY KEY,
    description  TEXT NOT NULL,      -- what the table represents, in business words
    row_grain    TEXT NOT NULL,      -- what one row is
    notes        TEXT                -- caveats the SQL writer must know
);

-- One row per column of every business table.
CREATE TABLE meta_columns (
    table_name         TEXT NOT NULL REFERENCES meta_tables(table_name),
    column_name        TEXT NOT NULL,
    data_type          TEXT NOT NULL,
    is_nullable        INTEGER NOT NULL CHECK (is_nullable    IN (0, 1)),
    is_primary_key     INTEGER NOT NULL CHECK (is_primary_key IN (0, 1)),
    is_pii             INTEGER NOT NULL DEFAULT 0 CHECK (is_pii       IN (0, 1)),
    is_timestamp       INTEGER NOT NULL DEFAULT 0 CHECK (is_timestamp IN (0, 1)),
    references_table   TEXT,         -- foreign-key target, if any
    references_column  TEXT,
    allowed_values     TEXT,         -- JSON array, taken from the CHECK ... IN (...) constraint
    description        TEXT NOT NULL,
    usage_note         TEXT,         -- how to use/filter it correctly (date-range guidance lives here)
    PRIMARY KEY (table_name, column_name)
);

-- Business vocabulary -> SQL. One row per concept; synonyms are alternative spellings.
CREATE TABLE meta_glossary (
    term         TEXT PRIMARY KEY,   -- canonical term, e.g. 'P1'
    synonyms     TEXT,               -- JSON array, e.g. ["Sev-1","Priority 1"]
    definition   TEXT NOT NULL,
    maps_to_sql  TEXT NOT NULL       -- predicate/expression to use in a WHERE clause
);

-- Named, agreed metric definitions.
CREATE TABLE meta_metrics (
    metric_name       TEXT PRIMARY KEY,
    description       TEXT NOT NULL,
    unit              TEXT NOT NULL,
    base_filter       TEXT,          -- which rows count (the population)
    formula_sql       TEXT NOT NULL, -- aggregate expression over incidents
    example_question  TEXT NOT NULL,
    example_sql       TEXT NOT NULL
);

-- How tables join. One row per foreign-key path.
CREATE TABLE meta_joins (
    join_name     TEXT PRIMARY KEY,
    left_table    TEXT NOT NULL REFERENCES meta_tables(table_name),
    left_column   TEXT NOT NULL,
    right_table   TEXT NOT NULL REFERENCES meta_tables(table_name),
    right_column  TEXT NOT NULL,
    join_type     TEXT NOT NULL CHECK (join_type IN ('INNER', 'LEFT')),
    cardinality   TEXT NOT NULL,
    alias_hint    TEXT,
    description   TEXT NOT NULL,
    example_sql   TEXT NOT NULL
);
