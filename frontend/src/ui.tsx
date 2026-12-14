import * as Dialog from '@radix-ui/react-dialog'
import { AlertCircle, CheckCircle2, CirclePause, CircleHelp, LoaderCircle, X } from 'lucide-react'
import type { ReactNode } from 'react'
import { pretty } from './api'

const labels: Record<string, string> = { success: 'Success', ready: 'Ready', enabled: 'Enabled', disabled: 'Disabled', running: 'Running', pending: 'Queued', blocked: 'Blocked', failed: 'Failed', partial: 'Partial', unknown: 'Unknown outcome', skipped: 'Skipped', cancelled: 'Cancelled', incomplete: 'Incomplete', unavailable: 'Unavailable', unchanged: 'Unchanged', external: 'External scheduling', stopped: 'Stopped', degraded: 'Degraded' }
export function Status({ value }: { value: string }) {
  const good = ['success', 'ready', 'enabled'].includes(value)
  const bad = ['blocked', 'failed', 'partial', 'degraded'].includes(value)
  const moving = ['running', 'pending'].includes(value)
  const Icon = good ? CheckCircle2 : bad ? AlertCircle : moving ? LoaderCircle : value === 'unknown' ? CircleHelp : CirclePause
  return <span className={'status ' + (good ? 'good' : bad ? 'warning' : '')}><Icon size={14} />{labels[value] ?? value}</span>
}
export function Empty({ children }: { children: ReactNode }) { return <div className="empty">{children}</div> }
export function JsonView({ value }: { value: unknown }) { return <pre className="json-view">{pretty(value)}</pre> }
export function JsonEditor({ label, value, onChange, rows = 12 }: { label: string, value: string, onChange: (v: string) => void, rows?: number }) {
  return <label className="field">{label}<textarea className="code" spellCheck={false} rows={rows} value={value} onChange={e => onChange(e.target.value)} /></label>
}
export function Modal({ title, open, onClose, children, wide = false }: { title: string, open: boolean, onClose: () => void, children: ReactNode, wide?: boolean }) {
  return <Dialog.Root open={open} onOpenChange={v => !v && onClose()}><Dialog.Portal><Dialog.Overlay className="modal-overlay" /><Dialog.Content className={'modal ' + (wide ? 'wide' : '')} aria-describedby={undefined}><div className="modal-head"><Dialog.Title>{title}</Dialog.Title><Dialog.Close className="icon-button" aria-label="Close"><X size={20} /></Dialog.Close></div>{children}</Dialog.Content></Dialog.Portal></Dialog.Root>
}
export function ErrorLine({ error }: { error: string }) { return error ? <div className="error" role="alert"><AlertCircle size={18} /><span>{error}</span></div> : null }
