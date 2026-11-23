import { ArrowUpRight, Clock3, Plus } from 'lucide-react';
import type { HistoryJob } from './types';

const TARGET_NAMES: Record<string, string> = {
  seedmoney: 'SeedMoney',
  'google-vrp': 'Google VRP',
  'meta-muse': 'Meta Muse',
  'hackthebox': 'Hack The Box',
  'vinted': 'Vinted',
  'bunq': 'bunq',
  'idenfy': 'iDenfy',
};
export function RunHistory({
  jobs,
  selected,
  onSelect,
  onNew,
  preparing = false,
}: {
  preparing?: boolean;
  jobs: HistoryJob[];
  selected: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
}) {
  return (
    <aside className="panel history" aria-label="Run history">
      <div className="row">
        <h2>Recent runs</h2>
        <button
          className="icon-button"
          disabled={preparing}
          onClick={onNew}
          aria-label="New investigation"
        >
          <Plus size={16} />
        </button>
      </div>
      <p className="muted history-caption">Open a saved run. Viewing never starts it.</p>
      {jobs.length ? (
        <div className="history-list">
          {jobs.map((job) => (
            <button
              key={job.id}
              className={`history-item ${job.id === selected ? 'selected' : ''}`}
              onClick={() => onSelect(job.id)}
              aria-pressed={job.id === selected}
              aria-label={`View run ${job.id}`}
            >
              <span className="row">
                <strong>
                  {TARGET_NAMES[job.target] || job.target}{' '}
                  <span className="muted">/{job.id.slice(-6)}</span>
                </strong>
                <ArrowUpRight size={14} />
              </span>
              <span className="history-status">{job.temporal_status}</span>
              <span className="history-date">
                <Clock3 size={11} />
                {job.created_at
                  ? new Date(job.created_at).toLocaleString(undefined, {
                      month: 'short',
                      day: 'numeric',
                      hour: 'numeric',
                      minute: '2-digit',
                    })
                  : 'Saved run'}
              </span>
            </button>
          ))}
        </div>
      ) : (
        <div className="empty">
          Nothing in the dark. Yet.
          <br />
          <small>Your first run will appear here.</small>
        </div>
      )}
    </aside>
  );
}
