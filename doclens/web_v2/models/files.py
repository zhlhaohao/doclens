"""files API 请求/响应模型。"""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class Entry(BaseModel):
    """目录条目（文件或子目录）。"""
    name: str
    path: str
    is_dir: bool
    size: int
    modified_at: datetime
    indexed: bool
    # ADR-0054 ghost 行：仅登记（元数据收录、空树、全文搜索不可见）。
    # 三态 = indexed / registered / 未收录。registered=True 时 indexed 恒 False。
    registered: bool = False
    writable: bool
    has_child_dirs: bool = False


class ListDirResponse(BaseModel):
    path: str
    entries: list[Entry]
    total: int


class DirStatsResponse(BaseModel):
    path: str
    file_count: int
    dir_count: int
    total_size_bytes: int


class AttrsResponse(BaseModel):
    """GET /files/attrs。路径不存在时 **不 404**，返回 exists=False + 其余字段省略
    （2026-12-25）：该端点的消费方是前端行内代码跳转钮的存在性探测（fileExists），
    每条聊天消息可能探测多条不存在的路径，404 会让浏览器控制台刷满「Failed to load
    resource」红字。存在性语义用 200 + exists 表达。"""
    exists: bool = True
    name: str = ""
    path: str = ""
    is_dir: bool = False
    size: int = 0
    modified_at: Optional[datetime] = None
    indexed: bool = False
    registered: bool = False
    writable: bool = False
    has_child_dirs: bool = False
    created_at: Optional[datetime] = None
    extension: Optional[str] = None
    is_protected: bool = False


class MkdirRequest(BaseModel):
    path: str


class CreateFileRequest(BaseModel):
    path: str


class SkippedItem(BaseModel):
    from_path: str
    reason: str


class MoveRequest(BaseModel):
    from_paths: list[str] = Field(..., min_length=1)
    dest_dir: str
    overwrite: bool = False


class MoveResponse(BaseModel):
    moved: list[str]
    skipped: list[SkippedItem]


class RenameRequest(BaseModel):
    path: str
    new_name: str


class UploadResponse(BaseModel):
    path: str
    bytes_written: int
    overwritten: bool
    reindex_triggered: bool
    recompressed: bool = False  # 图像超阈值已自动压缩（适配视觉解析体积上限）
    archive: Optional[str] = None  # "zip" | "tar" | None——可解压压缩包标记（ADR-0137），前端据此调 scan


class ArchiveScanResponse(BaseModel):
    """预解压（只读清点）结果。target_dir 与用户确认绑定，extract 时须回传核对。"""

    path: str
    kind: str                      # "zip" | "tar"
    file_count: int                # 将解出的文件数（不含跳过项）
    total_bytes: int               # 解压后总字节（按条目声明值累计）
    skipped_illegal: int           # 文件名在本系统非法、将跳过的条目数
    skipped_symlink: int           # 符号链接 / 硬链接、将跳过的条目数
    target_dir: str                # 落点目录（相对 workdir，POSIX）


class ExtractRequest(BaseModel):
    path: str                               # 压缩包相对路径（POSIX）
    expected_target: Optional[str] = None   # scan 返回的 target_dir；不一致则 409 TARGET_CHANGED
    delete_archive: bool = False            # 解压成功后删除压缩包


class ExtractResponse(BaseModel):
    path: str
    target_dir: str
    extracted: int
    skipped_illegal: int
    skipped_symlink: int
    bytes_written: int
    deleted_archive: bool
    reindex_triggered: bool


class CreateFileResponse(BaseModel):
    path: str
    reindex_triggered: bool


class IndexedDocument(BaseModel):
    """已索引文档的扁平表示（用于前端文件名搜索）。"""
    path: str          # 相对工作目录的 POSIX 路径
    name: str          # 文件名（含扩展名）
    size: int          # bytes
    modified_at: datetime
    ghost: bool = False  # ADR-0054：仅登记行（文件名可搜、内容不可搜）


class IndexedDocumentsResponse(BaseModel):
    documents: list[IndexedDocument]
    total: int


class FilenameSearchHit(BaseModel):
    """文件名搜索命中（/files/search，2026-10-25 服务端化）。"""
    path: str
    name: str
    size: int = 0
    modified_at: datetime | None = None
    ghost: bool = False


class FilenameSearchResponse(BaseModel):
    results: list[FilenameSearchHit]
    total: int
