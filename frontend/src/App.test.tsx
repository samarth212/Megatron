import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from './App';
import { SafeMarkdown } from './ReportView';
import type { Job } from './types';
const limits = {
  max_model_calls: 50,
  max_target_requests: 80,
  max_donor_reads: 3,
  max_seconds: 2700,
};
const target = {
  id: 'seedmoney',
  name: 'SeedMoney',
  available: true,
  policy: 'a'.repeat(64),
  model: 'glm-5.3-uncensored',
  description: 'Approved read-only scope.',
  scope: 'Synthetic test scope only.',
  limits,
};
const job: Job = {
  id: 'job-one',
  target: 'seedmoney',
  created_at: '2026-11-04T00:00:00Z',
  step: 'verifying',
  phase: 'waiting',
  temporal_status: 'Running',
  message: 'Independently checking the evidence',
  terminal: false,
  can_stop: true,
  limits,
  usage: { model_calls: 12, target_requests: 3, donor_reads: 1 },
  activity: [{ id: 'validate', message: 'Investigation completed' }],
  last_activity_at: null,
  diagnostics: { job_id: 'job-one', workflow_id: 'megatron-launch-job-one', phase: 'waiting' },
};
let calls: { path: string; body?: Record<string, unknown> }[];
let ready = false;
let failLaunch = false;
function mockApi() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, options: RequestInit = {}) => {
      const path = url.replace('/api/dashboard', '');
      const body = options.body ? JSON.parse(String(options.body)) : undefined;
      calls.push({ path, body });
      let data: unknown;
      if (path === '/catalog') data = { targets: [target] };
      else if (path === '/jobs')
        data = {
          jobs: [
            {
              id: 'job-one',
              target: 'seedmoney',
              created_at: job.created_at,
              temporal_status: 'Open to check status',
            },
          ],
        };
      else if (path === '/launches' && body) {
        if (failLaunch) throw new Error('network interrupted');
        data = {
          request_id: body.request_id,
          target: 'seedmoney',
          phase: 'submitted',
          job_id: 'job-one',
          stage: 'submit',
          activity: [],
        };
      } else if (path.startsWith('/launches/'))
        data = {
          request_id: path.split('/').at(-1),
          target: 'seedmoney',
          phase: 'submitted',
          job_id: 'job-one',
          stage: 'submit',
          activity: [],
        };
      else if (path === '/jobs/job-one')
        data = ready
          ? {
              ...job,
              terminal: true,
              phase: 'ready_for_review',
              step: 'review',
              temporal_status: 'Finished',
              can_stop: false,
              message: 'Ready for your review',
            }
          : job;
      else if (path === '/jobs/job-one/reports')
        data = {
          report: {
            id: 'report-one',
            revision: 2,
            sha256: 'b'.repeat(64),
            title: 'Synthetic report',
            body: '# Saved assessment\n\nSynthetic limitations.',
            filename: 'report.md',
          },
          findings: [],
        };
      else if (path === '/jobs/job-one/reviews')
        data = body ? { ...body, id: 'review-one', at: '2026-11-04T00:00:00Z' } : { reviews: [] };
      else if (path.endsWith('/stop')) data = { job_id: 'job-one', status: 'stop_requested' };
      else throw new Error(`Unexpected API path: ${path}`);
      return new Response(JSON.stringify(data), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }),
  );
}
beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, '', '/');
  calls = [];
  ready = false;
  failLaunch = false;
  mockApi();
});
describe('operator flow', () => {
  it('requires approval and starts the fixed target exactly once', async () => {
    const user = userEvent.setup();
    render(<App />);
    const start = await screen.findByRole('button', { name: 'Start investigation' });
    expect(start).toBeDisabled();
    await user.click(screen.getByRole('checkbox'));
    await user.dblClick(start);
    await screen.findByRole('heading', { name: 'Work is underway.' });
    const starts = calls.filter((c) => c.path === '/launches' && c.body);
    expect(starts.length).toBeGreaterThanOrEqual(1);
    expect(new Set(starts.map((c) => c.body?.request_id)).size).toBe(1);
    expect(starts[0].body).toMatchObject({
      target: 'seedmoney',
      approved: true,
      policy: target.policy,
    });
    expect(localStorage.getItem('megatron.job')).toBe('"job-one"');
  });
  it('shows verification separately from Temporal running and stops the selected job', async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole('button', { name: 'View run job-one' }));
    await screen.findByRole('heading', { name: 'Work is underway.' });
    expect(screen.getByText('Running', { selector: '.pill' })).toBeVisible();
    expect(screen.getAllByText('Independently checking the evidence').length).toBeGreaterThan(0);
    await user.click(screen.getByRole('button', { name: 'Stop investigation' }));
    expect(calls.some((c) => c.path.endsWith('/stop'))).toBe(false);
    await user.click(screen.getByRole('button', { name: 'Confirm stop' }));
    expect(calls.filter((c) => c.path.endsWith('/stop'))).toEqual([
      {
        path: '/jobs/job-one/stop',
        body: { job_id: 'job-one', workflow_id: 'megatron-launch-job-one' },
      },
    ]);
  });
  it('keeps the same request after an ambiguous start failure', async () => {
    failLaunch = true;
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole('checkbox'));
    await user.click(screen.getByRole('button', { name: 'Start investigation' }));
    await screen.findByRole('alert');
    await user.click(screen.getByRole('button', { name: 'Start investigation' }));
    expect(
      new Set(calls.filter((c) => c.path === '/launches').map((c) => c.body?.request_id)).size,
    ).toBe(1);
  });
  it('saves review only against the displayed report hash', async () => {
    ready = true;
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole('button', { name: 'View run job-one' }));
    await screen.findByRole('heading', { name: /Your call/ });
    expect(screen.getByRole('button', { name: 'Save review decision' })).toBeDisabled();
    await user.click(screen.getByRole('radio', { name: /Request changes/ }));
    expect(screen.getByRole('button', { name: 'Save review decision' })).toBeDisabled();
    await user.type(screen.getByLabelText(/Review notes/), 'Need stronger controls.');
    await user.click(screen.getByRole('button', { name: 'Save review decision' }));
    await waitFor(() =>
      expect(calls.find((c) => c.path.endsWith('/reviews') && c.body)?.body).toMatchObject({
        decision: 'changes_requested',
        notes: 'Need stronger controls.',
        report_id: 'report-one',
        revision: 2,
        sha256: 'b'.repeat(64),
      }),
    );
    expect(screen.queryByRole('button', { name: 'Stop investigation' })).not.toBeInTheDocument();
  });
  it('never renders raw report HTML or loads report images', () => {
    const { container } = render(
      <SafeMarkdown
        body={
          '<script>window.compromised=true</script>\n\n![tracking](https://invalid.example/pixel)\n\n[bad](javascript:alert(1))'
        }
      />,
    );
    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('a[href^="javascript:"]')).toBeNull();
  });
});
