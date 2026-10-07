"""章节参考只保存经原文核验的摘录，不写入正式设定。"""
import hashlib
from database.state_manager import new_id, utcnow_iso


def content_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ChapterReferenceService:
    def __init__(self, db):
        self.db = db

    def require_chapter(self, project_id, chapter_id):
        row = self.db.query_one("SELECT chapter_id FROM active_chapters WHERE project_id=? AND chapter_id=?", (project_id, chapter_id))
        if not row:
            raise ValueError("章节不存在或不属于当前作品，请重新选择章节。")

    def list(self, project_id, chapter_id):
        self.require_chapter(project_id, chapter_id)
        rows = self.db.query_all("""SELECT r.*, d.extracted_text AS current_text
            FROM chapter_references r LEFT JOIN knowledge_documents d
            ON d.document_id=r.document_id AND d.project_id=r.project_id
            WHERE r.project_id=? AND r.chapter_id=? ORDER BY r.created_at, r.reference_id""", (project_id, chapter_id))
        result = []
        for row in rows:
            item = dict(row)
            current = item.pop("current_text")
            item["state"] = "missing" if current is None else "ready" if content_hash(current) == item["source_hash"] else "stale"
            result.append(item)
        return result

    def add(self, project_id, chapter_id, document_id, excerpt):
        self.require_chapter(project_id, chapter_id)
        doc = self.db.query_one("SELECT * FROM knowledge_documents WHERE document_id=? AND project_id=?", (document_id, project_id))
        if not doc or not excerpt.strip() or excerpt not in doc["extracted_text"]:
            raise ValueError("参考原文已变化或不属于当前作品，请重新打开资料选择原文。")
        digest = content_hash(excerpt)
        existing = self.db.query_one("SELECT reference_id FROM chapter_references WHERE chapter_id=? AND document_id=? AND excerpt_hash=?", (chapter_id, document_id, digest))
        if not existing and len(self.list(project_id, chapter_id)) >= 30:
            raise ValueError("本章已有 30 条参考，请移除不需要的资料后再添加。")
        ref_id = existing["reference_id"] if existing else new_id()
        self.db.execute("""INSERT INTO chapter_references
            (reference_id, project_id, chapter_id, document_id, title, excerpt,
             source_hash, excerpt_hash, created_at) VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(chapter_id,document_id,excerpt_hash) DO UPDATE SET source_hash=excluded.source_hash, title=excluded.title""",
            (ref_id, project_id, chapter_id, document_id, doc["title"], excerpt, content_hash(doc["extracted_text"]), digest, utcnow_iso()))
        return next(item for item in self.list(project_id, chapter_id) if item["reference_id"] == ref_id)

    def remove(self, project_id, chapter_id, reference_id):
        self.require_chapter(project_id, chapter_id)
        self.db.execute("DELETE FROM chapter_references WHERE project_id=? AND chapter_id=? AND reference_id=?", (project_id, chapter_id, reference_id))
