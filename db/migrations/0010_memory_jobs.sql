-- 回答本身是唯一任务，不复制正文。旧回答默认不回填。
ALTER TABLE app_messages
    ADD COLUMN memory_status text,
    ADD COLUMN memory_attempts integer NOT NULL DEFAULT 0 CHECK (memory_attempts >= 0),
    ADD COLUMN memory_due timestamptz,
    ADD CONSTRAINT memory_job_state CHECK (
        (memory_status IS NULL AND memory_due IS NULL AND memory_attempts=0)
        OR (memory_status IS NOT NULL AND role='assistant' AND
            ((memory_status IN ('pending','running') AND memory_due IS NOT NULL)
             OR (memory_status IN ('done','cancelled') AND memory_due IS NULL)))
    );
CREATE INDEX app_memory_due ON app_messages(memory_due, created_at)
    WHERE memory_due IS NOT NULL;
ALTER TABLE app_users ADD COLUMN profile_due timestamptz;
