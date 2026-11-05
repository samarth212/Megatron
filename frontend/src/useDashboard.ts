import { useCallback, useEffect, useRef, useState } from 'react';
import { api, ApiError, errorMessage } from './api';
import type { HistoryJob, Job, Launch, LaunchRequest, Target } from './types';
function stored<T>(key: string, fallback: T): T {
  try {
    return JSON.parse(localStorage.getItem(key) || 'null') || fallback;
  } catch {
    return fallback;
  }
}
function save(key: string, value: unknown) {
  try {
    value == null ? localStorage.removeItem(key) : localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* Server history survives browser storage failures. */
  }
}
const validId = (value: unknown): value is string =>
  typeof value === 'string' && /^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$/.test(value);
function initialJob() {
  const value =
    new URLSearchParams(location.search).get('job') || stored<unknown>('megatron.job', null);
  return validId(value) ? value : null;
}
const id = () =>
  'dash-' +
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
    n.toString(16).padStart(2, '0'),
  ).join('');
type View = { id: string | null; data: Job | null };
export function useDashboard() {
  const [targets, setTargets] = useState<Target[]>([]);
  const [history, setHistory] = useState<HistoryJob[]>([]);
  const [target, setTarget] = useState('seedmoney');
  const [approvedPolicy, setApprovedPolicy] = useState<string | null>(null);
  const approved =
    approvedPolicy !== null && approvedPolicy === targets.find((t) => t.id === target)?.policy;
  function setApproved(value: boolean) {
    setApprovedPolicy(value ? targets.find((t) => t.id === target)?.policy || null : null);
  }
  // Selection and its snapshot change in one update. Controls never see a new ID with old data.
  const [view, setView] = useState<View>(() => ({ id: initialJob(), data: null }));
  const viewRef = useRef(view);
  const navigation = useRef(0);
  const pending = useRef<LaunchRequest | null>(stored('megatron.launch', null));
  const [launchId, setLaunchId] = useState<string | null>(
    validId(pending.current?.request_id) ? pending.current!.request_id : null,
  );
  const launchNavigation = useRef(0);
  const [launch, setLaunch] = useState<Launch | null>(null);
  const [starting, setStarting] = useState(false);
  const startInFlight = useRef(false);
  const [stopRequests, setStopRequests] = useState<Record<string, boolean>>({});
  const stopInFlight = useRef(new Set<string>());
  const [actionErrors, setActionErrors] = useState<Record<string, string | null>>({});
  const [jobErrors, setJobErrors] = useState<Record<string, string | null>>({});
  const [error, setError] = useState<string | null>(null);
  const [connectedAt, setConnectedAt] = useState<number | null>(null);
  const [generation, setGeneration] = useState(0);
  const select = useCallback((value: string | null) => {
    if (value !== null && !validId(value)) return;
    navigation.current += 1;
    const next = viewRef.current.id === value ? viewRef.current : { id: value, data: null };
    viewRef.current = next;
    setView(next);
    setError(null);
    save('megatron.job', value);
    const url = new URL(location.href);
    value ? url.searchParams.set('job', value) : url.searchParams.delete('job');
    window.history.replaceState(null, '', url);
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      api<{ targets: Target[] }>('/catalog', undefined, controller.signal),
      api<{ jobs: HistoryJob[] }>('/jobs', undefined, controller.signal),
    ])
      .then(([catalog, jobs]) => {
        if (controller.signal.aborted) return;
        setTargets(catalog.targets);
        setHistory(jobs.jobs);
        setError(null);
        setConnectedAt(Date.now());
      })
      .catch((error) => {
        if (!controller.signal.aborted) setError(errorMessage(error));
      });
    return () => controller.abort();
  }, [generation]);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      try {
        const result = await api<{ jobs: HistoryJob[] }>('/jobs', undefined, controller.signal);
        if (!controller.signal.aborted) setHistory(result.jobs);
      } catch {
        /* Read-only history failure cannot change a selected job. */
      }
      if (!controller.signal.aborted) timer = setTimeout(refresh, 10000);
    };
    timer = setTimeout(refresh, 10000);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, []);
  useEffect(() => {
    if (!launchId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const result = await api<Launch>(
          `/launches/${encodeURIComponent(launchId)}`,
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        if (result.request_id !== launchId)
          throw new ApiError(
            'Launch identity changed. Refresh to inspect the saved request.',
            'IDENTITY_MISMATCH',
            409,
          );
        setLaunch(result);
        setConnectedAt(Date.now());
        if (result.phase === 'submitted' && validId(result.job_id)) {
          // A receipt may follow the launch screen, but never override deliberate browsing.
          if (navigation.current === launchNavigation.current && viewRef.current.id === null)
            select(result.job_id);
          save('megatron.launch', null);
          pending.current = null;
          setLaunchId(null);
          return;
        }
        if (['failed', 'exited', 'interrupted'].includes(result.phase)) return;
      } catch (error) {
        if (!controller.signal.aborted) {
          if (error instanceof ApiError && error.status === 404) {
            setLaunchId(null);
            setError('No saved launch was found. Start again to retry the same request safely.');
            return;
          }
          setError(errorMessage(error));
        }
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, 3000);
    };
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [launchId, generation, select]);
  const selectedJob = view.id;
  useEffect(() => {
    if (!selectedJob) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const current = () => !controller.signal.aborted && viewRef.current.id === selectedJob;
    const poll = async () => {
      try {
        const result = await api<Job>(
          `/jobs/${encodeURIComponent(selectedJob)}`,
          undefined,
          controller.signal,
        );
        if (!current()) return;
        if (
          result.id !== selectedJob ||
          result.diagnostics.job_id !== selectedJob ||
          result.diagnostics.workflow_id !== 'megatron-launch-' + selectedJob
        ) {
          viewRef.current = { id: selectedJob, data: null };
          setView(viewRef.current);
          throw new ApiError(
            'Job status belongs to a different run. Controls are blocked.',
            'IDENTITY_MISMATCH',
            409,
          );
        }
        const next = { id: selectedJob, data: result };
        viewRef.current = next;
        setView(next);
        setConnectedAt(Date.now());
        setJobErrors((previous) => ({
          ...previous,
          [selectedJob]:
            result.phase === 'unavailable'
              ? 'Temporal status is unavailable. Live activity is not confirmed.'
              : null,
        }));
        const jobs = await api<{ jobs: HistoryJob[] }>('/jobs', undefined, controller.signal);
        if (!current()) return;
        setHistory(jobs.jobs);
        if (result.terminal || ['not_started', 'not_configured'].includes(result.phase)) {
          setStopRequests((previous) => ({ ...previous, [selectedJob]: false }));
          setActionErrors((previous) => ({ ...previous, [selectedJob]: null }));
          return;
        }
      } catch (error) {
        if (current())
          setJobErrors((previous) => ({ ...previous, [selectedJob]: errorMessage(error) }));
      }
      if (current()) timer = setTimeout(poll, 5000);
    };
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [selectedJob, generation]);
  async function start() {
    const chosen = targets.find((t) => t.id === target);
    if (startInFlight.current || !approved || !chosen?.policy) return;
    startInFlight.current = true;
    setStarting(true);
    setError(null);
    const request = pending.current || {
      request_id: id(),
      target,
      approved: true as const,
      policy: chosen.policy,
    };
    pending.current = request;
    save('megatron.launch', request);
    select(null);
    launchNavigation.current = navigation.current;
    try {
      const result = await api<Launch>('/launches', request);
      if (result.request_id !== request.request_id)
        throw new ApiError(
          'Launch confirmation belongs to another request.',
          'IDENTITY_MISMATCH',
          409,
        );
      setLaunch(result);
      setLaunchId(result.request_id);
      setApproved(false);
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      startInFlight.current = false;
      setStarting(false);
    }
  }
  async function stop(requestedId: string) {
    const displayed = viewRef.current;
    if (
      displayed.id !== requestedId ||
      displayed.data?.id !== requestedId ||
      !displayed.data.can_stop ||
      stopInFlight.current.has(requestedId)
    )
      return;
    const workflowId = displayed.data.diagnostics.workflow_id;
    stopInFlight.current.add(requestedId);
    setStopRequests((previous) => ({ ...previous, [requestedId]: true }));
    setActionErrors((previous) => ({ ...previous, [requestedId]: null }));
    try {
      const result = await api<{ job_id: string; status: string }>(
        `/jobs/${encodeURIComponent(requestedId)}/stop`,
        { job_id: requestedId, workflow_id: workflowId },
        undefined,
        35000,
      );
      if (
        result.job_id !== requestedId ||
        !['stop_requested', 'already_finished'].includes(result.status)
      )
        throw new ApiError('Stop could not be confirmed for this run.', 'STOP_UNCONFIRMED', 409);
      if (result.status === 'already_finished')
        setStopRequests((previous) => ({ ...previous, [requestedId]: false }));
      if (viewRef.current.id === requestedId) setGeneration((g) => g + 1);
    } catch (error) {
      setStopRequests((previous) => ({ ...previous, [requestedId]: false }));
      setActionErrors((previous) => ({ ...previous, [requestedId]: errorMessage(error) }));
    } finally {
      stopInFlight.current.delete(requestedId);
    }
  }
  function newRun() {
    select(null);
    setLaunchId(null);
    setLaunch(null);
    setApproved(false);
    pending.current = null;
    save('megatron.launch', null);
    setError(null);
  }
  const busy =
    starting ||
    !!(launchId && !launch) ||
    !!(launch && !['submitted', 'failed', 'exited', 'interrupted'].includes(launch.phase));
  return {
    targets,
    history: history.map((item) =>
      stopRequests[item.id] ? { ...item, temporal_status: 'Stop requested' } : item,
    ),
    target,
    setTarget,
    approved,
    setApproved,
    selectedJob,
    select,
    job: view.data,
    launch,
    starting: busy,
    stopping: !!(selectedJob && (stopRequests[selectedJob] || view.data?.stop_requested)),
    error: (selectedJob && (actionErrors[selectedJob] || jobErrors[selectedJob])) || error,
    connectedAt,
    start,
    stop,
    newRun,
    reconnect: () => setGeneration((g) => g + 1),
  };
}
