"""关于对话框的浏览器 ↔ 后端网络测速端点。"""
import os

from fastapi import APIRouter, Query, Request, Response

from doclens.web_v2.api.errors import CortexAPIError

router = APIRouter()

DEFAULT_TRANSFER_BYTES = 4 * 1024 * 1024
MAX_TRANSFER_BYTES = 16 * 1024 * 1024
_NO_STORE = {"Cache-Control": "no-store"}


@router.get("/network/ping", status_code=204)
async def network_ping() -> Response:
    """空响应用于测量 HTTP 往返时延，不读取索引或其他运行状态。"""
    return Response(status_code=204, headers=_NO_STORE)


@router.get("/network/download")
async def network_download(
    bytes: int = Query(DEFAULT_TRANSFER_BYTES, ge=1, le=MAX_TRANSFER_BYTES),
) -> Response:
    """返回不可压缩的随机字节，避免 gzip 让带宽结果虚高。"""
    return Response(
        content=os.urandom(bytes),
        media_type="application/octet-stream",
        headers=_NO_STORE,
    )


@router.post("/network/upload")
async def network_upload(request: Request) -> dict[str, int]:
    """流式丢弃上传内容，避免为测速在服务端保留一份大缓冲。"""
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > MAX_TRANSFER_BYTES:
        raise CortexAPIError(413, "PAYLOAD_TOO_LARGE", "测速数据不得超过 16 MiB")

    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > MAX_TRANSFER_BYTES:
            raise CortexAPIError(413, "PAYLOAD_TOO_LARGE", "测速数据不得超过 16 MiB")
    return {"received_bytes": received}
