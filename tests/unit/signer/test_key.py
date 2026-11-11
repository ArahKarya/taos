"""File kunci signer: izin 600, dua format, isi tidak pernah bocor (F7-2)."""

import json
import logging
import pickle
from pathlib import Path

import pytest
from solders.keypair import Keypair

from taos.obs.logging import redact
from taos.signer.key import SignerKeyError, WalletKey, load_signer_key


def _write(path: Path, text: str, mode: int = 0o600) -> Path:
    path.write_text(text)
    path.chmod(mode)
    return path


def test_loads_base58_secret(tmp_path: Path) -> None:
    kp = Keypair()
    key = load_signer_key(_write(tmp_path / "k", str(kp) + "\n"))

    assert key.pubkey == kp.pubkey()


def test_loads_solana_keygen_json_array(tmp_path: Path) -> None:
    kp = Keypair()
    key = load_signer_key(_write(tmp_path / "k", json.dumps(list(bytes(kp)))))

    assert key.pubkey == kp.pubkey()


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660])
def test_refuses_loose_permissions(tmp_path: Path, mode: int) -> None:
    path = _write(tmp_path / "k", str(Keypair()), mode)

    with pytest.raises(SignerKeyError, match="chmod 600"):
        load_signer_key(path)


def test_refuses_symlink(tmp_path: Path) -> None:
    target = _write(tmp_path / "real", str(Keypair()))
    link = tmp_path / "k"
    link.symlink_to(target)

    with pytest.raises(SignerKeyError, match="regular file"):
        load_signer_key(link)


def test_refuses_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SignerKeyError, match="not found"):
        load_signer_key(tmp_path / "absent")


@pytest.mark.parametrize(
    "content",
    [
        "not-a-key",
        "[1, 2, 3]",
        json.dumps([300] * 64),
        json.dumps([True] * 64),
        '{"a": 1}',
        "[1, 2,",
    ],
)
def test_invalid_content_is_never_echoed(tmp_path: Path, content: str) -> None:
    path = _write(tmp_path / "k", content)

    with pytest.raises(SignerKeyError) as info:
        load_signer_key(path)

    assert "content not shown" in str(info.value)
    assert content not in str(info.value)


def test_mismatched_public_half_is_rejected(tmp_path: Path) -> None:
    secret = bytearray(bytes(Keypair()))
    secret[40] ^= 0xFF
    path = _write(tmp_path / "k", json.dumps(list(secret)))

    with pytest.raises(SignerKeyError, match="content not shown"):
        load_signer_key(path)


def test_wallet_key_never_reveals_secret(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    kp = Keypair()
    secret_b58, secret_hex = str(kp), bytes(kp).hex()
    key = load_signer_key(_write(tmp_path / "k", secret_b58))
    logging.getLogger("taos.signer").warning("loaded %s / %r", key, key)

    shown = f"{key} {key!r} {caplog.text}"
    assert secret_b58 not in shown
    assert secret_hex not in shown
    assert str(kp.pubkey()) in str(key)
    with pytest.raises(TypeError):
        pickle.dumps(key)
    with pytest.raises(AttributeError):
        key._keypair = kp  # type: ignore[misc]


def test_loaded_key_is_registered_for_redaction(tmp_path: Path) -> None:
    kp = Keypair()
    as_json = json.dumps(list(bytes(kp)))
    load_signer_key(_write(tmp_path / "k", as_json))

    assert redact(f"x {as_json} y {kp} z {bytes(kp).hex()}") == "x *** y *** z ***"


def test_wallet_key_wrapper_signs(tmp_path: Path) -> None:
    kp = Keypair()
    key = WalletKey(kp)

    assert key.sign_message(b"m") == kp.sign_message(b"m")


def test_key_file_opened_without_following_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os  # noqa: PLC0415

    flags: list[int] = []
    real_open = os.open

    def spy(path: object, flag: int, *args: object) -> int:
        flags.append(flag)
        return real_open(path, flag, *args)  # type: ignore[arg-type]

    monkeypatch.setattr("taos.signer.key.os.open", spy)
    load_signer_key(_write(tmp_path / "k", str(Keypair())))

    assert flags[0] & os.O_NOFOLLOW
    assert flags[0] & os.O_NONBLOCK


def test_fifo_key_path_refused_without_blocking(tmp_path: Path) -> None:
    import os  # noqa: PLC0415

    fifo = tmp_path / "k"
    os.mkfifo(fifo, 0o600)

    with pytest.raises(SignerKeyError, match="regular file"):
        load_signer_key(fifo)
