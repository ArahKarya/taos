import { createContext, useContext } from "react";

export interface ProfileCtx {
  /** The profile per-profile views and the status line show. */
  current: string | null;
  all: string[];
  pollS: number;
  select: (profile: string) => void;
}

export const ProfileContext = createContext<ProfileCtx>({ current: null, all: [], pollS: 15, select: () => undefined });

export function useCurrentProfile(): ProfileCtx {
  return useContext(ProfileContext);
}
