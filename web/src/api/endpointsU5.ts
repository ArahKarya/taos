/** U5 reads and actions: mode promotion (docs/specs/U5-ui-api.md). */
import type { PageArgs } from "./endpoints";
import { get, getPage } from "./client";
import { postAction, type ActionArgs } from "./endpointsU3";
import type { Promotion, PromotionEvent } from "./typesU5";

const p = (profile: string) => `/profiles/${encodeURIComponent(profile)}`;

export interface PromotionQuery {
  paper?: string;
  script?: string;
  baselines?: boolean;
}

export const apiU5 = {
  promotion: (profile: string, q: PromotionQuery = {}) =>
    get<Promotion>(`${p(profile)}/promotion`, { paper: q.paper, script: q.script, baselines: q.baselines ? "true" : undefined }),
  history: (profile: string, a: PageArgs = {}) => getPage<PromotionEvent>(`${p(profile)}/promotion/history`, { ...a }),
  promote: (profile: string, target: string, opt: { paper?: string; script?: string }, x: ActionArgs) =>
    postAction(profile, "promote", x, Object.fromEntries(Object.entries({ target, paper_profile: opt.paper, script_profile: opt.script }).filter(([, v]) => v))),
  commit: (profile: string, stageId: string, x: ActionArgs) => postAction(profile, "promote-commit", x, { stage_id: stageId }),
  cancel: (profile: string, stageId: string, x: ActionArgs) => postAction(profile, "promote-cancel", x, { stage_id: stageId }),
  demote: (profile: string, target: string, x: ActionArgs) => postAction(profile, "demote", x, { target }),
};
