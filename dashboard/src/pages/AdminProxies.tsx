import { useState, useEffect, useMemo } from 'react'
import { AdminLayout } from '../components/layout/AdminLayout'
import {
  ShieldCheck, Globe, RefreshCw, Zap, CheckCircle2,
  XCircle, Server, ChevronDown, ChevronUp,
  ArrowRightLeft, Check, Sparkles, Unlink, UserMinus, Search, X,
  Ban, RotateCcw, CloudDownload, Activity, AlertTriangle
} from 'lucide-react'
import { clsx } from 'clsx'
import {
  getAdminProxies,
  testAdminProxy,
  toggleAdminNetworkMode,
  getAdminProxyBoundUsers,
  unbindAllAdminProxies,
  unbindUserAdminProxies,
  disableAdminProxies,
  enableAdminProxies,
  syncAdminProxies,
  checkNowAdminProxies,
  type ProxyCardInfo,
  type NetworkMode,
  type BoundProxyUser,
  type ProxiesStatusResponse
} from '../lib/botApi'
import toast from 'react-hot-toast'

type StatusFilter = 'all' | 'active' | 'new' | 'disabled'

function formatShortTime(iso?: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (isNaN(d.getTime())) return '—'
  return d.toLocaleTimeString('ar-SA', { hour: '2-digit', minute: '2-digit' })
}

