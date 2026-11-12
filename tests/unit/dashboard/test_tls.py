"""TLS opsional dashboard (B58): validasi start fail-closed, peringatan, muat ulang."""

import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from taos.dashboard.tls import TlsError, TlsFiles, TlsProvider, check
from tests.unit.dashboard.certs import write_cert

NOW = datetime.now(UTC)


def test_valid_pair_builds_a_tls12_plus_context(tmp_path: Path) -> None:
    cert, key = write_cert(tmp_path)

    found = check(TlsFiles(cert, key), now=NOW, allowed_hosts=("pi.tail1234.ts.net",))

    assert found.context.minimum_version.name in {"TLSv1_2", "TLSv1_3"}
    assert found.names == ("pi.tail1234.ts.net",)
    assert found.warnings == ()


def test_expired_certificate_is_refused(tmp_path: Path) -> None:
    cert, key = write_cert(tmp_path, valid_from=NOW - timedelta(days=90), valid_days=30)

    with pytest.raises(TlsError, match="expired"):
        check(TlsFiles(cert, key), now=NOW)


def test_not_yet_valid_certificate_is_refused(tmp_path: Path) -> None:
    cert, key = write_cert(tmp_path, valid_from=NOW + timedelta(days=2))

    with pytest.raises(TlsError, match="not valid yet"):
        check(TlsFiles(cert, key), now=NOW)


@pytest.mark.parametrize("mode", [0o640, 0o644, 0o604])
def test_key_readable_by_others_is_refused(tmp_path: Path, mode: int) -> None:
    cert, key = write_cert(tmp_path, key_mode=mode)

    with pytest.raises(TlsError, match="chmod 600"):
        check(TlsFiles(cert, key), now=NOW)


def test_key_0400_is_accepted(tmp_path: Path) -> None:
    cert, key = write_cert(tmp_path, key_mode=0o400)

    assert check(TlsFiles(cert, key), now=NOW).names


def test_mismatched_key_is_refused_without_key_material(tmp_path: Path) -> None:
    cert, _key = write_cert(tmp_path, prefix="a")
    _cert, other_key = write_cert(tmp_path, prefix="b")

    with pytest.raises(TlsError, match="do not match") as caught:
        check(TlsFiles(cert, other_key), now=NOW)
    assert "PRIVATE KEY" not in str(caught.value)


def test_symlink_and_missing_files_are_refused(tmp_path: Path) -> None:
    cert, key = write_cert(tmp_path)
    link = tmp_path / "link.key"
    link.symlink_to(key)

    with pytest.raises(TlsError, match="symlink"):
        check(TlsFiles(cert, link), now=NOW)
    with pytest.raises(TlsError, match="does not exist"):
        check(TlsFiles(tmp_path / "nope.crt", key), now=NOW)
    with pytest.raises(TlsError, match="not a regular file"):
        check(TlsFiles(tmp_path, key), now=NOW)


def test_garbage_certificate_is_refused(tmp_path: Path) -> None:
    _cert, key = write_cert(tmp_path)
    bad = tmp_path / "bad.crt"
    bad.write_text("not a cert", encoding="utf-8")

    with pytest.raises(TlsError, match="PEM"):
        check(TlsFiles(bad, key), now=NOW)


def test_warnings_for_near_expiry_and_uncovered_names(tmp_path: Path) -> None:
    cert, key = write_cert(tmp_path, valid_from=NOW - timedelta(days=80), valid_days=90)

    found = check(TlsFiles(cert, key), now=NOW, allowed_hosts=("other.example",))

    assert any("expires" in w for w in found.warnings)
    assert any("do not cover" in w for w in found.warnings)


def test_wildcard_name_covers_one_label(tmp_path: Path) -> None:
    cert, key = write_cert(tmp_path, name="*.tail1234.ts.net")

    covered = check(TlsFiles(cert, key), now=NOW, allowed_hosts=("pi.tail1234.ts.net",))
    deeper = check(TlsFiles(cert, key), now=NOW, allowed_hosts=("a.pi.tail1234.ts.net",))

    assert covered.warnings == ()
    assert deeper.warnings != ()


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _touch_later(path: Path) -> None:
    stamp = path.stat().st_mtime + 5
    os.utime(path, (stamp, stamp))


def test_reload_on_change_at_most_once_a_minute(tmp_path: Path) -> None:
    cert, key = write_cert(tmp_path)
    clock = _Clock()
    provider = TlsProvider(TlsFiles(cert, key), clock=clock)
    first = provider.start().context
    assert provider() is first

    write_cert(tmp_path)  # sertifikat baru, nama berkas sama (mis. certbot renew)
    _touch_later(cert)
    _touch_later(key)
    clock.now += 30
    assert provider() is first  # belum semenit: belum dicek
    clock.now += 31
    renewed = provider()

    assert renewed is not first


def test_broken_new_files_keep_the_old_context(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cert, key = write_cert(tmp_path)
    clock = _Clock()
    provider = TlsProvider(TlsFiles(cert, key), clock=clock)
    first = provider.start().context

    cert.write_text("half written", encoding="utf-8")
    _touch_later(cert)
    clock.now += 61
    with caplog.at_level(logging.ERROR, logger="taos.dashboard"):
        kept = provider()

    assert kept is first
    assert "TLS reload failed" in caplog.text
    health = provider.health()
    assert health["last_reload_error"] is not None
    assert "PEM" in str(health["last_reload_error"])
    assert isinstance(health["days_left"], int)
