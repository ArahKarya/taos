"""Entry point CLI `taos`."""

import dataclasses
import json
import os
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, cast

import typer

import taos
from taos import operator
from taos.autopilot.cli import autopilot_app
from taos.backtest.cli import backtest_app
from taos.backtest.command import parse_day
from taos.browse.command import journal_app
from taos.chat import ChatOptions, run_chat
from taos.config.loader import ConfigError
from taos.config.profile import ProfileError, init_profile, profile_paths
from taos.dashboard import command as dashboard
from taos.datahub.cli import data_app
from taos.doctor import render_table, report_to_dict, run_doctor
from taos.eval.compare import (
    SignalDecision,
    SignalKey,
    compare,
    render_comparison,
    signal_decisions,
)
from taos.hardening import harden_process
from taos.pipeline import command as pipeline_command
from taos.promote import EvalOptions, promote
from taos.promote_eval import render_evaluation
from taos.report import ReportRequest, report_profile
from taos.run import RunOptions, run_profile
from taos.runtime import RuntimeConfigError
from taos.venues.base import VenueError

app = typer.Typer(
    name="taos",
    help="Trading Agent Operating System.",
    add_completion=False,
)


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"taos {taos.__version__}")
        raise typer.Exit


@app.callback(invoke_without_command=True)
def root(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Tampilkan versi lalu keluar.",
            callback=_print_version,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Trading Agent Operating System."""
    del version  # sudah ditangani callback eager `_print_version`
    # Tanpa subcommand, tampilkan bantuan dengan exit 0 (Click >= 8.2 memakai exit 2).
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


@app.command("init")
def init_command(
    profile: Annotated[str, typer.Argument(help="Nama profil, mis. binance-paper.")],
    force: Annotated[
        bool, typer.Option("--force", help="Backup profil yang ada lalu buat ulang.")
    ] = False,
) -> None:
    """Buat profil baru: config.yaml, .env (600), DB termigrasi, folder log."""
    try:
        result = init_profile(profile, force=force)
    except ProfileError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    paths = result.paths
    if result.backup is not None:
        typer.echo(f"Backup profil lama: {result.backup}")
    typer.echo(f"Profil '{paths.name}' dibuat di {paths.root}")
    typer.echo(f"  1. Isi rahasia di {paths.env} (izin tetap 600)")
    typer.echo(f"  2. Sesuaikan {paths.config}")
    typer.echo(f"  3. Jalankan: taos doctor --profile {paths.name}")


@app.command("doctor")
def doctor_command(
    profile: Annotated[str, typer.Option("--profile", "-p", help="Nama profil yang diperiksa.")],
    as_json: Annotated[bool, typer.Option("--json", help="Output JSON untuk mesin.")] = False,
    live: Annotated[
        bool, typer.Option("--live", help="Juga cek venue live: jaringan, jam, kunci, izin, stop.")
    ] = False,
) -> None:
    """Periksa profil (offline; --live juga menghubungi venue). Exit 1 jika ada yang gagal."""
    report = run_doctor(profile, live=live)
    if as_json:
        typer.echo(json.dumps(report_to_dict(report), ensure_ascii=False, indent=2))
    else:
        typer.echo(render_table(report))
    raise typer.Exit(0 if report.ok else 1)


@app.command("run")
def run_command(
    profile: Annotated[str, typer.Option("--profile", "-p", help="Nama profil.")],
) -> None:
    """Jalankan strategi aktif (paper, shadow, live_micro; foreground, Ctrl-C/SIGTERM berhenti)."""
    if os.environ.get("INVOCATION_ID"):  # review L7: daemon systemd = tanpa core dump/ptrace
        harden_process()
    raise typer.Exit(run_profile(RunOptions(profile=profile), write=typer.echo))


app.add_typer(backtest_app, name="backtest")
app.add_typer(journal_app, name="journal")
app.add_typer(autopilot_app, name="autopilot")  # A1 (B66)
app.add_typer(data_app, name="data")  # Data Hub


@app.command("report")
def report_command(  # noqa: PLR0913, PLR0917 - opsi CLI (typer)
    profile: Annotated[str, typer.Option("--profile", "-p", help="Nama profil.")],
    strategy: Annotated[
        str | None, typer.Option("--strategy", help="Hanya strategi ini (semua versinya).")
    ] = None,
    since: Annotated[
        str | None, typer.Option("--since", help="Mulai periode, YYYY-MM-DD (UTC).")
    ] = None,
    baselines: Annotated[
        bool, typer.Option("--baselines/--no-baselines", help="Hitung baseline (data pasar).")
    ] = True,
    as_json: Annotated[bool, typer.Option("--json", help="Keluaran JSON.")] = False,
    compare_with: Annotated[
        str | None, typer.Option("--compare", help="Bandingkan sinyal/keputusan dengan profil ini.")
    ] = None,
) -> None:
    """Metrik evaluasi dari journal: return, drawdown, Sharpe, biaya LLM, baseline."""
    try:
        start = parse_day(since) if since else None
    except ValueError as exc:
        typer.echo(f"Error: --since: {exc}")
        raise typer.Exit(1) from None
    if compare_with is not None:
        raise typer.Exit(_compare_profiles(profile, compare_with, start))
    request = ReportRequest(profile=profile, strategy=strategy, since=start, baselines=baselines)
    raise typer.Exit(report_profile(request, write=typer.echo, as_json=as_json))


def _compare_profiles(a: str, b: str, since: datetime | None) -> int:
    """Shadow vs paper (F3-2): sinyal per candle dan keputusan Risk Engine kedua profil."""
    start = since or datetime.now(UTC) - timedelta(days=7)
    decisions: list[dict[SignalKey, SignalDecision]] = []
    try:
        for name in (a, b):
            path = profile_paths(name).trades_db
            if not path.exists():
                raise ProfileError(f"profile {name!r} has no trading journal")
            conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
            try:
                decisions.append(signal_decisions(conn, since=start))
            finally:
                conn.close()
    except (ProfileError, sqlite3.Error) as exc:
        typer.echo(f"Error: {exc}")
        return 1
    for line in render_comparison(compare(decisions[0], decisions[1]), a, b):
        typer.echo(line)
    return 0


@app.command("chat")
def chat_command(
    profile: Annotated[str, typer.Option("--profile", "-p", help="Nama profil.")],
    resume: Annotated[
        str | None, typer.Option("--resume", help="Lanjutkan sesi dengan ID ini.")
    ] = None,
    toolsets: Annotated[
        str | None,
        typer.Option("--toolsets", help="Toolset aktif, dipisah koma (default: agent.toolsets)."),
    ] = None,
    provider_script: Annotated[
        Path | None,
        typer.Option("--provider-script", hidden=True, help="Respons model berskrip (test)."),
    ] = None,
) -> None:
    """Sesi chat interaktif dengan agent (in-process)."""
    selected = tuple(t.strip() for t in toolsets.split(",") if t.strip()) if toolsets else None
    options = ChatOptions(
        profile=profile, resume=resume, toolsets=selected, provider_script=provider_script
    )
    raise typer.Exit(run_chat(options, write=typer.echo))


ProfileOption = Annotated[str, typer.Option("--profile", "-p", help="Nama profil.")]
VenueOption = Annotated[
    str | None, typer.Option("--venue", help="Hanya venue ini (default: semua venue).")
]
YesOption = Annotated[bool, typer.Option("--yes", help="Konfirmasi kedua (wajib).")]


def _operator_call(action: Callable[[], object]) -> object:
    try:
        return action()
    except (
        ProfileError, ConfigError, FileNotFoundError, RuntimeConfigError, ValueError,
        operator.PanicNotExecutedError,
    ) as exc:  # fmt: skip
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None


@app.command("kill")
def kill_command(profile: ProfileOption, venue: VenueOption = None) -> None:
    """Kill switch: tolak order baru dan batalkan order penambah posisi; stop tetap aktif."""
    outcome = _operator_call(lambda: operator.kill(profile, venue))
    assert isinstance(outcome, operator.KillOutcome)  # noqa: S101
    typer.echo(f"Kill switch ON ({venue or 'global'}). Stops stay active. Undo: taos resume --yes")
    if outcome.via_daemon:
        typer.echo(f"Enforced by the daemon now: {outcome.cancelled} order(s) cancelled.")
    elif outcome.unconfirmed:
        typer.echo(f"WARNING: {outcome.unconfirmed}.")
    _echo_dex_notice(profile)  # posisi DEX tetap terbuka; swap mati = tutup manual (M5)


@app.command("panic")
def panic_command(
    profile: ProfileOption, venue: VenueOption = None, yes: YesOption = False
) -> None:
    """Panic: batalkan semua order dan tutup semua posisi dengan market order."""
    if not yes:
        typer.echo("Refusing: panic closes ALL positions at market. Re-run with --yes.", err=True)
        raise typer.Exit(1)
    outcome = _operator_call(lambda: operator.panic(profile, venue))
    assert isinstance(outcome, operator.PanicOutcome)  # noqa: S101
    if outcome.via_daemon:
        typer.echo(
            f"Panic ON. Enforced by the daemon: {outcome.cancelled} orders cancelled, "
            f"{outcome.closed} positions closed, {outcome.remaining_positions} still open."
        )
    elif outcome.delegated_to_pid is not None and outcome.unconfirmed:
        typer.echo(f"Panic ON (recorded). WARNING: {outcome.unconfirmed}. Check: taos status")
    elif outcome.delegated_to_pid is not None:
        typer.echo(f"Panic ON. 'taos run' (pid {outcome.delegated_to_pid}) enforces it within 1s.")
    else:
        typer.echo(
            f"Panic ON. Executed directly: {outcome.cancelled} orders cancelled, "
            f"{outcome.closed} positions closed."
        )
        if outcome.remaining_positions:
            typer.echo(
                f"WARNING: {outcome.remaining_positions} position(s) still open; their stops were "
                "kept. Panic stays on and is retried by 'taos run'.",
                err=True,
            )
    # Semua cabang (review #130 M5): posisi tersisa, atau daemon yang hasilnya belum terlihat.
    if outcome.remaining_positions or outcome.delegated_to_pid is not None:
        _echo_dex_notice(profile)
    if not outcome.via_daemon and outcome.delegated_to_pid is None and outcome.remaining_positions:
        raise typer.Exit(1)


@app.command("baseline")
def baseline_command(
    profile: ProfileOption,
    accept: Annotated[
        bool, typer.Option("--accept", help="Terima saldo sekarang sebagai baseline baru.")
    ] = False,
    yes: YesOption = False,
) -> None:
    """Saldo milik operator di akun live (B22): tampilkan, atau terima setelah deposit/penarikan."""
    if accept and not yes:
        typer.echo(
            "Refusing: --accept rewrites the operator baseline. Re-run with --yes.", err=True
        )
        raise typer.Exit(1)
    proposal = _operator_call(lambda: operator.baseline(profile, accept=accept))
    assert isinstance(proposal, operator.BaselineProposal)  # noqa: S101
    typer.echo(f"Operator baseline on {proposal.venue} (TAOS never trades these):")
    for asset in sorted(set(proposal.current) | set(proposal.proposed)):
        old = proposal.current.get(asset)
        new = proposal.proposed.get(asset)
        if old != new or asset in proposal.relevant:
            typer.echo(f"  {asset}: {_fmt_qty(old)} -> {_fmt_qty(new)}")
    typer.echo("Accepted." if proposal.applied else "Not changed. Apply with: --accept --yes")


def _fmt_qty(value: Decimal | None) -> str:
    return "-" if value is None else format(value.normalize(), "f")


@app.command("resume")
def resume_command(
    profile: ProfileOption, venue: VenueOption = None, yes: YesOption = False
) -> None:
    """Matikan kill switch/panic (hanya operator)."""
    if not yes:
        typer.echo("Refusing: resume re-enables trading. Re-run with --yes.", err=True)
        raise typer.Exit(1)
    _operator_call(lambda: operator.resume(profile, venue))
    state = _operator_call(lambda: operator.status(profile))
    assert isinstance(state, operator.Status)  # noqa: S101
    remaining = ", ".join(f"{v}={m}" for v, m in state.venue_modes.items())
    typer.echo(f"Kill switch OFF ({venue or 'global and all venues'}).")
    if state.global_mode or remaining:
        typer.echo(f"Still active: {state.global_mode or ''} {remaining}".strip())


@app.command("status")
def status_command(
    profile: ProfileOption, as_json: Annotated[bool, typer.Option("--json")] = False
) -> None:
    """Status kill switch, posisi, dan order terbuka."""
    result = _operator_call(lambda: operator.status(profile))
    assert isinstance(result, operator.Status)  # noqa: S101
    if as_json:
        typer.echo(json.dumps(dataclasses.asdict(result), indent=2))
        return
    kill = (
        result.global_mode or ", ".join(f"{v}={m}" for v, m in result.venue_modes.items()) or "off"
    )
    runner = f"pid {result.running_pid}" if result.running_pid else "not running"
    if result.via_daemon:
        runner += " (via daemon)"
    typer.echo(f"kill switch: {kill} | taos run: {runner} | open orders: {result.open_orders}")
    _echo_transport(result.daemon)
    for position in result.positions:
        typer.echo(
            "  {venue} {symbol} qty={qty} entry={avg_entry} stop={stop} ({stop_mode})".format(
                **position
            )
        )
    for venue, outcome in result.reconciliation.items():
        _echo_reconciliation(profile, venue, outcome)
    _echo_unbooked_fees(profile)


def _echo_transport(daemon: dict[str, object] | None) -> None:
    """Jalur data pasar aktif (B51); hanya diketahui proses `taos run` lewat daemon."""
    feeds = daemon.get("marketdata") if daemon else None
    if isinstance(feeds, dict):
        shown = cast("dict[str, object]", feeds)
        typer.echo(f"market data: agent={shown.get('agent')} guardian={shown.get('guardian')}")


def _echo_unbooked_fees(profile: str) -> None:
    """Fee swap Solana FAILED yang belum dibukukan OMS (B56; dibaca dari journal, tanpa RPC)."""
    from taos.dex_ops import unbooked_fee_lines  # noqa: PLC0415

    try:
        lines = unbooked_fee_lines(profile)
    except (ConfigError, ProfileError, OSError) as exc:
        typer.echo(f"unbooked swap fees unavailable: {exc}")
        return
    for line in lines:
        typer.echo(line)


@app.command("memory")
def memory_command(
    profile: ProfileOption,
    action: Annotated[
        list[str] | None, typer.Argument(help="accept|reject <id>, forget <text>")
    ] = None,
) -> None:
    """Memori agent: lihat catatan dan profil, putuskan usulan profil dari agent."""
    from taos.gateway.memory_command import memory_command as run  # noqa: PLC0415

    try:
        paths = profile_paths(profile)
    except ProfileError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    if not paths.state_db.exists():
        typer.echo(f"Error: profile '{profile}' has no state.db yet", err=True)
        raise typer.Exit(1)
    typer.echo(run(paths.state_db, list(action or [])))


@app.command("jobs")
def jobs_command(
    profile: ProfileOption, limit: Annotated[int, typer.Option(min=1, max=500)] = 20
) -> None:
    """Jadwal job, run terakhir, dan jumlah slot ganda dari ledger scheduler."""
    from taos.scheduler.report import jobs_report, render_jobs  # noqa: PLC0415

    try:
        report = jobs_report(profile_paths(profile), limit=limit)
    except (ProfileError, FileNotFoundError, RuntimeError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    for line in render_jobs(report):
        typer.echo(line)


def _echo_dex_notice(profile: str) -> None:
    """Venue Solana live dengan swap mati: panic tidak bisa menjual posisi DEX (F7-3)."""
    from taos.config.loader import load_config  # noqa: PLC0415
    from taos.live_solana import swaps_disabled_notice  # noqa: PLC0415

    try:
        notice = swaps_disabled_notice(load_config(profile_paths(profile).config))
    except (ConfigError, ProfileError):
        return
    if notice is not None:
        typer.echo(f"WARNING: {notice}", err=True)


def _echo_reconciliation(profile: str, venue: str, outcome: dict[str, object]) -> None:
    state = outcome["status"]
    typer.echo(f"reconciliation {venue}: {state} at {outcome['at']}")
    diffs = outcome.get("diffs")
    rows: list[object] = list(diffs) if isinstance(diffs, list) else []  # pyright: ignore[reportUnknownArgumentType]
    for row in rows:
        if isinstance(row, dict):
            fields = cast(dict[str, object], row)
            typer.echo("  " + " ".join(f"{k}={v}" for k, v in sorted(fields.items())))
    if state not in {"ok", "dust_only"}:
        typer.echo(
            "  opening orders are blocked until this is resolved (R5). After a deposit or"
            f" withdrawal outside TAOS run: taos baseline --profile {profile} --accept --yes"
        )


@app.command("signer")
def signer_command(
    profile: Annotated[str, typer.Option("--profile", "-p", help="Nama profil.")],
) -> None:
    """Jalankan signer Solana terpisah (kunci di signer/solana.key, izin 600; Ctrl-C berhenti)."""
    # Impor di sini: proses agent yang memuat CLI tidak ikut memuat modul signer.
    from taos.signer.app import run_signer  # noqa: PLC0415

    raise typer.Exit(run_signer(profile, write=typer.echo))


@app.command("signer-selftest")
def signer_selftest_command(
    profile: Annotated[str, typer.Option("--profile", "-p", help="Nama profil.")],
    lamports: Annotated[
        int, typer.Option("--lamports", help="Jumlah transfer ke diri sendiri (lamport).")
    ] = 1000,
) -> None:
    """Uji signer -> kirim -> konfirmasi di devnet: transfer SOL ke wallet sendiri (B45)."""
    from taos.live_solana import selftest_profile  # noqa: PLC0415 - httpx/solders hanya di sini
    from taos.venues.solana_selftest import SelftestRefusedError  # noqa: PLC0415

    try:
        report = selftest_profile(profile, lamports=lamports)
    except (SelftestRefusedError, ConfigError, ProfileError, VenueError) as exc:
        typer.echo(f"selftest not run: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"cluster {report.cluster}, wallet {report.wallet}, {report.lamports} lamports")
    typer.echo(f"outcome: {report.outcome} {report.signature or ''} {report.detail}".rstrip())
    raise typer.Exit(0 if report.ok else 1)


dex_app = typer.Typer(help="Swap venue Solana live: lihat dan selesaikan swap yang macet.")
app.add_typer(dex_app, name="dex")


@dex_app.command("swaps")
def dex_swaps_command(profile: ProfileOption) -> None:
    """Daftar swap terbaru (pending memblokir swap baru sampai pasti)."""
    from taos.dex_ops import DexOpsError, list_swaps  # noqa: PLC0415

    try:
        rows = list_swaps(profile)
    except (DexOpsError, ConfigError, ProfileError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    for row in rows:
        flag = " [SUSPECT at finalized]" if row.finality == "suspect" else ""
        typer.echo(f"{row.created_at:%Y-%m-%d %H:%M:%S} {row.client_order_id} {row.order.side}"
                   f" {row.order.qty} {row.order.symbol} {row.status}{flag}"
                   f" {row.signature or '-'} {row.reason}".rstrip())  # fmt: skip
    burned = [f"{fee.amount} {fee.asset}" for r in rows if (fee := r.failed_fee) is not None]
    if burned:
        typer.echo(
            "network fees burned by failed swaps (booked in journal PnL by `taos run`,"
            " B56): " + ", ".join(burned)
        )
    _echo_token_account_check(profile)


def _echo_token_account_check(profile: str) -> None:
    """Saldo token di luar ATA wallet: diperingatkan, tidak pernah dihitung diam-diam."""
    from taos.dex_ops import token_account_check  # noqa: PLC0415
    from taos.signer.client import SignerUnavailableError  # noqa: PLC0415

    try:
        warnings = token_account_check(profile)
    except (SignerUnavailableError, VenueError, RuntimeConfigError) as exc:
        typer.echo(f"token account check skipped: {exc}")
        return
    for warning in warnings:
        typer.echo(f"warning: {warning}")


@dex_app.command("resolve")
def dex_resolve_command(  # noqa: PLR0913, PLR0917 - satu argumen per opsi CLI
    client_order_id: Annotated[str, typer.Argument(help="client_order_id swap yang pending.")],
    profile: ProfileOption,
    as_: Annotated[str, typer.Option("--as", help="failed atau confirmed.")],
    signature: Annotated[str | None, typer.Option("--signature")] = None,
    filled_qty: Annotated[str | None, typer.Option("--filled-qty")] = None,
    price: Annotated[str | None, typer.Option("--price")] = None,
    yes: YesOption = False,
) -> None:
    """Selesaikan swap macet setelah cek ulang on-chain (`taos run` harus berhenti)."""
    from taos.dex_ops import DexOpsError, resolve_swap  # noqa: PLC0415

    try:
        if as_ not in {"failed", "confirmed"}:
            raise DexOpsError("--as must be failed or confirmed")
        note = resolve_swap(
            profile, client_order_id, as_="failed" if as_ == "failed" else "confirmed", yes=yes,
            signature=signature, filled_qty=_decimal_option(filled_qty),
            price=_decimal_option(price),
        )  # fmt: skip
    except (DexOpsError, ConfigError, ProfileError, VenueError, RuntimeConfigError) as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"{client_order_id} resolved as {as_}: {note}")


@dex_app.command("waive-fee")
def dex_waive_fee_command(
    signature: Annotated[str, typer.Argument(help="signature swap FAILED yang fee-nya tertunda.")],
    profile: ProfileOption,
    reason: Annotated[str, typer.Option("--reason", help="alasan (dicatat di jejak audit).")],
) -> None:
    """Bukukan 0 untuk fee tertunda yang meta-nya tak terbaca (operator; taos run berhenti)."""
    import getpass  # noqa: PLC0415

    from taos.dex_ops import DexOpsError, waive_fee  # noqa: PLC0415

    try:
        user = getpass.getuser()
    except (KeyError, OSError):
        user = "unknown"
    try:
        outcome = waive_fee(profile, signature, reason=reason, actor=f"operator:cli:{user}")
    except (DexOpsError, ConfigError, ProfileError) as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"{signature}: {outcome} (fee booked as 0; audit recorded)")


def _decimal_option(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        raise typer.BadParameter(f"not a number: {value}") from None


skill_app = typer.Typer(help="Kelola strategi (skill).")
app.add_typer(skill_app, name="skill")


@skill_app.command("activate")
def skill_activate_command(
    name: Annotated[str, typer.Argument(help="Nama folder skill.")],
    profile: ProfileOption,
    yes: YesOption = False,
) -> None:
    """Tinjau lalu aktifkan strategi (wajib untuk strategi buatan agent, FR-SKL-03)."""
    from taos.config.loader import load_config  # noqa: PLC0415
    from taos.skills.activation import activate, preview  # noqa: PLC0415
    from taos.skills.drafts import DraftError  # noqa: PLC0415

    try:
        paths = profile_paths(profile)
        config = load_config(paths.config)
        shown = preview(paths, config, name)
    except (ProfileError, ConfigError, DraftError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(shown.content)
    typer.echo(f"sha256: {shown.sha256}")
    for note in shown.notes:
        typer.echo(f"• {note}")
    if shown.problems:
        for problem in shown.problems:
            typer.echo(f"✗ {problem}")
        raise typer.Exit(1)
    if not yes and not typer.confirm("Activate exactly this version?"):
        raise typer.Exit(1)
    try:
        digest = activate(paths, config, name, shown.sha256)
    except DraftError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Activated {name} (reviewed sha256 {digest[:12]}). Restart taos run to load it.")


@app.command("dashboard")
def dashboard_command(  # noqa: PLR0913, PLR0917 - opsi CLI (typer)
    profile: Annotated[
        list[str] | None, typer.Option("--profile", "-p", help="Profil ditampilkan (bisa diulang).")
    ] = None,
    all_profiles: Annotated[bool, typer.Option("--all", help="Semua profil di TAOS_HOME.")] = False,
    bind: Annotated[
        str | None,
        typer.Option("--bind", help="Alamat IP bind (default dari config, 127.0.0.1)."),
    ] = None,
    port: Annotated[int | None, typer.Option("--port", min=1, max=65535, help="Port HTTP.")] = None,
    refresh: Annotated[int, typer.Option("--refresh", min=5, help="Auto-refresh, detik.")] = 15,
    allow_wildcard: Annotated[
        bool, typer.Option("--allow-wildcard", help="Izinkan --bind 0.0.0.0 / ::.")
    ] = False,
) -> None:
    """Dashboard web hanya-baca (token wajib di <profil>/dashboard.token, izin 600)."""
    options = dashboard.DashboardOptions(
        profiles=tuple(profile or ()), all_profiles=all_profiles, bind=bind, port=port,
        refresh_s=refresh, allow_wildcard=allow_wildcard,
    )  # fmt: skip
    try:
        plan = dashboard.prepare(options)
    except dashboard.DashboardError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    if not plan.loopback:
        typer.echo(
            f"WARNING: listening on {plan.host}, not loopback. Use this only on a Tailscale address"
            " or a trusted network; prefer an SSH tunnel.",
            err=True,
        )
    for line in plan.banner():
        typer.echo(line)
    try:
        dashboard.serve(plan)
    except OSError as exc:
        typer.echo(f"Error: cannot listen on {plan.host}:{plan.port}: {exc}", err=True)
        raise typer.Exit(1) from None


@app.command("dashboard-check-access")
def dashboard_check_access_command(profile: ProfileOption) -> None:
    """U3 (B60): uji NYATA hak user ini (`sudo -u taos-dash taos dashboard-check-access`)."""
    from taos.privsep import probe  # noqa: PLC0415

    try:
        paths = profile_paths(profile)
    except ProfileError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    if not paths.root.is_dir():
        # `sudo -u taos-dash` membuang TAOS_HOME (env_reset): tanpa ini semua baris FAIL dan
        # terlihat seperti pemisahan hak yang rusak, padahal profilnya saja tidak ditemukan.
        typer.echo(
            f"Error: profile {profile!r} not found at {paths.root}; set TAOS_HOME"
            f" (e.g. sudo -u taos-dash TAOS_HOME=/var/lib/taos taos dashboard-check-access ...)",
            err=True,
        )
        raise typer.Exit(1)
    findings = probe(paths)
    for finding in findings:
        typer.echo(f"{'ok  ' if finding.ok else 'FAIL'} {finding.name}: {finding.detail}")
    raise typer.Exit(0 if all(f.ok for f in findings) else 1)


@app.command("config-recover")
def config_recover_command(profile: ProfileOption) -> None:
    """U4a (B61): ExecStartPre pertama. Kembalikan backup bila perubahan web tidak bisa start.

    Selalu exit 0 (kecuali profil tidak valid): start tetap dicoba dengan berkas hasilnya."""
    from taos.settings.guard import recover_and_record  # noqa: PLC0415

    try:
        paths = profile_paths(profile)
    except ProfileError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    found = recover_and_record(paths)
    if found is None:
        typer.echo("settings: nothing to recover")
        return
    if not found.rolled_back:
        typer.echo(f"settings NOT rolled back ({found.reason}): {found.skipped}")
        return
    typer.echo(f"settings rolled back ({found.reason}); restored {', '.join(found.restored)}")


board_app = typer.Typer(help="Papan pipeline multi-agent (F8): analisis dan usulan, bukan order.")
app.add_typer(board_app, name="board")
RunIdArgument = Annotated[str, typer.Argument(help="ID run, mis. p-1a2b3c4d.")]


@board_app.command("list")
def board_list_command(
    profile: ProfileOption, limit: Annotated[int, typer.Option(min=1, max=200)] = 10
) -> None:
    """Run pipeline terbaru dan pemutus sirkuit yang terbuka."""
    raise typer.Exit(pipeline_command.board_list(profile, limit, typer.echo))


@board_app.command("show")
def board_show_command(run_id: RunIdArgument, profile: ProfileOption) -> None:
    """Tugas satu run: status, percobaan, dependensi, hasil (usulan sintesis)."""
    raise typer.Exit(pipeline_command.board_show(profile, run_id, typer.echo))


@board_app.command("cancel")
def board_cancel_command(run_id: RunIdArgument, profile: ProfileOption) -> None:
    """Batalkan tugas yang belum selesai di run ini (idempoten)."""
    raise typer.Exit(pipeline_command.board_cancel(profile, run_id, typer.echo))


@board_app.command("run")
def board_run_command(
    pipeline: Annotated[str, typer.Argument(help="Nama template di <profil>/pipelines/.")],
    profile: ProfileOption,
    inline: Annotated[
        bool,
        typer.Option(
            "--inline",
            help="Kerjakan di foreground tanpa daemon (profil paper; ditolak bila daemon jalan).",
        ),
    ] = False,
) -> None:
    """Antrikan satu run pipeline; dikerjakan daemon `taos run` (atau langsung dengan --inline)."""
    raise typer.Exit(pipeline_command.board_run(profile, pipeline, typer.echo, inline=inline))


profile_app = typer.Typer(help="Kelola mode profil (paper -> shadow -> live_micro).")
app.add_typer(profile_app, name="profile")


@profile_app.command("promote")
def promote_command(
    profile: Annotated[str, typer.Option("--profile", "-p", help="Profil yang dinaikkan.")],
    paper: Annotated[
        str | None, typer.Option("--paper", help="Profil paper pembanding (untuk shadow).")
    ] = None,
    yes: YesOption = False,
    script_profile: Annotated[
        str | None,
        typer.Option("--script-profile", help="Profil yang menjalankan versi script berdampingan."),
    ] = None,
    baselines: Annotated[
        bool,
        typer.Option("--baselines/--no-baselines", help="Baseline buy & hold dan backtest."),
    ] = True,
) -> None:
    """Syarat naik mode (PRD 9) dan evaluasi per strategi (FR-EVAL-04); --yes menerapkan."""
    options = EvalOptions(script_profile=script_profile, baselines=baselines)
    try:
        result = promote(profile, paper_profile=paper, yes=yes, options=options)
    except (ProfileError, ConfigError, sqlite3.Error, ValueError) as exc:
        typer.echo(f"Error: {exc}")
        raise typer.Exit(1) from None
    typer.echo(f"Profile {profile}: {result.current} -> {result.target or '(none)'}")
    for criterion in result.criteria:
        typer.echo(f"  {'✓' if criterion.ok else '✗'} {criterion.name}: {criterion.detail}")
    if result.comparison is not None:
        for line in render_comparison(result.comparison, profile, paper or "paper")[2:]:
            typer.echo(line)
    if result.evaluation is not None:
        for line in render_evaluation(result.evaluation):
            typer.echo(line)
    typer.echo(result.guidance)
    if result.applied:
        typer.echo(f"Applied: {profile} is now in mode {result.target}. Restart taos run.")
    raise typer.Exit(0 if result.ready or result.target is None else 1)


def main() -> None:
    app()
