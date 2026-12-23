from pathlib import Path

from port_checkout.registry import checkout, list_leases, release, which


def test_catalog_status_uses_live_lease_port(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PORT_CHECKOUT_DIR", str(tmp_path / "reg"))
    monkeypatch.setenv("PORT_CHECKOUT_RANGE", "18700-18710")
    monkeypatch.setenv("PORT_CHECKOUT_USER_UNIT_DIR", str(tmp_path / "units"))
    (tmp_path / "units").mkdir()
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        '{"apps":[{"name":"web","prefer":18700,"project":"web","start":["true"]}]}',
        encoding="utf-8",
    )
    monkeypatch.setenv("PORT_CHECKOUT_CATALOG", str(catalog))
    from port_checkout.registry import catalog_status, enroll_catalog

    enroll_catalog()
    checkout("web", prefer=18701)
    apps = {row["name"]: row for row in catalog_status()}
    assert apps["web"]["prefer"] == 18700
    assert apps["web"]["port"] == 18701
    assert apps["web"]["url"] == "http://127.0.0.1:18701"


def test_checkout_is_ordered_and_sticky(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PORT_CHECKOUT_DIR", str(tmp_path))
    monkeypatch.setenv("PORT_CHECKOUT_RANGE", "18700-18710")
    first = checkout("alpha", prefer=18700)
    second = checkout("beta")
    again = checkout("alpha")
    assert first == 18700
    assert second == 18701
    assert again == 18700
    assert which("beta") == 18701
    assert release("alpha") == 18700
    reused = checkout("gamma")
    assert reused == 18700
    names = {item["name"] for item in list_leases()}
    assert names == {"beta", "gamma"}


def test_sticky_name_keeps_port_even_if_bound(tmp_path: Path, monkeypatch):
    import socket

    monkeypatch.setenv("PORT_CHECKOUT_DIR", str(tmp_path))
    monkeypatch.setenv("PORT_CHECKOUT_RANGE", "18730-18735")
    port = checkout("sticky")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    try:
        assert checkout("sticky") == port
        other = checkout("other")
        assert other != port
    finally:
        sock.close()


def test_enroll_keeps_distinct_sticky_ports(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PORT_CHECKOUT_DIR", str(tmp_path))
    from port_checkout.registry import enroll_catalog, list_reservations

    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        '{"apps":[{"name":"a","prefer":8765,"project":"a"},{"name":"b","prefer":8765,"project":"b"}]}',
        encoding="utf-8",
    )
    monkeypatch.setenv("PORT_CHECKOUT_CATALOG", str(catalog))
    rows = enroll_catalog()
    ports = {row["name"]: row["port"] for row in rows}
    assert ports["a"] == 8765
    assert ports["b"] != 8765
    names = {item["name"] for item in list_reservations()}
    assert names == {"a", "b"}


def test_skips_bound_port(tmp_path: Path, monkeypatch):
    import socket

    monkeypatch.setenv("PORT_CHECKOUT_DIR", str(tmp_path))
    monkeypatch.setenv("PORT_CHECKOUT_RANGE", "18720-18722")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 18720))
    sock.listen(1)
    try:
        port = checkout("occupied-test", prefer=18720)
        assert port == 18721
    finally:
        sock.close()
