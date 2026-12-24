import { useEffect, useRef, useState } from "react";
import { Folder } from "lucide-react";
import { api } from "../api";

type DirectoryListing = {
  path: string | null;
  parent: string | null;
  selectable: boolean;
  directories: Array<{ name: string; path: string }>;
  truncated: boolean;
};

/** Lists the container's folders so a path can be chosen instead of typed. */
export default function FolderPicker({ endpoint, title, start, onChoose, onClose }: {
  endpoint: string;
  title: string;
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
        const next = await api<DirectoryListing>(`${endpoint}${query}`);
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
  }, [endpoint, target]);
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
      aria-label={title}
      tabIndex={-1}
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
    >
      <div className="library-picker-bar">
        <span>
          <strong>{title}</strong>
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
