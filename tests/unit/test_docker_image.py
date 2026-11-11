"""Image Docker (NFR-07, B55) divalidasi statis: Docker tidak harus terpasang di mesin CI/Pi."""

import re
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "Dockerfile"
DOCKERIGNORE = ROOT / ".dockerignore"
COMPOSE = ROOT / "deploy" / "docker-compose.example.yml"
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSW|PRIVATE|MNEMONIC|SEED", re.IGNORECASE)


def _instructions() -> list[tuple[str, str]]:
    """(INSTRUKSI, argumen) per baris logis: komentar dibuang, lanjutan `\\` digabung."""
    logical: list[str] = []
    pending = ""
    for raw in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        logical.append(pending + line)
        pending = ""
    assert not pending, "dangling line continuation"
    return [(row.split(None, 1)[0].upper(), row.split(None, 1)[1]) for row in logical]


def _args(name: str) -> list[str]:
    return [arg for instr, arg in _instructions() if instr == name]


def _assigned_names(arg: str) -> list[str]:
    return re.findall(r"(?:^|\s)([A-Za-z_][A-Za-z0-9_]*)=", " " + arg)


def test_every_copied_source_exists_in_the_build_context() -> None:
    ignored = set(DOCKERIGNORE.read_text(encoding="utf-8").split())
    sources: list[str] = []
    for arg in _args("COPY"):
        if arg.startswith("--from="):
            continue  # dari stage atau image lain, bukan konteks build
        *srcs, _dest = arg.split()
        sources += srcs
    assert sources
    for src in sources:
        assert (ROOT / src).exists(), f"COPY source missing: {src}"
        assert src not in ignored, f"COPY source excluded by .dockerignore: {src}"


def test_no_secret_looking_arg_or_env() -> None:
    names = [n for arg in _args("ENV") for n in _assigned_names(arg)]
    names += [arg.split("=", 1)[0] for arg in _args("ARG")]
    assert names
    assert [n for n in names if SECRET_NAME.search(n)] == []
    assert not any(".env" in arg for arg in _args("COPY"))


def test_runs_taos_as_non_root_with_a_volume_and_healthcheck() -> None:
    instructions = _instructions()
    users = _args("USER")
    assert users
    assert users[-1].split(":")[0] not in {"root", "0"}
    last_user = max(i for i, (name, _) in enumerate(instructions) if name == "USER")
    last_cmd = max(i for i, (name, _) in enumerate(instructions) if name == "CMD")
    assert last_user < last_cmd
    assert "taos run --profile" in _args("CMD")[-1]
    assert "$TAOS_PROFILE" in _args("CMD")[-1]
    assert any("TAOS_HOME=/var/lib/taos" in arg for arg in _args("ENV"))
    assert _args("VOLUME") == ['["/var/lib/taos"]']
    assert "taos doctor" in _args("HEALTHCHECK")[-1]


def test_reproducible_install_from_the_lockfile() -> None:
    syncs = [arg for arg in _args("RUN") if "uv sync" in arg]
    assert syncs
    for arg in syncs:
        assert "--frozen" in arg
        assert "--no-dev" in arg


def test_base_images_are_pinned_and_match_requires_python() -> None:
    images = [arg.split("=", 1)[1] for arg in _args("ARG") if arg.startswith("PYTHON_IMAGE=")]
    images += [arg.split("=", 1)[1].split()[0] for arg in _args("COPY") if "--from=" in arg]
    images = [i for i in images if ":" in i]  # stage lokal (`--from=build`) tanpa tag
    assert len(images) == 2
    for image in images:
        tag = image.rsplit(":", 1)[1]
        assert tag != "latest"
        assert re.match(r"\d+\.\d+\.\d+", tag), image
    project = cast("dict[str, Any]", tomllib.loads((ROOT / "pyproject.toml").read_text()))
    minimum = re.search(r">=\s*(\d+\.\d+)", project["project"]["requires-python"])
    assert minimum is not None
    python_tag = images[0].rsplit(":", 1)[1]
    assert python_tag.startswith(minimum.group(1) + ".")


@pytest.mark.parametrize(
    "pattern", [".git", "tests", ".venv", "profiles", "*.db", ".env", "*.env", "*.key"]
)
def test_dockerignore_keeps_secrets_and_state_out(pattern: str) -> None:
    assert pattern in DOCKERIGNORE.read_text(encoding="utf-8").split()


def _services() -> dict[str, dict[str, Any]]:
    loaded = cast("dict[str, Any]", yaml.safe_load(COMPOSE.read_text(encoding="utf-8")))
    return cast("dict[str, dict[str, Any]]", loaded["services"])


def test_compose_runs_three_services_as_separate_users_read_only() -> None:
    services = _services()
    assert set(services) == {"run", "dashboard", "signer"}
    uids = {name: str(svc["user"]).split(":")[0] for name, svc in services.items()}
    assert len(set(uids.values())) == 3
    assert "0" not in uids.values()
    for name, service in services.items():
        assert service["read_only"] is True, name
        assert "env_file" not in service, name
        env = cast("dict[str, str]", service.get("environment") or {})
        assert [k for k in env if SECRET_NAME.search(k)] == [], name


def test_compose_dashboard_is_loopback_only_and_signer_is_opt_in() -> None:
    services = _services()
    assert all(port.startswith("127.0.0.1:") for port in services["dashboard"]["ports"])
    assert services["signer"]["profiles"] == ["signer"]
    signer_volumes = services["signer"]["volumes"]
    assert not any(str(v).startswith("taos-home:") for v in signer_volumes)
    assert not any("signer" in str(v) for v in services["dashboard"]["volumes"])
