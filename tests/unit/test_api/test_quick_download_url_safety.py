"""快速下载 URL 负向测试：URL 内嵌凭据与云元数据端点必须拒绝。"""

from __future__ import annotations

import pytest

from researchdatahub.api.quick_download import _validate_user_url


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://[fe80::1]/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://100.100.100.200/latest/meta-data/",
        "https://user:password@example.com/data.nc",  # pragma: allowlist secret
        "file:///etc/passwd",
        "ftp://example.com/data.nc",
        "http:///no-host",
    ],
)
def test_unsafe_urls_are_rejected(url: str) -> None:
    with pytest.raises(ValueError, match="url"):
        _validate_user_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://data.rda.ucar.edu/d633000/example.nc",
        "http://127.0.0.1:8765/fixture.nc",
        "https://example.com/path?query=1",
    ],
)
def test_normal_urls_are_accepted(url: str) -> None:
    _validate_user_url(url)
