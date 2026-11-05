import type { ReactNode } from 'react';
import { Radar, LockKeyhole } from 'lucide-react';
export function Layout({ children }: { children: ReactNode }) {
  return (
    <div className="app-shell">
      <header className="masthead">
        <a className="brand" href="/" aria-label="Megatron home">
          <span className="brand-icon">
            <Radar size={23} />
          </span>
          megatron<span className="brand-caption">operator console</span>
        </a>
        <span className="local-label">
          <LockKeyhole size={13} /> private workspace
        </span>
      </header>
      <main>
        <section className="intro">
          <p className="eyebrow">AUTONOMOUS RESEARCH. HUMAN JUDGMENT.</p>
          <h1>Find the signal.</h1>
          <p>Investigate. Verify. Decide what leaves the room.</p>
        </section>
        {children}
      </main>
      <footer>
        <span>Temporal + modified Decepticon</span>
        <span>Scope first. Evidence always.</span>
      </footer>
    </div>
  );
}
