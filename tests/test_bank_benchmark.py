"""Small checks for the integration harness. No Docker startup or large fixtures."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from scripts import benchmark_bank as bench
from scripts import benchmark_postgres as pg
from scripts.large_csv import LOANS, PAYMENTS, TERM, BenchmarkError, write_pair

CID = "b" * 64


def test_exact_local_port():
    assert pg.local_port("127.0.0.1:49323") == 49323


@pytest.mark.parametrize(
    "value", ["0.0.0.0:5432", "127.0.0.1:0", "127.0.0.1:65536", "127.0.0.1:3\nother:123"]
)
def test_reject_unexpected_mapping(value):
    with pytest.raises(BenchmarkError):
        pg.local_port(value)


def test_reject_demo_database_before_setup():
    with pytest.raises(BenchmarkError, match="non-benchmark"):
        bench.configure(
            "warehouse", {"NAME": "warehouse_db", "HOST": pg.HOST, "USER": "warehouse_user"}
        )


def test_reject_remote_context(monkeypatch):
    calls = []
    monkeypatch.setenv("DOCKER_HOST", "unix:///local")
    monkeypatch.setenv("DOCKER_CONTEXT", "remote")

    def remote(*args):
        calls.append(args[0])
        return "ssh://elsewhere"

    monkeypatch.setattr(pg, "docker", remote)
    with pytest.raises(BenchmarkError, match="local Docker"), pg.isolated_postgres():
        pytest.fail("A remote Docker context was accepted")
    assert calls == ["context"]


@pytest.mark.parametrize("fail_setup", [False, True])
def test_private_container_cleanup(monkeypatch, fail_setup):
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    calls = []

    def fake_docker(*args, env=None):
        calls.append(args)
        if args[0] == "run":
            assert "--rm" in args and "--pull=never" in args and "127.0.0.1::5432" in args
            assert not {"--volume", "--mount", "-v"}.intersection(args)
            assert env["POSTGRES_PASSWORD"] not in " ".join(args)
            assert env["POSTGRES_DB"].startswith("bootstrap_")
            return CID
        return {
            "context": "unix:///test",
            "port": "127.0.0.1:49323",
            "exec": "Filesystem 1024-blocks Used Available Capacity Mounted\n/dev/disk 1024 25 999 2% /pg",
            "stop": CID,
        }[args[0]]

    def fake_provision(port, db, secret):
        assert port == 49323 and db.startswith("bootstrap_") and secret
        if fail_setup:
            raise RuntimeError("simulation")
        return {}, "170000"

    monkeypatch.setattr(pg, "docker", fake_docker)
    monkeypatch.setattr(pg, "provision", fake_provision)
    with pytest.raises(RuntimeError, match="simulation"), pg.isolated_postgres() as (_, _, space):
        assert space() == 999 * 1024
        raise RuntimeError("simulation")
    assert calls[-1] == ("stop", "--time", "20", CID)
    assert [c[0] for c in calls].count("stop") == 1


def test_bad_free_space_result_stops(monkeypatch):
    monkeypatch.setattr(pg, "docker", lambda *args: "")
    with pytest.raises(BenchmarkError, match="measure"):
        pg.free_bytes(CID)


def test_space_scales_from_small_databases():
    first = {
        "bytes": 10_000_000,
        "bank": {"database_bytes": 90_000_000},
        "warehouse_bytes": 60_000_000,
    }
    enough = 8 * bench.GIB
    assert bench.disk_budget(enough, enough, 230_000_000, first, 200_000_000) == 4_500_000_000
    with pytest.raises(BenchmarkError, match="Docker space"):
        bench.disk_budget(bench.GIB, enough, 230_000_000, first, 200_000_000)
    with pytest.raises(BenchmarkError, match="disk space"):
        bench.disk_budget(enough, 4_600_000_000, 230_000_000, first, 200_000_000)


def test_missing_pair_is_not_generated(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "HOME", tmp_path)
    with pytest.raises(BenchmarkError, match="benchmark_csv"):
        bench.pair_path(10_000_000)
    assert not list(tmp_path.iterdir())


def test_orphan_uses_different_loan_and_preserves_profile(tmp_path, monkeypatch):
    from adapter import bank_upload

    folder = tmp_path / "input"
    write_pair(folder, 200_000)

    def fake_upload(portfolio, *, loans, payments, expected, unit):
        assert loans.name == LOANS and payments.name == PAYMENTS and expected == "2"
        assert loans.read().splitlines()[1].split(b";")[2] == b"LOAN_000001"
        assert payments.read().splitlines()[1].startswith(b"LOAN_000002;1;")

    monkeypatch.setattr(bank_upload, "upload_pair", fake_upload)
    monkeypatch.setattr(
        bench, "sync", lambda _: SimpleNamespace(status="FAILED", errors={"ORPHAN_PAYMENT": 1})
    )
    monkeypatch.setattr(bench, "active", lambda *args: (2, {"loans": 2}))
    bench.rejection_check(None, folder, 2, 2, (2, {"loans": 2}))
    with pytest.raises(BenchmarkError, match="profile"):
        bench.rejection_check(None, folder, 2, 2, (2, {"loans": 1}))


@pytest.mark.parametrize(
    "status,changed,expected",
    [(413, False, True), (201, True, False), (422, True, False), (503, False, False)],
)
def test_direct_limit_requires_rejection_and_unchanged_snapshot(
    monkeypatch, status, changed, expected
):
    from adapter import bank_client

    first = SimpleNamespace(version=1)
    states = iter([first, SimpleNamespace(version=2) if changed else first])

    def fake_post(url, *, data, allow_redirects, **kwargs):
        assert url == "http://127.0.0.1:49101/bank/api/update" and not allow_redirects
        assert sum(map(len, data)) == len(data) > 200_001
        return nullcontext(SimpleNamespace(status_code=status))

    client = SimpleNamespace(
        latest=lambda kind: next(states), _http=SimpleNamespace(post=fake_post)
    )
    monkeypatch.setattr(bank_client, "BankClient", lambda _: nullcontext(client))
    monkeypatch.setattr(bank_client, "BANK_ORIGIN", "http://127.0.0.1:49101")
    monkeypatch.setattr(bench, "LIMIT", 200_000)
    monkeypatch.setattr(bench, "disk_budget", lambda *args: None)
    portfolio = SimpleNamespace(tenant_id="BANK001", loan_type="RETAIL")
    result = bench.direct_limit_probe(portfolio, lambda: {"raw_rows": TERM + 1}, lambda: 1, {})
    assert result["rejected"] is expected
