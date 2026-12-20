CREATE TABLE IF NOT EXISTS podcasts (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    topic TEXT NOT NULL,
    source_summary TEXT NOT NULL DEFAULT '',
    duration_preset TEXT NOT NULL DEFAULT '10m',
    style TEXT NOT NULL DEFAULT 'simple',
    language TEXT NOT NULL DEFAULT 'auto',
    host_a_json TEXT NOT NULL DEFAULT '{}',
    host_b_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'running',
    stage TEXT NOT NULL DEFAULT 'ingesting',
    stage_detail TEXT NOT NULL DEFAULT '',
    error TEXT,
    audio_path TEXT NOT NULL DEFAULT '',
    duration_s REAL NOT NULL DEFAULT 0.0,
    corrections_count INTEGER NOT NULL DEFAULT 0,
    omitted_notes_json TEXT NOT NULL DEFAULT '[]',
    last_position_s REAL NOT NULL DEFAULT 0.0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_podcasts_created
    ON podcasts(created_at DESC);

CREATE TABLE IF NOT EXISTS podcast_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    podcast_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    speaker TEXT NOT NULL,
    speaker_name TEXT NOT NULL,
    text TEXT NOT NULL,
    say_text TEXT NOT NULL,
    start_s REAL NOT NULL DEFAULT 0.0,
    end_s REAL NOT NULL DEFAULT 0.0,
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_podcast_turns_order
    ON podcast_turns(podcast_id, turn_index ASC);

CREATE TABLE IF NOT EXISTS podcast_sources (
    id TEXT PRIMARY KEY,
    podcast_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    ref TEXT NOT NULL DEFAULT '',
    char_count INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_podcast_sources_episode
    ON podcast_sources(podcast_id, created_at ASC);
