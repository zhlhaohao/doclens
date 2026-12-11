# -*- coding: utf-8 -*-
"""LLM 调用失败的「是否值得退避重试」统一判定（2026-11-18）。

**为什么抽到这里**：判定口径此前散落两处且都漏：

1. 主代理 ``planify/streaming/runner.py::is_retryable_llm_error``——认
   SDK 原生 ``RateLimitError``/``APIConnectionError``/``APITimeoutError``
   与 5xx；但**不认 SSE 流中的 error 事件**（HTTP 状态 200，异常体带
   上游业务码，见 :mod:`planify.core.llm.upstream_errors`）→ 主代理
   一次都不重试，整轮报废。
2. 子代理 ``planify/subagent/runner.py::_chat_with_retry``——只看
   ``getattr(e, "retryable", False)``，**planify 归一异常之外的 SDK 原生
   异常一律判为不可重试**（2026-11-18 12:39 实测：bigmodel 429 被记为
   ``retryable=False``，4 次子代理派发全部瞬间失败）。

本模块是唯一判定点：主代理与子代理都从这里取，避免两处口径漂移。
"""
from __future__ import annotations

import logging

from .upstream_errors import is_retryable_upstream_error

logger = logging.getLogger(__name__)

#: SDK 原生异常类名白名单（瞬时类：限流 / 连接失败 / 超时）
RETRYABLE_EXCEPTION_NAMES = frozenset(
    {"RateLimitError", "APIConnectionError", "APITimeoutError"}
)


def is_retryable_llm_error(e: BaseException) -> bool:
    """LLM 调用是否值得退避重试（瞬时 429/网络抖动/上游瞬时故障）。

    两类来源都认：planify 归一异常（``LLMRateLimitError``/``LLMNetworkError``
    的 ``retryable=True``）与 SDK 原生异常（anthropic/openai SDK 经
    provider.astream 直穿的 RateLimitError / APIConnectionError / 5xx
    APIStatusError）。认证/上下文超限/4xx 参数错误一律不可重试。

    **额度耗尽必须先判**（2026-12-11 真机）：GLM 的 5 小时 / 每周使用上限
    也以 ``429 + error.type=rate_limit_error`` 下发（业务码 1308），SDK 类名
    白名单 ``RateLimitError`` 会立即短路成「可重试」，永远走不到下面的
    provider 业务码判定——退避 3/6/12 秒共 4 次全部 429，额度窗口要等
    1.5 小时后才重置，重试纯属空转，用户看到的是「模型服务暂时不可用」
    而实际是套餐额度用完。所以额度判定前移到白名单之前。
    """
    # 额度耗尽（套餐窗口上限 / 余额不足）：窗口重置前重试无用。
    # 放在 SDK 类名白名单之前——RateLimitError 既可能是真限流也可能是额度耗尽。
    if is_quota_exhausted_llm_error(e):
        return False
    # planify 归一异常
    if bool(getattr(e, "retryable", False)):
        return True
    # SDK 原生异常类名
    if type(e).__name__ in RETRYABLE_EXCEPTION_NAMES:
        return True
    # SDK 5xx 服务端错误（overloaded / internal）：status_code 属性判别
    status = getattr(e, "status_code", None)
    if isinstance(status, int) and 500 <= status < 600:
        return True
    # 上游业务码 / SSE 流中 error 事件（HTTP 200 也能带业务码）
    # provider 分表（2026-11-18）：GLM 1000=鉴权失败（不可重试）vs
    # MiniMax 1000=未知错误（可重试）——必须按 provider 隔离查表。
    # provider 来源：provider 层在抛出点贴的 _planify_provider 标记。
    try:
        from .provider_context import provider_of
        from .upstream_errors import is_retryable_upstream_error

        if is_retryable_upstream_error(e, provider=provider_of(e)):
            return True
    except Exception:  # noqa: BLE001 — 分类器自身异常不得阻断判定
        logger.debug("上游错误分类失败，按不可重试处理", exc_info=True)
    return False


