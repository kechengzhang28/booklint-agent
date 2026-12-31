ALTER TABLE books ADD COLUMN IF NOT EXISTS author text, ADD COLUMN IF NOT EXISTS language text;
ALTER TABLE agent_sessions ADD COLUMN selected text[] NOT NULL DEFAULT '{}';
ALTER TABLE agent_runs ALTER COLUMN book_id DROP NOT NULL,
    ADD COLUMN sent_books text[] NOT NULL DEFAULT '{}',
    ADD COLUMN book_ids text[] NOT NULL DEFAULT '{}',
    ADD COLUMN access_request jsonb,
    ADD COLUMN grants jsonb NOT NULL DEFAULT '[]',
    ADD COLUMN deliveries jsonb NOT NULL DEFAULT '{}';
UPDATE agent_runs SET sent_books=ARRAY[book_id],book_ids=ARRAY[book_id] WHERE book_id IS NOT NULL;
