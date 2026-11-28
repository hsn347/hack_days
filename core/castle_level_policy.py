# -*- coding: utf-8 -*-
"""
core/castle_level_policy.py — سياسة تقييد المهام للقلاع مستوى 35 وما أقل (Single Source of Truth)
═════════════════════════════════════════════════════════════════════════════════════════════
المصدر المرجعي الوحيد لقاعدة البيانات، محرك البوت، ومنسق المسيرات لتحديد:
  1. المهام المسموحة والمقفلة للقلاع التي مستواها الحقيقي (bid=101) <= 35.
  2. مستويات الفتح الموثقة من سورس اللعبة (Lua) للمهام الإلزامية لضمان صفر طلبات مرفوضة.
  3. تصفية وإطفاء المهام المقفلة في إعدادات القلعة مع الحفاظ على العزل الجذري لمهمة العفريت (elf).
"""

from __future__ import annotations

import copy
from typing import Any, Dict, FrozenSet, List, Tuple

LOW_CASTLE_MAX_LEVEL: int = 35
UNLOCK_CASTLE_LEVEL: int = 36

# المهارات المسموحة للقلاع <= 35 (شجرة التطوير الرسمية في Lua: develop / skillType = 2)
ALLOWED_LOW_CASTLE_SKILLS: FrozenSet[str] = frozenset({
    "harvest",   # 12008 — الحصاد الوافر
    "gather",    # 12022 — الجمع السريع
    "fast_dig",  # 12028 — الاستخراج السريع
})

# المهام الجذرية الاختيارية المقفلة حتى وصول القلعة لمستوى 36+
LOCKED_LOW_CASTLE_ROOT_TASKS: FrozenSet[str] = frozenset({
    "research",
    "watermill",
    "prestige",
    "prestige_box",
    "caravan",
    "hero_draw",
    "stamina",
    "savings_bank",
    "warrior_exchange",
    "hospital",
    "tactics_hall",
    "fountain",
    "material_workshop",
    "shield",
    "port_delegate",
    "territory_expansion",
    "torch_chest",
    "open_torch_chest",
    "auction",
    "hero_consign",
    "troy_treasure",
    "elf",
    "mail",
})

# أولويات march_manager المقفلة حتى وصول القلعة لمستوى 36+
# (المسموح داخل march_manager: gather, gold_gather, combat[choice=='invaders'])
LOCKED_LOW_CASTLE_MARCH_SUBTASKS: FrozenSet[str] = frozenset({
    "abra",
    "prestige_invaders",
    "prestige_stronghold",
    "prestige_gather",
    "transport",
    "ruins",
    "rebels",
    "stronghold",
})

# مستويات الفتح الموثقة في سورس Lua للمهام الإلزامية التلقائية (ضمان صفر طلبات مرفوضة)
MANDATORY_TASK_MIN_CASTLE_LEVEL: Dict[str, int] = {
    "daily_luxury_gift": 4,   # constant.lua: ACTIVITY_MAIN_IU_RANK = 4
    "imperial_mausoleum": 8,  # gameConstantVarDef.lua: CASTLE_LV8_LIMITED = 8
    "blacksmith_forge": 25,   # equipment_refine.lua + build115.lua: Blacksmith Lv.25 -> Castle Lv.25
    "treasure_pavilion": 40,  # constant.lua: LORDTREASURE_UNLOCK_LV = 40
}

# تطبيع أسماء المهارات بدون استيراد tasks.skills لتجنب الاستيراد الدائري
_SKILL_CANONICAL_ALIASES: Dict[str, str] = {
    "harvest": "harvest", "الحصاد": "harvest", "حصاد": "harvest", "الحصاد الوافر": "harvest", "حصاد وافر": "harvest", "12008": "harvest",
    "gather": "gather", "الجمع": "gather", "جمع": "gather", "الجمع السريع": "gather", "جمع سريع": "gather", "12022": "gather",
    "fast_dig": "fast_dig", "fastdig": "fast_dig", "hizlikazi": "fast_dig", "hizli_kazi": "fast_dig",
    "الاستخراج": "fast_dig", "استخراج": "fast_dig", "الاستخراج السريع": "fast_dig", "استخراج سريع": "fast_dig",
    "الحفر السريع": "fast_dig", "حفر سريع": "fast_dig", "12028": "fast_dig", "quick_mining": "fast_dig",
    "mining": "fast_dig", "extract": "fast_dig", "fast_extract": "fast_dig", "gold_mining": "fast_dig",
    "warehouse": "warehouse", "المخزن": "warehouse", "مخزن": "warehouse", "حصاد المخزن": "warehouse",
    "حصاد الموارد": "warehouse", "حصاد الموارد الوافر": "warehouse", "58120": "warehouse", "58121": "warehouse",
    "tampon_hasat": "warehouse", "tamponhasat": "warehouse", "bumper_harvest": "warehouse",
    "stamina": "stamina", "الطاقة": "stamina", "طاقة": "stamina", "الطاقة الوافرة": "stamina",
    "طاقة وافرة": "stamina", "13021": "stamina", "second_wind": "stamina", "ikinci_ruzgar": "stamina",
}


