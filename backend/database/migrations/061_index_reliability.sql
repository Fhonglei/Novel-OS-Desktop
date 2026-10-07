-- 索引身份与失败清理属于派生状态，不进入项目 ZIP。
CREATE TABLE IF NOT EXISTS knowledge_index_routes (
    project_id TEXT NOT NULL,
    library_id TEXT NOT NULL,
    collection_name TEXT NOT NULL,
    PRIMARY KEY (project_id, library_id)
);
CREATE TABLE IF NOT EXISTS knowledge_vector_cleanup (
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    collection_name TEXT NOT NULL,
    last_error TEXT,
    PRIMARY KEY (project_id, source_id, collection_name)
);
