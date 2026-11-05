import { RefreshCw } from 'lucide-react';
import { Layout } from './Layout';
import { TargetPicker } from './TargetPicker';
import { RunHistory } from './RunHistory';
import { JobProgress } from './JobProgress';
import { ActivityFeed, LaunchProgress } from './ActivityFeed';
import { ReportSection } from './ReportSection';
import { useDashboard } from './useDashboard';
export function App() {
  const dashboard = useDashboard();
  const { job, launch } = dashboard;
  const preparing = launch && launch.phase !== 'submitted' && !dashboard.selectedJob;
  return (
    <Layout>
      {dashboard.error && (
        <div className="notice" role="alert">
          <span>{dashboard.error}</span>
          <button className="ghost" onClick={dashboard.reconnect}>
            <RefreshCw size={13} />
            Reconnect
          </button>
        </div>
      )}
      <div className="workspace-grid">
        <div>
          {!dashboard.selectedJob && !preparing && (
            <TargetPicker
              targets={dashboard.targets}
              selected={dashboard.target}
              onSelect={(id) => {
                dashboard.setTarget(id);
                dashboard.setApproved(false);
              }}
              approved={dashboard.approved}
              onApprove={dashboard.setApproved}
              onStart={dashboard.start}
              busy={dashboard.starting}
            />
          )}
          {preparing && (
            <>
              <LaunchProgress launch={launch} />
              {['failed', 'exited', 'interrupted'].includes(launch.phase) && (
                <button className="ghost" onClick={dashboard.newRun}>
                  Back to target selection
                </button>
              )}
            </>
          )}
          {dashboard.selectedJob && !job && (
            <section className="panel">
              <p role="status" className="muted">
                Reconnecting to your investigation…
              </p>
            </section>
          )}
          {job && (
            <>
              <JobProgress
                key={job.id}
                job={job}
                stopping={dashboard.stopping}
                onStop={() => dashboard.stop(job.id)}
              />
              <ActivityFeed job={job} />
              {job.terminal && (
                <ReportSection
                  key={job.id}
                  jobId={job.id}
                  ready={['ready_for_review', 'completed_scope'].includes(job.phase)}
                />
              )}
            </>
          )}
        </div>
        <RunHistory
          jobs={dashboard.history}
          selected={dashboard.selectedJob}
          onSelect={dashboard.select}
          onNew={dashboard.newRun}
          preparing={dashboard.starting}
        />
      </div>
      <div className="connection-note">
        <span className={`connection-dot ${dashboard.error ? 'offline' : ''}`} />
        {dashboard.error
          ? 'Connection needs attention'
          : dashboard.connectedAt
            ? 'Connected to your local workspace'
            : 'Connecting…'}
        <span>Refresh-safe. Jobs run independently.</span>
      </div>
    </Layout>
  );
}