#: 「未识别错误」最后机会重试的次数上限（含首次调用）。事故形态见
#: :func:`is_unclassified_llm_error` 的 docstring。
UNCLASSIFIED_ERROR_MAX_ATTEMPTS = 2


def is_unclassified_llm_error(e: BaseException) -> bool:
    """错误是否属「未识别上游错误」——值得给一次最后机会重试。

    事故形态（``.doclens/logs/debug_20261207.log:2322``，2026-12-07
    11:19:45）：GLM ``/anthropic`` 端点在循环 #4 首次调用、尚未出任何
    token 时返回::

        HTTP 400 {"type":"api_error","code":"400",
                  "message":"[400][API 调用参数有误，请检查文档。]"}

    该错误四类判据全部未命中：``api_error`` 不在不可重试 type 表、
    不是额度耗尽 type、业务码 ``400`` 不在 GLM 任何码表（GLM 参数错误
    是 1210，它却回了 400）、HTTP 400 也不在状态码元组里——
    :func:`is_retryable_upstream_error` 掉到末尾默认 ``False``，主代理
    一次都不重试，整轮直接报废。事后用库里的真实消息体 + 等价体量 +
    缓存命中路径原样重放 4 次全部 200，近 12 天日志里同类 400 仅此
    1 次——典型上游瞬时拒绝，却被归进了「重试无用」。

    判定口径：**是上游 HTTP 错误**（``status_code`` 为整数）、**不属于
    瞬时错误**、且**未显式命中任何已知不可重试清单**。

    「未命中已知清单」必须用 :func:`is_known_non_retryable_error` 显式
    判，而不能读 :func:`is_retryable_upstream_error` 的返回值——后者
    对「命中清单」与「四类全漏」都返回 ``False``，布尔值上无法区分。

    安全边界：只认 ``status_code`` 属性为整数的异常（SDK 原生
    ``APIStatusError`` 及同形），本地异常（解析失败、工具超时等）
    ``status_code`` 为 None，一律不算——它们重试无用且不属于上游抖动。
    """
    from .provider_context import provider_of
    from .upstream_errors import (
        is_known_non_retryable_error,
        is_retryable_upstream_error,
    )

    status = getattr(e, "status_code", None)
    if not isinstance(status, int):
        return False
    try:
        provider = provider_of(e)
        if is_retryable_upstream_error(e, provider=provider):
            return False
        if is_known_non_retryable_error(e, provider=provider):
            return False
    except Exception:  # noqa: BLE001 — 分类器自身异常不得阻断判定
        logger.debug("未识别错误分类失败，按不给最后机会处理", exc_info=True)
        return False
    return True


def is_quota_exhausted_llm_error(e: BaseException) -> bool:
    """LLM 调用失败是否属「额度耗尽」（套餐窗口上限 / 余额不足，ADR-0061）。

    额度耗尽不重试、也不是配置错误——是兜底切换的触发信号之一。
    分类器自身异常按「不是」处理（宁可不切换，不可误切换）。
    """
    try:
        from .provider_context import provider_of
        from .upstream_errors import is_quota_exhausted_error

        return is_quota_exhausted_error(e, provider=provider_of(e))
    except Exception:  # noqa: BLE001
        logger.debug("额度耗尽分类失败，按非额度错误处理", exc_info=True)
        return False


def user_facing_llm_error(e: BaseException) -> str:
    """异常 → 用户可见文案（上游瞬时故障脱敏，其余原样）。"""
    try:
        from .provider_context import provider_of
        from .upstream_errors import friendly_upstream_error

        friendly = friendly_upstream_error(e, provider=provider_of(e))
        if friendly:
            return friendly
    except Exception:  # noqa: BLE001 — 脱敏失败不得影响错误收场
        logger.debug("上游错误脱敏失败，回退原文", exc_info=True)
    return str(e)
