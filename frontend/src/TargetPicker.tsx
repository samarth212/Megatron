import { ArrowUpRight, ShieldCheck, Timer, Cpu } from 'lucide-react';
import type { Target } from './types';
export const modelName = (name?: string) =>
  name === 'glm-5.3-uncensored' ? 'GLM 5.3 Uncensored' : name || 'Configured model';
export function TargetPicker({
  targets,
  selected,
  onSelect,
  approved,
  onApprove,
  onStart,
  busy,
}: {
  targets: Target[];
  selected: string;
  onSelect: (id: string) => void;
  approved: boolean;
  onApprove: (approved: boolean) => void;
  onStart: () => void;
  busy: boolean;
}) {
  const target = targets.find((t) => t.id === selected);
  return (
    <section className="panel" aria-labelledby="target-title">
      <div className="panel-heading">
        <h2 id="target-title">
          <span className="section-number">01</span>New investigation
        </h2>
        <span className="pill">
          <ShieldCheck size={12} /> Read-only
        </span>
      </div>
      <label className="label" htmlFor="target">
        Target
      </label>
      <select
        id="target"
        value={selected}
        disabled={busy}
        onChange={(e) => onSelect(e.target.value)}
      >
        {targets.map((t) => (
          <option key={t.id} value={t.id}>
            {t.name}
          </option>
        ))}
      </select>
      <p className="muted" style={{ fontSize: 13, marginTop: 10 }}>
        {target?.description || 'Loading your configured targets…'}
      </p>
      {target?.available ? (
        <>
          <div className="metadata">
            <span>
              <Cpu size={14} />
              {modelName(target.model)}
            </span>
            <span>
              <Timer size={14} />
              {Math.floor((target.limits?.max_seconds || 0) / 60)} minute maximum
            </span>
          </div>
          <details>
            <summary>Scope & run limits</summary>
            <div className="scope">{target.scope}</div>
            <p>
              {target.limits?.max_model_calls} model requests · {target.limits?.max_target_requests}{' '}
              target requests · {target.limits?.max_donor_reads} donor reads
            </p>
          </details>
          <label className="approval">
            <input
              type="checkbox"
              checked={approved}
              disabled={busy}
              onChange={(e) => onApprove(e.target.checked)}
            />
            <span>I authorize one read-only investigation within this scope and these limits.</span>
          </label>
        </>
      ) : (
        <p className="notice" role="status" style={{ marginTop: 20 }}>
          {target?.reason || 'Checking local setup…'}
        </p>
      )}
      <div className="start-row">
        <small>
          Independent verification included.
          <br />
          You decide what happens to the report.
        </small>
        <button
          className="primary"
          onClick={onStart}
          disabled={!target?.available || !approved || busy}
        >
          {busy ? 'Starting…' : 'Start investigation'}
          <ArrowUpRight size={16} />
        </button>
      </div>
    </section>
  );
}
