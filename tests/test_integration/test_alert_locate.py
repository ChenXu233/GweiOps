# tests/test_integration/test_alert_locate.py
"""告警定位:对得上才动手,对不上或对上多个都转人工。"""

from __future__ import annotations

from engine.incidents.locate import locate_signal


def _server(slug: str, name: str, hostname: str, address: str) -> dict:
    return {
        "id": f"server:{slug}",
        "kind": "server",
        "slug": slug,
        "name": name,
        "key": slug,
        "attributes": {"hostname": hostname, "addresses": [address]},
    }


def _service(slug: str, name: str) -> dict:
    return {"id": f"service:{slug}", "kind": "service", "slug": slug, "name": name, "attributes": {}}


def _resources() -> list[dict]:
    return [
        _server("web-01", "web-01", "web-01", "10.0.0.11"),
        _service("api-gateway", "api-gateway", ),
    ]


def test_server_label_resolves_to_the_machine():
    signal = {"extra": {"labels": {"instance": "web-01"}}}
    located = locate_signal(signal, _resources())
    assert located["kind"] == "server"
    assert located["ref"] == "web-01"
    assert located["matched_by"] == "instance"


def test_address_with_port_still_matches():
    signal = {"labels": {"instance": "10.0.0.11:9100"}}
    located = locate_signal(signal, _resources())
    assert located["kind"] == "server"
    assert located["ref"] == "web-01"


def test_service_label_resolves_to_the_service():
    signal = {"labels": {"service": "api-gateway"}}
    located = locate_signal(signal, _resources())
    assert located["kind"] == "service"
    assert located["ref"] == "api-gateway"


def test_unknown_label_stays_none_instead_of_guessing():
    signal = {"labels": {"instance": "db-99"}}
    located = locate_signal(signal, _resources())
    assert located["kind"] == "none"
    assert "db-99" not in located["reason"] or "没有资源" in located["reason"]


def test_two_candidates_is_ambiguous_not_a_pick():
    pool = _resources() + [_server("web-01-old", "web-01", "web-01", "10.0.0.99")]
    signal = {"labels": {"hostname": "web-01"}}
    located = locate_signal(signal, pool)
    assert located["kind"] == "ambiguous"
    assert "不猜" in located["reason"]


def test_no_labels_says_so():
    located = locate_signal({"title": "disk full"}, _resources())
    assert located["kind"] == "none"
    assert "没有标签" in located["reason"]
