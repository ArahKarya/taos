import { useState, type FormEvent } from "react";
import { fmt } from "../i18n";
import { term } from "../i18n/term";
import { useCurrentProfile } from "./profile";
import { COMMAND_WORDS, normalizeCommand, resolveCommand } from "./terminal";
import { useTerminalNav } from "./useTerminalNav";

/**
 * `CMD [ BTC <GO> ] GO`: a small fixed set of words that jump to an overview panel or a screen.
 * Unknown words only print a hint; nothing here acts on the market or the config.
 */
export function CommandBar() {
  const { current } = useCurrentProfile();
  const go = useTerminalNav(current);
  const [value, setValue] = useState("");
  const [message, setMessage] = useState("");

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const word = normalizeCommand(value);
    if (!word) {
      setMessage(term.cmd.empty);
      return;
    }
    const target = resolveCommand(word);
    if (!target) {
      setMessage(fmt(term.cmd.unknown, { cmd: word, list: COMMAND_WORDS.join(", ") }));
      return;
    }
    if (target.kind === "missing") {
      setMessage(target.message);
      return;
    }
    setMessage("");
    setValue("");
    go(target);
  };

  return (
    <form aria-label={term.cmd.aria} onSubmit={submit} className="term-cmd">
      <div className="flex min-w-0 items-stretch">
        <label htmlFor="term-cmd-input" className="term-cmd-label">
          {term.cmd.label}
        </label>
        <input
          id="term-cmd-input"
          type="text"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder={term.cmd.placeholder}
          autoComplete="off"
          autoCapitalize="characters"
          spellCheck={false}
          aria-describedby="term-cmd-msg"
          className="term-cmd-input"
        />
        <button type="submit" className="term-cmd-go" aria-label={term.cmd.goAria}>
          {term.cmd.go}
        </button>
      </div>
      <p id="term-cmd-msg" role="status" className={message ? "term-cmd-msg" : "sr-only"}>
        {message}
      </p>
    </form>
  );
}