export function AdminProxiesPage() {
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [checkingAll, setCheckingAll] = useState(false)

  const [proxies, setProxies] = useState<ProxyCardInfo[]>([])
  const [totalCastles, setTotalCastles] = useState(0)
  const [totalUsers, setTotalUsers] = useState(0)
  const [residentialCount, setResidentialCount] = useState(0)
  const [freeCount, setFreeCount] = useState(0)
  const [activeCount, setActiveCount] = useState(0)
  const [newCount, setNewCount] = useState(0)
  const [disabledCount, setDisabledCount] = useState(0)
  const [systemicWarning, setSystemicWarning] = useState(false)
  const [lastCheck, setLastCheck] = useState<ProxiesStatusResponse['last_check']>(undefined)
  const [networkMode, setNetworkMode] = useState<NetworkMode>('residential')
  const [serverIp, setServerIp] = useState<string>('')

  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all')
  const [selectedKeys, setSelectedKeys] = useState<Set<string>>(new Set())
  const [testingKey, setTestingKey] = useState<string | null>(null)
  const [enablingKey, setEnablingKey] = useState<string | null>(null)
  const [testResults, setTestResults] = useState<Record<string, { ok: boolean; ping?: number; msg: string }>>({})
  const [expandedKeys, setExpandedKeys] = useState<Set<string>>(new Set())

  // Evict Modal State (single or bulk)
  const [evictModalKeys, setEvictModalKeys] = useState<string[]>([])
  const [isEvicting, setIsEvicting] = useState(false)

  // Mode Switch Modal State
  const [showConfirmModal, setShowConfirmModal] = useState(false)
  const [targetMode, setTargetMode] = useState<NetworkMode | null>(null)
  const [isToggling, setIsToggling] = useState(false)

  // Unbind All & User Modals State
  const [showUnbindAllModal, setShowUnbindAllModal] = useState(false)
  const [isUnbindingAll, setIsUnbindingAll] = useState(false)
  const [showUnbindUserModal, setShowUnbindUserModal] = useState(false)
  const [boundUsers, setBoundUsers] = useState<BoundProxyUser[]>([])
  const [loadingBoundUsers, setLoadingBoundUsers] = useState(false)
  const [userSearch, setUserSearch] = useState('')
  const [confirmingUid, setConfirmingUid] = useState<string | null>(null)
  const [unbindingUid, setUnbindingUid] = useState<string | null>(null)

  const fetchProxies = async (isManual = false) => {
    if (isManual) setRefreshing(true)
    try {
      const data = await getAdminProxies()
      const list = data.proxies_list || []
      setProxies(list)
      setTotalCastles(data.total_bound_castles || 0)
      setTotalUsers(data.total_bound_users || 0)
      setResidentialCount(data.residential_count || 0)
      setFreeCount(data.free_count || 0)
      setActiveCount(data.active_count ?? list.filter(p => p.status === 'active').length)
      setNewCount(data.new_count ?? list.filter(p => p.status === 'new').length)
      setDisabledCount(data.disabled_count ?? list.filter(p => p.status === 'disabled').length)
      setSystemicWarning(Boolean(data.systemic_warning))
      setLastCheck(data.last_check)
      if (data.server_ip) setServerIp(data.server_ip)

      // تنظيف التحديد من أي بروكسي أصبح معطّلاً أو اختفى
      const selectableSet = new Set(
        list.filter(p => p.status !== 'disabled').map(p => p.proxy_key || `${p.ip}:${p.port}`)
      )
      setSelectedKeys(prev => {
        if (prev.size === 0) return prev
        const next = new Set<string>()
        prev.forEach(k => { if (selectableSet.has(k)) next.add(k) })
        return next
      })

      const rawMode = (data.network_mode || (data.enabled ? 'residential' : 'direct')) as NetworkMode
      const normalizedMode = rawMode === 'socks5' ? 'residential' : rawMode
      setNetworkMode(normalizedMode)
    } catch {
      toast.error('تعذر جلب بيانات البروكسيات')
    } finally {
      setLoading(false)
      if (isManual) setRefreshing(false)
    }
  }

  useEffect(() => {
    fetchProxies()
  }, [])

  const filteredProxies = useMemo(() => {
    if (statusFilter === 'all') return proxies
    return proxies.filter(p => (p.status || 'active') === statusFilter)
  }, [proxies, statusFilter])

  const visibleSelectableKeys = useMemo(
    () => filteredProxies.filter(p => p.status !== 'disabled').map(p => p.proxy_key || `${p.ip}:${p.port}`),
    [filteredProxies]
  )

  const allVisibleSelected = visibleSelectableKeys.length > 0 && visibleSelectableKeys.every(k => selectedKeys.has(k))

  const toggleSelectKey = (key: string) => {
    setSelectedKeys(prev => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  const toggleSelectAllVisible = () => {
    setSelectedKeys(prev => {
      const next = new Set(prev)
      if (allVisibleSelected) {
        visibleSelectableKeys.forEach(k => next.delete(k))
      } else {
        visibleSelectableKeys.forEach(k => next.add(k))
      }
      return next
    })
  }

  const handleTestProxy = async (p: ProxyCardInfo) => {
    const key = p.proxy_key || `${p.ip}:${p.port}`
    setTestingKey(key)
    try {
      const result = await testAdminProxy(p.full_url)
      setTestResults(prev => ({ ...prev, [key]: result }))
      if (result.ok) {
        toast.success(`متصل (${result.ping}ms)`)
      } else if (result.disabled_now) {
        toast.error(`تعطّل البروكسي وتم إخلاؤه (${result.msg})`)
        fetchProxies()
      } else {
        toast.error(`فشل: ${result.msg}`)
      }
    } catch {
      setTestResults(prev => ({ ...prev, [key]: { ok: false, msg: 'فشل الفحص' } }))
      toast.error('تعذر فحص البروكسي')
    } finally {
      setTestingKey(null)
    }
  }

  const handleSyncProvider = async () => {
    setSyncing(true)
    try {
      const res = await syncAdminProxies()
      toast.success(res.message || 'تم التحديث من المزود')
      fetchProxies()
    } catch (err: any) {
      toast.error(err.message || 'فشل التحديث من المزود')
    } finally {
      setSyncing(false)
    }
  }

  const handleCheckAll = async () => {
    setCheckingAll(true)
    try {
      const res = await checkNowAdminProxies()
      if (res.summary?.systemic) {
        toast.error(res.message || 'عطل شبكة عام — لم يُعطّل أي بروكسي')
      } else {
        toast.success(res.message || 'اكتمل الفحص')
      }
      fetchProxies()
    } catch (err: any) {
      toast.error(err.message || 'فشل فحص البروكسيات')
    } finally {
      setCheckingAll(false)
    }
  }

  const handleConfirmEvict = async () => {
    if (evictModalKeys.length === 0) return
    setIsEvicting(true)
    try {
      const res = await disableAdminProxies(evictModalKeys)
      toast.success(res.message || 'تم الإخلاء بنجاح')
      setEvictModalKeys([])
      setSelectedKeys(prev => {
        const next = new Set(prev)
        evictModalKeys.forEach(k => next.delete(k))
        return next
      })
      fetchProxies()
    } catch (err: any) {
      toast.error(err.message || 'فشل إخلاء البروكسي')
    } finally {
      setIsEvicting(false)
    }
  }

  const handleEnableProxy = async (key: string) => {
    setEnablingKey(key)
    try {
      const res = await enableAdminProxies([key])
      const detail = res.results?.[key]
      if (res.enabled?.includes(key)) {
        toast.success(`تم التفعيل (${detail?.ping ?? 0}ms)`)
      } else {
        toast.error(detail ? `بقي معطّلاً: ${detail.msg}` : 'فشل الفحص — بقي معطّلاً')
      }
      fetchProxies()
    } catch (err: any) {
      toast.error(err.message || 'فشل إعادة التفعيل')
    } finally {
      setEnablingKey(null)
    }
  }

  const handleConfirmToggle = async () => {
    if (!targetMode) return
    setIsToggling(true)
    try {
      const res = await toggleAdminNetworkMode(targetMode)
      setNetworkMode(targetMode)
      setShowConfirmModal(false)
      toast.success(res.message || 'تم تحديث النمط')
      fetchProxies()
    } catch (err: any) {
      toast.error(err.message || 'فشل تحديث النمط')
    } finally {
      setIsToggling(false)
    }
  }

  const openUnbindUserModal = async () => {
    setShowUnbindUserModal(true)
    setUserSearch('')
    setConfirmingUid(null)
    setLoadingBoundUsers(true)
    try {
      const res = await getAdminProxyBoundUsers()
      setBoundUsers(res.users || [])
    } catch (err: any) {
      toast.error(err.message || 'تعذر جلب المستخدمين')
    } finally {
      setLoadingBoundUsers(false)
    }
  }

  const handleConfirmUnbindAll = async () => {
    setIsUnbindingAll(true)
    try {
      const res = await unbindAllAdminProxies()
      setShowUnbindAllModal(false)
      toast.success(res.message || 'تم فك ربط جميع القلاع')
      fetchProxies()
    } catch (err: any) {
      toast.error(err.message || 'فشل فك ربط القلاع')
    } finally {
      setIsUnbindingAll(false)
    }
  }

  const handleUnbindUser = async (user: BoundProxyUser) => {
    setUnbindingUid(user.uid)
    try {
      const res = await unbindUserAdminProxies(user.uid)
      setBoundUsers(prev => prev.filter(u => u.uid !== user.uid))
      setConfirmingUid(null)
      toast.success(res.message || `تم فك ربط ${user.username}`)
      fetchProxies()
    } catch (err: any) {
      toast.error(err.message || 'فشل فك ربط المستخدم')
    } finally {
      setUnbindingUid(null)
    }
  }

  const filteredBoundUsers = useMemo(() => {
    const q = userSearch.trim().toLowerCase()
    if (!q) return boundUsers
    return boundUsers.filter(u =>
      u.username.toLowerCase().includes(q) ||
      u.email.toLowerCase().includes(q) ||
      u.uid.toLowerCase().includes(q) ||
      u.bound_castles.some(em => em.toLowerCase().includes(q))
    )
  }, [boundUsers, userSearch])

  const evictAffectedCount = useMemo(() => {
    if (evictModalKeys.length === 0) return 0
    const keySet = new Set(evictModalKeys)
    return proxies.reduce((acc, p) => {
      const k = p.proxy_key || `${p.ip}:${p.port}`
      return keySet.has(k) ? acc + (p.assigned_castles?.length || 0) : acc
    }, 0)
  }, [evictModalKeys, proxies])

  const toggleExpand = (key: string) => {
    setExpandedKeys(prev => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  const getModeLabel = (mode: NetworkMode) => {
    if (mode === 'residential' || mode === 'socks5') return 'سكنية مدفوعة'
    if (mode === 'free') return 'مجانية'
    return serverIp ? `مباشر (${serverIp})` : 'مباشر'
  }

  const getStatusMeta = (status: ProxyCardInfo['status']) => {
    if (status === 'disabled') {
      return {
        label: 'معطّل',
        badge: 'bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/25',
      }
    }
    if (status === 'new') {
      return {
        label: 'جديد',
        badge: 'bg-sky-500/10 text-sky-600 dark:text-sky-400 border-sky-500/25',
      }
    }
    return {
      label: 'نشط',
      badge: 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/25',
    }
  }

  return (
    <AdminLayout title="البروكسيات والشبكة">
      <div className="space-y-4 max-w-7xl mx-auto px-2 sm:px-4 py-4" dir="rtl">
        {/* Header */}
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 bg-white dark:bg-[#0c140f] p-4 rounded-2xl border border-slate-200/80 dark:border-emerald-500/20 shadow-xs">
          <div className="flex items-center gap-3">
            <div className={clsx(
              "p-2.5 rounded-xl border shrink-0",
              networkMode === 'residential' || networkMode === 'socks5'
                ? "bg-emerald-500/10 border-emerald-500/20 text-emerald-600 dark:text-emerald-400"
                : networkMode === 'free'
                ? "bg-sky-500/10 border-sky-500/20 text-sky-600 dark:text-sky-400"
                : "bg-amber-500/10 border-amber-500/20 text-amber-600 dark:text-amber-400"
            )}>
              {networkMode === 'residential' || networkMode === 'socks5' ? (
                <Sparkles size={20} />
              ) : networkMode === 'free' ? (
                <ShieldCheck size={20} />
              ) : (
                <Server size={20} />
              )}
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <h1 className="text-lg font-bold text-slate-900 dark:text-white">البروكسيات</h1>
              <span className={clsx(
                "text-[11px] px-2 py-0.5 rounded-md font-mono font-bold border",
                networkMode === 'residential' || networkMode === 'socks5'
                  ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20"
                  : networkMode === 'free'
                  ? "bg-sky-500/10 text-sky-600 dark:text-sky-400 border-sky-500/20"
                  : "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20"
              )}>
                {getModeLabel(networkMode)}
              </span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {/* 3-way Mode Switcher */}
            <div className="flex items-center p-1 rounded-xl bg-slate-100 dark:bg-white/5 border border-slate-200/80 dark:border-white/10 text-xs gap-1">
              <button
                onClick={() => {
                  if (networkMode !== 'residential' && networkMode !== 'socks5') {
                    setTargetMode('residential')
                    setShowConfirmModal(true)
                  }
                }}
                className={clsx(
                  "flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg font-bold cursor-pointer",
                  networkMode === 'residential' || networkMode === 'socks5'
                    ? "bg-white dark:bg-emerald-500/20 text-emerald-700 dark:text-emerald-300 shadow-xs border border-slate-200/60 dark:border-emerald-500/30"
                    : "text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white"
                )}
              >
                <Sparkles size={13} className="text-emerald-500" />
                <span>سكني</span>
              </button>

              <button
                onClick={() => {
                  if (networkMode !== 'free') {
                    setTargetMode('free')
                    setShowConfirmModal(true)
                  }
                }}
                className={clsx(
                  "flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg font-bold cursor-pointer",
                  networkMode === 'free'
                    ? "bg-white dark:bg-sky-500/20 text-sky-700 dark:text-sky-300 shadow-xs border border-slate-200/60 dark:border-sky-500/30"
                    : "text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white"
                )}
              >
                <ShieldCheck size={13} className="text-sky-500" />
                <span>مجاني</span>
              </button>

              <button
                onClick={() => {
                  if (networkMode !== 'direct') {
                    setTargetMode('direct')
                    setShowConfirmModal(true)
                  }
                }}
                className={clsx(
                  "flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg font-bold cursor-pointer",
                  networkMode === 'direct'
                    ? "bg-white dark:bg-amber-500/20 text-amber-700 dark:text-amber-300 shadow-xs border border-slate-200/60 dark:border-amber-500/30"
                    : "text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white"
                )}
              >
                <Globe size={13} className="text-amber-500" />
                <span>مباشر</span>
              </button>
            </div>

            <button
              onClick={handleSyncProvider}
              disabled={syncing}
              className="flex items-center gap-1.5 px-3 py-2 text-xs font-bold rounded-xl bg-sky-500/10 hover:bg-sky-500/20 text-sky-700 dark:text-sky-300 border border-sky-500/25 cursor-pointer disabled:opacity-50"
            >
              <CloudDownload size={13} className={syncing ? 'animate-pulse' : ''} />
              <span>{syncing ? 'جاري التحديث...' : 'تحديث المزود'}</span>
            </button>

            <button
              onClick={handleCheckAll}
              disabled={checkingAll}
              className="flex items-center gap-1.5 px-3 py-2 text-xs font-bold rounded-xl bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-700 dark:text-emerald-300 border border-emerald-500/25 cursor-pointer disabled:opacity-50"
            >
              <Activity size={13} className={checkingAll ? 'animate-spin' : ''} />
              <span>{checkingAll ? 'جاري الفحص...' : 'فحص الكل'}</span>
            </button>

            <button
              onClick={openUnbindUserModal}
              disabled={totalCastles === 0}
              className="flex items-center gap-1.5 px-3 py-2 text-xs font-bold rounded-xl bg-slate-100 dark:bg-white/5 hover:bg-slate-200 dark:hover:bg-white/10 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-white/10 cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
            >
              <UserMinus size={13} />
              <span>فك مستخدم</span>
            </button>

            <button
              onClick={() => setShowUnbindAllModal(true)}
              disabled={totalCastles === 0}
              className="flex items-center gap-1.5 px-3 py-2 text-xs font-bold rounded-xl bg-rose-500/10 hover:bg-rose-500/20 text-rose-600 dark:text-rose-400 border border-rose-500/25 cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
            >
              <Unlink size={13} />
              <span>فك الكل</span>
            </button>

            <button
              onClick={() => fetchProxies(true)}
              disabled={refreshing}
              className="flex items-center gap-1.5 px-3 py-2 text-xs font-semibold rounded-xl bg-slate-100 dark:bg-white/5 hover:bg-slate-200 dark:hover:bg-white/10 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-white/10 cursor-pointer"
              aria-label="تحديث"
            >
              <RefreshCw size={13} className={refreshing ? 'animate-spin text-emerald-500' : ''} />
              <span>تحديث</span>
            </button>
          </div>
        </div>

        {/* Alerts */}
        {systemicWarning && (
          <div className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/25 text-amber-700 dark:text-amber-300 flex items-center gap-2 text-xs font-semibold">
            <AlertTriangle size={15} className="shrink-0" />
            <span>عطل شبكة عام في آخر فحص — تم تجميد التعطيل التلقائي لحماية البروكسيات.</span>
          </div>
        )}

        {!loading && activeCount === 0 && networkMode !== 'direct' && (
          <div className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 dark:text-rose-300 flex items-center gap-2 text-xs font-semibold">
            <AlertTriangle size={15} className="shrink-0" />
            <span>لا يوجد بروكسي نشط حالياً — الاتصال المباشر موقوف تلقائياً لحماية IP السيرفر.</span>
          </div>
        )}

        {/* Top Summary Cards */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <div className="p-3.5 rounded-xl bg-white dark:bg-[#0c140f] border border-slate-200/80 dark:border-white/10 shadow-xs">
            <div className="text-xs text-slate-500 dark:text-slate-400 font-medium">البروكسيات النشطة</div>
            <div className="mt-1 flex items-baseline gap-2 flex-wrap">
              <span className="text-xl font-bold text-emerald-600 dark:text-emerald-400 font-mono">{activeCount}</span>
              <span className="text-[11px] text-slate-400">
                {residentialCount} سكني · {freeCount} مجاني
              </span>
            </div>
          </div>

          <div className="p-3.5 rounded-xl bg-white dark:bg-[#0c140f] border border-slate-200/80 dark:border-white/10 shadow-xs">
            <div className="text-xs text-slate-500 dark:text-slate-400 font-medium">معطّل / جديد</div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="text-xl font-bold text-rose-600 dark:text-rose-400 font-mono">{disabledCount}</span>
              <span className="text-xs text-slate-400">/</span>
              <span className="text-base font-bold text-sky-600 dark:text-sky-400 font-mono">{newCount}</span>
            </div>
          </div>

          <div className="p-3.5 rounded-xl bg-white dark:bg-[#0c140f] border border-slate-200/80 dark:border-white/10 shadow-xs">
            <div className="text-xs text-slate-500 dark:text-slate-400 font-medium">القلاع / المستخدمون</div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="text-xl font-bold text-slate-900 dark:text-white font-mono">{totalCastles}</span>
              <span className="text-[11px] text-slate-400">({totalUsers} مستخدم)</span>
            </div>
          </div>

          <div className="p-3.5 rounded-xl bg-white dark:bg-[#0c140f] border border-slate-200/80 dark:border-white/10 shadow-xs">
            <div className="text-xs text-slate-500 dark:text-slate-400 font-medium">آخر فحص دوري</div>
            <div className="mt-1 flex items-baseline gap-2 flex-wrap">
              <span className="text-base font-bold text-slate-900 dark:text-white font-mono">
                {formatShortTime(lastCheck?.at)}
              </span>
              {lastCheck?.tested !== undefined && (
                <span className="text-[11px] text-slate-400">
                  فحص {lastCheck.tested} · عطّل {lastCheck.disabled ?? 0}
                </span>
              )}
            </div>
          </div>
        </div>

        {/* Filter & Multi-Evict Toolbar */}
        <div className="flex flex-wrap items-center justify-between gap-2 bg-white dark:bg-[#0c140f] p-2.5 rounded-xl border border-slate-200/80 dark:border-white/10">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { id: 'all', label: 'الكل', count: proxies.length },
                { id: 'active', label: 'نشط', count: activeCount },
                { id: 'new', label: 'جديد', count: newCount },
                { id: 'disabled', label: 'معطّل', count: disabledCount },
              ] as const
            ).map(tab => (
              <button
                key={tab.id}
                onClick={() => setStatusFilter(tab.id)}
                className={clsx(
                  "px-3 py-1.5 rounded-lg text-xs font-bold cursor-pointer flex items-center gap-1.5 border",
                  statusFilter === tab.id
                    ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30"
                    : "bg-transparent text-slate-600 dark:text-slate-400 border-transparent hover:bg-slate-100 dark:hover:bg-white/5"
                )}
              >
                <span>{tab.label}</span>
                <span className="font-mono text-[11px] opacity-80">{tab.count}</span>
              </button>
            ))}
          </div>

          <div className="flex items-center gap-2">
            {visibleSelectableKeys.length > 0 && (
              <button
                onClick={toggleSelectAllVisible}
                className="px-2.5 py-1.5 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-white/5 border border-slate-200/80 dark:border-white/10 cursor-pointer"
              >
                {allVisibleSelected ? 'إلغاء التحديد' : 'تحديد الكل'}
              </button>
            )}

            {selectedKeys.size > 0 && (
              <button
                onClick={() => setEvictModalKeys(Array.from(selectedKeys))}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold bg-rose-600 hover:bg-rose-700 text-white cursor-pointer"
              >
                <Ban size={13} />
                <span>إخلاء المحدد ({selectedKeys.size})</span>
              </button>
            )}
          </div>
        </div>

        {/* Evict Confirmation Modal */}
        {evictModalKeys.length > 0 && (
          <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-xs">
            <div className="bg-white dark:bg-[#0c140f] border border-slate-200 dark:border-rose-500/30 rounded-2xl w-full max-w-md p-5 shadow-2xl space-y-4" dir="rtl">
              <div className="flex items-center gap-3">
                <div className="p-2.5 rounded-xl border shrink-0 bg-rose-500/10 border-rose-500/20 text-rose-600 dark:text-rose-400">
                  <Ban size={20} />
                </div>
                <div>
                  <h3 className="font-bold text-slate-900 dark:text-white text-base">
                    {evictModalKeys.length === 1 ? 'إخلاء وتعطيل بروكسي' : `إخلاء وتعطيل ${evictModalKeys.length} بروكسيات`}
                  </h3>
                  <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                    القلاع المتأثرة: <span className="font-bold font-mono text-rose-600 dark:text-rose-400">{evictAffectedCount}</span>
                  </p>
                </div>
              </div>

              <div className="p-3 rounded-xl bg-slate-50 dark:bg-white/5 border border-slate-200/60 dark:border-white/5 text-xs text-slate-600 dark:text-slate-300 leading-relaxed">
                يُعطّل نهائياً ولا يعود إلا بقرار المشرف. القلاع الشغالة عليه تتوقف وتنتظر دورتها القادمة وتُوزّع تلقائياً على الصالحة.
              </div>

              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  onClick={() => setEvictModalKeys([])}
                  disabled={isEvicting}
                  className="px-4 py-2 rounded-xl text-xs font-bold text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-white/5 cursor-pointer"
                >
                  إلغاء
                </button>
                <button
                  onClick={handleConfirmEvict}
                  disabled={isEvicting}
                  className="flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-rose-600 hover:bg-rose-700 text-white shadow-xs cursor-pointer disabled:opacity-50"
                >
                  {isEvicting ? <RefreshCw size={13} className="animate-spin" /> : <Ban size={13} />}
                  <span>تأكيد الإخلاء</span>
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Mode Confirmation Modal */}
        {showConfirmModal && (
          <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-xs">
            <div className="bg-white dark:bg-[#0c140f] border border-slate-200 dark:border-emerald-500/30 rounded-2xl w-full max-w-md p-5 shadow-2xl space-y-4" dir="rtl">
              <div className="flex items-center gap-3">
                <div className={clsx(
                  "p-2.5 rounded-xl border shrink-0",
                  targetMode === 'residential'
                    ? "bg-emerald-500/10 border-emerald-500/20 text-emerald-600"
                    : targetMode === 'free'
                    ? "bg-sky-500/10 border-sky-500/20 text-sky-600"
                    : "bg-amber-500/10 border-amber-500/20 text-amber-600"
                )}>
                  <ArrowRightLeft size={20} />
                </div>
                <div>
                  <h3 className="font-bold text-slate-900 dark:text-white text-base">تغيير نمط الاتصال</h3>
                  <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                    إلى: <span className="font-bold text-slate-800 dark:text-white">{targetMode ? getModeLabel(targetMode) : ''}</span>
                  </p>
                </div>
              </div>

              <div className="p-3 rounded-xl bg-slate-50 dark:bg-white/5 border border-slate-200/60 dark:border-white/5 text-xs text-slate-600 dark:text-slate-300">
                يُطبَّق التغيير على كل قلعة في دورتها القادمة دون مقاطعة الجلسات الجارية.
              </div>

              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  onClick={() => setShowConfirmModal(false)}
                  disabled={isToggling}
                  className="px-4 py-2 rounded-xl text-xs font-bold text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-white/5 cursor-pointer"
                >
                  إلغاء
                </button>
                <button
                  onClick={handleConfirmToggle}
                  disabled={isToggling}
                  className="flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-emerald-600 hover:bg-emerald-700 text-white shadow-xs cursor-pointer disabled:opacity-50"
                >
                  {isToggling ? <RefreshCw size={13} className="animate-spin" /> : <Check size={14} />}
                  <span>تأكيد</span>
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Unbind All Modal */}
        {showUnbindAllModal && (
          <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-xs">
            <div className="bg-white dark:bg-[#0c140f] border border-slate-200 dark:border-rose-500/30 rounded-2xl w-full max-w-md p-5 shadow-2xl space-y-4" dir="rtl">
              <div className="flex items-center gap-3">
                <div className="p-2.5 rounded-xl border shrink-0 bg-rose-500/10 border-rose-500/20 text-rose-600 dark:text-rose-400">
                  <Unlink size={20} />
                </div>
                <div>
                  <h3 className="font-bold text-slate-900 dark:text-white text-base">فك ربط كل القلاع</h3>
                  <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                    المربوطة: <span className="font-bold font-mono text-rose-600 dark:text-rose-400">{totalCastles} قلعة</span>
                  </p>
                </div>
              </div>

              <div className="p-3 rounded-xl bg-slate-50 dark:bg-white/5 border border-slate-200/60 dark:border-white/5 text-xs text-slate-600 dark:text-slate-300">
                تُعاد توزيعها تلقائياً في دورتها القادمة دون مقاطعة البوتات الجارية.
              </div>

              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  onClick={() => setShowUnbindAllModal(false)}
                  disabled={isUnbindingAll}
                  className="px-4 py-2 rounded-xl text-xs font-bold text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-white/5 cursor-pointer"
                >
                  إلغاء
                </button>
                <button
                  onClick={handleConfirmUnbindAll}
                  disabled={isUnbindingAll}
                  className="flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-rose-600 hover:bg-rose-700 text-white shadow-xs cursor-pointer disabled:opacity-50"
                >
                  {isUnbindingAll ? <RefreshCw size={13} className="animate-spin" /> : <Unlink size={14} />}
                  <span>تأكيد الفك</span>
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Unbind User Modal */}
        {showUnbindUserModal && (
          <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-xs">
            <div className="bg-white dark:bg-[#0c140f] border border-slate-200 dark:border-emerald-500/30 rounded-2xl w-full max-w-lg p-5 shadow-2xl space-y-3.5" dir="rtl">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <div className="p-2 rounded-xl border shrink-0 bg-rose-500/10 border-rose-500/20 text-rose-600 dark:text-rose-400">
                    <UserMinus size={18} />
                  </div>
                  <h3 className="font-bold text-slate-900 dark:text-white text-base">فك ربط مستخدم</h3>
                </div>
                <button
                  onClick={() => {
                    setShowUnbindUserModal(false)
                    setConfirmingUid(null)
                  }}
                  className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-white/5 cursor-pointer"
                  aria-label="إغلاق"
                >
                  <X size={16} />
                </button>
              </div>

              <div className="relative">
                <Search size={14} className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 pointer-events-none" />
                <input
                  type="text"
                  value={userSearch}
                  onChange={(e) => setUserSearch(e.target.value)}
                  placeholder="بحث بالاسم أو الإيميل أو القلعة..."
                  className="w-full pr-9 pl-3 py-2 text-xs rounded-xl bg-slate-50 dark:bg-white/5 border border-slate-200 dark:border-white/10 text-slate-900 dark:text-white placeholder:text-slate-400 focus:outline-none focus:border-emerald-500/50"
                />
              </div>

              <div className="max-h-80 overflow-y-auto space-y-2 pl-1">
                {loadingBoundUsers ? (
                  <div className="flex items-center justify-center py-10 text-emerald-500">
                    <RefreshCw size={18} className="animate-spin" />
                  </div>
                ) : filteredBoundUsers.length === 0 ? (
                  <div className="py-10 text-center text-xs text-slate-500 dark:text-slate-400">
                    {boundUsers.length === 0 ? 'لا يوجد مستخدمون بقلاع مربوطة' : 'لا توجد نتائج'}
                  </div>
                ) : (
                  filteredBoundUsers.map((u) => {
                    const isConfirming = confirmingUid === u.uid
                    const isBusy = unbindingUid === u.uid
                    return (
                      <div
                        key={u.uid}
                        className="flex items-center justify-between gap-2 p-3 rounded-xl bg-slate-50 dark:bg-white/5 border border-slate-200/70 dark:border-white/10"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2">
                            <span className="text-xs font-bold text-slate-900 dark:text-white truncate">{u.username}</span>
                            <span className="shrink-0 text-[10px] px-1.5 py-0.5 rounded-md font-mono font-bold bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/20">
                              {u.bound_castles_count} قلعة
                            </span>
                          </div>
                          <div className="text-[11px] font-mono text-slate-500 dark:text-slate-400 truncate mt-0.5">
                            {u.email}
                          </div>
                        </div>

                        <div className="flex items-center gap-1.5 shrink-0">
                          {isConfirming ? (
                            <>
                              <button
                                onClick={() => handleUnbindUser(u)}
                                disabled={isBusy}
                                className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-bold bg-rose-600 hover:bg-rose-700 text-white cursor-pointer disabled:opacity-50"
                              >
                                {isBusy && <RefreshCw size={11} className="animate-spin" />}
                                <span>تأكيد؟</span>
                              </button>
                              <button
                                onClick={() => setConfirmingUid(null)}
                                disabled={isBusy}
                                className="p-1.5 rounded-lg text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-white hover:bg-slate-200/60 dark:hover:bg-white/10 cursor-pointer"
                                aria-label="إلغاء"
                              >
                                <X size={13} />
                              </button>
                            </>
                          ) : (
                            <button
                              onClick={() => setConfirmingUid(u.uid)}
                              className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-bold bg-rose-500/10 hover:bg-rose-500/20 text-rose-600 dark:text-rose-400 border border-rose-500/25 cursor-pointer"
                            >
                              <Unlink size={12} />
                              <span>فك</span>
                            </button>
                          )}
                        </div>
                      </div>
                    )
                  })
                )}
              </div>
            </div>
          </div>
        )}

        {/* Loading Indicator */}
        {loading && (
          <div className="flex flex-col items-center justify-center py-16 gap-3 text-emerald-500">
            <div className="w-8 h-8 border-2 border-emerald-500/30 border-t-emerald-500 rounded-full animate-spin" />
            <span className="text-xs font-medium">جاري التحميل...</span>
          </div>
        )}

        {/* Empty Filtered State */}
        {!loading && filteredProxies.length === 0 && (
          <div className="py-12 text-center text-xs text-slate-500 dark:text-slate-400 bg-white dark:bg-[#0a110d] rounded-2xl border border-slate-200/80 dark:border-white/10">
            لا توجد بروكسيات ضمن هذا التصنيف
          </div>
        )}

        {/* Proxy Cards Grid */}
        {!loading && filteredProxies.length > 0 && (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3.5">
            {filteredProxies.map((p) => {
              const key = p.proxy_key || `${p.ip}:${p.port}`
              const status = p.status || 'active'
              const isDisabled = status === 'disabled'
              const isSelected = selectedKeys.has(key)
              const test = testResults[key]
              const isTesting = testingKey === key
              const isEnabling = enablingKey === key
              const isExpanded = expandedKeys.has(key)
              const count = p.assigned_castles?.length || 0
              const isResidential = p.type === 'residential' || (!p.type && (networkMode === 'residential' || networkMode === 'socks5'))
              const stMeta = getStatusMeta(status)
              const ping = typeof p.last_ping_ms === 'number' && p.last_ping_ms >= 0 ? p.last_ping_ms : null

              return (
                <div
                  key={key}
                  className={clsx(
                    "rounded-2xl p-4 bg-white dark:bg-[#0a110d] border shadow-xs flex flex-col justify-between",
                    isSelected
                      ? "border-rose-500/60 ring-1 ring-rose-500/30"
                      : isDisabled
                      ? "border-rose-500/25 opacity-85"
                      : "border-slate-200/80 dark:border-white/10 hover:border-emerald-500/30"
                  )}
                >
                  <div>
                    {/* Top Row */}
                    <div className="flex items-center justify-between gap-2 mb-2">
                      <div className="flex items-center gap-2 min-w-0">
                        {!isDisabled && (
                          <input
                            type="checkbox"
                            checked={isSelected}
                            onChange={() => toggleSelectKey(key)}
                            aria-label={`تحديد ${key}`}
                            className="w-4 h-4 rounded accent-rose-600 cursor-pointer shrink-0"
                          />
                        )}
                        <div className="flex items-center gap-1 font-mono font-bold text-sm text-slate-900 dark:text-white truncate">
                          <span className="truncate">{p.ip}</span>
                          <span className="text-xs text-slate-400 font-normal shrink-0">:{p.port}</span>
                        </div>
                      </div>

                      <div className="flex items-center gap-1 shrink-0">
                        <span className={clsx("text-[10px] px-1.5 py-0.5 rounded font-bold border", stMeta.badge)}>
                          {stMeta.label}
                        </span>
                        <span className={clsx(
                          "text-[10px] px-1.5 py-0.5 rounded font-bold border",
                          isResidential
                            ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20"
                            : "bg-sky-500/10 text-sky-600 dark:text-sky-400 border-sky-500/20"
                        )}>
                          {isResidential ? 'سكني' : 'مجاني'}
                        </span>
                        <span className="text-[11px] px-1.5 py-0.5 rounded bg-slate-100 dark:bg-white/5 border border-slate-200/60 dark:border-white/10 text-slate-600 dark:text-slate-300 font-mono">
                          {p.country || '??'}
                        </span>
                      </div>
                    </div>

                    {/* Provider + Ping Row */}
                    <div className="mb-2.5 text-[11px] text-slate-500 dark:text-slate-400 flex items-center justify-between gap-2">
                      <span className="truncate font-medium">
                        {p.asn ? `${p.asn}${p.city ? ` (${p.city})` : ''}` : (p.city || '—')}
                      </span>
                      {ping !== null && (
                        <span className={clsx(
                          "shrink-0 font-mono font-bold px-1.5 py-0.5 rounded border text-[10px]",
                          ping < 1500
                            ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20"
                            : ping < 3000
                            ? "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20"
                            : "bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/20"
                        )}>
                          {ping}ms
                        </span>
                      )}
                    </div>

                    {/* Disabled Reason */}
                    {isDisabled && p.disabled_reason && (
                      <div className="mb-2.5 p-2 rounded-xl bg-rose-500/10 border border-rose-500/20 text-[11px] text-rose-600 dark:text-rose-400 leading-snug">
                        <div className="line-clamp-2">{p.disabled_reason}</div>
                      </div>
                    )}

                    {/* Castles count bar */}
                    <div className="p-2.5 rounded-xl bg-slate-50 dark:bg-white/5 border border-slate-200/60 dark:border-white/5 mb-2.5">
                      <div className="flex items-center justify-between mb-1 text-xs">
                        <span className="text-slate-500 dark:text-slate-400 font-medium">القلاع</span>
                        <span className="font-bold text-emerald-600 dark:text-emerald-400 font-mono">{count}</span>
                      </div>
                      <div className="w-full h-1.5 rounded-full bg-slate-200 dark:bg-white/10 overflow-hidden">
                        <div
                          className={clsx("h-full rounded-full", isDisabled ? "bg-rose-500" : "bg-emerald-500")}
                          style={{ width: `${Math.min(100, (count / 50) * 100)}%` }}
                        />
                      </div>
                    </div>

                    {/* Test Result */}
                    {test && (
                      <div
                        className={clsx(
                          "p-2 rounded-xl text-xs mb-2.5 flex items-center gap-1.5 border",
                          test.ok
                            ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20"
                            : "bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/20"
                        )}
                      >
                        {test.ok ? <CheckCircle2 size={14} className="shrink-0" /> : <XCircle size={14} className="shrink-0" />}
                        <span className="truncate">{test.msg} {test.ping !== undefined && test.ping >= 0 ? `(${test.ping}ms)` : ''}</span>
                      </div>
                    )}

                    {/* Expandable Castles List */}
                    {count > 0 && (
                      <div className="mb-2.5">
                        <button
                          onClick={() => toggleExpand(key)}
                          className="w-full flex items-center justify-between text-xs text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-white py-1 cursor-pointer"
                        >
                          <span>عرض القلاع ({count})</span>
                          {isExpanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                        </button>
                        {isExpanded && (
                          <div className="mt-1 max-h-36 overflow-y-auto space-y-1 p-2 rounded-xl bg-slate-50 dark:bg-black/20 border border-slate-200/50 dark:border-white/5 text-[11px] font-mono text-slate-600 dark:text-slate-300">
                            {p.assigned_castles.map((em, i) => (
                              <div key={i} className="truncate py-0.5 border-b border-slate-200/30 dark:border-white/5 last:border-none">
                                • {em}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Card Actions */}
                  <div className="flex items-center gap-2 pt-1">
                    {isDisabled ? (
                      <>
                        <button
                          onClick={() => handleEnableProxy(key)}
                          disabled={isEnabling || isTesting}
                          className="flex-1 flex items-center justify-center gap-1.5 py-2 text-xs font-bold rounded-xl bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-700 dark:text-emerald-300 border border-emerald-500/30 cursor-pointer disabled:opacity-50"
                        >
                          {isEnabling ? <RefreshCw size={13} className="animate-spin" /> : <RotateCcw size={13} />}
                          <span>{isEnabling ? 'فحص وتفعيل...' : 'إعادة تفعيل'}</span>
                        </button>
                        <button
                          onClick={() => handleTestProxy(p)}
                          disabled={isTesting || isEnabling}
                          className="px-3 py-2 text-xs font-bold rounded-xl bg-slate-100 dark:bg-white/5 hover:bg-slate-200 dark:hover:bg-white/10 text-slate-700 dark:text-slate-300 border border-slate-200 dark:border-white/10 cursor-pointer disabled:opacity-50 flex items-center gap-1"
                        >
                          {isTesting ? <RefreshCw size={13} className="animate-spin" /> : <Zap size={13} />}
                          <span>فحص</span>
                        </button>
                      </>
                    ) : (
                      <>
                        <button
                          onClick={() => handleTestProxy(p)}
                          disabled={isTesting}
                          className="flex-1 flex items-center justify-center gap-1.5 py-2 text-xs font-bold rounded-xl bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-600 dark:text-emerald-400 border border-emerald-500/30 cursor-pointer disabled:opacity-50"
                        >
                          {isTesting ? <RefreshCw size={13} className="animate-spin" /> : <Zap size={13} />}
                          <span>{isTesting ? 'فحص...' : 'فحص'}</span>
                        </button>
                        <button
                          onClick={() => setEvictModalKeys([key])}
                          disabled={isTesting}
                          className="px-3 py-2 text-xs font-bold rounded-xl bg-rose-500/10 hover:bg-rose-500/20 text-rose-600 dark:text-rose-400 border border-rose-500/25 cursor-pointer disabled:opacity-50 flex items-center gap-1"
                        >
                          <Ban size={13} />
                          <span>إخلاء</span>
                        </button>
                      </>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>
    </AdminLayout>
  )
}
export default AdminProxiesPage