def is_low_castle(castle_level: Any, synced: bool = True) -> bool:
    """
    التحقق هل تخضع القلعة لسياسة التقييد (<= 35):
    لا يُفعّل التقييد إلا عند تأكيد فحص المستوى من الذاكرة الحية (synced=True)
    وكان المستوى الفعلي بين 1 و 35.
    """
    if not synced:
        return False
    try:
        lv = int(castle_level or 0)
    except (TypeError, ValueError):
        return False
    return 1 <= lv <= LOW_CASTLE_MAX_LEVEL


def filter_allowed_low_castle_skills(raw_skills: Any) -> List[str]:
    """تصفية قائمة المهارات لإبقاء مهارات شجرة التطوير الثلاث المسموحة فقط."""
    ordered_allowed = ("harvest", "gather", "fast_dig")
    if raw_skills is None:
        return []

    tokens: List[str] = []
    if isinstance(raw_skills, (list, tuple, set)):
        tokens = [str(item).strip().lower() for item in raw_skills if str(item).strip()]
    elif isinstance(raw_skills, str):
        val = raw_skills.strip().lower()
        if val:
            tokens = [p.strip() for p in val.replace("،", ",").split(",") if p.strip()]
    elif isinstance(raw_skills, dict):
        for k, v in raw_skills.items():
            if k != "enabled" and bool(v):
                tokens.append(str(k).strip().lower())

    filtered: List[str] = []
    for tok in tokens:
        if tok in ("all", "الكل", "all_skills"):
            for allowed_k in ordered_allowed:
                if allowed_k not in filtered:
                    filtered.append(allowed_k)
            continue
        canon = _SKILL_CANONICAL_ALIASES.get(tok)
        if canon in ALLOWED_LOW_CASTLE_SKILLS and canon not in filtered:
            filtered.append(canon)
    return filtered


