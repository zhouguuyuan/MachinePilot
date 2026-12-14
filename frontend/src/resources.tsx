import { useEffect, useState } from 'react'
import { FolderPlus, Play, Search, Pause, Save, FileSearch } from 'lucide-react'
import { api, Json, pretty, resourceUrl } from './api'
import { Empty, ErrorLine, JsonEditor, JsonView, Modal, Status } from './ui'

export const names: Record<string, string> = { 'smart-clean': 'Smart clean', 'smart-git': 'Repository maintenance', 'smart-backup': 'Data backup', 'smart-health': 'Host health', 'smart-service': 'Service supervision', 'smart-organizer': 'File organization', 'smart-dependency': 'Dependency updates', 'smart-workspace': 'Workspaces' }
export const permissionNames: Record<string, string> = { read_content: 'Read file content', write: 'Modify authorized paths', trash: 'Recoverable quarantine', archive: 'Versioned archive', permanent_delete: 'Permanent deletion', ai: 'Call AI', network: 'Network access', backup: 'Write to backup repository', restore: 'Restore or undo', service_restart: 'Start / stop / restart specified services', dependency_update: 'Update dependency declarations and lockfiles', git_commit: 'Git commit', git_merge: 'Git merge', git_push: 'Git push', deploy: 'Deploy' }
const initial = { id: '', name: '', plugin: 'smart-health', path: null, enabled: false, policy: {}, permissions: { read_paths: [], write_paths: [] }, schedule: { owner: 'manual', trigger: 'manual', interval_seconds: 3600, timeout_seconds: 600, timezone: 'local', coalesce: true, debounce_seconds: 3 }, runtimes: {} }

