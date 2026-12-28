-- Minimal tenant-isolated index for versioned EPUB storage.

CREATE TABLE IF NOT EXISTS books (
    tenant_id TEXT NOT NULL,
    book_id TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT,
    language TEXT,
    original_version CHAR(64) NOT NULL,
    current_version CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, book_id),
    UNIQUE (tenant_id, original_version)
);

CREATE TABLE IF NOT EXISTS book_versions (
    tenant_id TEXT NOT NULL,
    book_id TEXT NOT NULL,
    version CHAR(64) NOT NULL,
    parent_version CHAR(64),
    kind TEXT NOT NULL CHECK (kind IN ('original', 'working', 'export')),
    object_key TEXT NOT NULL,
    size_bytes BIGINT NOT NULL CHECK (size_bytes > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, book_id, version),
    FOREIGN KEY (tenant_id, book_id)
        REFERENCES books (tenant_id, book_id)
        ON DELETE CASCADE
);

ALTER TABLE books ENABLE ROW LEVEL SECURITY;
ALTER TABLE books FORCE ROW LEVEL SECURITY;
ALTER TABLE book_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE book_versions FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS books_tenant_isolation ON books;
CREATE POLICY books_tenant_isolation ON books
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

DROP POLICY IF EXISTS book_versions_tenant_isolation ON book_versions;
CREATE POLICY book_versions_tenant_isolation ON book_versions
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE book_versions ADD COLUMN IF NOT EXISTS manifest JSONB;
