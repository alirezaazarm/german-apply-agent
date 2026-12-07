"""Google Drive MCP server supporting Docs, PDFs, images, and general files."""

from __future__ import annotations

import io
import os
import re
from pathlib import Path
from typing import Any

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload, MediaInMemoryUpload
from mcp.server.fastmcp import FastMCP

DEFAULT_SA_PATH = "/root/AGY/gsheets-sa.json"
DEFAULT_DOWNLOAD_DIR = "/root/AGY/drive_downloads"

GOOGLE_DOC_MIME = "application/vnd.google-apps.document"
GOOGLE_SHEET_MIME = "application/vnd.google-apps.spreadsheet"
GOOGLE_SLIDE_MIME = "application/vnd.google-apps.presentation"
GOOGLE_FOLDER_MIME = "application/vnd.google-apps.folder"

EXPORT_DEFAULTS: dict[str, tuple[str, str]] = {
    GOOGLE_DOC_MIME: ("text/markdown", ".md"),
    GOOGLE_SHEET_MIME: ("text/csv", ".csv"),
    GOOGLE_SLIDE_MIME: ("text/plain", ".txt"),
}

DOC_FORMAT_MIME: dict[str, tuple[str, str]] = {
    "markdown": ("text/markdown", ".md"),
    "md": ("text/markdown", ".md"),
    "text": ("text/plain", ".txt"),
    "txt": ("text/plain", ".txt"),
    "html": ("text/html", ".html"),
    "pdf": ("application/pdf", ".pdf"),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".docx",
    ),
}

MIME_EXTENSION_MAP: dict[str, str] = {
    "text/markdown": ".md",
    "text/plain": ".txt",
    "text/html": ".html",
    "text/csv": ".csv",
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "image/png": ".png",
    "image/jpeg": ".jpg",
}

mcp = FastMCP("google-drive")


def _get_service():
    sa_path = os.environ.get("SERVICE_ACCOUNT_PATH", DEFAULT_SA_PATH)
    readonly = os.environ.get("DRIVE_READONLY", "false").lower() == "true"
    scopes = [
        "https://www.googleapis.com/auth/drive.readonly"
        if readonly
        else "https://www.googleapis.com/auth/drive"
    ]
    creds = service_account.Credentials.from_service_account_file(sa_path, scopes=scopes)
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _default_folder_id(folder_id: str | None) -> str | None:
    if folder_id:
        return folder_id
    env_folder = os.environ.get("DRIVE_FOLDER_ID", "").strip()
    return env_folder or None


def _escape_query(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _build_mime_clause(mime_type: str | None) -> str | None:
    if not mime_type:
        return None
    escaped = _escape_query(mime_type)
    if mime_type.endswith("/"):
        return f"mimeType contains '{escaped}'"
    return f"mimeType = '{escaped}'"


def _safe_filename(name: str) -> str:
    base = os.path.basename(name.strip()) or "downloaded_file"
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base)


def _format_file_entry(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item.get("id"),
        "name": item.get("name"),
        "mimeType": item.get("mimeType"),
        "size": item.get("size"),
        "modifiedTime": item.get("modifiedTime"),
        "parents": item.get("parents", []),
        "webViewLink": item.get("webViewLink"),
    }


def _download_bytes(request) -> bytes:
    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    return buf.getvalue()


