import { useEffect, useState } from 'react';
import { api, errorMessage } from './api';
export type Proof = { id: string; path: string; sha256: string };
export function ProofView({
  items,
  jobId,
  documentId,
}: {
  items: Proof[];
  jobId: string;
  documentId: string;
}) {
  const [selected, setSelected] = useState<string | null>(null);
  const [content, setContent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setContent(null);
    setError(null);
    if (!selected) return;
    const controller = new AbortController();
    api<{ content: string }>(
      `/jobs/${jobId}/documents/${documentId}/proof/${selected}`,
      undefined,
      controller.signal,
    )
      .then((data) => setContent(data.content))
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorMessage(e));
      });
    return () => controller.abort();
  }, [selected, jobId, documentId]);
  if (!items.length) return null;
  return (
    <div className="proof-view">
      <h3>Saved verifier evidence</h3>
      <p className="muted tiny">Read the exact saved bytes pinned by the independent verifier.</p>
      <div className="proof-files">
        {items.map((item) => (
          <button
            key={item.id}
            className="ghost"
            aria-pressed={selected === item.id}
            onClick={() => setSelected(selected === item.id ? null : item.id)}
          >
            {item.path.split('/').at(-1)}
          </button>
        ))}
      </div>
      {selected && (
        <div>
          {error ? (
            <p role="alert" className="error">
              {error}
            </p>
          ) : content !== null ? (
            <pre>{content}</pre>
          ) : (
            <p role="status" className="muted">
              Loading saved proof…
            </p>
          )}
        </div>
      )}
    </div>
  );
}
