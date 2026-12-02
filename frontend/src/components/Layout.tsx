import { Bell, Bot, Container, Gauge, HardDrive, LogOut, Menu, Settings, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'
import { api } from '../api'
import { Brand } from '../App'
import { clearLiveQueryCache } from '../hooks/useLiveQuery'

const links = [
  ['/', 'Overview', Gauge], ['/storage', 'Storage', HardDrive], ['/disks', 'Disks', HardDrive], ['/docker', 'Docker', Container], ['/alerts', 'Alerts', Bell], ['/sense', 'Ask SENSE', Bot], ['/settings', 'Settings', Settings],
] as const

type SenseConfig = { provider: string; model: string }

const providerLabel = (provider: string) =>
  provider === 'ollama' ? 'Ollama' : provider === 'openai_compatible' ? 'OpenAI-compatible' : 'AI'

export default function Layout({ onLogout }: { onLogout: () => void }) {
  const location = useLocation()
  const viewingSense = useRef(false)
  useEffect(() => { viewingSense.current = location.pathname === "/sense" }, [location.pathname])
  const [open, setOpen] = useState(false)
  const [monitoringConnected, setMonitoringConnected] = useState<boolean | null>(null)
  const [senseUnread, setSenseUnread] = useState(0)
  const [senseConfig, setSenseConfig] = useState<SenseConfig | null>(null)
  const [serverName, setServerName] = useState('')
  const firstNavLink = useRef<HTMLAnchorElement | null>(null)
  const openButton = useRef<HTMLButtonElement | null>(null)
  useEffect(() => {
    let active = true
    void api<{ server_name?: string }>('/api/settings/general')
      .then((general) => { if (active) setServerName(general?.server_name?.trim() ?? '') })
      .catch(() => undefined)
    return () => { active = false }
  }, [])
  useEffect(() => {
    if (!open) return
    firstNavLink.current?.focus()
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      setOpen(false)
      openButton.current?.focus()
    }
    document.addEventListener('keydown', closeOnEscape)
    return () => document.removeEventListener('keydown', closeOnEscape)
  }, [open])
  const browserNotices = useRef(false)
  const lastNoticeId = useRef<number | null>(null)
  const noticesInitialized = useRef(false)
  useEffect(() => {
    let active = true
    const renewActivity = () => {
      if (document.visibilityState === 'visible') {
        void api('/api/activity', { method: 'POST' })
          .then(() => { if (active) setMonitoringConnected(true) })
          .catch(() => { if (active) setMonitoringConnected(false) })
      }
    }
    const renewWhenVisible = () => { if (document.visibilityState === 'visible') renewActivity() }
    renewActivity()
    const timer = window.setInterval(renewActivity, 15_000)
    document.addEventListener('visibilitychange', renewWhenVisible)
    return () => {
      active = false
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', renewWhenVisible)
    }
  }, [])
  useEffect(() => {
    let active = true
    const refreshSenseConfig = () => {
      void api<{ provider?: string; model?: string; browser_notifications?: boolean }>('/api/settings/ai')
        .then((settings) => {
          if (!active) return
          browserNotices.current = Boolean(settings?.browser_notifications)
          setSenseConfig({ provider: settings?.provider ?? 'disabled', model: settings?.model ?? '' })
        })
        .catch(() => { if (active) setSenseConfig({ provider: 'unavailable', model: '' }) })
    }
    refreshSenseConfig()
    window.addEventListener('serversense:ai-settings-updated', refreshSenseConfig)
    const refresh = () => {
      void api<{ unread: number; items: Array<{ id: number; title: string; preview: string }> }>('/api/ai/notifications?unread_only=true')
        .then((result) => {
          if (!active) return
          setSenseUnread(result?.unread ?? 0)
          const newest = result?.items?.[0]
          if (noticesInitialized.current && newest && newest.id > (lastNoticeId.current ?? 0) && browserNotices.current && !(viewingSense.current && document.visibilityState === 'visible') && 'Notification' in window && Notification.permission === 'granted') {
            new Notification(newest.title, { body: newest.preview })
          }
          if (newest) lastNoticeId.current = newest.id
          noticesInitialized.current = true
        })
        .catch(() => undefined)
    }
    refresh()
    window.addEventListener('serversense:notifications-updated', refresh)
    const timer = window.setInterval(refresh, 5000)
    return () => {
      active = false
      window.clearInterval(timer)
      window.removeEventListener('serversense:notifications-updated', refresh)
      window.removeEventListener('serversense:ai-settings-updated', refreshSenseConfig)
    }
  }, [])
  const aiConfigured = Boolean(
    senseConfig && senseConfig.provider !== 'disabled' && senseConfig.provider !== 'unavailable' && senseConfig.model.trim(),
  )
  const senseStatus = aiConfigured
    ? { title: 'SENSE AI configured', detail: `${providerLabel(senseConfig!.provider)} · ${senseConfig!.model}` }
    : senseConfig?.provider === 'unavailable'
      ? { title: 'SENSE available', detail: 'AI configuration unavailable' }
      : senseConfig
        ? { title: 'SENSE available', detail: 'AI model not configured' }
        : { title: 'SENSE available', detail: 'Checking AI configuration…' }
  const logout = async () => {
    try {
      await api('/api/auth/logout', { method: 'POST' })
    } catch {
      // The local session view is cleared even if the server is unreachable.
    } finally {
      clearLiveQueryCache()
      onLogout()
    }
  }
  return <div className="app-shell">
    <aside className={open ? 'sidebar open' : 'sidebar'}>
      <div className="sidebar-head"><Brand /><button className="icon-button mobile-only" onClick={() => setOpen(false)} aria-label="Close navigation"><X /></button></div>
      <nav>{links.map(([to, label, Icon], index) => <NavLink key={to} ref={index === 0 ? firstNavLink : undefined} to={to} end={to === '/'} onClick={() => setOpen(false)}><Icon size={18} />{label}{label === 'Ask SENSE' && (senseUnread ? <span className="sense-unread">{senseUnread}</span> : <span className="ai-dot" />)}</NavLink>)}</nav>
      <div className="sidebar-foot"><div className="sense-status"><span className="status-dot good"/><div><strong>{senseStatus.title}</strong><small title={senseStatus.detail}>{senseStatus.detail}</small></div></div><button className="logout" onClick={logout}><LogOut size={17}/> Sign out</button></div>
    </aside>
    {open && <button type="button" className="sidebar-backdrop mobile-only" aria-hidden="true" tabIndex={-1} onClick={() => setOpen(false)} />}
    <main><header className="topbar"><button ref={openButton} className="icon-button mobile-only" onClick={() => setOpen(true)} aria-label="Open navigation" aria-expanded={open}><Menu /></button><div><span className="eyebrow">SERVER INTELLIGENCE</span><strong>{serverName || 'ServerSense'}</strong></div><span className={monitoringConnected === false ? "live offline" : "live"} aria-live="polite"><i/> {monitoringConnected == null ? "Checking monitoring" : monitoringConnected ? "Monitoring active" : "Connection interrupted"}</span></header><Outlet /></main>
  </div>
}
