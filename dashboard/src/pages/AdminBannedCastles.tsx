import { useState, useMemo } from 'react'
import { Search, X, RefreshCw, Ban, Copy, ShieldAlert, Clock, ClipboardList } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { AdminLayout } from '../components/layout/AdminLayout'
import {
  fetchAdminBannedCastles,
  fetchAdminAuditLogs,
  type AdminBannedCastle,
} from '../lib/botApi'

const RECENT_MS = 3 * 24 * 60 * 60 * 1000
type MainTab = 'banned' | 'audit'
type Period = 'recent' | 'older'

function parseTs(s?: string | null): number | null {
  if (!s) return null
  const ts = new Date(s).getTime()
  return Number.isNaN(ts) ? null : ts
}

function formatDateTime(s?: string | null): string {
  const ts = parseTs(s)
  if (ts === null) return '—'
  const d = new Date(ts)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}/${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

const ACTION_LABELS: Record<string, string> = {
  update_subscription: 'تحديث اشتراك',
  approve_user: 'موافقة على مستخدم',
  ban_user: 'حظر مستخدم',
  unban_user: 'رفع حظر مستخدم',
  approve_castle: 'قبول قلعة',
  reject_castle: 'رفض قلعة',
}

export function AdminBannedCastlesPage() {
  const [tab, setTab] = useState<MainTab>('banned')
  const [search, setSearch] = useState('')
  const [period, setPeriod] = useState<Period>('recent')

  const {
    data: castles = [],
    isLoading: loadingBanned,
    isRefetching: refetchingBanned,
    refetch: refetchBanned,
  } = useQuery({
    queryKey: ['admin_banned_castles'],
    queryFn: fetchAdminBannedCastles,
    staleTime: 45_000,
    refetchOnWindowFocus: false,
  })

  const {
    data: auditLogs = [],
    isLoading: loadingAudit,
    isRefetching: refetchingAudit,
    refetch: refetchAudit,
  } = useQuery({
    queryKey: ['admin_audit_logs'],
    queryFn: () => fetchAdminAuditLogs(150),
    enabled: tab === 'audit',
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  })

  const { visible, recentCount, olderCount } = useMemo(() => {
    const q = search.trim().toLowerCase()
    const now = Date.now()
    const matched = castles.filter(c => {
      if (!q) return true
      return [
        c.game_email, c.lord_name, c.castle_name, c.seal_reason, c.alliance_name,
        c.owner.email, c.owner.username, c.owner.phone, c.owner.tenant_domain,
      ].some(v => (v || '').toLowerCase().includes(q))
    })
    const isRecent = (c: AdminBannedCastle) => {
      const ts = parseTs(c.banned_at)
      return ts !== null && now - ts <= RECENT_MS
    }
    const recent = matched.filter(isRecent)
    const older = matched.filter(c => !isRecent(c))
    return {
      visible: period === 'recent' ? recent : older,
      recentCount: recent.length,
      olderCount: older.length,
    }
  }, [castles, search, period])

  const filteredLogs = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return auditLogs
    return auditLogs.filter(l =>
      [l.actor_email, l.target_uid, l.action, JSON.stringify(l.details || {})]
        .some(v => (v || '').toLowerCase().includes(q))
    )
  }, [auditLogs, search])

  const copyText = (text: string) => {
    navigator.clipboard.writeText(text)
    toast.success('تم النسخ')
  }

  return (
    <AdminLayout title="القلاع المحظورة وسجل التدقيق">
      <div className="space-y-5 mx-auto max-w-7xl">
        {/* Header + Tabs */}
        <div className="flex sm:flex-row flex-col justify-between sm:items-center gap-3">
          <div className="flex items-center gap-2">
            <button
              onClick={() => setTab('banned')}
              className={`flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-bold transition-all cursor-pointer ${
                tab === 'banned'
                  ? 'bg-red-500/15 text-red-600 dark:text-red-400 border border-red-500/30'
                  : 'bg-white dark:bg-white/5 text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-white/10'
              }`}
            >
              <Ban size={16} />
              <span>القلاع المحظورة ({castles.length})</span>
            </button>
            <button
              onClick={() => setTab('audit')}
              className={`flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-bold transition-all cursor-pointer ${
                tab === 'audit'
                  ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-500/30'
                  : 'bg-white dark:bg-white/5 text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-white/10'
              }`}
            >
              <ClipboardList size={16} />
              <span>سجل التدقيق الإداري</span>
            </button>
          </div>

          <button
            onClick={() => (tab === 'banned' ? refetchBanned() : refetchAudit())}
            disabled={refetchingBanned || refetchingAudit}
            className="flex items-center gap-2 bg-white hover:bg-slate-100 dark:bg-white/5 dark:hover:bg-white/10 px-3.5 py-2 border border-slate-200 dark:border-white/10 rounded-xl font-bold text-xs cursor-pointer"
          >
            <RefreshCw size={14} className={refetchingBanned || refetchingAudit ? 'animate-spin' : ''} />
            <span>تحديث</span>
          </button>
        </div>

        {/* Search Bar */}
        <div className="relative">
          <Search size={16} className="top-1/2 right-3.5 absolute text-slate-400 -translate-y-1/2" />
          <input
            type="text"
            value={search}
            onChange={e => setSearch(e.target.value)}
            placeholder={tab === 'banned' ? 'ابحث بإيميل القلعة أو المالك أو سبب الحظر...' : 'ابحث بإيميل المشرف أو نوع العملية...'}
            className="bg-white dark:bg-white/5 py-2.5 pr-10 pl-9 border border-slate-200 focus:border-emerald-500 dark:border-white/10 rounded-xl focus:outline-none w-full text-sm"
          />
          {search && (
            <button onClick={() => setSearch('')} className="top-1/2 left-3 absolute text-slate-400 hover:text-slate-600 -translate-y-1/2 cursor-pointer">
              <X size={15} />
            </button>
          )}
        </div>

        {/* Tab 1: Banned Castles */}
        {tab === 'banned' && (
          <div className="space-y-4">
            <div className="flex items-center gap-2">
              <button
                onClick={() => setPeriod('recent')}
                className={`px-3 py-1.5 rounded-lg text-xs font-bold cursor-pointer ${
                  period === 'recent' ? 'bg-red-500 text-white' : 'bg-white dark:bg-white/5 text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-white/10'
                }`}
              >
                آخر 3 أيام ({recentCount})
              </button>
              <button
                onClick={() => setPeriod('older')}
                className={`px-3 py-1.5 rounded-lg text-xs font-bold cursor-pointer ${
                  period === 'older' ? 'bg-slate-700 text-white' : 'bg-white dark:bg-white/5 text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-white/10'
                }`}
              >
                الأقدم ({olderCount})
              </button>
            </div>

            {loadingBanned ? (
              <div className="py-12 text-slate-500 text-sm text-center">جاري تحميل القلاع المحظورة...</div>
            ) : visible.length === 0 ? (
              <div className="bg-white dark:bg-white/5 py-12 border border-slate-200 dark:border-white/10 rounded-2xl text-slate-500 text-sm text-center">
                لا توجد قلاع محظورة في هذا القسم ✅
              </div>
            ) : (
              <div className="gap-4 grid grid-cols-1 md:grid-cols-2">
                {visible.map(c => (
                  <div key={c.castle_id} className="space-y-2.5 bg-white dark:bg-white/5 p-4 border border-red-200/70 dark:border-red-500/20 rounded-2xl">
                    <div className="flex justify-between items-start gap-2">
                      <div>
                        <div className="flex items-center gap-2">
                          <ShieldAlert size={16} className="text-red-500 shrink-0" />
                          <span className="font-bold text-sm">{c.game_email}</span>
                          <button onClick={() => copyText(c.game_email)} className="text-slate-400 hover:text-emerald-500 cursor-pointer" title="نسخ الإيميل">
                            <Copy size={13} />
                          </button>
                        </div>
                        <div className="mt-0.5 text-slate-500 text-xs">
                          {c.lord_name || c.castle_name || '—'} • لفل {c.castle_level ?? '—'} • بروكسي {c.proxy_index ?? '—'}
                        </div>
                      </div>
                      <span className="bg-red-500/10 px-2 py-0.5 rounded-md font-bold text-[11px] text-red-600 dark:text-red-400">
                        {c.conn_state || c.state}
                      </span>
                    </div>

                    {c.seal_reason && (
                      <div className="bg-red-50 dark:bg-red-500/10 p-2.5 rounded-xl text-red-700 dark:text-red-300 text-xs">
                        {c.seal_reason}
                      </div>
                    )}

                    <div className="flex justify-between items-center pt-1 border-slate-100 dark:border-white/5 border-t text-slate-500 text-xs">
                      <span>المالك: <strong className="text-slate-700 dark:text-slate-200">{c.owner.email || c.owner.username || '—'}</strong></span>
                      <span className="flex items-center gap-1"><Clock size={12} /> {formatDateTime(c.banned_at)}</span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Tab 2: Audit Logs */}
        {tab === 'audit' && (
          <div className="bg-white dark:bg-white/5 border border-slate-200 dark:border-white/10 rounded-2xl overflow-hidden">
            {loadingAudit ? (
              <div className="py-12 text-slate-500 text-sm text-center">جاري تحميل سجل التدقيق...</div>
            ) : filteredLogs.length === 0 ? (
              <div className="py-12 text-slate-500 text-sm text-center">لا توجد عمليات مسجلة في سجل التدقيق بعد.</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-xs text-right">
                  <thead className="bg-slate-50 dark:bg-white/5 text-slate-500">
                    <tr>
                      <th className="px-4 py-3">الوقت</th>
                      <th className="px-4 py-3">المشرف</th>
                      <th className="px-4 py-3">العملية</th>
                      <th className="px-4 py-3">المستهدف (UID)</th>
                      <th className="px-4 py-3">التفاصيل</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-white/5">
                    {filteredLogs.map(item => (
                      <tr key={item.id} className="hover:bg-slate-50/70 dark:hover:bg-white/5">
                        <td className="px-4 py-2.5 text-slate-500 whitespace-nowrap">{formatDateTime(item.created_at)}</td>
                        <td className="px-4 py-2.5 font-medium">{item.actor_email || item.actor_uid}</td>
                        <td className="px-4 py-2.5 font-bold text-emerald-600 dark:text-emerald-400">
                          {ACTION_LABELS[item.action] || item.action}
                        </td>
                        <td className="px-4 py-2.5 font-mono text-slate-500">{item.target_uid}</td>
                        <td className="px-4 py-2.5 max-w-xs font-mono text-[11px] text-slate-500 truncate">
                          {JSON.stringify(item.details || {})}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </div>
    </AdminLayout>
  )
}