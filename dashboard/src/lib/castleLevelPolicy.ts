import type { Castle, TaskTab } from '../types'

export const LOW_CASTLE_MAX_LEVEL = 35
export const UNLOCK_CASTLE_LEVEL = 36

/** المهارات المسموحة للقلاع <= 35 (شجرة التطوير الرسمية develop في سورس اللعبة) */
export const ALLOWED_LOW_CASTLE_SKILLS: ReadonlySet<string> = new Set([
  'harvest',
  'gather',
  'fast_dig',
])

/** التبويبات المقفلة بالكامل للقلاع المفحوصة مستوى 35 وما أقل */
export const LOW_CASTLE_LOCKED_TABS: ReadonlySet<TaskTab> = new Set([
  'watermill',
  'transport',
  'prestige',
  'events',
])

/**
 * تحديد هل القلعة خاضعة حالياً لقفل المهام (مستوى 35 وما أقل):
 * - في وضع الإعدادات الجماعية (isBatchMode): تبقى الواجهة مفتوحة والتصفية تتم تلقائياً بالسيرفر.
 * - قبل فحص مستوى القلعة الحقيقي في أول دورة (castle_level_synced === false): تبقى مفتوحة لحماية القلاع القوية.
 */
export function isCastleLevelLocked(castle: Castle | undefined | null, isBatchMode = false): boolean {
  if (isBatchMode || !castle?.castle_info) return false
  const synced = Boolean(castle.castle_info.castle_level_synced)
  if (!synced) return false
  const lv = Number(castle.castle_info.castle_level || 0)
  return lv >= 1 && lv <= LOW_CASTLE_MAX_LEVEL
}
