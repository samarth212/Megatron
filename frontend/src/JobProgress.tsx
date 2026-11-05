import { useEffect, useState } from 'react';
import { Check, Square, Timer, Radio, FileCheck2 } from 'lucide-react';
import type { Job, Step } from './types';
const steps: { id: Step; label: string }[] = [
  { id: 'preparing', label: 'Prepare' },
  { id: 'investigating', label: 'Investigate' },
  { id: 'verifying', label: 'Verify' },
  { id: 'reporting', label: 'Report' },
  { id: 'review', label: 'Your review' },
];
export const duration = (seconds: number) =>
  `${Math.floor(Math.max(0, seconds) / 60)}m ${String(Math.floor(Math.max(0, seconds) % 60)).padStart(2, '0')}s`;
export function JobProgress({
  job,
  stopping,
  onStop,
}: {
  job: Job;
  stopping: boolean;
  onStop: () => void;
}) {
  const [now, setNow] = useState(Date.now());
  const [confirm, setConfirm] = useState(false);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => setConfirm(false), [job.id]);
  const active = steps.findIndex((s) => s.id === job.step);
  const finished = ['ready_for_review', 'completed_scope'].includes(job.phase);
  const notStarted = ['not_started', 'not_configured'].includes(job.phase);
  const stopped = ['cancelled', 'interrupted'].includes(job.phase);
  const end = job.terminal && job.last_activity_at ? job.last_activity_at * 1000 : now;
  const start =
    job.deadline && job.limits.max_seconds
      ? (job.deadline - job.limits.max_seconds) * 1000
      : Date.parse(job.created_at);
  return (
    <section className="panel run-panel" aria-labelledby="run-title">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">SEEDMONEY / {job.id}</p>
          <h2 id="run-title">
            {notStarted
              ? 'This job has not run.'
              : finished
                ? 'The evidence is in.'
                : job.phase === 'unavailable'
                  ? 'Checking the connection.'
                  : stopped
                    ? 'Investigation stopped.'
                    : job.terminal
                      ? 'This run needs a look.'
                      : 'Work is underway.'}
          </h2>
        </div>
        <span
          className={`pill ${job.phase === 'unavailable' || (job.terminal && !finished) ? 'warning' : ''}`}
        >
          <span className={job.terminal ? '' : 'status-dot'} />
          {stopping ? 'Stopping' : job.temporal_status}
        </span>
      </div>
      <ol className="steps" aria-label="Investigation steps">
        {steps.map((step, index) => (
          <li
            key={step.id}
            className={
              !notStarted && index < active
                ? 'done'
                : !notStarted && index === active
                  ? 'current'
                  : ''
            }
            aria-current={!notStarted && index === active ? 'step' : undefined}
          >
            <span className="step-icon">
              {!notStarted && index < active ? <Check size={14} /> : <span>{index + 1}</span>}
            </span>
            <span>{step.label}</span>
          </li>
        ))}
      </ol>
      <div className={`current-task ${job.terminal && !finished ? 'ended' : ''}`} role="status">
        <span className="task-icon">
          {finished ? <FileCheck2 size={21} /> : <Radio size={21} />}
        </span>
        <div>
          <h3>{job.message}</h3>
          <p>
            {notStarted
              ? 'Opening a saved job does not launch it. Choose New investigation to authorize a fresh run.'
              : job.phase === 'unavailable'
                ? 'This is the last saved stage. Live activity is not confirmed.'
                : job.phase === 'completed_scope'
                  ? 'The bounded investigation finished. No verified High/Critical goal was claimed.'
                  : finished
                    ? 'Read the findings and limitations before making your decision.'
                    : job.terminal
                      ? 'Saved work is preserved. Open diagnostics for the run identifiers.'
                      : 'Agents work independently of this browser. You can leave and come back.'}
          </p>
        </div>
      </div>
      <div className="usage-grid">
        {[
          {
            label: 'Model requests',
            value: job.usage.model_calls,
            max: job.limits.max_model_calls,
          },
          {
            label: 'Target requests',
            value: job.usage.target_requests,
            max: job.limits.max_target_requests,
          },
          {
            label: 'Sensitive reads',
            value: job.usage.donor_reads,
            max: job.limits.max_donor_reads,
          },
        ].map((item) => (
          <div className="usage" key={item.label}>
            <span>{item.label}</span>
            <strong>
              {item.value ?? '—'}
              <small> / {item.max ?? '—'}</small>
            </strong>
            <div className="meter">
              <span
                style={{ width: `${Math.min(100, ((item.value || 0) / (item.max || 1)) * 100)}%` }}
              />
            </div>
          </div>
        ))}
      </div>
      <div className="run-bottom">
        <span className="muted">
          <Timer size={13} />
          {notStarted
            ? 'Not started'
            : `${Number.isFinite(start) ? duration((end - start) / 1000) : '—'} elapsed`}
          {!job.terminal && job.deadline ? ` · ${duration(job.deadline - now / 1000)} left` : ''}
        </span>
        {job.can_stop && (
          <button className="danger" disabled={stopping} onClick={() => setConfirm(true)}>
            <Square size={11} />
            {stopping ? 'Stop requested' : 'Stop investigation'}
          </button>
        )}
      </div>
      {confirm && !stopping && (
        <div className="stop-confirm" role="group" aria-label="Confirm stop">
          <p>Stop run {job.id}? Saved evidence stays available.</p>
          <button onClick={() => setConfirm(false)}>Keep running</button>
          <button
            className="danger"
            onClick={() => {
              setConfirm(false);
              onStop();
            }}
          >
            Confirm stop
          </button>
        </div>
      )}
      <details className="diagnostics">
        <summary>Technical details</summary>
        <dl>
          {Object.entries(job.diagnostics).map(([key, value]) => (
            <div key={key}>
              <dt>{key.replaceAll('_', ' ')}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      </details>
    </section>
  );
}
