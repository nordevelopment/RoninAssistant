CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL DEFAULT 'global',
    category TEXT NOT NULL DEFAULT 'fact',
    key TEXT,
    content TEXT NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    tags_text TEXT NOT NULL DEFAULT '',
    importance INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
    pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1)),
    source_session_id TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'archived')),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    last_accessed_at REAL,
    access_count INTEGER NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_memories_active_scope_key
    ON memories(scope, key)
    WHERE status = 'active' AND key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_memories_scope_status_updated
    ON memories(scope, status, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_memories_pinned_active
    ON memories(pinned, status, scope, importance DESC, updated_at DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    key_text,
    content,
    tags_text,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts_trigram USING fts5(
    key_text,
    content,
    tags_text,
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS trg_memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, key_text, content, tags_text)
    VALUES (NEW.rowid, COALESCE(NEW.key, ''), NEW.content, NEW.tags_text);
    INSERT INTO memories_fts_trigram(rowid, key_text, content, tags_text)
    VALUES (NEW.rowid, COALESCE(NEW.key, ''), NEW.content, NEW.tags_text);
END;

CREATE TRIGGER IF NOT EXISTS trg_memories_ad AFTER DELETE ON memories BEGIN
    DELETE FROM memories_fts WHERE rowid = OLD.rowid;
    DELETE FROM memories_fts_trigram WHERE rowid = OLD.rowid;
END;

CREATE TRIGGER IF NOT EXISTS trg_memories_au AFTER UPDATE OF key, content, tags_text ON memories BEGIN
    DELETE FROM memories_fts WHERE rowid = OLD.rowid;
    INSERT INTO memories_fts(rowid, key_text, content, tags_text)
    VALUES (NEW.rowid, COALESCE(NEW.key, ''), NEW.content, NEW.tags_text);
    DELETE FROM memories_fts_trigram WHERE rowid = OLD.rowid;
    INSERT INTO memories_fts_trigram(rowid, key_text, content, tags_text)
    VALUES (NEW.rowid, COALESCE(NEW.key, ''), NEW.content, NEW.tags_text);
END;
