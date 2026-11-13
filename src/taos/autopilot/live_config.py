"""Blok `autopilot` yang berlaku di siklus (review A1, LOW): config daemon beku sejak start, tetapi
operator yang MEMPERKETAT lewat setelan web / config.yaml harus berlaku di siklus berikutnya.

Nilai berkas hanya dipakai bila lebih ketat; pelonggaran tetap butuh restart (dan jalur tunda
U4a). Berkas tak terbaca = config yang berjalan (penulis setelan sudah menjaga berkas valid).
"""

from taos.config.autopilot_schema import AutopilotConfig


def tighter(running: AutopilotConfig, found: AutopilotConfig | None) -> AutopilotConfig:
    if found is None:
        return running
    return AutopilotConfig(
        enabled=running.enabled and found.enabled,
        interval_minutes=max(running.interval_minutes, found.interval_minutes),
        max_active=min(running.max_active, found.max_active),
        max_actions_per_day=min(running.max_actions_per_day, found.max_actions_per_day),
        max_backtests_per_day=min(running.max_backtests_per_day, found.max_backtests_per_day),
        cooldown_hours=max(running.cooldown_hours, found.cooldown_hours),
        stop_on_daily_loss_pct=min(running.stop_on_daily_loss_pct, found.stop_on_daily_loss_pct),
        stop_on_drawdown_pct=min(running.stop_on_drawdown_pct, found.stop_on_drawdown_pct),
        dev_mode=running.dev_mode and found.dev_mode,
    )
