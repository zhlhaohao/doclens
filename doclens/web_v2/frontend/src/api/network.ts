// 关于对话框网络测速：HTTP 往返时延 + 下行 / 上行有效带宽。
// 计时包含中间件与 HTTP 传输；4 MiB 不可压缩数据避免 gzip 干扰结果。
import { ApiError } from "./client";

export const NETWORK_TEST_BYTES = 4 * 1024 * 1024;

export interface NetworkSpeedResult {
  /** 5 次空请求中的最小往返时间，排除偶发抖动 */
  latencyMs: number;
  downloadMbps: number;
  uploadMbps: number;
  transferBytes: number;
}

export type NetworkTestProgress = "latency" | "download" | "upload";

/** Web Crypto 单次最多填充 64 KiB；分块生成完整上传负载。 */
function _randomBytes(size: number): Uint8Array {
  const bytes = new Uint8Array(size);
  for (let offset = 0; offset < bytes.length; offset += 65_536) {
    crypto.getRandomValues(bytes.subarray(offset, offset + 65_536));
  }
  return bytes;
}

async function _checkResponse(response: Response, operation: string): Promise<void> {
  if (response.ok) return;
  let detail = response.statusText;
  try {
    const body = await response.json();
    detail = body.detail ?? detail;
  } catch {
    // 代理 / 网关错误页不是 JSON；保留 HTTP 状态供界面呈现。
  }
  throw new ApiError(response.status, "network_test_failed", `${operation}失败：${detail}`);
}

export async function measureNetworkSpeed(
  onProgress?: (step: NetworkTestProgress) => void,
): Promise<NetworkSpeedResult> {
  const latencySamples: number[] = [];
  onProgress?.("latency");
  for (let i = 0; i < 5; i += 1) {
    const start = performance.now();
    const response = await fetch("/api/network/ping", {
      cache: "no-store",
      signal: AbortSignal.timeout(10_000),
    });
    await _checkResponse(response, "时延测试");
    latencySamples.push(performance.now() - start);
  }

  onProgress?.("download");
  let start = performance.now();
  const downloadResponse = await fetch(`/api/network/download?bytes=${NETWORK_TEST_BYTES}`, {
    cache: "no-store",
    // 强制不协商 gzip；后端也返回不可压缩的随机数据，双保险。
    headers: { "Accept-Encoding": "identity" },
    signal: AbortSignal.timeout(30_000),
  });
  await _checkResponse(downloadResponse, "下载测试");
  const downloadBuffer = await downloadResponse.arrayBuffer();
  const downloadMs = performance.now() - start;
  if (downloadBuffer.byteLength !== NETWORK_TEST_BYTES) {
    throw new Error(`下载测试失败：收到 ${downloadBuffer.byteLength} 字节，预期 ${NETWORK_TEST_BYTES} 字节`);
  }

  onProgress?.("upload");
  start = performance.now();
  const uploadResponse = await fetch("/api/network/upload", {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: new Blob([_randomBytes(NETWORK_TEST_BYTES) as Uint8Array<ArrayBuffer>], {
      type: "application/octet-stream",
    }),
    signal: AbortSignal.timeout(30_000),
  });
  await _checkResponse(uploadResponse, "上传测试");
  const uploadMs = performance.now() - start;
  const uploadBody = await uploadResponse.json() as { received_bytes?: number };
  if (uploadBody.received_bytes !== NETWORK_TEST_BYTES) {
    throw new Error("上传测试失败：后端接收字节数不符");
  }

  const mbps = (bytes: number, ms: number) => (bytes * 8 * 1000) / (ms * 1_000_000);
  return {
    latencyMs: Math.min(...latencySamples),
    downloadMbps: mbps(NETWORK_TEST_BYTES, downloadMs),
    uploadMbps: mbps(NETWORK_TEST_BYTES, uploadMs),
    transferBytes: NETWORK_TEST_BYTES,
  };
}
