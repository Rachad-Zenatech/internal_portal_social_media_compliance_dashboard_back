"""Add explicit reporting assignments without guessing teams from shared roles."""


async def setup_manager_teams(conn):
    await conn.execute("""
        ALTER TABLE users ADD COLUMN IF NOT EXISTS review_manager_id UUID
            REFERENCES users(id) ON DELETE SET NULL;
        CREATE INDEX IF NOT EXISTS idx_users_review_manager ON users(review_manager_id)
            WHERE review_manager_id IS NOT NULL;
    """)
