import { request, ApiError } from "./client";

/** 路径在知识库内是否真实存在（GET /files/attrs 的 exists 字段）。
 *  供 chat-message 行内代码「跳转预览」钮做存在性校验——启发式只判「像路径」，
 *  不查文件系统；这里确认后再放行显示，避免出现打不开的跳转钮（2026-12-16）。
 *  不存在时后端返回 200 + exists=false 而非 404（2026-12-25：404 会在浏览器控制台
 *  刷「Failed to load resource」红字，探测失败是正常结果不是资源加载失败）。 */
export async function fileExists(path: string): Promise<boolean> {
  try {
    const attrs = await request<FileAttrs>(`/api/files/attrs?path=${encodeURIComponent(path)}`);
    return attrs.exists;
  } catch {
    return false;
  }
}

export interface FileEntry {
  name: string;
  path: string;
  is_dir: boolean;
  size: number;
  modified_at: string;
  indexed: boolean;
  /** ADR-0054：仅登记（ghost 行）——文件名可搜、内容不参与全文搜索。 */
  registered?: boolean;
  writable: boolean;
  has_child_dirs: boolean;
}

/** GET /files/attrs 的响应。路径不存在时后端返回 200 + exists=false、其余字段为
 *  默认值（不 404——该端点用于存在性探测，404 会刷红浏览器控制台，2026-12-25）。 */
export interface FileAttrs extends FileEntry {
  exists: boolean;
  created_at: string | null;
  extension: string | null;
  is_protected: boolean;
}

export interface ListDirResponse {
  path: string;
  entries: FileEntry[];
  total: number;
}
export interface DirStatsResponse {
  path: string;
  file_count: number;
  dir_count: number;
  total_size_bytes: number;
}
export interface MkdirResponse { ok: true; path: string; reindex_triggered: boolean; }
export interface CreateFileResponse { path: string; reindex_triggered: boolean; }
export interface DeleteResponse { ok: true; deleted: string; reindex_triggered: boolean; }
export interface SkippedItem { from_path: string; reason: string; }
export interface MoveResponse { moved: string[]; skipped: SkippedItem[]; }
export interface RenameResponse extends FileEntry {}
export interface UploadResponse {
  path: string;
  bytes_written: number;
  overwritten: boolean;
  reindex_triggered: boolean;
  recompressed?: boolean;
  /** "zip" | "tar" | null——可解压压缩包标记（ADR-0137），前端据此调 scanArchive。 */
  archive?: "zip" | "tar" | null;
}

/** 预解压（只读清点）结果——ADR-0137。target_dir 与用户确认绑定，extract 时回传核对。 */
export interface ArchiveScanResponse {
  path: string;
  kind: "zip" | "tar";
  file_count: number;
  total_bytes: number;
  skipped_illegal: number;
  skipped_symlink: number;
  target_dir: string;
}

export interface ExtractResponse {
  path: string;
  target_dir: string;
  extracted: number;
  skipped_illegal: number;
  skipped_symlink: number;
  bytes_written: number;
  deleted_archive: boolean;
  reindex_triggered: boolean;
}

/** 可解压后缀（与后端 _archive_ext.py 同源）——前端判断选中项/上传文件是否触发解压流程。 */
export const ARCHIVE_EXT_RE = /\.(zip|tar|tgz|tar\.gz|tar\.bz2|tar\.xz)$/i;
export const isArchiveName = (name: string): boolean => ARCHIVE_EXT_RE.test(name);

const qs = (p: string) => `/api/files${p}`;

export const filesApi = {
  /** 盘符清单 + 家目录（ADR-0049「此电脑」层数据源 + 快速跳转目标）。 */
  listDrives: async (): Promise<{ drives: string[]; home: string }> => {
    const resp = await fetch("/api/files/drives");
    const body = await resp.json().catch(() => null);
    if (!resp.ok) throw new Error(`files/drives HTTP ${resp.status}`);
    return { drives: (body?.drives ?? []) as string[], home: (body?.home ?? "") as string };
  },
  list: (path: string, limit = 200, offset = 0) =>
    request<ListDirResponse>(
      qs(`/list?path=${encodeURIComponent(path)}&limit=${limit}&offset=${offset}`),
    ),
  stats: (path: string) =>
    request<DirStatsResponse>(qs(`/stats?path=${encodeURIComponent(path)}`)),
  attrs: (path: string) =>
    request<FileAttrs>(qs(`/attrs?path=${encodeURIComponent(path)}`)),
  mkdir: (path: string) =>
    request<MkdirResponse>(qs("/mkdir"), { method: "POST", json: { path } }),
  createFile: (path: string) =>
    request<CreateFileResponse>(qs("/create"), { method: "POST", json: { path } }),
  remove: (path: string) =>
    request<DeleteResponse>(qs(`?path=${encodeURIComponent(path)}`), { method: "DELETE" }),
  move: (fromPaths: string[], destDir: string, overwrite = false) =>
    request<MoveResponse>(qs("/move"), {
      method: "POST",
      json: { from_paths: fromPaths, dest_dir: destDir, overwrite },
    }),
  rename: (path: string, newName: string) =>
    request<RenameResponse>(qs("/rename"), { method: "POST", json: { path, new_name: newName } }),
  upload: (file: File, destDir: string, overwrite = false) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("dest_dir", destDir);
    fd.append("overwrite", String(overwrite));
    return request<UploadResponse>(qs("/upload"), { method: "POST", body: fd });
  },
  /** 预解压：只读清点压缩包（ADR-0137）。 */
  scanArchive: (path: string) =>
    request<ArchiveScanResponse>("/api/files/archive/scan", { method: "POST", json: { path } }),
  /** 确认后同步解压。expectedTarget 与 scan 返回值不一致则 409 TARGET_CHANGED。 */
  extractArchive: (path: string, expectedTarget: string, deleteArchive: boolean) =>
    request<ExtractResponse>("/api/files/extract", {
      method: "POST",
      json: { path, expected_target: expectedTarget, delete_archive: deleteArchive },
    }),
};

export { ApiError };