export function ResourceWizard({ plugins, onClose, onSaved, defaults }: { plugins: Json[], onClose: () => void, onSaved: () => void, defaults?: Json }) {
  const [step, setStep] = useState(0)
  const [draft, setDraft] = useState<Json>(() => ({ ...structuredClone(initial), ...structuredClone(defaults ?? {}) }))
  const [policy, setPolicy] = useState('{}')
  const [paths, setPaths] = useState('{"read_paths": [], "write_paths": []}')
  const [runtimes, setRuntimes] = useState<Json>({ runtimes: {} })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const plugin = plugins.find(p => p.id === draft.plugin)
  useEffect(() => { api('/runtimes').then(setRuntimes).catch(e => setError(e.message)) }, [])
  async function choose(id: string) {
    setError('')
    try {
      const schema = await api('/plugins/' + id + '/schema')
      const defaults = Object.fromEntries(Object.entries(schema.properties ?? {}).filter(([, v]) => (v as Json).default !== undefined).map(([k, v]) => [k, (v as Json).default]))
      setPolicy(pretty(defaults)); setDraft({ ...draft, plugin: id, policy: defaults, permissions: { read_paths: [], write_paths: [] } })
    } catch (e) { setError((e as Error).message) }
  }
  useEffect(() => { void choose('smart-health') }, [])
  function next() {
    try {
      if (!/^[a-z][a-z0-9_-]{0,63}$/.test(draft.id)) throw new Error('Resource ID must start with a lowercase letter and contain only lowercase letters, digits, underscores, or hyphens, up to 64 characters')
      if (!draft.name.trim() || draft.name.length > 160) throw new Error('Name is required and must not exceed 160 characters')
      if (draft.path && !draft.path.startsWith('/')) throw new Error('Resource path must be absolute; host health may leave it blank')
      const parsedPolicy = JSON.parse(policy), parsedPaths = JSON.parse(paths)
      if (!parsedPolicy || typeof parsedPolicy !== 'object' || Array.isArray(parsedPolicy)) throw new Error('Persistent policy must be a JSON object, not an array or null')
      if (!parsedPaths || typeof parsedPaths !== 'object' || Array.isArray(parsedPaths)) throw new Error('Additional authorized paths must be a JSON object')
      setDraft({ ...draft, policy: parsedPolicy, permissions: { ...draft.permissions, ...parsedPaths } })
      setError(''); setStep(step + 1)
    } catch (e) { setError((e as Error).message) }
  }
  async function save() {
    setBusy(true); setError('')
    try { await api('/resources', { resource: { ...draft, policy: JSON.parse(policy), enabled: false } }); onSaved(); onClose() }
    catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return <Modal title="Add maintenance resource" open onClose={onClose} wide>
    <ol className="steps">{['Choose plugin', 'Declare policy', 'Permissions and scheduling', 'Confirm registration'].map((s, i) => <li key={s} aria-current={step === i ? 'step' : undefined} className={step === i ? 'current' : ''}>{i + 1}. {s}</li>)}</ol>
    <ErrorLine error={error} />
    {step === 0 && <div className="form-grid">
      <label className="field">Resource ID<input placeholder="e.g. downloads" value={draft.id} onChange={e => setDraft({ ...draft, id: e.target.value })} /><small>Start with a lowercase letter; use only letters, digits, underscores, or hyphens.</small></label>
      <label className="field">Name<input placeholder="e.g. Downloads organization" value={draft.name} onChange={e => setDraft({ ...draft, name: e.target.value })} /></label>
      <label className="field">Management plugin<select value={draft.plugin} onChange={e => void choose(e.target.value)}>{plugins.filter(p => p.type === 'management-plugin' && !p.removed).map(p => <option value={p.id} key={p.id}>{names[p.id] ?? p.name} ({p.id})</option>)}</select></label>
      <label className="field">Resource path<input placeholder="Absolute path; optional for host health" value={draft.path ?? ''} onChange={e => setDraft({ ...draft, path: e.target.value || null })} /></label>
      <div className="notice full">{plugin?.description}{plugin && !plugin.enabled && <p>This plugin is disabled. Register a disabled resource first, then enable the plugin on its page. Permissions are not expanded automatically.</p>}</div>
    </div>}
    {step === 1 && <><p className="muted">The plugin JSON Schema validates policies. This form declares intent without execution. Discover and preview actual resources after saving.</p><JsonEditor label="Persistent policy JSON" value={policy} onChange={setPolicy} rows={16} />{draft.plugin === 'smart-backup' && <p className="notice">Set repository and password_env or a restricted password_file. Inconsistent database copies are rejected by default. Backup targets must lie within an existing parent directory explicitly authorized in the next step.</p>}</>}
    {step === 2 && <><h3>Per-resource permissions</h3><p className="muted">Write, network, AI, and publication permissions default off. Policies do not replace permission grants. Reference keys through environment variables only.</p><div className="permission-grid">{Object.entries(permissionNames).map(([key, label]) => <label className="check" key={key}><input type="checkbox" checked={!!draft.permissions[key]} onChange={e => setDraft({ ...draft, permissions: { ...draft.permissions, [key]: e.target.checked } })} />{label}</label>)}</div>
      <JsonEditor label="Additional authorized paths JSON (reads outside the root, backup targets, etc.)" rows={4} value={paths} onChange={setPaths} />
      <div className="form-grid"><label className="field">Scheduling owner<select value={draft.schedule.owner} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, owner: e.target.value } })}><option value="manual">Manual only</option><option value="daemon">Platform daemon</option><option value="systemd">Existing systemd unit</option></select></label>
        <label className="field">Trigger<select value={draft.schedule.trigger} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, trigger: e.target.value } })}>{['manual', 'interval', 'cron', 'file', 'anomaly'].map(x => <option key={x}>{x}</option>)}</select></label>
        {draft.schedule.trigger === 'interval' && <label className="field">Interval (seconds)<input type="number" min="5" value={draft.schedule.interval_seconds} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, interval_seconds: Number(e.target.value) } })} /></label>}
        {draft.schedule.trigger === 'cron' && <label className="field">Cron (five fields)<input placeholder="0 3 * * *" value={draft.schedule.cron ?? ''} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, cron: e.target.value } })} /></label>}
        {draft.schedule.trigger === 'anomaly' && <label className="field">Anomaly source resource ID<input value={draft.schedule.event_source ?? ''} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, event_source: e.target.value } })} /></label>}
        {draft.schedule.owner === 'systemd' && <label className="field">Existing unit<input value={draft.schedule.unit ?? ''} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, unit: e.target.value } })} /></label>}
        <label className="field">Execution timeout (seconds)<input type="number" min="1" value={draft.schedule.timeout_seconds} onChange={e => setDraft({ ...draft, schedule: { ...draft.schedule, timeout_seconds: Number(e.target.value) } })} /></label>
      </div><h3>AI lifecycle (optional)</h3><div className="form-grid">{['bootstrap', 'operate', 'reconcile'].map(phase => <label className="field" key={phase}>{phase}<select value={draft.runtimes[phase] ?? ''} onChange={e => { const v = { ...draft.runtimes }; if (e.target.value) v[phase] = e.target.value; else delete v[phase]; setDraft({ ...draft, runtimes: v }) }}><option value="">No AI Runtime</option>{Object.keys(runtimes.runtimes ?? {}).map(id => <option key={id}>{id}</option>)}</select></label>)}</div></>}
    {step === 3 && <><div className="notice">Registration always leaves the resource disabled. Discover and review its plan in resource details, then explicitly enable it. Configured permissions continue to apply only to this resource, not others.</div><JsonView value={{ ...draft, policy: JSON.parse(policy), enabled: false }} /></>}
    <div className="modal-foot"><button onClick={step ? () => setStep(step - 1) : onClose}>{step ? 'Back' : 'Cancel'}</button>{step < 3 ? <button className="primary" onClick={next}>Next</button> : <button className="primary" onClick={() => void save()} disabled={busy}>{busy ? 'Registering…' : 'Register disabled resource'}</button>}</div>
  </Modal>
}

