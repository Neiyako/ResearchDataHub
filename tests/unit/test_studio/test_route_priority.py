"""路线优先级（规格 §6 / 测试 F）：NCAR > GEE > CDS，但资格优先于来源。"""

from __future__ import annotations

from collections.abc import Sequence

from researchdatahub.studio.assemble import select_route
from researchdatahub.studio.models import RoutePolicyKind, RouteProposal


def _route(
    route_id: str,
    source_id: str,
    *,
    qualification: str = "QUALIFIED",
    capability: str = "PASS",
    transport: str = "https",
    selected: bool = False,
) -> RouteProposal:
    return RouteProposal(
        route_id=route_id,
        source_id=source_id,
        dataset_id="era5-pressure-levels",
        transport=transport,
        adapter=transport,
        qualification=qualification,
        capability_status=capability,
        reason="fixture",
        selected=selected,
    )


def _selected(
    routes: Sequence[RouteProposal], policy: RoutePolicyKind = RoutePolicyKind.BULK_FIRST
) -> RouteProposal:
    result = select_route(routes, policy=policy)
    chosen = [item for item in result if item.selected]
    assert len(chosen) == 1
    return chosen[0]


def test_ncar_wins_when_all_qualified() -> None:
    chosen = _selected(
        [
            _route("cds-era5", "cds", transport="cds_api"),
            _route("gee-era5", "gee"),
            _route("ncar-era5", "ncar"),
        ]
    )
    assert chosen.source_id == "ncar"


def test_gee_wins_when_ncar_is_unqualified() -> None:
    chosen = _selected(
        [
            _route("ncar-era5", "ncar", qualification="UNVERIFIED"),
            _route("gee-era5", "gee"),
            _route("cds-era5", "cds", transport="cds_api"),
        ]
    )
    assert chosen.source_id == "gee"


def test_cds_wins_only_when_it_is_the_qualified_one() -> None:
    chosen = _selected(
        [
            _route("ncar-era5", "ncar", qualification="UNSUPPORTED"),
            _route("gee-era5", "gee", capability="FAILED"),
            _route("cds-era5", "cds", transport="cds_api"),
        ]
    )
    assert chosen.source_id == "cds"


def test_unqualified_ncar_never_beats_qualified_cds() -> None:
    """来源优先级不能覆盖"科学语义不匹配"——不合格就是不能选。"""
    chosen = _selected(
        [
            _route("ncar-era5", "ncar", qualification="UNVERIFIED"),
            _route("cds-era5", "cds", transport="cds_api"),
        ]
    )
    assert chosen.source_id == "cds"


def test_qualification_beats_capability_beats_source() -> None:
    chosen = _selected(
        [
            _route("ncar-era5", "ncar", capability="UNKNOWN"),
            _route("cds-era5", "cds", transport="cds_api"),
        ]
    )
    assert chosen.source_id == "cds"


def test_cds_restricted_policy_still_excludes_cds() -> None:
    result = select_route(
        [
            _route("ncar-era5", "ncar", qualification="UNVERIFIED"),
            _route("cds-era5", "cds", transport="cds_api"),
        ],
        policy=RoutePolicyKind.CDS_RESTRICTED,
    )
    chosen = [item for item in result if item.selected]
    assert len(chosen) == 1
    assert chosen[0].source_id == "ncar"


def test_gee_export_is_not_http_download() -> None:
    """GEE 只有 export 能力时，不能靠"来源优先级"把它当成 HTTP 文件路线。"""
    chosen = _selected(
        [
            _route("ncar-era5", "ncar", qualification="UNVERIFIED"),
            _route("gee-era5", "gee", capability="UNSUPPORTED", transport="export"),
            _route("cds-era5", "cds", transport="cds_api"),
        ]
    )
    assert chosen.source_id == "cds"


def test_not_implemented_transport_never_beats_unknown() -> None:
    """Globus/Zarr 未实现时，不能因为 bulk-first 压过可探测的 HTTPS。"""
    chosen = _selected(
        [
            _route(
                "ncar-globus",
                "ncar",
                qualification="discovered",
                capability="NOT_IMPLEMENTED",
                transport="globus",
            ),
            _route(
                "ncar-https",
                "ncar",
                qualification="discovered",
                capability="UNKNOWN",
                transport="https",
            ),
        ]
    )
    assert chosen.route_id == "ncar-https"
