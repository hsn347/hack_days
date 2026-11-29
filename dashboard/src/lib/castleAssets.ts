import type { CastleInfo } from '../types'

const NEW_CASTLE_ICON = '/images/castles/castle_skin_initial_square.png'

/**
 * Resolve custom in-game player avatar URL when present, or empty string if absent.
 */
export function getCastleCustomAvatarUrl(
  castleId: string,
  info?: Pick<CastleInfo, 'avatar'> | null
): string {
  const avatarPath = String(info?.avatar || '').trim()
  if (!avatarPath) return ''
  if (avatarPath.startsWith('http://') || avatarPath.startsWith('https://')) {
    return avatarPath
  }
  if (avatarPath.startsWith('/') || avatarPath.includes('customAvatar')) {
    return `/api/castles/${castleId}/avatar`
  }
  return ''
}

/**
 * Resolve the official Ottoman castle sprite matching the castle's synced level
 * (mirrors worldMapDefine.lua + buildLogic.transformBuildLvToWarLv).
 * New/unsynced or level-1 castles return the initial castle skin icon.
 */
export function getCastleLevelImage(
  castleLevel?: number | null,
  castleLevelSynced?: boolean | null
): string {
  const lv = Number(castleLevel || 0)
  if (!castleLevelSynced || !Number.isFinite(lv) || lv <= 1) {
    return NEW_CASTLE_ICON
  }

  const intLv = Math.floor(lv)
  if (intLv < 40) {
    const capped = Math.min(Math.max(intLv, 2), 30)
    return `/images/castles/castle_lv${capped}_square.png`
  }

  const warLv = Math.min(Math.max(1, Math.floor((intLv - 30) / 10)), 10)
  return `/images/castles/castle_war_lv${warLv}_square.png`
}