export function ResourceDetail({ resource, onClose, refresh, notify }: { resource: Json, onClose: () => void, refresh: () => Promise<void>, notify: (s: string) => void }) {
  const [tab, setTab] = useState('strategy')
  const [plan, setPlan] = useState<Json | null>(null)
  const [output, setOutput] = useState<unknown>(resource.latest ?? null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [configuration, setConfiguration] = useState(pretty(resource))
  const [action, setAction] = useState('operate')
  const [runId, setRunId] = useState('')
  const [proposalTarget, setProposalTarget] = useState<number | null>(null)
  const [proposalId, setProposalId] = useState('')
  const [proposalPolicy, setProposalPolicy] = useState('{}')
  const native = resource.origin === 'existing-engine'
  async function perform(kind: string) {
    setError(''); setBusy(true)
    try {
      let result: Json
      if (kind === 'save') {
        const value = JSON.parse(configuration)
        for (const key of ['origin', 'editable', 'isolation', 'latest']) delete value[key]
        result = await api(resourceUrl(resource.id, 'save'), { resource: value, revision: resource.revision })
        setPlan(null); notify('Configuration saved; old plans invalidated'); await refresh(); onClose()
      } else if (kind === 'register-proposal') {
        if (proposalTarget === null || !proposalId) throw new Error('Select a proposal and enter a new resource ID')
        result = await api(resourceUrl(resource.id, 'proposal/' + proposalTarget), { id: proposalId, name: proposalId, policy: JSON.parse(proposalPolicy) })
        notify('Proposal registered as a disabled resource without inherited write, AI, or publication permissions'); setProposalTarget(null); refresh()
      } else if (kind === 'accept-structure') {
        result = await api(resourceUrl(resource.id, 'accept-structure'), { directories: plan?.snapshot.structure, confirm: true })
        setPlan(null); notify('Directory structure approved. Preview again; cleanup has not run')
      } else if (kind === 'bootstrap' || kind === 'reconcile') {
        result = await api(resourceUrl(resource.id, 'propose'), { phase: kind })
        if (result.agent?.status === 'success') {
          setConfiguration(pretty({ ...resource, policy: result.agent.output.policy, enabled: false }))
          notify('Policy proposal loaded into the editor, not saved or authorized. Saving leaves the resource disabled')
        }
      } else if (kind === 'enabled') {
        result = await api(resourceUrl(resource.id, 'enabled'), { enabled: !resource.enabled, revision: resource.revision })
        if (result.status === 'blocked' || result.status === 'failed') throw new Error(pretty(result))
        notify(resource.enabled ? 'Resource paused' : 'Resource enabled'); await refresh(); onClose()
      } else {
        if (kind === 'run' && (!plan || !['ready', 'unchanged'].includes(plan.status))) throw new Error('Preview and review the current action first')
        result = await api(resourceUrl(resource.id, kind), kind === 'run' ? { action, preview_id: plan?.preview_id } : { action })
        if (kind === 'plan') { setPlan(result); setRunId('') }
        if (kind === 'run') { setPlan(null); setRunId(result.run_id); notify('Task queued:' + result.run_id); refresh() }
      }
      setOutput(result); setTab('output')
    } catch (e) {
      if (kind === 'run') setPlan(null)
      setError((e as Error).message)
    } finally { setBusy(false) }
  }
  return <Modal title={resource.name ?? resource.id} open onClose={onClose} wide><div className="detail-summary"><Status value={resource.enabled ? 'enabled' : 'disabled'} /><span>{names[resource.plugin] ?? resource.plugin}</span><span>{native ? 'Existing engine / systemd owner' : 'Isolated resource worker'}</span></div><p className="path">{resource.path ?? 'Host-level resource'}</p><ErrorLine error={error} />
    <div className="toolbar"><button disabled={busy} onClick={() => void perform('discover')}><Search size={16} />Discover</button><button disabled={busy} onClick={() => void perform('plan')}><FileSearch size={16} />Preview</button><button className="primary" disabled={busy || !resource.enabled || !plan || !['ready', 'unchanged'].includes(plan.status)} onClick={() => void perform('run')}><Play size={16} />Run this plan</button>{(!native || resource.id.startsWith('clean:')) && <button disabled={busy} onClick={() => void perform('enabled')}><Pause size={16} />{resource.enabled ? 'Pause resource' : 'Enable resource'}</button>}</div>
    {!native && <div className="toolbar"><button disabled={busy || !resource.permissions.ai || !resource.runtimes.bootstrap} onClick={() => void perform('bootstrap')}>AI initial policy</button><button disabled={busy || !resource.permissions.ai || !resource.runtimes.reconcile} onClick={() => void perform('reconcile')}>AI focused review</button><span className="muted">Requires explicit AI permission and the corresponding phase Runtime. Proposals are not saved automatically.</span></div>}
    {resource.plugin === 'smart-clean' && plan?.snapshot?.unknown_directories?.length > 0 && <div className="notice">New directories are outside cleanup scope: {plan?.snapshot.unknown_directories.join(', ')}. Approval subjects these directories to existing retention and cleanup permissions.<button disabled={busy} onClick={() => void perform('accept-structure')}>Approve this directory structure</button></div>}
    {runId && <p role="status">Task queued:{runId}</p>}
    {!native && resource.plugin === 'smart-backup' && <label className="field inline">Backup action<select value={action} onChange={e => { setAction(e.target.value); setPlan(null) }}>{['operate', 'init', 'snapshots', 'check', 'restore', 'retain'].map(a => <option key={a}>{a}</option>)}</select></label>}
    <div className="tabs">{[['strategy', 'Policy and permissions'], ['output', 'Discovery / plan / result'], ...(!native ? [['edit', 'Edit resource']] : [])].map(([id, name]) => <button key={id} aria-pressed={tab === id} onClick={() => setTab(id)}>{name}</button>)}</div>
    {tab === 'strategy' && <><JsonView value={native ? resource.policy : { policy: resource.policy, permissions: resource.permissions, schedule: resource.schedule, runtimes: resource.runtimes }} />{native && <div className="notice">This resource reads the original policy without duplicating permission grants. Domain configuration retains its schema and gates. Pause/resume Git from Automations without implicitly changing per-repository publication modes.</div>}</>}
    {tab === 'output' && (output ? <JsonView value={output} /> : <Empty>No discovery or plan yet. Choose Discover to inspect actual resources and Preview to review intended actions.</Empty>)}
    {tab === 'output' && resource.plugin === 'smart-workspace' && (output as Json)?.proposals?.length > 0 && <section><h3>Create proposed resources from associations</h3>{(output as Json).proposals.map((p: Json, i: number) => <div className="notice" key={i}><strong>{names[p.target_plugin]}</strong><p className="path">{p.path}</p><p>{p.reason}</p><button onClick={() => { setProposalTarget(i); setProposalPolicy(p.target_plugin === 'smart-git' ? '{"mode":"review"}' : p.target_plugin === 'smart-backup' ? '{"repository":"enter-an-explicit-backup-target"}' : '{}') }}>Configure this proposal</button></div>)}{proposalTarget !== null && <><label className="field">New resource ID<input value={proposalId} onChange={e => setProposalId(e.target.value)} /></label><JsonEditor label="Receiving plugin policy JSON" value={proposalPolicy} onChange={setProposalPolicy} rows={6} /><p className="muted">New resources always start disabled and inherit no workspace permissions or Runtimes. Virtual-environment proposals are for review, not proof of safe deletion. Receiving plugins repeat their own protection checks.</p><button disabled={busy} onClick={() => void perform('register-proposal')}>Register disabled proposal</button></>}</section>}
    {tab === 'edit' && <><p className="muted">Preserve id and edit against the Schema. Path or permission changes invalidate old plans. enabled=true still requires permission checks; use Enable resource for preflight validation.</p><JsonEditor label="Resource configuration JSON" value={configuration} onChange={setConfiguration} rows={20} /><button disabled={busy} className="primary" onClick={() => void perform('save')}><Save size={16} />Save configuration</button></>}
    <div className="modal-foot"><span className="muted">{busy ? 'Calling the actual executor…' : resource.id}</span><button onClick={onClose}>Close</button></div>
  </Modal>
}

export function ResourceList({ resources, filter, open, add }: { resources: Json[], filter: string, open: (r: Json) => void, add: () => void }) {
  const [query, setQuery] = useState('')
  const [plugin, setPlugin] = useState(filter)
  useEffect(() => setPlugin(filter), [filter])
  const values = resources.filter(r => (!plugin || r.plugin === plugin) && (r.name + r.id + r.path).toLowerCase().includes(query.toLowerCase()))
  return <><div className="toolbar"><label className="search"><Search size={17} /><input aria-label="Search resources" placeholder="Search names, paths, or repositories" value={query} onChange={e => setQuery(e.target.value)} /></label><select aria-label="Filter plugins" value={plugin} onChange={e => setPlugin(e.target.value)}><option value="">All plugins</option>{Object.entries(names).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select><button className="primary push" onClick={add}><FolderPlus size={16} />Add resource</button></div>
    {!values.length ? <Empty><h3>No matching maintenance resources</h3><p>Declare policies and permissions when adding resources; they default to disabled. Existing Clean/Git engines read their original registries directly.</p><button onClick={add}>Add resource</button></Empty> : <div className="resource-list">{values.map(r => <button className="resource-row" key={r.id} onClick={() => open(r)}><span className="resource-icon">{r.plugin === 'smart-git' ? 'Git' : 'Directory'}</span><span className="resource-title"><strong>{r.name ?? r.id}</strong><span className="path">{r.path ?? 'Host-level resource'}</span></span><span>{names[r.plugin] ?? r.plugin}</span><span className="owner">{r.schedule.owner === 'systemd' ? 'systemd' : r.schedule.owner === 'daemon' ? 'Platform scheduling' : 'Manual'}</span><Status value={r.enabled ? 'enabled' : 'disabled'} /></button>)}</div>}
  </>
}
