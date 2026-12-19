"""Constants of strawberry.app.resume."""

WRITE_DELAY_SECONDS = 1.0

SCHEMA_VERSION = 2

SCHEMA_V1 = """
CREATE TABLE session (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    channel_id   TEXT NOT NULL,
    guild_id     TEXT,
    guild_name   TEXT,
    channel_name TEXT,
    joined_at    REAL NOT NULL,
    -- set when the channel was left on purpose; null for anything else
    -- (a restart, a crash, a lost connection)
    left_at      REAL
);
CREATE TABLE playing (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    item_id  TEXT NOT NULL, title TEXT NOT NULL, kind TEXT NOT NULL,
    detail   TEXT NOT NULL, target TEXT NOT NULL,
    ytdlp    INTEGER NOT NULL, titled INTEGER NOT NULL,
    position REAL NOT NULL
);
CREATE TABLE queue (
    slot     INTEGER PRIMARY KEY,
    item_id  TEXT NOT NULL, title TEXT NOT NULL, kind TEXT NOT NULL,
    detail   TEXT NOT NULL, target TEXT NOT NULL,
    ytdlp    INTEGER NOT NULL, titled INTEGER NOT NULL
);
CREATE TABLE plays (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL,
    kind         TEXT NOT NULL,
    detail       TEXT NOT NULL,
    channel_id   TEXT,
    channel_name TEXT,
    guild_name   TEXT,
    started_at   REAL NOT NULL,
    ended_at     REAL,
    seconds      REAL,
    -- finished, skipped, stopped, failed, or interrupted (it never said)
    reason       TEXT
);
CREATE INDEX plays_started ON plays (started_at DESC);
"""

SCHEMA_V2 = """
CREATE TABLE player (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    -- the settings in force, as the web API spells them (JSON)
    settings TEXT NOT NULL,
    -- what "auto" quality had grown to ("width,height,fps"), or null
    floor    TEXT,
    paused   INTEGER NOT NULL
);
"""

MIGRATIONS = (SCHEMA_V1, SCHEMA_V2)

ITEM = "item_id, title, kind, detail, target, ytdlp, titled"
