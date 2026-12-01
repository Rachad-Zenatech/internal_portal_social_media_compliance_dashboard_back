"""Additive storage for versioned per-change text suggestions, serialized by the post row lock."""


async def ensure_text_suggestions(conn):
    await conn.execute("""ALTER TABLE content_submissions
        ADD COLUMN IF NOT EXISTS review_text_suggestions jsonb NOT NULL DEFAULT '[]'::jsonb,
        ADD COLUMN IF NOT EXISTS review_text_edit_session jsonb,
        ADD COLUMN IF NOT EXISTS review_text_decision_history jsonb NOT NULL DEFAULT '{}'::jsonb""")
