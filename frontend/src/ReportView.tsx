import { useEffect, useState } from 'react';
import Markdown from 'react-markdown';
import { ArrowDownToLine, ChevronDown, ShieldCheck } from 'lucide-react';
import { api, errorMessage } from './api';
import { ProofView, type Proof } from './ProofView';
import type { Finding, ReportData } from './types';
export function SafeMarkdown({ body }: { body: string }) {
  return (
    <div className="markdown">
      <Markdown
        skipHtml
        disallowedElements={['img', 'iframe', 'script', 'style']}
        components={{
          a: ({ href, children }) =>
            href && /^https?:\/\//i.test(href) ? (
              <a href={href} target="_blank" rel="noreferrer noopener">
                {children}
              </a>
            ) : (
              <span className="artifact-reference">{children}</span>
            ),
        }}
      >
        {body}
      </Markdown>
    </div>
  );
}
function FindingCard({ finding, jobId }: { finding: Finding; jobId: string }) {
  const [body, setBody] = useState<string | null>(null);
  const [proof, setProof] = useState<Proof[]>([]);
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!open || body) return;
    const controller = new AbortController();
    api<{ body: string; evidence: Proof[] }>(
      `/jobs/${jobId}/documents/${finding.id}`,
      undefined,
      controller.signal,
    )
      .then((data) => {
        setBody(data.body);
        setProof(data.evidence || []);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorMessage(e));
      });
    return () => controller.abort();
  }, [open, body, jobId, finding.id]);
  return (
    <article className="finding">
      <div className="row">
        <span className={`severity ${finding.severity}`}>{finding.severity}</span>
        <span className={`pill ${finding.verification === 'verified' ? '' : 'warning'}`}>
          <ShieldCheck size={11} />
          {finding.verification.replaceAll('_', ' ')}
        </span>
      </div>
      <h3>{finding.title}</h3>
      {finding.cvss != null && (
        <p className="tiny muted">
          CVSS {finding.cvss} · revision {finding.revision}
        </p>
      )}
      {finding.caveats && <p className="finding-caveats">{finding.caveats}</p>}
      <button className="ghost" onClick={() => setOpen(!open)} aria-expanded={open}>
        Evidence & finding details
        <ChevronDown size={13} />
      </button>
      {open && (
        <div>
          {error ? (
            <p role="alert" className="error">
              {error}
            </p>
          ) : body ? (
            <>
              <SafeMarkdown body={body} />
              <ProofView items={proof} jobId={jobId} documentId={finding.id} />
            </>
          ) : (
            <p role="status" className="muted">
              Loading finding…
            </p>
          )}
        </div>
      )}
    </article>
  );
}
export function ReportView({ data, jobId }: { data: ReportData; jobId: string }) {
  const [showReport, setShowReport] = useState(true);
  const report = data.report;
  function download() {
    if (!report) return;
    const url = URL.createObjectURL(new Blob([report.body], { type: 'text/markdown' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = report.filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return (
    <section className="panel" aria-labelledby="report-title">
      <div className="panel-heading">
        <h2 id="report-title">
          <span className="section-number">03</span>The assessment
        </h2>
        {report && (
          <button className="ghost" onClick={download}>
            <ArrowDownToLine size={13} />
            Download
          </button>
        )}
      </div>
      {data.report_error && (
        <div className="notice" role="alert">
          <span>
            {data.report_error.message}
            <details>
              <summary>Details</summary>
              {data.report_error.code}
            </details>
          </span>
        </div>
      )}
      <p className="muted report-intro">
        Verification is evidence, not a guarantee. Review the controls, limits, and recommendations
        below.
      </p>
      {data.findings.length ? (
        <div className="findings">
          {data.findings.map((f) => (
            <FindingCard key={f.id + f.revision} finding={f} jobId={jobId} />
          ))}
        </div>
      ) : (
        <div className="empty">
          No candidate findings recorded. Read the coverage and limitations.
        </div>
      )}
      {report ? (
        <>
          <button
            className="report-toggle ghost"
            onClick={() => setShowReport(!showReport)}
            aria-expanded={showReport}
          >
            {showReport ? 'Hide' : 'Read'} full assessment
            <ChevronDown size={13} />
          </button>
          {showReport && <SafeMarkdown body={report.body} />}
        </>
      ) : (
        <p role="status" className="muted">
          No assessment file is available for this run.
        </p>
      )}
    </section>
  );
}