def enforce_low_castle_config(cfg: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """
    إطفاء جميع المهام والخيارات الفرعية المقفلة للقلاع <= 35 وإرجاع:
      (نسخة الإعدادات المصفّاة، قائمة المفاتيح التي تم تغييرها).
    يحافظ على جميع المهام المسموحة، ويحفظ elf.formation_id معزولاً في جذر config.elf (القاعدة 7).
    """
    if not isinstance(cfg, dict):
        return cfg, []

    result = copy.deepcopy(cfg)
    changed: List[str] = []

    # 1. المهام الجذرية المقفلة (بما في ذلك elf في الجذر فقط دون ربطه بـ march_manager)
    for key in LOCKED_LOW_CASTLE_ROOT_TASKS:
        if key not in result:
            continue
        val = result[key]
        if isinstance(val, dict):
            if bool(val.get("enabled", False)):
                val["enabled"] = False
                changed.append(key)
            if key == "prestige" and isinstance(val.get("subtasks"), dict):
                sub_changed = False
                for sk_k, sk_v in list(val["subtasks"].items()):
                    if bool(sk_v):
                        val["subtasks"][sk_k] = False
                        sub_changed = True
                if sub_changed and "prestige.subtasks" not in changed:
                    changed.append("prestige.subtasks")
        elif isinstance(val, bool) and val:
            result[key] = {"enabled": False}
            changed.append(key)

    # 2. تصفية مهارات الأمير (إبقاء شجرة التطوير الثلاث فقط: harvest, gather, fast_dig)
    sk_cfg = result.get("skills")
    if isinstance(sk_cfg, dict):
        if "target_skills" in sk_cfg:
            orig_ts = sk_cfg.get("target_skills")
            filtered_ts = filter_allowed_low_castle_skills(orig_ts)
            if orig_ts != filtered_ts:
                sk_cfg["target_skills"] = filtered_ts
                changed.append("skills.target_skills")
            if bool(sk_cfg.get("enabled", False)) and len(filtered_ts) == 0:
                sk_cfg["enabled"] = False
                changed.append("skills")
        elif bool(sk_cfg.get("enabled", False)):
            # وجود مفاتيح مهارات مباشرة أو بدون target_skills
            filtered_ts = filter_allowed_low_castle_skills(sk_cfg)
            sk_cfg["target_skills"] = filtered_ts
            if len(filtered_ts) == 0:
                sk_cfg["enabled"] = False
                changed.append("skills")

    # 3. تصفية المهام الفرعية داخل march_manager (المسموح: gather, gold_gather, combat[invaders])
    mm_cfg = result.get("march_manager")
    if isinstance(mm_cfg, dict):
        for sub_key in LOCKED_LOW_CASTLE_MARCH_SUBTASKS:
            if sub_key not in mm_cfg:
                continue
            sub_val = mm_cfg[sub_key]
            if isinstance(sub_val, dict):
                if bool(sub_val.get("enabled", False)):
                    sub_val["enabled"] = False
                    changed.append(f"march_manager.{sub_key}")
            elif isinstance(sub_val, bool) and sub_val:
                mm_cfg[sub_key] = {"enabled": False}
                changed.append(f"march_manager.{sub_key}")

        combat_cfg = mm_cfg.get("combat")
        if isinstance(combat_cfg, dict):
            choice = str(combat_cfg.get("choice", "invaders") or "invaders").strip().lower()
            if choice != "invaders":
                if bool(combat_cfg.get("enabled", False)):
                    combat_cfg["enabled"] = False
                    changed.append(f"march_manager.combat({choice})")
                combat_cfg["choice"] = "invaders"
                if f"march_manager.combat({choice})" not in changed:
                    changed.append("march_manager.combat.choice")

    # 4. أمان إضافي لمفتاح abra القديم على المستوى العام إن وُجد
    top_abra = result.get("abra")
    if isinstance(top_abra, dict) and bool(top_abra.get("enabled", False)):
        top_abra["enabled"] = False
        changed.append("abra")

    return result, changed


def is_pipeline_task_allowed(task_key: str, castle_level: int) -> Tuple[bool, str]:
    """
    بوابة التحقق السريعة (0ms) قبل تشغيل كل خطوة في BotManager.execute_task_pipeline:
      1. فحص مستوى الفتح الرسمي من سورس Lua للمهام الإلزامية (ضمان 0 طلب مرفوض).
      2. فحص قفل المهام الاختيارية للقلاع <= 35 حتى مستوى 36+.
    """
    try:
        lv = int(castle_level or 0)
    except (TypeError, ValueError):
        lv = 0

    if lv <= 0:
        return True, ""

    # 1. بوابات المهام الإلزامية وفق سورس اللعبة (تُطبق على كل قلعة تحت مستوى الفتح)
    min_req = MANDATORY_TASK_MIN_CASTLE_LEVEL.get(task_key)
    if min_req is not None and lv < min_req:
        return False, f"مقفلة للقلعة {lv}/{min_req}+"

    # 2. قفل المهام الاختيارية غير المسموحة للقلاع <= 35
    if lv <= LOW_CASTLE_MAX_LEVEL and task_key in LOCKED_LOW_CASTLE_ROOT_TASKS:
        return False, f"مقفلة للقلعة {lv}/{UNLOCK_CASTLE_LEVEL}+"

    return True, ""


def is_march_priority_allowed(
    priority_key: str,
    castle_level: int,
    combat_choice: str = "invaders",
) -> Tuple[bool, str]:
    """
    بوابة التحقق الدفاعية (0ms) داخل MarchManagerTask.run():
    للقلاع <= 35 يُسمح فقط بـ: gather, gold_gather, combat (عند choice == 'invaders').
    """
    try:
        lv = int(castle_level or 0)
    except (TypeError, ValueError):
        lv = 0

    if lv <= 0 or lv > LOW_CASTLE_MAX_LEVEL:
        return True, ""

    if priority_key in LOCKED_LOW_CASTLE_MARCH_SUBTASKS:
        return False, f"مقفلة للقلعة {lv}/{UNLOCK_CASTLE_LEVEL}+"

    if priority_key == "combat":
        choice = str(combat_choice or "").strip().lower()
        if choice != "invaders":
            return False, f"مقفلة للقلعة {lv}/{UNLOCK_CASTLE_LEVEL}+"

    return True, ""
