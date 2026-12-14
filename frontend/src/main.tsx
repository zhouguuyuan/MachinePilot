import React, { useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Activity, Box, CalendarClock, CircleHelp, Cpu, FolderOpen, LayoutDashboard, RefreshCw, Settings, ShieldCheck, Store } from 'lucide-react'
import { api, Json } from './api'
import { ErrorLine } from './ui'
import { ResourceDetail, ResourceList, ResourceWizard } from './resources'
import { ActivityPage, Automations, Marketplace, Overview, Plugins, Runtimes, SettingsPage } from './pages'
import { GettingStarted } from './onboarding'
import './style.css'

const navigation = [
  { id: 'overview', title: 'Overview', icon: LayoutDashboard, description: 'Your host and maintenance tasks in one place.' },
  { id: 'resources', title: 'Resources', icon: FolderOpen, description: 'Declare policies, permissions, and execution boundaries per resource.' },
  { id: 'automations', title: 'Automations', icon: CalendarClock, description: 'Traceable triggers and one scheduling owner.' },
  { id: 'plugins', title: 'Plugins', icon: Box, description: 'Eight management capabilities and your installed extensions.' },
  { id: 'marketplace', title: 'Marketplace', icon: Store, description: 'Known sources, pinned versions, and explicit permissions.' },
  { id: 'runtimes', title: 'Runtimes', icon: Cpu, description: 'Choose Harness and model providers independently.' },
  { id: 'activity', title: 'Activity', icon: Activity, description: 'Actual records, partial failures, and recoverable operations.' },
  { id: 'settings', title: 'Settings', icon: Settings, description: 'Local configuration, background status, and data locations.' },
]
function currentPage() { const id = location.hash.slice(1) || 'overview'; return navigation.some(p => p.id === id) ? id : 'overview' }

function App() {
  const [page, setPage] = useState(currentPage), [data, setData] = useState<Json>({}), [error, setError] = useState(''), [toast, setToast] = useState('')
  const [loading, setLoading] = useState(true), [wizard, setWizard] = useState(false), [detail, setDetail] = useState<Json | null>(null), [filter, setFilter] = useState('')
  const [wizardDefaults, setWizardDefaults] = useState<Json | undefined>()
  const selected = navigation.find(n => n.id === page)!
  const refresh = useCallback(async () => {
    setError('')
    try {
      const [overview, resources, plugins, automations, marketplace, runtimes, activity, settings] = await Promise.all(['/overview', '/resources', '/plugins', '/automations', '/marketplace', '/runtimes', '/activity', '/settings'].map(path => api(path)))
      setData({ overview, resources: resources.resources, plugins: plugins.plugins, automations: automations.automations, marketplace, runtimes, activity: activity.activity, settings })
      document.documentElement.dataset.theme = settings.preferences.theme
    } catch (e) { setError((e as Error).message) } finally { setLoading(false) }
  }, [])
  useEffect(() => { void refresh(); const change = () => setPage(currentPage()); window.addEventListener('hashchange', change); return () => window.removeEventListener('hashchange', change) }, [refresh])
  useEffect(() => {
    const events = new EventSource('/api/events')
    events.addEventListener('activity', (event) => { try { const values = JSON.parse((event as MessageEvent).data); setData(old => ({ ...old, activity: values, ...(old.overview ? { overview: { ...old.overview, activity: values.slice(0, 10) } } : {}) })) } catch { setError('Invalid activity stream format; refresh to reload') } })
    return () => events.close()
  }, [])
  useEffect(() => { if (!toast) return; const id = setTimeout(() => setToast(''), 6000); return () => clearTimeout(id) }, [toast])
  useEffect(() => {
    if (page !== 'overview') return
    const id = setInterval(() => { api('/overview').then(overview => setData(old => ({ ...old, overview }))).catch(e => setError(e.message)) }, 15000)
    return () => clearInterval(id)
  }, [page])
  const go = (id: string) => { location.hash = id }
  const refreshed = () => refresh()
  const addHealth = () => { setWizardDefaults({ id: 'host', name: 'Read-only host health' }); setWizard(true) }
  const addResource = () => { setWizardDefaults(undefined); setWizard(true) }
  return <div className="app-shell"><a className="skip-link" href="#main">Skip to main content</a><aside className="sidebar"><a className="brand" href="#overview"><span className="brand-symbol"><ShieldCheck size={25} /></span><span>MachinePilot<small>Local maintenance workbench</small></span></a><nav aria-label="Main navigation">{navigation.map(n => { const Icon = n.icon; return <a key={n.id} href={'#' + n.id} aria-current={page === n.id ? 'page' : undefined}><Icon size={19} /><span>{n.title}</span></a> })}</nav><div className="sidebar-foot"><span className="local-dot" />Local access only<p>Persistent policies. Per-resource permissions.<br />Execution requires your authorization.</p></div></aside><div className="workspace"><div className="topbar"><span><span className="connection-dot" />Local console</span><span>127.0.0.1 <ShieldCheck size={14} /></span></div><main id="main"><header className="page-heading"><div><h1>{selected.title}</h1><p>{selected.description}</p></div><button onClick={refreshed} aria-label="Refresh data"><RefreshCw size={16} />Refresh</button></header><ErrorLine error={error} />
    {loading && <div className="loading" role="status">Loading local policies and execution records…</div>}
    {!loading && !data.resources && <div className="empty"><h2>Cannot load the local platform</h2><p>Check that the service is running, inspect the error above, then refresh. Demo data will not replace missing results.</p><button onClick={refreshed}>Reload</button></div>}
    {data.resources && <>
      {data.resources.length === 0 && ['overview', 'resources'].includes(page) && <GettingStarted plugins={data.plugins} refresh={refreshed} addHealth={addHealth} />}
      {page === 'overview' && <Overview data={data.overview} plugins={data.plugins} resources={data.resources} select={id => { setFilter(id); go('resources') }} activity={() => go('activity')} />}
      {page === 'resources' && <ResourceList resources={data.resources} filter={filter} open={setDetail} add={addResource} />}
      {page === 'automations' && <Automations values={data.automations} refresh={refreshed} open={setDetail} notify={setToast} />}
      {page === 'plugins' && <Plugins plugins={data.plugins} refresh={refreshed} notify={setToast} />}
      {page === 'marketplace' && <Marketplace data={data.marketplace} refresh={refreshed} notify={setToast} />}
      {page === 'runtimes' && <Runtimes data={data.runtimes} refresh={refreshed} notify={setToast} />}
      {page === 'activity' && <ActivityPage values={data.activity} refresh={refreshed} notify={setToast} />}
      {page === 'settings' && <SettingsPage data={data.settings} refresh={refreshed} notify={setToast} />}
    </>}
    </main><footer className="main-footer"><span>MachinePilot / Local-first</span><span><CircleHelp size={14} />Unknown states stay unknown. Previews do not establish execution success.</span></footer></div>{wizard && <ResourceWizard plugins={data.plugins ?? []} defaults={wizardDefaults} onClose={() => setWizard(false)} onSaved={() => { setFilter(''); go('resources'); refreshed() }} />}{detail && <ResourceDetail resource={detail} onClose={() => setDetail(null)} refresh={refreshed} notify={setToast} />}{toast && <div className="toast" role="status">{toast}</div>}</div>
}

createRoot(document.getElementById('root')!).render(<React.StrictMode><App /></React.StrictMode>)
