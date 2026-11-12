import { fmt } from "../i18n";
import { cannotActText, u3 } from "../i18n/u3";
import type { Actor } from "./actor";

/** "bertindak sebagai <login> · <device>" next to every place an action can be taken. */
export function Identity({ actor, className = "" }: { actor: Actor; className?: string }) {
  if (actor.loading) return null;
  if (!actor.canAct) {
    return (
      <p className={`m-0 ${className}`} data-testid="identity">
        <span className="tag tag-warn">[{u3.identity.readOnly.toUpperCase()}]</span> <span className="text-fg">{cannotActText(actor.reasonCode)}</span>
      </p>
    );
  }
  const id = actor.identity;
  return (
    <p className={`m-0 text-muted ${className}`} data-testid="identity">
      <span aria-hidden="true">◆ </span>
      {id ? fmt(u3.identity.actingAs, { login: id.login, node: id.node ?? u3.identity.unknownNode }) : null}
    </p>
  );
}
