import { type FormEvent, useState } from "react";
import { Clapperboard, Folder, Library, LoaderCircle, Music, Plus, Save, Trash2, Tv } from "lucide-react";
import { api } from "../api";
import { nonCredentialInput } from "../autofill";
import { formatDateTime } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";
import { ActionFeedback } from "./ActionFeedback";
import FolderPicker from "./FolderPicker";
import SettingsRow from "./SettingsRow";
import { Card } from "./UI";
import { useActionStatus } from "./useActionStatus";

type LibraryKind = "movie" | "tv" | "music";
type LibraryRoot = { id?: string; name: string; path: string; kind: LibraryKind };
const KIND_LABEL: Record<LibraryKind, string> = { movie: "Movies", tv: "TV", music: "Music" };
const kindIcon = (kind: LibraryKind) =>
  kind === "tv" ? <Tv size={18} /> : kind === "music" ? <Music size={18} /> : <Clapperboard size={18} />;
export type LibraryConfig = {
  roots: LibraryRoot[];
  scan_status: string;
  scan_captured_at?: string | null;
  title_count?: number | null;
  file_count?: number | null;
  library_display?: string | null;
};

const MAX_FOLDERS = 8;
const plural = (value: number, noun: string) =>
  `${value.toLocaleString()} ${noun}${value === 1 ? "" : "s"}`;
const sameRoot = (left: LibraryRoot | undefined, right: LibraryRoot) =>
  left?.name === right.name && left.path === right.path && left.kind === right.kind;

export default function LibraryFolders({
  initialConfig,
  active,
  demoMode,
}: {
  initialConfig: LibraryConfig;
  active: boolean;
  demoMode: boolean;
}) {
  const { timeZone } = useTimeZone();
  const { actions, runAction } = useActionStatus();
  const [config, setConfig] = useState(initialConfig);
  const [draft, setDraft] = useState<LibraryRoot[]>(initialConfig.roots ?? []);
  const [openIndex, setOpenIndex] = useState<number | null>(null);
  const [picking, setPicking] = useState(false);

  const saved = config.roots ?? [];
  const dirty = draft.length !== saved.length || draft.some((root, index) => !sameRoot(saved[index], root));
  const saving = actions.save?.phase === "pending";
  const show = (index: number | null) => {
    setPicking(false);
    setOpenIndex(index);
  };
  const change = (index: number, update: Partial<LibraryRoot>) =>
    setDraft((current) => current.map((root, at) => (at === index ? { ...root, ...update } : root)));
  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    await runAction(
      "save",
      "Saving library folders…",
      async () => {
        const updated = await api<LibraryConfig>("/api/settings/media-libraries", {
          method: "PUT",
          body: JSON.stringify({
            roots: draft.map(({ id, name, path, kind }) => ({ id, name, path, kind })),
          }),
        });
        setConfig(updated);
        setDraft(updated.roots);
        show(null);
      },
      "Library folders saved.",
    );
  };

  const status: string[] = [];
  if (config.scan_captured_at) {
    status.push(
      `${plural(config.title_count ?? 0, "title")} in ${plural(config.file_count ?? 0, "file")}, ${config.library_display ?? "size unavailable"}. Last complete scan ${formatDateTime(config.scan_captured_at, timeZone)}.`,
    );
  } else {
    status.push(saved.length ? "Waiting for the first complete library scan." : "No library folders are configured.");
  }
  if (config.scan_status === "collection_failed") {
    status.push("Latest scan failed; the previous snapshot is preserved. Scanning retries automatically.");
  }
  status.push(demoMode ? "Demo mode does not scan library folders." : "Scans run hourly after the folders are saved.");

  return (
    <Card className="settings-card" hidden={!active} aria-label="Media library folders">
      <div className="settings-title with-action">
        <span><Library /></span>
        <div>
          <h2>Library folders</h2>
          <p>Your movie, TV and music folders. ServerSense measures the files inside each title. Paths stay on the server.</p>
        </div>
        <button
          className="secondary"
          type="button"
          disabled={draft.length >= MAX_FOLDERS}
          onClick={() => {
            setDraft([...draft, { name: "", path: "", kind: "movie" }]);
            show(draft.length);
          }}
        >
          <Plus size={16} aria-hidden="true" /> Add folder
        </button>
      </div>
      <p className="muted settings-status">{status.join(" ")}</p>
      <form {...nonCredentialInput} className="library-form" onSubmit={(event) => void save(event)}>
        {draft.length > 0 && (
          <ul className="settings-rows" aria-label="Library folders">
            {draft.map((root, index) => {
              const unsaved = !sameRoot(saved[index], root);
              // A closed row cannot show the browser's message, so an incomplete one opens.
              const reveal = () => setOpenIndex(index);
              return (
                <SettingsRow
                  key={root.id ?? `new-${index}`}
                  id={`library-${index}`}
                  icon={kindIcon(root.kind)}
                  name={root.name || "New folder"}
                  detail={root.path || "No folder chosen"}
                  state={unsaved ? "Unsaved changes" : KIND_LABEL[root.kind] ?? "Movies"}
                  tone={unsaved ? "warn" : "neutral"}
                  open={openIndex === index}
                  onToggle={() => show(openIndex === index ? null : index)}
                >
                  <div className="field-grid">
                    <label>
                      Library name
                      <input {...nonCredentialInput} value={root.name} onInvalid={reveal} onChange={(event) => change(index, { name: event.target.value })} required />
                    </label>
                    <label>
                      Type
                      <select value={root.kind} onChange={(event) => change(index, { kind: event.target.value as LibraryKind })}>
                        <option value="movie">Movies</option>
                        <option value="tv">TV</option>
                        <option value="music">Music</option>
                      </select>
                    </label>
                  </div>
                  <div className="input-action">
                    <label>
                      Container path
                      <input {...nonCredentialInput} value={root.path} onInvalid={reveal} onChange={(event) => change(index, { path: event.target.value })} placeholder="/media/movies" required />
                    </label>
                    <button className="secondary" type="button" onClick={() => setPicking(true)}>
                      <Folder size={16} /> Browse
                    </button>
                  </div>
                  {picking && openIndex === index && (
                    <FolderPicker
                      endpoint="/api/settings/media-libraries/directories"
                      title="Choose library folder"
                      start={root.path || undefined}
                      onClose={() => setPicking(false)}
                      onChoose={(path) => {
                        change(index, { path });
                        setPicking(false);
                      }}
                    />
                  )}
                  <div className="form-actions row-actions">
                    <button
                      className="secondary danger"
                      type="button"
                      onClick={() => {
                        show(null);
                        setDraft((current) => current.filter((_, at) => at !== index));
                      }}
                    >
                      <Trash2 size={16} /> Remove folder
                    </button>
                  </div>
                </SettingsRow>
              );
            })}
          </ul>
        )}
        {(dirty || saving) && (
          <div className="form-actions">
            <button className="secondary" type="button" disabled={saving} onClick={() => { show(null); setDraft(saved); }}>
              Discard changes
            </button>
            <button className="primary" disabled={saving}>
              {saving ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}
              Save library folders
            </button>
          </div>
        )}
        <ActionFeedback status={actions.save} />
      </form>
    </Card>
  );
}
