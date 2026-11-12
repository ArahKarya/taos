/** Strategy editor (U4b): `/strategi/<p>/<name>/edit` and `/strategi/<p>/<name>/versi`. Stub. */
export interface EditorPageProps {
  profile: string;
  name: string;
  tab: "edit" | "versi";
}

export default function EditorPage({ name, tab }: EditorPageProps) {
  return (
    <p className="m-0 text-muted">
      {name} · {tab}
    </p>
  );
}
