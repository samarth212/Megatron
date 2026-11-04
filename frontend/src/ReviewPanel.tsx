import { useEffect, useState } from 'react';
import { CheckCheck, MessageSquare, X } from 'lucide-react';
import { api, errorMessage } from './api';
import type { Decision, Report, Review } from './types';
const choices: { value: Decision; label: string; description: string }[] = [
  { value: 'approved', label: 'Approve', description: 'Ready for the next human step.' },
  {
    value: 'changes_requested',
    label: 'Request changes',
    description: 'Record what needs more work.',
  },
  { value: 'rejected', label: 'Reject', description: 'Record why this should not proceed.' },
];
const names: Record<Decision, string> = {
  approved: 'Approved locally',
  changes_requested: 'Changes requested',
  rejected: 'Rejected',
};
export function ReviewPanel({ report, jobId }: { report: Report; jobId: string }) {
  const [decision, setDecision] = useState<Decision | null>(null);
  const [notes, setNotes] = useState('');
  const [reviews, setReviews] = useState<Review[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<{ reviews: Review[] }>(`/jobs/${jobId}/reviews`, undefined, controller.signal)
      .then((data) => setReviews(data.reviews))
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorMessage(e));
      });
    return () => controller.abort();
  }, [jobId]);
  const latest = reviews.find(
    (r) =>
      r.report_id === report.id && r.revision === report.revision && r.sha256 === report.sha256,
  );
  async function save() {
    if (!decision || saving) return;
    setSaving(true);
    setError(null);
    try {
      const result = await api<Review>(`/jobs/${jobId}/reviews`, {
        decision,
        notes: notes.trim(),
        report_id: report.id,
        revision: report.revision,
        sha256: report.sha256,
      });
      setReviews([result, ...reviews.filter((r) => r.id !== result.id)]);
      setDecision(null);
      setNotes('');
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  }
  return (
    <section className="panel review-panel" aria-labelledby="review-title">
      <div className="panel-heading">
        <h2 id="review-title">
          <span className="section-number">04</span>Your call.
        </h2>
        <span className="pill neutral">{latest ? names[latest.decision] : 'Awaiting review'}</span>
      </div>
      <p className="muted report-intro">
        Read the assessment and evidence, then record your decision for report revision{' '}
        {report.revision}.
      </p>
      {latest && (
        <div className="saved-decision" role="status">
          <CheckCheck size={17} />
          <div>
            <strong>{names[latest.decision]}</strong>
            <p>{latest.notes || 'Decision saved for this exact report.'}</p>
            <small>{new Date(latest.at).toLocaleString()}</small>
          </div>
        </div>
      )}
      <fieldset className="decision-options">
        <legend className="label">Review decision</legend>
        {choices.map((choice) => (
          <label key={choice.value} className={decision === choice.value ? 'chosen' : ''}>
            <input
              type="radio"
              name="review-decision"
              checked={decision === choice.value}
              onChange={() => setDecision(choice.value)}
            />
            <strong>{choice.label}</strong>
            <small>{choice.description}</small>
          </label>
        ))}
      </fieldset>
      <label className="label" htmlFor="review-notes">
        Review notes {decision && decision !== 'approved' ? '(required)' : '(optional)'}
      </label>
      <textarea
        id="review-notes"
        maxLength={4000}
        value={notes}
        onChange={(e) => setNotes(e.target.value)}
        placeholder="Caveats, questions, or what needs another look…"
      />
      {error && (
        <p role="alert" className="error review-error">
          {error}
        </p>
      )}
      <div className="start-row review-actions">
        <small>
          Saved locally. No external submission.
          <br />
          Change requests do not start another test.
        </small>
        <button
          className="primary"
          disabled={!decision || saving || (decision !== 'approved' && !notes.trim())}
          onClick={save}
        >
          {saving ? 'Saving…' : 'Save review decision'}
        </button>
      </div>
      {reviews.length > 1 && (
        <details className="diagnostics">
          <summary>Review history</summary>
          {reviews.map((r) => (
            <p key={r.id}>
              {names[r.decision]} · revision {r.revision} · {new Date(r.at).toLocaleString()}
              <br />
              {r.notes}
            </p>
          ))}
        </details>
      )}
    </section>
  );
}
