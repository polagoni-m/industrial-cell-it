-- Historian schema (PostgreSQL 16). Narrow "tag / sample" layout, as in
-- most process historians: one row per stored value.
CREATE TABLE IF NOT EXISTS tag (
    id              serial PRIMARY KEY,
    path            text UNIQUE NOT NULL,      -- e.g. Production.Good
    deadband        double precision NOT NULL, -- absolute exception deviation
    max_interval_s  double precision NOT NULL  -- store at least this often
);

CREATE TABLE IF NOT EXISTS sample (
    ts       timestamptz NOT NULL,
    tag_id   integer NOT NULL REFERENCES tag (id),
    value    double precision,
    quality  smallint NOT NULL DEFAULT 0      -- 0 good, 1 bad (comm. loss)
);
CREATE INDEX IF NOT EXISTS sample_tag_ts ON sample (tag_id, ts);

-- logger counters: notifications received vs rows stored (deadband effect)
CREATE TABLE IF NOT EXISTS logger_stats (
    ts        timestamptz NOT NULL DEFAULT now(),
    tag_id    integer NOT NULL REFERENCES tag (id),
    received  bigint NOT NULL,
    stored    bigint NOT NULL
);
