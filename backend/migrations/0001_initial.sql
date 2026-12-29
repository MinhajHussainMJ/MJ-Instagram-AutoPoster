CREATE TABLE IF NOT EXISTS users (
    id VARCHAR(36) PRIMARY KEY,
    email VARCHAR(254) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    created_at DATETIME NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_users_email ON users(email);

CREATE TABLE IF NOT EXISTS publishing_settings (
    user_id VARCHAR(36) PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    enabled BOOLEAN NOT NULL DEFAULT 0,
    total_posts INTEGER NOT NULL DEFAULT 0 CHECK (total_posts >= 0),
    frequency VARCHAR(10) NOT NULL DEFAULT 'daily' CHECK (frequency IN ('daily', 'custom')),
    interval_days INTEGER NOT NULL DEFAULT 1 CHECK (interval_days >= 1),
    publishing_time TIME NOT NULL DEFAULT '08:00:00',
    first_date DATE NOT NULL,
    end_date DATE,
    published_count INTEGER NOT NULL DEFAULT 0 CHECK (published_count >= 0),
    next_run_at DATETIME,
    last_claimed_local_date DATE,
    updated_at DATETIME NOT NULL
);

CREATE TABLE IF NOT EXISTS instagram_accounts (
    user_id VARCHAR(36) PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    instagram_user_id VARCHAR(64) NOT NULL UNIQUE,
    username VARCHAR(100) NOT NULL,
    page_id VARCHAR(64) NOT NULL,
    encrypted_access_token TEXT NOT NULL,
    encrypted_user_access_token TEXT NOT NULL,
    token_expires_at DATETIME,
    connected_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);

CREATE TABLE IF NOT EXISTS posts (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    storage_path VARCHAR(255) NOT NULL,
    image_url TEXT NOT NULL,
    caption VARCHAR(2200) NOT NULL DEFAULT '',
    queue_position INTEGER NOT NULL,
    scheduled_at DATETIME NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'scheduled', 'publishing', 'published', 'failed')),
    instagram_media_id VARCHAR(64) UNIQUE,
    published_at DATETIME,
    error_details TEXT,
    retry_blocked BOOLEAN NOT NULL DEFAULT 0,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_retry_at DATETIME,
    claimed_at DATETIME,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    CONSTRAINT uq_posts_user_storage UNIQUE (user_id, storage_path),
    CONSTRAINT uq_posts_user_position UNIQUE (user_id, queue_position)
);
CREATE INDEX IF NOT EXISTS ix_posts_user_id ON posts(user_id);
CREATE INDEX IF NOT EXISTS ix_posts_status ON posts(status);
CREATE INDEX IF NOT EXISTS posts_due_idx ON posts(status, scheduled_at, next_retry_at);