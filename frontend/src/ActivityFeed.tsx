import { Check, Circle, Terminal } from 'lucide-react';
import type { Job, Launch } from './types';
export function ActivityFeed({ job }: { job: Job }) {
  return (
    <section className="panel" aria-labelledby="activity-title">
      <div className="panel-heading">
        <h2 id="activity-title">
          <span className="section-number">02</span>Activity
        </h2>
        <span className="muted tiny">Plain English. No noise.</span>
      </div>
      <ol className="activity-feed">
        {job.activity.map((event) => (
          <li key={event.id}>
            <Check size={14} />
            <span>{event.message}</span>
          </li>
        ))}
        {!job.terminal && (
          <li className="live">
            <Circle size={12} />
            <span>{job.message}</span>
          </li>
        )}
      </ol>
      {job.last_activity_at && (
        <p className="tiny muted">
          Latest agent activity: {new Date(job.last_activity_at * 1000).toLocaleTimeString()}
        </p>
      )}
    </section>
  );
}
export function LaunchProgress({ launch }: { launch: Launch }) {
  const failed = ['failed', 'exited', 'interrupted'].includes(launch.phase);
  return (
    <section className="panel" aria-labelledby="launch-title">
      <div className="panel-heading">
        <h2 id="launch-title">
          {failed ? 'The run could not start.' : 'Waking up the workspace.'}
        </h2>
        <span className={`pill ${failed ? 'warning' : ''}`}>
          {failed ? 'Needs attention' : 'Preparing'}
        </span>
      </div>
      <p role="status" className="muted">
        {failed
          ? 'Inspect the error below. A new allowance will never be created automatically.'
          : launch.message}
      </p>
      <ol className="activity-feed">
        {launch.activity.map((item, index) => (
          <li key={item.id + index}>
            <Check size={14} />
            <span>{item.message}</span>
          </li>
        ))}
      </ol>
      <small>You can close this page. Reopening it reconnects to the saved launch.</small>
      <details className="diagnostics">
        <summary>
          <Terminal size={12} /> Launch diagnostics
        </summary>
        <dl>
          <div>
            <dt>Request</dt>
            <dd>{launch.request_id}</dd>
          </div>
          <div>
            <dt>Stage</dt>
            <dd>{launch.stage}</dd>
          </div>
          {launch.code && (
            <div>
              <dt>Error</dt>
              <dd>{launch.code}</dd>
            </div>
          )}
          {launch.cleanup && (
            <div>
              <dt>Cleanup</dt>
              <dd>{launch.cleanup}</dd>
            </div>
          )}
        </dl>
      </details>
    </section>
  );
}
