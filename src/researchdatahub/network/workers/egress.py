"""Worker 出网策略：拒绝把下载请求指向本机/内网/云元数据地址。

Worker 的 ``origin_uri`` 来自调用方（协调进程或远程客户端），不能假设它一定指向
公网数据源。没有这一层时，任何能提交任务的人都能让 worker 访问
``127.0.0.1`` / ``169.254.169.254`` / 内网服务，并通过 ``GET /v1/files`` 取回响应体。

地址判定与 DNS 解析统一由 :mod:`researchdatahub.core.net` 提供；本模块只保留
Worker 的策略差异：默认要求 https，且禁止私网/回环目标。
"""

from __future__ import annotations

from researchdatahub.core.net import NetworkTargetDenied, validate_network_target

__all__ = ["EgressDenied", "validate_egress_url"]


class EgressDenied(ValueError):
    """目标地址不被 worker 的出网策略允许。"""


def validate_egress_url(url: str, *, allow_private: bool = False) -> None:
    """校验 URL 的 scheme、userinfo 与解析后的地址；不允许时抛 :class:`EgressDenied`。"""
    try:
        validate_network_target(
            url,
            allow_private=allow_private,
            require_https=not allow_private,
            label="origin_uri",
        )
    except NetworkTargetDenied as exc:
        raise EgressDenied(str(exc)) from exc
