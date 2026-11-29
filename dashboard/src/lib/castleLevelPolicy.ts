import type { Castle, TaskTab } from '../types'

export const LOW_CASTLE_MAX_LEVEL = 0
export const UNLOCK_CASTLE_LEVEL = 1

/** جميع المهارات مفتوحة في الواجهة والتخطي يتم برمجياً من الذاكرة الحية حسب شروط اللعبة */
export const ALLOWED_LOW_CASTLE_SKILLS: ReadonlySet<string> = new Set([
  'harvest',
  'gather',
  'fast_dig',
  'warehouse',
  'stamina',
])

/** لا توجد تبويبات مقفلة في الواجهة لأي مستوى قلعة */
export const LOW_CASTLE_LOCKED_TABS: ReadonlySet<TaskTab> = new Set()

/**
 * تم إلغاء قفل القلاع (36+) في الواجهة بالكامل:
 * جميع المهام والتبويبات متاحة للمستخدم، ويتولى البوت التخطي الذكي حسب شروط سورس اللعبة.
 */
export function isCastleLevelLocked(_castle: Castle | undefined | null, _isBatchMode = false): boolean {
  return false
}