import { useState } from 'react'
import { CheckCircle2, HeartPulse, Play, ShieldCheck } from 'lucide-react'
import { api, Json } from './api'
import { ErrorLine } from './ui'

export function GettingStarted({ plugins, refresh, addHealth }: { plugins: Json[], refresh: () => void, addHealth: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const enabled = plugins.some(p => p.id === 'smart-health' && p.enabled)
  async function enableHealth() {
    setBusy(true); setError('')
    try { await api('/plugins/smart-health/action', { action: 'enable' }); refresh() }
    catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return <section className="getting-started" aria-labelledby="getting-started-title">
    <div className="getting-started-heading"><HeartPulse size={27} /><div><h2 id="getting-started-title">Start with a read-only health check</h2><p>No AI keys, file changes, or automatic scheduled tasks.</p></div></div>
    <ErrorLine error={error} />
    <ol className="getting-started-steps">
      <li><strong>Enable health plugin</strong><p>Add sampling capability without enabling resources automatically.</p>{enabled ? <span className="status good"><CheckCircle2 size={16} />Health plugin enabled</span> : <button disabled={busy} onClick={() => void enableHealth()}>{busy ? 'Enabling…' : 'Enable health plugin'}</button>}</li>
      <li><strong>Register a read-only resource</strong><p>The wizard supplies safe defaults. Confirmation leaves the resource disabled.</p><button className="primary" disabled={!enabled || busy} onClick={addHealth}>Add read-only health resource</button></li>
      <li><strong>Review, then explicitly run</strong><p>Open resource details: Discover → Enable resource → Preview → Run this plan. Then inspect the result in Activity.</p><span className="muted"><Play size={14} />The first check runs manually only</span></li>
    </ol>
    <p className="getting-started-boundary"><ShieldCheck size={16} />Linux requires working bubblewrap (bwrap) isolation. Missing dependencies or isolation denials produce errors, never automatic relaxation of safety boundaries.</p>
  </section>
}
