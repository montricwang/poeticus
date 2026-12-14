-- NULL 表示无有效画像。快照中的 memory_revision 可以落后于只追加的记忆版本。
ALTER TABLE app_users
    ADD COLUMN memory_revision BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN memory_pending TEXT,
    ADD COLUMN reader_profile JSONB;

-- 同一轮的成功重放不重复提取。后台任务只尝试一次，不自动重试。
ALTER TABLE app_messages ADD COLUMN memory_attempted BOOLEAN NOT NULL DEFAULT FALSE;
