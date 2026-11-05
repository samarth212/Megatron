import { useEffect, useState } from 'react';
import { api, errorMessage } from './api';
import { ReportView } from './ReportView';
import { ReviewPanel } from './ReviewPanel';
import type { ReportData } from './types';
export function ReportSection({ jobId, ready }: { jobId: string; ready: boolean }) {
  const [data, setData] = useState<ReportData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError(null);
    api<ReportData>(`/jobs/${jobId}/reports`, undefined, controller.signal)
      .then(setData)
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorMessage(e));
      });
    return () => controller.abort();
  }, [jobId, retry]);
  if (error)
    return (
      <div className="notice" role="alert">
        <span>{error}</span>
        <button onClick={() => setRetry((r) => r + 1)}>Reload report</button>
      </div>
    );
  if (!data)
    return (
      <section className="panel">
        <p role="status" className="muted">
          Loading the saved assessment…
        </p>
      </section>
    );
  return (
    <>
      {!ready && (
        <p className="notice">
          Saved draft only. The pipeline has not finalized this run for approval.
        </p>
      )}
      <ReportView data={data} jobId={jobId} />
      {ready && data.report && (
        <ReviewPanel key={data.report.sha256} jobId={jobId} report={data.report} />
      )}
    </>
  );
}
