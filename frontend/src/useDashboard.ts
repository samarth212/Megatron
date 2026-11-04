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
    /* Job history also survives on the server. */
  }
}
const id = () =>
  'dash-' +
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
    n.toString(16).padStart(2, '0'),
  ).join('');
export function useDashboard() {
  const [targets, setTargets] = useState<Target[]>([]);
  const [history, setHistory] = useState<HistoryJob[]>([]);
  const [target, setTarget] = useState('seedmoney');
  const [approved, setApproved] = useState(false);
  const [selectedJob, selectJob] = useState<string | null>(
    () => new URLSearchParams(location.search).get('job') || stored('megatron.job', null),
  );
  const [job, setJob] = useState<Job | null>(null);
  const pending = useRef<LaunchRequest | null>(stored('megatron.launch', null));
  const [launchId, setLaunchId] = useState<string | null>(pending.current?.request_id || null);
  const [launch, setLaunch] = useState<Launch | null>(null);
  const [starting, setStarting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [connectedAt, setConnectedAt] = useState<number | null>(null);
  const [generation, setGeneration] = useState(0);
  const select = useCallback((value: string | null) => {
    selectJob(value);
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
        /* The selected job query owns the connection indicator. */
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
        setLaunch(result);
        setConnectedAt(Date.now());
        if (result.phase === 'submitted' && result.job_id) {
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
  const previousJob = useRef(selectedJob);
  useEffect(() => {
    if (previousJob.current !== selectedJob) {
      setJob(null);
      previousJob.current = selectedJob;
    }
    if (!selectedJob) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const result = await api<Job>(
          `/jobs/${encodeURIComponent(selectedJob)}`,
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setJob(result);
        setConnectedAt(Date.now());
        setError(null);
        if (result.phase === 'unavailable')
          setError(
            'Temporal status is unavailable. Saved evidence is still shown; job activity is not confirmed.',
          );
        const jobs = await api<{ jobs: HistoryJob[] }>('/jobs', undefined, controller.signal);
        if (controller.signal.aborted) return;
        setHistory(jobs.jobs);
        if (result.terminal) {
          setStopping(false);
          return;
        }
      } catch (error) {
        if (!controller.signal.aborted) setError(errorMessage(error));
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, 5000);
    };
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [selectedJob, generation]);
  async function start() {
    const chosen = targets.find((t) => t.id === target);
    if (starting || !approved || !chosen?.policy) return;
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
    try {
      const result = await api<Launch>('/launches', request);
      select(null);
      setLaunch(result);
      setLaunchId(result.request_id);
      setApproved(false);
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      setStarting(false);
    }
  }
  async function stop() {
    if (!selectedJob || stopping) return;
    setStopping(true);
    try {
      await api(`/jobs/${encodeURIComponent(selectedJob)}/stop`, {});
      setGeneration((g) => g + 1);
    } catch (error) {
      setStopping(false);
      setError(errorMessage(error));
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
    history,
    target,
    setTarget,
    approved,
    setApproved,
    selectedJob,
    select,
    job,
    launch,
    starting: busy,
    stopping,
    error,
    connectedAt,
    start,
    stop,
    newRun,
    reconnect: () => setGeneration((g) => g + 1),
  };
}
