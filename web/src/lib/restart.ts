/**
 * Following a daemon restart (U4a §3.5), pure: the UI polls `GET settings` and decides from
 * each answer whether the daemon has stopped, is back on a NEW start (its `started_at` changed),
 * and whether the brick guard rolled the config back meanwhile (`recovery.at` changed).
 */
import type { Settings } from "../api/typesU4";

export interface RestartWatch {
  /** Client time the restart was accepted. */
  since: number;
  /** `running.started_at` before the restart: "back" means a different start. */
  prevStarted: string | null;
  /** `result.config_hash` of the restart answer (the config the daemon validated). */
  expectedHash: string | null;
  prevRecoveryAt: string | null;
}

export type RestartPhase =
  | { s: "waiting"; elapsedS: number; slow: boolean }
  | { s: "down"; elapsedS: number; slow: boolean }
  | { s: "back"; elapsedS: number; runningHash: string | null; rolledBack: boolean };

export const RESTART_SLOW_S = 90;

/** The daemon answers again from a different start than before the restart. */
export function isBack(watch: RestartWatch, settings: Pick<Settings, "running"> | undefined, pollFailed: boolean): boolean {
  const run = settings?.running;
  return !pollFailed && run !== undefined && run.daemon === "up" && run.started_at !== watch.prevStarted;
}

export function restartPhase(watch: RestartWatch, settings: Pick<Settings, "running" | "recovery"> | undefined, pollFailed: boolean, now: number): RestartPhase {
  const elapsedS = Math.max(0, Math.round((now - watch.since) / 1000));
  const slow = elapsedS >= RESTART_SLOW_S;
  const run = settings?.running;
  if (pollFailed || !run || run.daemon !== "up") return { s: "down", elapsedS, slow };
  if (run.started_at === watch.prevStarted) return { s: "waiting", elapsedS, slow };
  const recoveryAt = settings.recovery?.at ?? null;
  const rolledBack = recoveryAt !== null && recoveryAt !== watch.prevRecoveryAt;
  return { s: "back", elapsedS, runningHash: run.config_hash, rolledBack };
}
