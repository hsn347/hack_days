# -*- coding: utf-8 -*-
"""
core/castle_level_policy.py — بوابات مستويات الفتح الرسمية الموثقة من سورس اللعبة (Lua)
═════════════════════════════════════════════════════════════════════════════════════════════
تم إلغاء فصل وتقييد القلاع (<= 35 / 36+) بالكامل في الواجهة وقاعدة البيانات ومحرك البوت،
مع الإبقاء فقط على بوابات الفتح الرسمية الموثقة من سورس اللعبة (Lua) للمهام الإلزامية
لضمان صفر طلبات مرفوضة (0 Rejected Requests).
"""

from __future__ import annotations

import copy
from typing import Any, Dict, FrozenSet, List, Tuple

LOW_CASTLE_MAX_LEVEL: int = 0
UNLOCK_CASTLE_LEVEL: int = 1

# جميع المهارات متاحة في الإعدادات (ويتولى SkillsTask التحقق من فتح المهارة في الذاكرة الحية)
ALLOWED_LOW_CASTLE_SKILLS: FrozenSet[str] = frozenset({
    "harvest",   # 12008 — الحصاد الوافر
    "gather",    # 12022 — الجمع السريع
    "fast_dig",  # 12028 — الاستخراج السريع
    "warehouse", # 58120/58121 — حصاد الموارد الوافر
    "stamina",   # 13021 — الطاقة الوافرة
})

# تم إلغاء قفل القلاع <= 35 بالكامل (القوائم فارغة للتوافق الخلفي الآمن)
LOCKED_LOW_CASTLE_ROOT_TASKS: FrozenSet[str] = frozenset()
LOCKED_LOW_CASTLE_MARCH_SUBTASKS: FrozenSet[str] = frozenset()

# مستويات الفتح الموثقة في سورس Lua للمهام الإلزامية التلقائية (ضمان صفر طلبات مرفوضة)
MANDATORY_TASK_MIN_CASTLE_LEVEL: Dict[str, int] = {
    "daily_luxury_gift": 4,   # constant.lua: ACTIVITY_MAIN_IU_RANK = 4
    "imperial_mausoleum": 8,  # gameConstantVarDef.lua: CASTLE_LV8_LIMITED = 8
    "blacksmith_forge": 25,   # equipment_refine.lua + build115.lua: Blacksmith Lv.25 -> Castle Lv.25
    "treasure_pavilion": 40,  # constant.lua: LORDTREASURE_UNLOCK_LV = 40
}


def is_low_castle(castle_level: Any, synced: bool = True) -> bool:
    """تم إلغاء سياسة فصل القلاع الضعيفة (<= 35) بالكامل."""
    return False


def enforce_low_castle_config(cfg: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """تم إلغاء الإطفاء القسري لإعدادات القلعة؛ تبقى إعدادات المستخدم كما هي دون أي تعديل."""
    if not isinstance(cfg, dict):
        return cfg, []
    return copy.deepcopy(cfg), []


def is_pipeline_task_allowed(task_key: str, castle_level: int) -> Tuple[bool, str]:
    """
    بوابة التحقق السريعة (0ms) قبل تشغيل كل خطوة في BotManager.execute_task_pipeline:
    تفحص فقط مستوى الفتح الرسمي الموثق من سورس Lua للمهام الإلزامية (ضمان 0 طلب مرفوض).
    """
    try:
        lv = int(castle_level or 0)
    except (TypeError, ValueError):
        lv = 0

    if lv <= 0:
        return True, ""

    min_req = MANDATORY_TASK_MIN_CASTLE_LEVEL.get(task_key)
    if min_req is not None and lv < min_req:
        return False, f"مقفلة للقلعة {lv}/{min_req}+"

    return True, ""


def is_march_priority_allowed(
    priority_key: str,
    castle_level: int,
    combat_choice: str = "invaders",
) -> Tuple[bool, str]:
    """جميع أولويات المسيرات مسموحة وفق إعدادات المستخدم دون أي قفل على مستوى القلعة."""
    return True, ""