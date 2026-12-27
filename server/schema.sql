CREATE TABLE IF NOT EXISTS libraries (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS library_owner ON libraries(owner);

CREATE TABLE IF NOT EXISTS photos (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    thumbnail TEXT,
    UNIQUE(owner, fingerprint)
);

CREATE TABLE IF NOT EXISTS assets (
    library_id TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    photo_id TEXT NOT NULL REFERENCES photos(id),
    client_asset_id TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    burst_id TEXT,
    original TEXT,
    original_expires INTEGER,
    PRIMARY KEY (library_id, photo_id),
    UNIQUE (library_id, client_asset_id)
);
CREATE INDEX IF NOT EXISTS asset_photo ON assets(photo_id);
CREATE TABLE IF NOT EXISTS asset_aliases (
    library_id TEXT NOT NULL,
    client_asset_id TEXT NOT NULL,
    photo_id TEXT NOT NULL,
    PRIMARY KEY (library_id, client_asset_id),
    FOREIGN KEY (library_id, photo_id) REFERENCES assets(library_id, photo_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS recordings (
    library_id TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    touched_at INTEGER NOT NULL,
    PRIMARY KEY (library_id, id)
);
CREATE TABLE IF NOT EXISTS chunks (
    library_id TEXT NOT NULL,
    recording_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    digest TEXT NOT NULL,
    frames INTEGER NOT NULL,
    path TEXT,
    PRIMARY KEY (library_id, recording_id, idx),
    FOREIGN KEY (library_id, recording_id) REFERENCES recordings(library_id, id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS voices (
    id TEXT PRIMARY KEY,
    library_id TEXT NOT NULL,
    recording_id TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    binding_source TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    audio TEXT NOT NULL,
    status TEXT NOT NULL,
    clean_text TEXT NOT NULL DEFAULT '',
    timestamps TEXT NOT NULL DEFAULT '[]',
    UNIQUE (library_id, recording_id),
    UNIQUE (library_id, id),
    FOREIGN KEY (library_id, recording_id) REFERENCES recordings(library_id, id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS bindings (
    library_id TEXT NOT NULL,
    voice_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    PRIMARY KEY (voice_id, asset_id),
    FOREIGN KEY (library_id, voice_id) REFERENCES voices(library_id, id) ON DELETE CASCADE,
    FOREIGN KEY (library_id, asset_id) REFERENCES assets(library_id, photo_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS binding_asset ON bindings(library_id, asset_id);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    library_id TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('asr', 'journal')),
    payload TEXT NOT NULL,
    status TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS job_status ON jobs(kind, status, created_at);
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    width_px INTEGER NOT NULL,
    height_px INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS shares (
    token TEXT PRIMARY KEY,
    artifact_id TEXT NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency (
    owner TEXT NOT NULL,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    key TEXT NOT NULL,
    payload TEXT NOT NULL,
    status INTEGER NOT NULL,
    response TEXT NOT NULL,
    PRIMARY KEY (owner, method, path, key)
);
CREATE TABLE IF NOT EXISTS garbage (
    path TEXT PRIMARY KEY
);