@mcp.tool()
def list_files(
    folder_id: str | None = None,
    mime_type: str | None = None,
    page_size: int = 50,
) -> dict[str, Any]:
    """List files and folders inside a Google Drive folder.

    Args:
        folder_id: Google Drive folder ID. Defaults to DRIVE_FOLDER_ID if set.
        mime_type: Optional exact MIME type (e.g. 'application/pdf') or prefix
            ending with '/' (e.g. 'image/').
        page_size: Maximum number of items to return (1-200).
    """
    svc = _get_service()
    target_folder = _default_folder_id(folder_id)
    clauses = ["trashed = false"]
    if target_folder:
        clauses.append(f"'{_escape_query(target_folder)}' in parents")
    mime_clause = _build_mime_clause(mime_type)
    if mime_clause:
        clauses.append(mime_clause)

    clamped_size = max(1, min(page_size, 200))
    resp = (
        svc.files()
        .list(
            q=" and ".join(clauses),
            pageSize=clamped_size,
            fields="files(id, name, mimeType, size, modifiedTime, parents, webViewLink)",
            orderBy="folder,name",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        .execute()
    )
    files = [_format_file_entry(f) for f in resp.get("files", [])]
    return {"folder_id": target_folder, "count": len(files), "files": files}


@mcp.tool()
def search_files(
    query: str,
    folder_id: str | None = None,
    mime_type: str | None = None,
    max_results: int = 25,
) -> dict[str, Any]:
    """Search Google Drive files by name or content.

    Args:
        query: Text to search in file name or indexed content.
        folder_id: Optional folder ID to restrict search to direct children.
        mime_type: Optional exact MIME type or prefix ending with '/'.
        max_results: Maximum number of results (1-100).
    """
    svc = _get_service()
    escaped_q = _escape_query(query)
    clauses = [
        "trashed = false",
        f"(name contains '{escaped_q}' or fullText contains '{escaped_q}')",
    ]
    if folder_id:
        clauses.append(f"'{_escape_query(folder_id)}' in parents")
    mime_clause = _build_mime_clause(mime_type)
    if mime_clause:
        clauses.append(mime_clause)

    clamped_size = max(1, min(max_results, 100))
    resp = (
        svc.files()
        .list(
            q=" and ".join(clauses),
            pageSize=clamped_size,
            fields="files(id, name, mimeType, size, modifiedTime, parents, webViewLink)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        .execute()
    )
    files = [_format_file_entry(f) for f in resp.get("files", [])]
    return {"query": query, "count": len(files), "files": files}


@mcp.tool()
def get_file_metadata(file_id: str) -> dict[str, Any]:
    """Get detailed metadata for a Google Drive file or folder."""
    svc = _get_service()
    return (
        svc.files()
        .get(
            fileId=file_id,
            fields=(
                "id, name, mimeType, size, createdTime, modifiedTime, "
                "parents, webViewLink, owners(displayName,emailAddress)"
            ),
            supportsAllDrives=True,
        )
        .execute()
    )


@mcp.tool()
def read_document(
    file_id: str,
    format: str = "markdown",
    max_chars: int = 100000,
) -> dict[str, Any]:
    """Read text content from a Google Doc, Slide, Sheet, or plain-text file.

    For PDFs, images, and binary files, use download_file and inspect locally.

    Args:
        file_id: Google Drive file ID.
        format: Export format for Google Docs: 'markdown', 'text', or 'html'.
        max_chars: Maximum characters to return.
    """
    svc = _get_service()
    meta = (
        svc.files()
        .get(fileId=file_id, fields="id, name, mimeType, size", supportsAllDrives=True)
        .execute()
    )
    mime_type = meta.get("mimeType", "")
    name = meta.get("name", file_id)

    if mime_type == GOOGLE_DOC_MIME:
        export_mime, _ = DOC_FORMAT_MIME.get(format.lower(), ("text/markdown", ".md"))
        if export_mime not in ("text/markdown", "text/plain", "text/html"):
            export_mime = "text/markdown"
        try:
            raw = _download_bytes(svc.files().export_media(fileId=file_id, mimeType=export_mime))
        except HttpError:
            # Fallback to text/plain if markdown export is unsupported for this doc
            export_mime = "text/plain"
            raw = _download_bytes(svc.files().export_media(fileId=file_id, mimeType=export_mime))
        text = raw.decode("utf-8", errors="replace")
    elif mime_type == GOOGLE_SLIDE_MIME:
        export_mime = "text/plain"
        text = _download_bytes(
            svc.files().export_media(fileId=file_id, mimeType=export_mime)
        ).decode("utf-8", errors="replace")
    elif mime_type == GOOGLE_SHEET_MIME:
        export_mime = "text/csv"
        text = _download_bytes(
            svc.files().export_media(fileId=file_id, mimeType=export_mime)
        ).decode("utf-8", errors="replace")
    elif mime_type.startswith("text/") or mime_type in (
        "application/json",
        "application/xml",
        "application/javascript",
    ):
        export_mime = mime_type
        text = _download_bytes(
            svc.files().get_media(fileId=file_id, supportsAllDrives=True)
        ).decode("utf-8", errors="replace")
    else:
        return {
            "id": file_id,
            "name": name,
            "mimeType": mime_type,
            "error": (
                "Binary or non-text file (such as PDF or image). "
                "Use download_file to save it locally, then read it with read_file."
            ),
        }

    truncated = len(text) > max_chars
    return {
        "id": file_id,
        "name": name,
        "mimeType": mime_type,
        "exportedAs": export_mime,
        "truncated": truncated,
        "content": text[:max_chars],
    }


@mcp.tool()
def download_file(
    file_id: str,
    destination_path: str | None = None,
    export_mime_type: str | None = None,
) -> dict[str, Any]:
    """Download any Drive file (PDF, image, DOCX, etc.) or export a Google Workspace file.

    Args:
        file_id: Google Drive file ID.
        destination_path: Optional local file path. Defaults to DOWNLOAD_DIR/<name>.
        export_mime_type: Optional MIME type when exporting Google Docs/Sheets/Slides
            (e.g. 'application/pdf' or 'text/markdown').
    """
    svc = _get_service()
    meta = (
        svc.files()
        .get(fileId=file_id, fields="id, name, mimeType, size", supportsAllDrives=True)
        .execute()
    )
    mime_type = meta.get("mimeType", "")
    name = _safe_filename(meta.get("name", file_id))

    if mime_type == GOOGLE_FOLDER_MIME:
        return {"id": file_id, "name": name, "error": "Cannot download a folder."}

    is_google_app = mime_type.startswith("application/vnd.google-apps.")
    if is_google_app:
        if export_mime_type:
            target_mime = export_mime_type
            ext = MIME_EXTENSION_MAP.get(target_mime, "")
        else:
            target_mime, ext = EXPORT_DEFAULTS.get(mime_type, ("application/pdf", ".pdf"))
        raw = _download_bytes(svc.files().export_media(fileId=file_id, mimeType=target_mime))
        if ext and not name.lower().endswith(ext):
            name = f"{name}{ext}"
        actual_mime = target_mime
    else:
        raw = _download_bytes(svc.files().get_media(fileId=file_id, supportsAllDrives=True))
        actual_mime = mime_type

    if destination_path:
        out_path = Path(destination_path)
    else:
        download_dir = Path(os.environ.get("DOWNLOAD_DIR", DEFAULT_DOWNLOAD_DIR))
        out_path = download_dir / name

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(raw)
    return {
        "id": file_id,
        "name": meta.get("name"),
        "mimeType": actual_mime,
        "local_path": str(out_path.resolve()),
        "bytes_written": len(raw),
    }


@mcp.tool()
def upload_file(
    local_path: str,
    folder_id: str | None = None,
    name: str | None = None,
    convert_to_google_doc: bool = False,
) -> dict[str, Any]:
    """Upload a local file (PDF, image, text, DOCX, etc.) to Google Drive.

    Args:
        local_path: Path to the local file to upload.
        folder_id: Target Drive folder ID. Defaults to DRIVE_FOLDER_ID if set.
        name: Optional filename in Drive. Defaults to the local filename.
        convert_to_google_doc: If true, converts the uploaded file to a Google Doc.
    """
    src = Path(local_path)
    if not src.is_file():
        return {"error": f"Local file not found: {local_path}"}

    svc = _get_service()
    target_folder = _default_folder_id(folder_id)
    metadata: dict[str, Any] = {"name": name or src.name}
    if target_folder:
        metadata["parents"] = [target_folder]
    if convert_to_google_doc:
        metadata["mimeType"] = GOOGLE_DOC_MIME

    media = MediaFileUpload(str(src), resumable=True)
    created = (
        svc.files()
        .create(
            body=metadata,
            media_body=media,
            fields="id, name, mimeType, size, parents, webViewLink",
            supportsAllDrives=True,
        )
        .execute()
    )
    return _format_file_entry(created)


@mcp.tool()
def create_google_doc(
    title: str,
    content: str,
    content_format: str = "markdown",
    folder_id: str | None = None,
) -> dict[str, Any]:
    """Create a new Google Doc from Markdown, HTML, or plain text.

    Args:
        title: Document title.
        content: Document body text.
        content_format: 'markdown', 'html', or 'plain'.
        folder_id: Target Drive folder ID. Defaults to DRIVE_FOLDER_ID if set.
    """
    svc = _get_service()
    target_folder = _default_folder_id(folder_id)
    fmt_map = {
        "markdown": "text/markdown",
        "md": "text/markdown",
        "html": "text/html",
        "plain": "text/plain",
        "text": "text/plain",
    }
    source_mime = fmt_map.get(content_format.lower(), "text/plain")
    metadata: dict[str, Any] = {"name": title, "mimeType": GOOGLE_DOC_MIME}
    if target_folder:
        metadata["parents"] = [target_folder]

    media = MediaInMemoryUpload(content.encode("utf-8"), mimetype=source_mime, resumable=False)
    created = (
        svc.files()
        .create(
            body=metadata,
            media_body=media,
            fields="id, name, mimeType, parents, webViewLink",
            supportsAllDrives=True,
        )
        .execute()
    )
    return _format_file_entry(created)


@mcp.tool()
def create_folder(name: str, parent_folder_id: str | None = None) -> dict[str, Any]:
    """Create a new folder in Google Drive."""
    svc = _get_service()
    target_parent = _default_folder_id(parent_folder_id)
    metadata: dict[str, Any] = {"name": name, "mimeType": GOOGLE_FOLDER_MIME}
    if target_parent:
        metadata["parents"] = [target_parent]

    created = (
        svc.files()
        .create(
            body=metadata,
            fields="id, name, mimeType, parents, webViewLink",
            supportsAllDrives=True,
        )
        .execute()
    )
    return _format_file_entry(created)


if __name__ == "__main__":
    mcp.run(transport="stdio")
