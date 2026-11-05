export type Step = 'preparing' | 'investigating' | 'verifying' | 'reporting' | 'review';
export type Limits = {
  max_model_calls: number | null;
  max_target_requests: number | null;
  max_donor_reads: number | null;
  max_seconds: number | null;
};
export type Target = {
  id: string;
  name: string;
  description: string;
  available: boolean;
  reason?: string;
  model?: string;
  policy?: string;
  scope?: string;
  limits?: Limits;
};
export type HistoryJob = {
  id: string;
  target: string;
  created_at: string;
  temporal_status: string;
  step?: Step;
  phase?: string;
};
export type Job = HistoryJob & {
  step: Step;
  phase: string;
  message: string;
  terminal: boolean;
  can_stop: boolean;
  stop_requested?: boolean;
  model?: string;
  deadline?: number;
  limits: Limits;
  usage: { model_calls: number | null; target_requests: number | null; donor_reads: number | null };
  activity: { id: string; message: string }[];
  last_activity_at: number | null;
  diagnostics: { job_id: string; workflow_id: string; phase: string };
};
export type Launch = {
  request_id: string;
  target: string;
  created_at: string;
  phase: string;
  job_id: string | null;
  stage: string;
  message: string;
  code?: string;
  cleanup?: string;
  activity: { id: string; message: string; status: string }[];
};
export type Finding = {
  id: string;
  label: string;
  title: string;
  severity: string;
  verification: string;
  report_status: string;
  revision: number;
  caveats: string;
  cvss?: number;
};
export type Report = {
  id: string;
  revision: number;
  sha256: string;
  title: string;
  body: string;
  filename: string;
};
export type ReportData = {
  report_error?: { code: string; message: string };
  report: Report | null;
  findings: Finding[];
};
export type Decision = 'approved' | 'changes_requested' | 'rejected';
export type Review = {
  id: string;
  job_id: string;
  decision: Decision;
  notes: string;
  report_id: string;
  revision: number;
  sha256: string;
  at: string;
  actor: string;
};
export type LaunchRequest = { request_id: string; target: string; policy: string; approved: true };
