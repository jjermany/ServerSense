import { type FormEvent, useEffect, useRef, useState } from "react";
import { Clapperboard, Folder, Library, LoaderCircle, Plus, Save, Trash2, Tv } from "lucide-react";
import { api } from "../api";
import { nonCredentialInput } from "../autofill";
import { formatDateTime } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";
import { ActionFeedback } from "./ActionFeedback";
import SettingsRow from "./SettingsRow";
import { Card } from "./UI";
import { useActionStatus } from "./useActionStatus";

type LibraryRoot = { id?: string; name: string; path: string; kind: "movie" | "tv" };
export type LibraryConfig = {
  roots: LibraryRoot[];
  scan_status: string;
  scan_captured_at?: string | null;
  title_count?: number | null;
  file_count?: number | null;
  library_display?: string | null;
};
type DirectoryListing = {
  path: string | null;
  parent: string | null;
  selectable: boolean;
  directories: Array<{ name: string; path: string }>;
  truncated: boolean;
};

const MAX_FOLDERS = 8;
const plural = (value: number, noun: string) =>
  `${value.toLocaleString()} ${noun}${value === 1 ? "" : "s"}`;
const sameRoot = (left: LibraryRoot | undefined, right: LibraryRoot) =>
  left?.name === right.name && left.path === right.path && left.kind === right.kind;

function FolderPicker({ start, onChoose, onClose }: {
  start?: string;
  onChoose: (path: string) => void;
  onClose: () => void;
}) {
  const [listing, setListing] = useState<DirectoryListing>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [target, setTarget] = useState(start);
  const panel = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let current = true;
    const query = target ? `?path=${encodeURIComponent(target)}` : "";
    void (async () => {
      try {
        const next = await api<DirectoryListing>(`/api/settings/media-libraries/directories${query}`);
        if (!current) return;
        setListing(next);
        setError("");
      } catch (reason) {
        if (!current) return;
        setListing(undefined);
        setError(reason instanceof Error ? reason.message : "Folders could not be listed.");
      }
      setLoading(false);
    })();
    return () => { current = false; };
  }, [target]);
  useEffect(() => {
    panel.current?.scrollIntoView?.({ block: "nearest" });
    panel.current?.focus();
  }, [listing, error]);

  const open = (path?: string) => {
    if (path === target) return;
    setLoading(true);
    setTarget(path);
  };
  return (
    <div
      ref={panel}
      className="library-picker"
      role="dialog"
      aria-label="Choose library folder"
      tabIndex={-1}
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
    >
      <div className="library-picker-bar">
        <span>
          <strong>Choose library folder</strong>
          <b>{listing?.path ?? "Available folders"}</b>
        </span>
        <button className="secondary" type="button" onClick={onClose}>Close</button>
      </div>
      {loading && <p className="muted">Loading folders…</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
      {(listing?.path || listing?.parent || error) && (
        <div className="form-actions">
          <button className="secondary" type="button" disabled={loading} onClick={() => open()}>Available folders</button>
          {listing?.parent && (
            <button className="secondary" type="button" disabled={loading} onClick={() => open(listing.parent ?? undefined)}>
              Up one folder
            </button>
          )}
        </div>
      )}
      <div className="library-picker-list">
        {(listing?.directories ?? []).map((directory) => (
          <button className="secondary" type="button" key={directory.path} disabled={loading} onClick={() => open(directory.path)}>
            <Folder size={16} /> {directory.name}
          </button>
        ))}
      </div>
      {listing?.truncated && <p className="muted">Only the first folders in this directory are listed.</p>}
      {listing?.selectable && listing.path && (
        <button className="primary" type="button" disabled={loading} onClick={() => listing.path && onChoose(listing.path)}>
          Use this folder
        </button>
      )}
    </div>
  );
}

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
          <p>Your movie and TV folders. ServerSense measures the files inside each title. Paths stay on the server.</p>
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
                  icon={root.kind === "tv" ? <Tv size={18} /> : <Clapperboard size={18} />}
                  name={root.name || "New folder"}
                  detail={root.path || "No folder chosen"}
                  state={unsaved ? "Unsaved changes" : root.kind === "tv" ? "TV" : "Movies"}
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
                      <select value={root.kind} onChange={(event) => change(index, { kind: event.target.value as "movie" | "tv" })}>
                        <option value="movie">Movies</option>
                        <option value="tv">TV</option>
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
