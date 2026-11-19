CREATE UNIQUE INDEX source_imports_content_hash_per_user
    ON source_imports (user_id, source_content_hash);
