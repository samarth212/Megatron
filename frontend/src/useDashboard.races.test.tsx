import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { useDashboard } from './useDashboard';
import type { Job } from './types';
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
const snapshot = (id: string): Job => ({
  id,
  target: 'seedmoney',
  created_at: '2026-11-04T00:00:00Z',
  step: 'investigating',
  phase: 'waiting',
  temporal_status: 'Running',
  message: id,
  terminal: false,
  can_stop: true,
  limits: { max_model_calls: 50, max_target_requests: 80, max_donor_reads: 3, max_seconds: 2700 },
  usage: { model_calls: 0, target_requests: 0, donor_reads: 0 },
  activity: [],
  last_activity_at: null,
  diagnostics: { job_id: id, workflow_id: 'megatron-launch-' + id, phase: 'waiting' },
});
const response = (value: unknown) => new Response(JSON.stringify(value), { status: 200 });
beforeEach(() => {
  localStorage.clear();
  history.replaceState(null, '', '/');
});
it('clears the displayed snapshot atomically when choosing another run', async () => {
  const second = deferred<Response>();
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) =>
      url.endsWith('/catalog')
        ? response({ targets: [] })
        : url.endsWith('/jobs')
          ? response({ jobs: [] })
          : url.endsWith('/job-a')
            ? response(snapshot('job-a'))
            : second.promise,
    ),
  );
  const { result } = renderHook(useDashboard);
  act(() => result.current.select('job-a'));
  await waitFor(() => expect(result.current.job?.id).toBe('job-a'));
  act(() => result.current.select('job-b'));
  expect(result.current.selectedJob).toBe('job-b');
  expect(result.current.job).toBeNull();
  second.resolve(response(snapshot('job-b')));
  await waitFor(() => expect(result.current.job?.id).toBe('job-b'));
});
it('does not move a pending stop indicator to another selected job', async () => {
  const stopped = deferred<Response>();
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) =>
      url.endsWith('/catalog')
        ? response({ targets: [] })
        : url.endsWith('/jobs')
          ? response({ jobs: [] })
          : url.endsWith('/stop')
            ? stopped.promise
            : response(snapshot(url.split('/').at(-1)!)),
    ),
  );
  const { result } = renderHook(useDashboard);
  act(() => result.current.select('job-a'));
  await waitFor(() => expect(result.current.job?.id).toBe('job-a'));
  act(() => {
    void result.current.stop('job-a');
  });
  await waitFor(() => expect(result.current.stopping).toBe(true));
  act(() => result.current.select('job-b'));
  await waitFor(() => expect(result.current.job?.id).toBe('job-b'));
  expect(result.current.stopping).toBe(false);
  stopped.resolve(response({ job_id: 'job-a', status: 'stop_requested' }));
});
it('does not let a late launch receipt override a manual history selection', async () => {
  const receipt = deferred<Response>();
  localStorage.setItem(
    'megatron.launch',
    JSON.stringify({
      request_id: 'dash-pending',
      target: 'seedmoney',
      policy: 'a'.repeat(64),
      approved: true,
    }),
  );
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) =>
      url.endsWith('/catalog')
        ? response({ targets: [] })
        : url.endsWith('/jobs')
          ? response({ jobs: [] })
          : url.includes('/launches/')
            ? receipt.promise
            : response(snapshot('job-b')),
    ),
  );
  const { result } = renderHook(useDashboard);
  act(() => result.current.select('job-b'));
  await waitFor(() => expect(result.current.job?.id).toBe('job-b'));
  await act(async () => {
    receipt.resolve(response({ request_id: 'dash-pending', phase: 'submitted', job_id: 'job-a' }));
  });
  expect(result.current.selectedJob).toBe('job-b');
});

it('ignores a previous job response that arrives after another run is visible', async () => {
  const old = deferred<Response>();
  const fetcher = vi.fn(async (url: string, _options?: RequestInit) =>
    url.endsWith('/catalog')
      ? response({ targets: [] })
      : url.endsWith('/jobs')
        ? response({ jobs: [] })
        : url.endsWith('/job-a')
          ? old.promise
          : response(snapshot('job-b')),
  );
  vi.stubGlobal('fetch', fetcher);
  const { result } = renderHook(useDashboard);
  act(() => result.current.select('job-a'));
  await waitFor(() =>
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/job-a'))).toBe(true),
  );
  act(() => result.current.select('job-b'));
  await waitFor(() => expect(result.current.job?.id).toBe('job-b'));
  await act(async () => {
    old.resolve(response(snapshot('job-a')));
  });
  expect(result.current.job?.id).toBe('job-b');
  expect(
    fetcher.mock.calls.every(([, options]) => !(options as RequestInit | undefined)?.body),
  ).toBe(true);
});

it('refuses a stale stop callback after navigation', async () => {
  const calls: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, options?: RequestInit) => {
      if (options?.body) calls.push(url);
      return response(
        url.endsWith('/catalog')
          ? { targets: [] }
          : url.endsWith('/jobs')
            ? { jobs: [] }
            : snapshot(url.split('/').at(-1)!),
      );
    }),
  );
  const { result } = renderHook(useDashboard);
  act(() => result.current.select('job-a'));
  await waitFor(() => expect(result.current.job?.id).toBe('job-a'));
  const staleStop = result.current.stop;
  act(() => result.current.select('job-b'));
  await waitFor(() => expect(result.current.job?.id).toBe('job-b'));
  await act(async () => {
    await staleStop('job-a');
  });
  expect(calls).toEqual([]);
});

it('requires new consent if the displayed launch policy changes', async () => {
  let policy = 'a'.repeat(64);
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) =>
      response(
        url.endsWith('/catalog')
          ? { targets: [{ id: 'seedmoney', name: 'SeedMoney', available: true, policy }] }
          : { jobs: [] },
      ),
    ),
  );
  const { result } = renderHook(useDashboard);
  await waitFor(() => expect(result.current.targets).toHaveLength(1));
  act(() => result.current.setApproved(true));
  expect(result.current.approved).toBe(true);
  policy = 'b'.repeat(64);
  act(() => result.current.reconnect());
  await waitFor(() => expect(result.current.targets[0].policy).toBe(policy));
  expect(result.current.approved).toBe(false);
});
