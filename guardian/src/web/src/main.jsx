import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Activity, AlertTriangle, ArrowUpRight, Check, ChevronDown, CircleHelp, Clock3, Cpu, Fingerprint, Gauge, Layers3, Network, Play, RotateCcw, Shield, ShieldAlert, ShieldCheck, Sparkles, Waves, Zap } from 'lucide-react';
import './style.css';

const PROTOCOL_VERSION = '2026-07-28';
function App() {
  const [capabilities, setCapabilities] = useState(null);
  const [connection, setConnection] = useState('connecting');
  const [demo, setDemo] = useState({ overview: null, events: [], loading: true });

  useEffect(() => {
    let cancelled = false;
    async function loadDashboard() {
      try {
        const [overviewResponse, timelineResponse] = await Promise.all([
          fetch('/api/overview'), fetch('/api/timeline?limit=80'),
        ]);
        if (!overviewResponse.ok || !timelineResponse.ok) throw new Error('Unified dashboard API is unavailable.');
        const [overviewData, timelineData] = await Promise.all([
          overviewResponse.json(), timelineResponse.json(),
        ]);
        if (!cancelled) setDemo({ overview: overviewData, events: timelineData.events || [], loading: false });
      } catch (error) {
        if (!cancelled) setDemo((current) => ({ ...current, loading: false, error: error.message }));
      }
    }
    loadDashboard();
    const timer = setInterval(loadDashboard, 3000);
    return () => { cancelled = true; clearInterval(timer); };
  }, []);

  useEffect(() => {
    let cancelled = false;
    async function connect() {
      try {
        const response = await fetch('/api/capabilities');
        if (!response.ok) throw new Error('Guardian capability endpoint is unavailable.');
        const caps = await response.json();
        if (cancelled) return;
        setCapabilities(caps);
        setConnection(caps.model_available ? 'ready' : 'unavailable');
      } catch (error) {
        if (!cancelled) setConnection('unavailable');
      }
    }
    connect();
    return () => { cancelled = true; };
  }, []);

  return (
    <div className="app-shell">
      <aside className="rail" aria-label="Guardian dashboard">
        <div className="brand-mark" aria-hidden="true"><Shield size={21} /></div>
        <div className="rail-line" />
        <div className="rail-button active" aria-label="Live pipeline"><Activity size={18} /></div>
        <div className="rail-spacer" />
        <div className="avatar" title="Guardian team">9</div>
      </aside>

      <main className="main">
        <header className="topbar">
          <div className="crumb"><span>Guardian</span><span className="crumb-slash">/</span><b>Model lab</b></div>
          <div className="top-right">
            <div className="live-status" role="status"><span className={`status-dot ${connection === 'ready' ? '' : 'off'}`} />
              {connection === 'connecting' ? 'Connecting to Guardian API' : connection === 'ready' ? 'Local model ready' : 'Model unavailable'}
            </div>
            <div className="top-divider" />
            <span className="protocol-chip">MCP {capabilities?.protocol_version || PROTOCOL_VERSION}</span>
          </div>
        </header>

        <div className="content">
          <section className="hero">
            <div className="hero-copy">
              <div className="eyebrow"><span className="eyebrow-dot" /> GUARDIAN INTELLIGENCE <span className="version">{capabilities?.model_version || '—'}</span></div>
              <h1>Trust, before action.</h1>
              <p>Guardian evaluates live Twin telemetry — signature, physical bounds, correlation and reputation — before the City Brain acts. This page refreshes every 3 seconds.</p>
              <div className="hero-tags"><span><Fingerprint size={14} /> Advisory only</span><span><Cpu size={14} /> Random Forest</span><span><Layers3 size={14} /> Synthetic model</span></div>
            </div>
            <div className="hero-art" aria-hidden="true">
              <div className="orbit orbit-one" /><div className="orbit orbit-two" />
              <div className="hero-core"><ShieldCheck size={32} /></div>
              <div className="orbit-node n1" /><div className="orbit-node n2" /><div className="orbit-node n3" />
              <div className="signal s1"><span>MCP</span><small>local tool</small></div>
              <div className="signal s2"><span>MODEL</span><small>shadow signal</small></div>
            </div>
          </section>

          <section className="demo-dashboard" aria-labelledby="demo-title">
            <div className="demo-header">
              <div><span className="section-kicker">LIVE PIPELINE</span><h2 id="demo-title">End-to-end demonstration</h2><p>Twin telemetry evaluated by Guardian security, validation, correlation, the saved model, and scoring. Live readings arrive via the Twin Kafka stream and Guardian verdicts are sent to the City Brain.</p></div>
              <div className="demo-health" role="status"><span className={`status-dot ${(demo.overview?.guardian_status === 'ready' || connection === 'ready') ? '' : 'off'}`} />Guardian {demo.overview?.guardian_status || (connection === 'connecting' || demo.loading ? 'loading' : connection === 'ready' ? 'ready' : 'unavailable')}<span className="demo-health-sep">·</span>RF {capabilities ? (capabilities.model_available ? 'available' : 'unavailable') : (connection === 'connecting' || demo.loading ? 'loading' : 'unavailable')}</div>
            </div>

            <div className="demo-metrics" aria-label="System overview">
              {[
                ['Processed readings', demo.overview?.processed_readings],
                ['Trusted', demo.overview?.trusted_readings],
                ['Suspicious', demo.overview?.suspicious_readings],
                ['Rejected', demo.overview?.rejected_readings],
                ['Active incidents', demo.overview?.active_simulated_incidents?.length],
              ].map(([label, count]) => <div className="demo-metric" key={label}><span>{label}</span><b>{count ?? (demo.loading ? '…' : '—')}</b></div>)}
            </div>

            <div className="demo-lower-grid">
              <div className="demo-reputation"><div className="demo-control-heading"><div><span className="section-kicker">LAYER E</span><h3>Sensor reputation</h3></div></div>{demo.overview?.sensor_reputation?.length ? <div className="reputation-list">{demo.overview.sensor_reputation.slice(-5).map((rep) => <div key={rep.sensor_id}><b>{rep.sensor_id}</b><span>{rep.decayed_flag_score.toFixed(2)} decayed · {rep.raw_flag_count} flags{rep.quarantined || rep.isolated ? ' · contained' : ''}</span></div>)}</div> : <p className="demo-empty compact">No sensor history yet.</p>}</div>
              <div className="demo-timeline"><div className="demo-control-heading"><div><span className="section-kicker">AUDIT TRACE</span><h3>Event timeline</h3></div></div>{demo.events.length ? <ol>{demo.events.slice(-9).map((event) => <li key={event.event_id}><time>{new Date(event.occurred_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</time><span>{event.event_type.replaceAll('_', ' ')}</span><small>{event.data?.sensor_id || event.reading_id || 'Guardian'}</small></li>)}</ol> : <p className="demo-empty compact">Events from the backend appear here in order.</p>}</div>
            </div>
          </section>

          <footer><span><span className="footer-mark"><Shield size={13} /></span> Guardian <span className="footer-sep">/</span> 9antra</span><span>LIVE TWIN PIPELINE <i /> Auto-refreshes every 3s</span><span className="footer-lock">MCP tool calls stay on this laptop</span></footer>
        </div>
      </main>
    </div>
  );
}

createRoot(document.getElementById('root')).render(<App />);
