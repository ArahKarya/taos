import { Link } from "react-router";
import { usePromotion } from "../../api/queriesU5";
import type { Mode } from "../../api/types";
import { fmt } from "../../i18n";
import { reasonText, u5 } from "../../i18n/u5";
import { ModeBadge } from "../../ui/ModeBadge";
import { Pane } from "../../ui/Pane";
import { QueryView } from "../../ui/States";
import { Tag } from "../../ui/Tag";

/** Small pane on Sistem: config vs running mode, next step, ready or not, link to the screen. */
export function PromotionSummary({ profile }: { profile: string }) {
  const q = usePromotion(profile);
  const href = `/sistem/${encodeURIComponent(profile)}/promosi`;
  return (
    <Pane title={u5.system.pane} id="promotion" aside={<Link to={href} className="text-pri">{u5.system.open}</Link>}>
      <QueryView query={q} lines={2}>
        {({ data: p }) => (
          <p className="m-0 flex flex-wrap items-center gap-x-1">
            <ModeBadge mode={p.current_mode as Mode | null} />
            {p.restart_required ? <span className="tag tag-warn">[{u5.mode.restartTitle}]</span> : null}
            {!p.evaluated ? (
              <span className="text-muted">{reasonText(p.reason)}</span>
            ) : p.next ? (
              <>
                <span className="text-muted">{fmt(u5.system.next, { mode: p.next.mode })}</span>
                <Tag kind={p.next.ready ? "ok" : "fail"} label={p.next.ready ? " OK " : "FAIL"} />
                <span className={p.next.ready ? "text-profit" : "text-muted"}>{p.next.ready ? u5.next.ready : u5.next.notReady}</span>
              </>
            ) : (
              <span className="text-muted">{u5.system.none}</span>
            )}
            {p.stage ? <span className="tag tag-info">[{u5.system.staged}]</span> : null}
          </p>
        )}
      </QueryView>
    </Pane>
  );
}
