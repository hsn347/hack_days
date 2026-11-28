# -*- coding: utf-8 -*-
"""
tasks/skills.py — مهمة الاستعلام الذكي وتفعيل المهارات التلقائية (Skills Task)
═══════════════════════════════════════════════════════════════════════════════

بروتوكول تفعيل المهارات (Lord / Beauty Skills Protocol - CMD 1002):
  - الاستعلام الأولي: يتم تلقائياً عند تسجيل الدخول عبر conn.init_data['lordSkillCtrl']
  - استخدام / تفعيل مهارة:
    cmd: "1002", subcmd: "22", data: {"setId": setId, "skillID": skillID}

المهارات المدعومة:
  1. 🌾 الحصاد الوافر (Bountiful Harvest) — skillID: 12008
     - كولداون: 8 ساعات (28,800 ثانية).
     - المجموعة: مواهب الأمير (setId: "2" أو activeSetID).
     - الوظيفة: جمع موارد فوري لجميع حقول ومباني الإنتاج في القلعة.

  2. ⚡ الجمع السريع (Crazy / Fast Gathering) — skillID: 12022
     - كولداون: 24 ساعة (86,400 ثانية).
     - المجموعة: مواهب الأمير (setId: "2" أو activeSetID).
     - الوظيفة: تسريع جمع الموارد من الخريطة بنسبة 100% لمدة ساعتين.

  3. 🏛️ حصاد الموارد (Bumper Harvest / Tampon Hasat) — skillID: 58120 (Lv.1) / 58121 (Lv.2)
     - كولداون: 24 ساعة (86,400 ثانية).
     - المجموعة: مهارات الجارية / الحسناء (setId: "999").
     - الوظيفة: مضاعفة إنتاج موارد الحقول داخل القلعة بنسبة 150% إلى 200% لمدة 4 إلى 8 ساعات.

  4. ⚡ الطاقة الوافرة (Abundant Stamina / Second Wind) — skillID: 13021
     - كولداون: 4 ساعات (14,400 ثانية).
     - المجموعة: مواهب الأمير - الدعم (setId: "3" أو activeSetID).
     - الوظيفة: الحصول على 30 نقطة طاقة فوراً.

  5. ⛏️ الاستخراج السريع (Fast Extraction / Quick Mining) — skillID: 12028
     - كولداون: 24 ساعة (86,400 ثانية).
     - المجموعة: مواهب الأمير - الدعم (setId: "3" أو activeSetID).
     - الوظيفة: مضاعفة سرعة استخراج وجمع الذهب 100% لمدة ساعتين.

الاستعلام الذكي (Smart Inquiry):
  - فحص حالة التبريد (Cooldown) لكل مهارة بدقة متناهية من واقع سجلات السيرفر (CDData).
  - حساب الوقت المتبقي بالساعات والدقائق والثواني بدقة.
  - تفعيل المهارات الجاهزة فقط وتخطي المهارات التي لا تزال في فترة تبريد دون إرسال طلبات فاشلة.
  - محاكاة بشرية بفواصل زمنية عشوائية (Human Jitter) بين عمليات التفعيل.

الاستخدام كملف مستقل:
    python tasks/skills.py --email "jdjxlkdmdmjdkdm@gmail.com" --skills warehouse
    python tasks/skills.py --email "ossso5030@gmail.com" --check-only
    python tasks/skills.py --email "mohamedfarg6233@gmil.com" --skills stamina
"""

from __future__ import annotations

import sys
import os

if sys.platform == "win32":
    if hasattr(sys.stdout, "reconfigure"):
        getattr(sys.stdout, "reconfigure")(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        getattr(sys.stderr, "reconfigure")(encoding="utf-8", errors="replace")

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

import asyncio
import logging
import math
import random
import time
import argparse
from typing import Any, Dict, List, Optional, Tuple, Union

from tasks.base_task import BaseTask, TaskResult
from game_client import GameConnection
from core.session_manager import SessionManager


# ════════════════════════════════════════════════════════════════════
#  ثوابت كود اللعبة: البافات المرتبطة بالمهارات وشروط فتح الأطقم
# ════════════════════════════════════════════════════════════════════

SKILL_BUFF_MAP: Dict[str, Tuple[int, ...]] = {
    "gather": (4507,),
    "warehouse": (5350, 5351),
    "fast_dig": (5429,),
}

BUFF_DEFAULT_DURATIONS: Dict[int, int] = {
    4507: 7200,   # ساعتان (الجمع السريع 12022)
    5350: 14400,  # 4 ساعات (حصاد الموارد Lv.1 58120)
    5351: 28800,  # 8 ساعات (حصاد الموارد Lv.2 58121)
    5429: 7200,   # ساعتان (الاستخراج السريع 12028)
}

SKILL_SET_UNLOCK_REQUIREMENTS: Dict[str, Tuple[int, int]] = {
    # set_id -> (min_castle_lv, min_vip_lv)
    "1": (1, 0),
    "2": (10, 0),
    "3": (10, 7),
    "4": (10, 12),
}

BEAUTY_UNLOCK_CASTLE_LV = 15
RESOURCE_FARM_BIDS = (201, 202, 203, 204)
SKILL_CD_SAFETY_BUFFER_SEC = 1.0


# ════════════════════════════════════════════════════════════════════
#  تعريف المهارات المستهدفة وبياناتها
# ════════════════════════════════════════════════════════════════════

SUPPORTED_SKILLS: Dict[str, Dict[str, Any]] = {
    "harvest": {
        "id": 12008,
        "name": "الحصاد الوافر",
        "icon": "🌾",
        "base_cd": 28800,  # 8 ساعات
        "desc": "حصاد إنتاج جميع حقول القلعة فوراً"
    },
    "gather": {
        "id": 12022,
        "name": "الجمع السريع",
        "icon": "⚡",
        "base_cd": 86400,  # 24 ساعة
        "desc": "مضاعفة سرعة جمع الموارد 100% لمدة ساعتين"
    },
    "warehouse": {
        "id": 58120,
        "name": "حصاد الموارد",
        "icon": "🏛️",
        "base_cd": 86400,  # 24 ساعة
        "desc": "مكافأة إنتاج موارد حقول القلعة بنسبة 150%-200%"
    },
    "stamina": {
        "id": 13021,
        "name": "الطاقة الوافرة",
        "icon": "⚡",
        "base_cd": 14400,  # 4 ساعات
        "desc": "استعادة 30 نقطة طاقة فوراً"
    },
    "fast_dig": {
        "id": 12028,
        "name": "الاستخراج السريع",
        "icon": "⛏️",
        "base_cd": 86400,  # 24 ساعة
        "desc": "زيادة سرعة جمع الذهب 100% لمدة ساعتين"
    }
}

# خريطة معرف المهارة إلى المفتاح
SKILL_ID_TO_KEY = {v["id"]: k for k, v in SUPPORTED_SKILLS.items()}
SKILL_ID_TO_KEY[58121] = "warehouse"  # المستوى الثاني لمهارة الجارية

# خريطة أسماء ومترادفات المهارات
SKILL_ALIASES: Dict[str, str] = {
    "harvest": "harvest", "الحصاد": "harvest", "حصاد": "harvest", "الحصاد الوافر": "harvest", "حصاد وافر": "harvest", "12008": "harvest",
    "gather": "gather", "الجمع": "gather", "جمع": "gather", "الجمع السريع": "gather", "جمع سريع": "gather", "12022": "gather",
    "warehouse": "warehouse", "المخزن": "warehouse", "مخزن": "warehouse", "حصاد المخزن": "warehouse",
    "حصاد الموارد": "warehouse", "حصاد الموارد الوافر": "warehouse", "58120": "warehouse", "58121": "warehouse",
    "tampon_hasat": "warehouse", "tamponhasat": "warehouse", "bumper_harvest": "warehouse",
    "stamina": "stamina", "الطاقة": "stamina", "طاقة": "stamina", "الطاقة الوافرة": "stamina", "طاقة وافرة": "stamina", "13021": "stamina", "second_wind": "stamina", "ikinci_ruzgar": "stamina",
    "fast_dig": "fast_dig", "fastdig": "fast_dig", "hizlikazi": "fast_dig", "hizli_kazi": "fast_dig",
    "الاستخراج": "fast_dig", "استخراج": "fast_dig", "الاستخراج السريع": "fast_dig", "استخراج سريع": "fast_dig",
    "الحفر السريع": "fast_dig", "حفر سريع": "fast_dig", "12028": "fast_dig", "quick_mining": "fast_dig",
    "mining": "fast_dig", "extract": "fast_dig", "fast_extract": "fast_dig", "gold_mining": "fast_dig"
}


# ════════════════════════════════════════════════════════════════════
#  الدالة المساعدة: فحص وتحديد أطقم ومكان المهارة بذكاء
# ════════════════════════════════════════════════════════════════════

def find_skill_location(
    data_source: Any,
    skill_identifier: Union[int, str],
    server_now: Optional[float] = None,
) -> Dict[str, Any]:
    """
    دالة فحص وتحديد الطقم أو الأطقم التي تتواجد فيها مهارة معينة.

    المعاملات:
      - data_source: يمكن تمرير أي من:
          * قاموس lordSkillCtrl مباشرة
          * قاموس conn.init_data الكامل
          * كائن GameConnection
      - skill_identifier: معرف المهارة برقم (مثال: 13021) أو اسم/مفتاح (مثال: 'stamina' أو 'الطاقة الوافرة')
      - server_now: توقيت السيرفر الموثق (اختياري؛ يتم استخراجه تلقائياً من memory_engine إن وُجد)

    المخرجات:
      قاموس يحتوي على:
        - found: هل المهارة متعلمة وموجودة في أي طقم؟ (True/False)
        - skill_id: المعرف الرقمي للمهارة (int)
        - skill_name: الاسم المعرّب للمهارة
        - active_set_id: رقم الطقم النشط حالياً على القلعة
        - is_in_active_set: هل المهارة جاهزة وموجودة في الطقم النشط حالياً؟
        - recommended_set: الطقم الأفضل للاستخدام (النشط إن وجد، أو أول طقم يحوي المهارة)
        - needs_set_switch: هل يلزم إرسال أمر تبديل الطقم (1002/23) لتفعيلها؟
        - sets: قائمة تفصيلية بكل الأطقم التي وُجدت بها المهارة ونقاطها واسم الطقم
        - cooldown: تفاصيل وقت التبريد المتبقي إن وُجد (معتمدة على توقيت السيرفر و isWaitCB)
    """
    # 1. استخراج قاموس lordSkillCtrl وتوقيت السيرفر الموثق بمرونة
    lord_skill: Dict[str, Any] = {}
    resolved_now: Optional[float] = float(server_now) if server_now is not None else None

    if hasattr(data_source, "memory_engine") and data_source.memory_engine is not None and resolved_now is None:
        get_srv = getattr(data_source.memory_engine, "get_server_now", None) or getattr(data_source.memory_engine, "get_server_time", None)
        if callable(get_srv):
            try:
                resolved_now = float(get_srv())
            except Exception:
                resolved_now = None

    if hasattr(data_source, "init_data"):
        init_d = getattr(data_source, "init_data", {}) or {}
        lord_skill = init_d.get("lordSkillCtrl", {}) if isinstance(init_d, dict) else {}
        if resolved_now is None and isinstance(init_d, dict):
            tc = init_d.get("timeCtrl")
            if isinstance(tc, (int, float)) and not isinstance(tc, bool) and tc > 1_000_000_000:
                resolved_now = float(tc)
    elif isinstance(data_source, dict):
        if "lordSkillCtrl" in data_source:
            lord_skill = data_source.get("lordSkillCtrl", {}) or {}
            if resolved_now is None:
                tc = data_source.get("timeCtrl")
                if isinstance(tc, (int, float)) and not isinstance(tc, bool) and tc > 1_000_000_000:
                    resolved_now = float(tc)
        elif "setListData" in data_source or "activeSetID" in data_source:
            lord_skill = data_source
        else:
            lord_skill = data_source.get("lordSkillCtrl", {}) or {}

    if not isinstance(lord_skill, dict):
        lord_skill = {}

    if resolved_now is None:
        resolved_now = time.time()

    # 2. تحديد المعرف الرقمي وبيانات المهارة المستهدفة
    target_str = str(skill_identifier).strip().lower()
    canonical_key = SKILL_ALIASES.get(target_str, target_str)

    target_id: Optional[int] = None
    target_name = str(skill_identifier)
    target_icon = "✨"
    base_cd = 14400

    if canonical_key in SUPPORTED_SKILLS:
        meta = SUPPORTED_SKILLS[canonical_key]
        target_id = meta["id"]
        target_name = meta["name"]
        target_icon = meta["icon"]
        base_cd = meta["base_cd"]
    elif target_str.isdigit():
        target_id = int(target_str)
        # البحث في القاموس بالمعرف
        for k, v in SUPPORTED_SKILLS.items():
            if v["id"] == target_id:
                canonical_key = k
                target_name = v["name"]
                target_icon = v["icon"]
                base_cd = v["base_cd"]
                break

    if target_id is None:
        try:
            target_id = int(skill_identifier)
        except (ValueError, TypeError):
            return {
                "found": False,
                "error": f"تعذر التعرف على المهارة المستهدفة: '{skill_identifier}'",
                "skill_id": None,
                "skill_name": str(skill_identifier),
                "sets": []
            }

    sid_str = str(target_id)

    # 3. قراءة بيانات الأطقم النشطة من السيرفر
    active_set_id = str(lord_skill.get("activeSetID") or "1")
    set_list_data: Dict[str, Any] = lord_skill.get("setListData", {})
    cd_data: Dict[str, Any] = lord_skill.get("CDData", {})

    # كشف ذكي لمهارة الجارية (حصاد الموارد - طقم 999): اختيار المستوى الأفضل المفتوح (58121 إن وُجد وإلا 58120)
    if canonical_key == "warehouse" or target_id in (58120, 58121):
        s_999 = set_list_data.get("999", {})
        s_999_list = s_999.get("list", {}) if isinstance(s_999, dict) else {}
        if str(target_id) == "58121":
            target_id = 58121
            target_name = "حصاد الموارد Lv. 2"
        elif str(target_id) == "58120" and target_str == "58120":
            target_id = 58120
            target_name = "حصاد الموارد Lv. 1"
        else:
            if s_999_list.get("58121", 0) > 0:
                target_id = 58121
                target_name = "حصاد الموارد Lv. 2"
            else:
                target_id = 58120
                target_name = "حصاد الموارد Lv. 1" if s_999_list.get("58120", 0) > 0 else "حصاد الموارد"

        sid_str = str(target_id)
        base_cd = 86400
        target_icon = "🏛️"

    matching_sets: List[Dict[str, Any]] = []
    all_sets_summary: Dict[str, str] = {}

    # 4. فحص الأطقم والبحث عن المهارة
    for s_id, s_data in set_list_data.items():
        s_id_str = str(s_id)
        # تخطي طقم 999 هنا لمهارة الجارية لمنع التكرار وضمان التحقق الواقعي
        if s_id_str == "999" and target_id in (58120, 58121):
            continue
        title = s_data.get("title") or f"طقم {s_id_str}"
        all_sets_summary[s_id_str] = title

        skill_points = s_data.get("list", {}).get(sid_str, 0)
        if skill_points > 0:
            matching_sets.append({
                "set_id": s_id_str,
                "title": title,
                "points": skill_points,
                "is_active": (s_id_str == active_set_id),
                "power": s_data.get("power", 0),
                "used_points": s_data.get("usedPoint", 0)
            })

    # مهارة الجارية (حصاد الموارد 58120 / 58121) تتبع حصراً طقم 999 وتعتبر نشطة دوماً دون تبديل
    if target_id in (58120, 58121):
        s_999 = set_list_data.get("999", {})
        pts = s_999.get("list", {}).get(sid_str, 0) if isinstance(s_999, dict) else 0
        if pts > 0:
            matching_sets.append({
                "set_id": "999",
                "title": "مهارات الجارية",
                "points": pts,
                "is_active": True,
                "power": 0,
                "used_points": 0
            })

    is_found = len(matching_sets) > 0
    is_in_active = any(s["is_active"] for s in matching_sets)

    # تحديد الطقم الموصى به:
    # 1. مهارات الجارية تتبع دائماً طقم 999
    # 2. إذا كانت في الطقم النشط، نستخدمه لتفادي التبديل
    # 3. وإلا نستخدم أول طقم وُجدت به المهارة
    recommended_set: Optional[str] = None
    if target_id in (58120, 58121) or canonical_key == "warehouse":
        recommended_set = "999"
    elif is_in_active:
        recommended_set = active_set_id
    elif is_found:
        recommended_set = matching_sets[0]["set_id"]

    needs_switch = (is_found and not is_in_active and target_id not in (58120, 58121))

    # 5. حساب وقت التبريد (CD calculation) — بتوقيت السيرفر الموثق مع مراعاة isWaitCB وهامش الأمان
    now = resolved_now
    cd_info = cd_data.get(sid_str)
    in_cooldown = False
    is_wait_cb = False
    if isinstance(cd_info, dict):
        is_wait_cb = bool(cd_info.get("isWaitCB", False))
        try:
            total_cd = float(cd_info.get("CD", base_cd) or base_cd)
        except (TypeError, ValueError):
            total_cd = float(base_cd)
        try:
            begin_time = float(cd_info.get("beginTime", 0) or 0)
        except (TypeError, ValueError):
            begin_time = 0.0
        if begin_time > 0:
            remaining_f = total_cd - (now - begin_time)
            if remaining_f > -SKILL_CD_SAFETY_BUFFER_SEC:
                in_cooldown = True
                remain_sec = max(1, int(math.ceil(max(0.0, remaining_f))))
            else:
                remain_sec = 0
        else:
            remain_sec = 0
        if is_wait_cb:
            in_cooldown = True
            remain_sec = max(1, remain_sec)
        total_cd = int(total_cd)
    else:
        total_cd = base_cd
        remain_sec = 0

    h = remain_sec // 3600
    m = (remain_sec % 3600) // 60
    s = remain_sec % 60
    remain_formatted = f"{h:02d}:{m:02d}:{s:02d}"

    return {
        "found": is_found,
        "skill_id": target_id,
        "skill_key": canonical_key,
        "skill_name": target_name,
        "icon": target_icon,
        "active_set_id": active_set_id,
        "is_in_active_set": is_in_active,
        "recommended_set": recommended_set,
        "needs_set_switch": needs_switch,
        "sets": matching_sets,
        "all_available_sets": all_sets_summary,
        "cooldown": {
            "in_cooldown": in_cooldown,
            "is_wait_cb": is_wait_cb,
            "remain_seconds": remain_sec,
            "remain_formatted": remain_formatted,
            "total_cd": total_cd
        }
    }


class SkillsTask(BaseTask):
    """
    مهمة الاستعلام الذكي وتفعيل المهارات التلقائية.
    """
    name = "skills"

    def __init__(self, conn: GameConnection, config: Optional[Dict[str, Any]] = None):
        super().__init__(conn, config)
        self.check_only: bool = self.config.get("check_only", False)

        # المهارات المطلوب فحصها وتفعيلها:
        #   - غياب المفتاحين تماماً (أو None) => الافتراضي: كل المهارات (للتشغيل اليدوي CLI)
        #   - قائمة/نص فارغ => لا مهارات (لا يُرسل أي طلب)
        all_keys = list(SUPPORTED_SKILLS.keys())
        if "skills" in self.config and self.config.get("skills") is not None:
            requested: Any = self.config.get("skills")
        elif "target_skills" in self.config and self.config.get("target_skills") is not None:
            requested = self.config.get("target_skills")
        else:
            requested = None

        if requested is None:
            self.target_keys = all_keys
        else:
            if isinstance(requested, str):
                raw = [k.strip().lower() for k in requested.replace("،", ",").split(",") if k.strip()]
            elif isinstance(requested, (list, set, tuple)):
                raw = [str(k).strip().lower() for k in requested if str(k).strip()]
            else:
                raw = []

            self.target_keys = []
            for r in raw:
                if r in ("all", "الكل", "all_skills"):
                    self.target_keys = all_keys
                    break
                resolved = SKILL_ALIASES.get(r, r)
                if resolved in SUPPORTED_SKILLS and resolved not in self.target_keys:
                    self.target_keys.append(resolved)

    # ──────────────────────────────────────────────────────────────────
    #  فحوصات الجاهزية من الذاكرة الحية (Zero-Request Pre-Checks)
    # ──────────────────────────────────────────────────────────────────

    def _get_server_now(self) -> float:
        """توقيت السيرفر الموثق من محرك الذاكرة الحية (مطابق لـ timeCtrl:getServerTime في اللعبة)."""
        engine = getattr(self.conn, "memory_engine", None)
        getter = getattr(engine, "get_server_now", None) or getattr(engine, "get_server_time", None)
        if callable(getter):
            try:
                return float(getter())
            except Exception:
                pass
        return time.time()

    def _get_castle_info(self) -> Tuple[Optional[int], Optional[int]]:
        """يعيد (مستوى القلعة، عدد حقول الإنتاج المبنية) من cityCtrl.blist، أو None عند غياب البيانات."""
        city = self.conn.init_data.get("cityCtrl")
        if not isinstance(city, dict):
            return None, None
        blist = city.get("blist")
        if not isinstance(blist, list) or not blist:
            return None, None

        castle_lv = 0
        farms = 0
        for b in blist:
            if not isinstance(b, dict):
                continue
            binfo = b.get("binfo") if isinstance(b.get("binfo"), dict) else b
            try:
                bid = int(binfo.get("bid"))
                lv = int(binfo.get("lv", 0) or 0)
            except (TypeError, ValueError):
                continue
            if bid == 101:
                castle_lv = max(castle_lv, lv)
            elif bid in RESOURCE_FARM_BIDS and lv >= 1:
                farms += 1
        return (castle_lv if castle_lv > 0 else None), farms

    @staticmethod
    def _is_set_unlocked(set_id: str, castle_lv: Optional[int], vip_lv: int) -> Tuple[bool, Optional[str]]:
        """شروط فتح الأطقم مطابقة لـ lordskill_set_config.lua وشرط الجارية (قلعة >= 15)."""
        if set_id == "999":
            if castle_lv is not None and castle_lv < BEAUTY_UNLOCK_CASTLE_LV:
                return False, f"مهارات الجارية تتطلب قلعة {BEAUTY_UNLOCK_CASTLE_LV}+ (الحالية {castle_lv})"
            return True, None
        req = SKILL_SET_UNLOCK_REQUIREMENTS.get(set_id)
        if req is None:
            return False, f"طقم المواهب [{set_id}] غير معروف"
        min_castle, min_vip = req
        if castle_lv is not None and castle_lv < min_castle:
            return False, f"الطقم [{set_id}] يتطلب قلعة {min_castle}+ (الحالية {castle_lv})"
        if vip_lv < min_vip:
            return False, f"الطقم [{set_id}] يتطلب VIP {min_vip}+ (الحالي {vip_lv})"
        return True, None

    def _check_active_skill_buff(self, skill_key: str, server_now: float) -> Tuple[bool, int]:
        """هل باف المهارة نشط الآن في buffCtrl؟ (اللعبة تقفل زر الاستخدام أثناء نشاطه). يعيد (نشط، ثوانٍ متبقية)."""
        buff_ids = SKILL_BUFF_MAP.get(skill_key)
        if not buff_ids:
            return False, 0
        raw = self.conn.init_data.get("buffCtrl")
        if isinstance(raw, dict):
            raw = raw.get("buffList")
        if not isinstance(raw, list):
            return False, 0

        best_remain = 0
        for b in raw:
            if not isinstance(b, dict):
                continue
            try:
                bid = int(b.get("id", b.get("buffId")))
            except (TypeError, ValueError):
                continue
            if bid not in buff_ids:
                continue
            end_time = 0.0
            try:
                et = float(b.get("endTime") or 0)
                if et > 0:
                    end_time = et
                else:
                    bt = float(b.get("beginTime") or 0)
                    dur = float(b.get("time") or BUFF_DEFAULT_DURATIONS.get(bid, 0))
                    if bt > 0 and dur > 0:
                        end_time = bt + dur
            except (TypeError, ValueError):
                end_time = 0.0
            if end_time > 0:
                if end_time > server_now:
                    best_remain = max(best_remain, int(math.ceil(end_time - server_now)))
            else:
                # باف موجود بلا توقيت: السيرفر يزيله عند الانتهاء، فنعتبره نشطاً احتياطاً
                best_remain = max(best_remain, 1)
        return best_remain > 0, best_remain

    # ──────────────────────────────────────────────────────────────────
    #  الاستعلام الذكي عن المهارات (Smart Inquiry)
    # ──────────────────────────────────────────────────────────────────

    def get_skills_status(self) -> List[Dict[str, Any]]:
        """
        استعلام ذكي عن حالة المهارات، وأماكن أطقمها، وأوقات التبريد المتبقية، وجاهزيتها.
        يستخدم دالة find_skill_location لفحص أطقم المواهب وتحديد الطقم الأنسب بذكاء.
        """
        ctx = self._build_context()
        results = []
        for key in self.target_keys:
            if key not in SUPPORTED_SKILLS:
                continue
            results.append(self._evaluate_skill(key, ctx))
        return results

    def _build_context(self) -> Dict[str, Any]:
        """لقطة حية من الذاكرة الحية (قراءة فقط) تُستخدم في تقييم جاهزية المهارات."""
        init = self.conn.init_data
        lord_skill = init.get("lordSkillCtrl", {})
        if not isinstance(lord_skill, dict):
            lord_skill = {}
        vip_ctrl = init.get("vipCtrl", {})
        try:
            vip_lv = int(vip_ctrl.get("vipLv", 0) or 0) if isinstance(vip_ctrl, dict) else 0
        except (TypeError, ValueError):
            vip_lv = 0
        castle_lv, farms = self._get_castle_info()
        return {
            "lord_skill": lord_skill,
            "active_set": str(lord_skill.get("activeSetID") or "1"),
            "vip_lv": vip_lv,
            "castle_lv": castle_lv,
            "farms": farms,
            "server_now": self._get_server_now(),
        }

    def _evaluate_skill(self, key: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        """تقييم جاهزية مهارة واحدة بالكامل من الذاكرة الحية دون أي طلب سيرفر."""
        meta = SUPPORTED_SKILLS[key]
        active_set: str = ctx["active_set"]
        vip_lv: int = ctx["vip_lv"]
        castle_lv: Optional[int] = ctx["castle_lv"]
        farms: Optional[int] = ctx["farms"]
        server_now: float = ctx["server_now"]

        loc = find_skill_location(ctx["lord_skill"], key, server_now)
        is_unlocked = bool(loc.get("found", False))
        sets_ids = [str(s.get("set_id")) for s in loc.get("sets", [])]
        cooldown_data = loc.get("cooldown", {})
        has_cooldown = bool(cooldown_data.get("in_cooldown", False))
        remain_sec = cooldown_data.get("remain_seconds", 0)
        time_str = cooldown_data.get("remain_formatted", "00:00:00")
        cd_total = cooldown_data.get("total_cd", meta["base_cd"])

        needs_set_switch = False
        candidate_sets: List[str] = []
        target_set = active_set
        if key == "warehouse":
            target_set = "999"
        elif is_unlocked:
            if active_set in sets_ids:
                target_set = active_set
            else:
                needs_set_switch = True
                candidate_sets = [sid for sid in sets_ids if self._is_set_unlocked(sid, castle_lv, vip_lv)[0]]
                target_set = candidate_sets[0] if candidate_sets else (sets_ids[0] if sets_ids else active_set)

        buff_active, buff_remain = (False, 0)
        skip_reason: Optional[str] = None
        if is_unlocked and not has_cooldown:
            buff_active, buff_remain = self._check_active_skill_buff(key, server_now)
            if key == "warehouse":
                _ok, reason = self._is_set_unlocked("999", castle_lv, vip_lv)
                if not _ok:
                    skip_reason = reason
            if skip_reason is None and key == "harvest" and farms is not None and farms <= 0:
                skip_reason = "لا يوجد أي حقل إنتاج مبني في القلعة"
            if skip_reason is None and needs_set_switch:
                # حماية الذهب: التبديل بين أطقم المواهب مجاني فقط عند VIP 7 فما فوق
                if vip_lv < 7:
                    skip_reason = f"تتطلب طقم المواهب [{target_set}] ولكن القلعة VIP {vip_lv} (التبديل المجاني يتطلب VIP 7+ لمنع استهلاك 1000 ذهب)"
                elif not candidate_sets:
                    reasons = [self._is_set_unlocked(sid, castle_lv, vip_lv)[1] for sid in sets_ids]
                    skip_reason = next((r for r in reasons if r), "لا يوجد طقم مواهب مفتوح يحوي المهارة")

        is_ready = bool(is_unlocked and not has_cooldown and not buff_active and skip_reason is None)

        return {
            "key": key,
            "id": loc.get("skill_id", meta["id"]),
            "name": loc.get("skill_name", meta["name"]),
            "icon": loc.get("icon", meta["icon"]),
            "desc": meta["desc"],
            "set_id": target_set,
            "active_set": active_set,
            "is_unlocked": is_unlocked,
            "is_active_set_match": bool(loc.get("is_in_active_set", False)),
            "needs_set_switch": needs_set_switch,
            "candidate_sets": candidate_sets,
            "matching_sets": loc.get("sets", []),
            "cd_total": cd_total,
            "remain_seconds": remain_sec,
            "remain_formatted": time_str,
            "buff_active": buff_active,
            "buff_remain_seconds": buff_remain,
            "is_ready": is_ready,
            "skip_reason": skip_reason,
        }

    @staticmethod
    def _group_by_set(switching: List[Dict[str, Any]]) -> List[Tuple[str, List[Dict[str, Any]]]]:
        """تجميع المهارات التي تحتاج تبديل طقم في أقل عدد ممكن من الأطقم (تبديل واحد لكل طقم)."""
        remaining = list(switching)
        groups: List[Tuple[str, List[Dict[str, Any]]]] = []
        while remaining:
            counts: Dict[str, int] = {}
            for s in remaining:
                for sid in s.get("candidate_sets", []):
                    counts[sid] = counts.get(sid, 0) + 1
            if not counts:
                break
            best = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            grp = [s for s in remaining if best in s.get("candidate_sets", [])]
            groups.append((best, grp))
            remaining = [s for s in remaining if best not in s.get("candidate_sets", [])]
        return groups

    # ──────────────────────────────────────────────────────────────────
    #  تفعيل مهارة واحدة (Skill Activation)
    # ──────────────────────────────────────────────────────────────────

    async def _activate_skill(self, skill_info: Dict[str, Any], set_id: str) -> Tuple[bool, str]:
        """
        إرسال طلب تفعيل المهارة (1002/22) بعد فحص نهائي لحظي من الذاكرة الحية.
        لا يعدّل الذاكرة الحية إطلاقاً: التبريد وبقية الحالة تصل من ردود وإشعارات السيرفر عبر LiveMemoryEngine.
        """
        # فحص لحظي أخير: جاهزية المهارة والطقم الحي الفعلي (لضمان 0 طلبات مرفوضة)
        ctx = self._build_context()
        fresh = self._evaluate_skill(skill_info["key"], ctx)
        if not fresh["is_ready"]:
            if fresh["skip_reason"]:
                return False, f"تم التخطي قبل الإرسال: {fresh['skip_reason']}"
            if fresh["buff_active"]:
                return False, "تم التخطي قبل الإرسال: باف المهارة لا يزال نشطاً"
            return False, "تم التخطي قبل الإرسال: المهارة غير جاهزة (تبريد أو غير مفتوحة)"
        if set_id != "999" and ctx["active_set"] != set_id:
            return False, f"تم التخطي قبل الإرسال: الطقم الحي [{ctx['active_set']}] لا يطابق الطقم المطلوب [{set_id}]"

        payload = {
            "setId": set_id,
            "skillID": int(fresh["id"])
        }

        self.log.info(
            f"🚀 جارٍ تفعيل مهارة [{fresh['name']}] (ID: {fresh['id']}, Set: {set_id})..."
        )

        try:
            rsp = await self.conn.query("1002", "22", payload)
        except Exception as e:
            return False, f"استثناء أثناء تفعيل المهارة: {e}"

        if not rsp:
            return False, "لم يتم استلام رد من السيرفر أثناء تفعيل المهارة"

        err = str(rsp.get("err", ""))
        if err == "0":
            rsp_data = rsp.get("data", {})
            try:
                new_cd = int(rsp_data.get("CD", fresh["cd_total"])) if isinstance(rsp_data, dict) else int(fresh["cd_total"])
            except (TypeError, ValueError):
                new_cd = int(fresh["cd_total"] or 0)
            hours = new_cd // 3600
            hours_label = f"{hours} ساعات" if (3 <= hours <= 10) else (f"{hours} ساعة" if hours > 10 else ("ساعتان" if hours == 2 else "ساعة واحدة"))
            return True, f"تم التفعيل بنجاح (فترة التبريد: {hours_label})"
        if err in ("3013", "3027"):
            return False, "المهارة لا تزال قيد فترة التبريد في السيرفر (In Cooldown)"
        if err == "3020":
            return False, f"المهارة غير موجودة في طقم المواهب رقم {set_id}"
        if err == "7":
            return False, f"طقم المواهب {set_id} غير نشط في القلعة"
        if err == "3006":
            return False, "المهارة غير مفتوحة أو لم يتم تعلمها"
        return False, f"فشل التفعيل (كود الخطأ: {err})"

    async def _switch_set(self, set_id: str) -> bool:
        """
        إرسال طلب تبديل الطقم (1002/23) بعد التأكد أن الطقم الحي مختلف وأن الشروط مستوفاة.
        يعتمد على رد السيرفر الذي يلتقطه LiveMemoryEngine لتحديث activeSetID (بلا أي كتابة يدوية).
        """
        ctx = self._build_context()
        if ctx["active_set"] == set_id:
            return True
        if set_id == "999":
            return False
        if ctx["vip_lv"] < 7:
            self.log.info(f"⏭️ تم تخطي التبديل إلى الطقم [{set_id}] لحماية الذهب (VIP {ctx['vip_lv']} < 7)")
            return False
        ok, reason = self._is_set_unlocked(set_id, ctx["castle_lv"], ctx["vip_lv"])
        if not ok:
            self.log.info(f"⏭️ تم تخطي التبديل إلى الطقم [{set_id}]: {reason}")
            return False

        self.log.info(f"🔄 تبديل طقم المواهب من [{ctx['active_set']}] إلى [{set_id}] (VIP {ctx['vip_lv']} مجاني)...")
        try:
            sw_rsp = await self.conn.query("1002", "23", {"setID": set_id})
        except Exception as e:
            self.log.warning(f"⚠️ استثناء أثناء تبديل الطقم إلى [{set_id}]: {e}")
            return False
        if not sw_rsp or str(sw_rsp.get("err", "")) != "0":
            err_code = str(sw_rsp.get("err", "timeout")) if sw_rsp else "no_response"
            self.log.warning(f"⚠️ فشل تبديل طقم المواهب إلى [{set_id}] (كود {err_code})")
            return False

        # انتظار وصول التحديث الحي للطقم من رد السيرفر (قراءة فقط)
        for _ in range(8):
            if self._build_context()["active_set"] == set_id:
                return True
            await asyncio.sleep(0.25)
        self.log.warning(f"⚠️ لم يظهر الطقم [{set_id}] نشطاً في الذاكرة الحية بعد التبديل — تخطي مهاراته")
        return False

    # ──────────────────────────────────────────────────────────────────
    #  تنفيذ المهمة (Main Task Flow)
    # ──────────────────────────────────────────────────────────────────

    async def run(self) -> TaskResult:
        """
        تنفيذ الاستعلام والتفعيل التلقائي للمهارات الجاهزة.
        """
        # لا انتظار مصطنع: إن لم تكن بيانات المهارات محمّلة في الذاكرة الحية نتخطى فوراً دون أي طلب
        lord_skill_mem = self.conn.init_data.get("lordSkillCtrl")
        if not isinstance(lord_skill_mem, dict) or not lord_skill_mem:
            return TaskResult.ok("⏭️ بيانات المهارات غير محمّلة في الذاكرة الحية — تم التخطي", skills=[], activated=0)

        if not self.target_keys:
            return TaskResult.ok("⏭️ لا توجد مهارات محددة", skills=[], activated=0)

        skills = self.get_skills_status()
        if not skills:
            return TaskResult.fail("لم يتم العثور على مهارات للفحص!")

        ready_skills = [s for s in skills if s["is_ready"]]
        cooldown_skills = [s for s in skills if s["is_unlocked"] and not s["is_ready"]]
        locked_skills = [s for s in skills if not s["is_unlocked"]]

        # طباعة تنبيهات المهارات التي تم تخطيها (VIP، شروط الأطقم، حقول الإنتاج...)
        for s in skills:
            if s.get("skip_reason"):
                self.log.info(f"⏭️ {s['icon']} [{s['name']}]: {s['skip_reason']}")

        # طباعة تقرير الاستعلام
        self._print_inquiry_report(skills)

        # إذا كان وضع الفحص فقط
        if self.check_only:
            msg = f"🔍 تم الاستعلام: جاهزة: {len(ready_skills)} | قيد التبريد: {len(cooldown_skills)} | غير مفتوحة: {len(locked_skills)}"
            return TaskResult.ok(msg, skills=skills, ready_count=len(ready_skills))

        if not ready_skills:
            return TaskResult.ok(
                f"⏳ لا توجد مهارات جاهزة للتفعيل حالياً (قيد التبريد: {len(cooldown_skills)} | غير مفتوحة: {len(locked_skills)})",
                skills=skills,
                activated=0
            )

        activated_count = 0
        failed_count = 0
        sent_any = False
        original_set = self._build_context()["active_set"]
        switched_any = False

        async def _run_one(skill: Dict[str, Any], set_id: str) -> None:
            nonlocal activated_count, failed_count, sent_any
            # فاصل زمني أمان ضد الحظر (Human Jitter) بين الطلبات المتتالية
            if sent_any:
                jitter = round(random.uniform(2.0, 3.8), 2)
                self.log.info(f"🛡️ انتظار أمان بشري: {jitter} ثانية...")
                await asyncio.sleep(jitter)
            ok, note = await self._activate_skill(skill, set_id)
            if note.startswith("تم التخطي قبل الإرسال"):
                failed_count += 1
                self.log.info(f"{skill['icon']} [{skill['name']}]: ⏭️ {note}")
                return
            sent_any = True
            if ok:
                activated_count += 1
                self.log.info(f"{skill['icon']} [{skill['name']}]: ✅ {note}")
            else:
                failed_count += 1
                self.log.warning(f"{skill['icon']} [{skill['name']}]: ❌ {note}")

        direct_skills = [s for s in ready_skills if not s["needs_set_switch"]]
        switching_skills = [s for s in ready_skills if s["needs_set_switch"]]

        try:
            # 1) المهارات التي لا تحتاج تبديل طقم (الطقم النشط + مهارة الجارية 999)
            for skill in direct_skills:
                await _run_one(skill, "999" if skill["key"] == "warehouse" else skill["active_set"])

            # 2) تجميع بقية المهارات حسب الطقم: تبديل واحد لكل طقم
            for set_id, group in self._group_by_set(switching_skills):
                if sent_any:
                    await asyncio.sleep(round(random.uniform(1.0, 1.5), 2))
                if not await self._switch_set(set_id):
                    failed_count += len(group)
                    continue
                switched_any = True
                await asyncio.sleep(round(random.uniform(1.0, 1.5), 2))
                for skill in group:
                    await _run_one(skill, set_id)
        finally:
            # 3) العودة للطقم الأصلي مرة واحدة فقط، اعتماداً على الطقم الحي الفعلي من الذاكرة الحية
            if switched_any and original_set not in ("", "999") and getattr(self.conn, "_alive", True):
                try:
                    await asyncio.sleep(2.5)
                    live_set = self._build_context()["active_set"]
                    if live_set != original_set:
                        self.log.info(f"🔁 إعادة تفعيل الطقم الأصلي [{original_set}] بعد اكتمال المهارات...")
                        re_rsp = await self.conn.query("1002", "23", {"setID": original_set})
                        if re_rsp and str(re_rsp.get("err", "")) == "0":
                            self.log.info(f"✅ تم استرجاع الطقم الأصلي [{original_set}] بنجاح.")
                        else:
                            self.log.warning(f"⚠️ تعذر استرجاع الطقم الأصلي [{original_set}]: {re_rsp}")
                except Exception as ex:
                    self.log.warning(f"⚠️ خطأ أثناء استرجاع الطقم الأصلي [{original_set}]: {ex}")

        skills_word = "مهارة واحدة" if activated_count == 1 else ("مهارتين" if activated_count == 2 else f"{activated_count} مهارات")
        summary = (
            f"🎯 اكتملت المهمة: تم تفعيل {skills_word} بنجاح"
            + (f" (وتخطي/فشل {failed_count})" if failed_count > 0 else "")
            + f" | قيد التبريد: {len(cooldown_skills)}"
            + (f" | غير مفتوحة: {len(locked_skills)}" if locked_skills else "")
        )
        return TaskResult.ok(summary, activated=activated_count, failed=failed_count)

    # ──────────────────────────────────────────────────────────────────
    #  عرض التقرير التنسيقي في الطرفية
    # ──────────────────────────────────────────────────────────────────

    def _print_inquiry_report(self, skills: List[Dict[str, Any]]):
        """تقرير الطرفية — معطّل في Thread Pool mode (المعلومات تمر عبر Firebase)."""
        pass


# ════════════════════════════════════════════════════════════════════
#  نقطة الدخول كملف مستقل (CLI Runner)
# ════════════════════════════════════════════════════════════════════

async def _cli_main():
    parser = argparse.ArgumentParser(description="مهمة الاستعلام الذكي وتفعيل المهارات")
    parser.add_argument("--email", type=str, help="البريد الإلكتروني للحساب")
    parser.add_argument("--check-only", action="store_true", help="استعلام فقط وعرض حالة المهارات دون تفعيل")
    parser.add_argument("--skills", type=str, default=None, help="المهارات المطلوبة (harvest,gather,warehouse)")
    args = parser.parse_args()

    sm = SessionManager()
    accounts = sm.load()
    if not accounts:
        print("❌ لا توجد حسابات مسجلة في session_cache.json!")
        return

    target_email = args.email or next(iter(accounts.keys()))
    acc = accounts.get(target_email)
    if not acc:
        print(f"❌ الحساب {target_email} غير موجود!")
        return

    print(f"📡 جارٍ الاتصال بالحساب: {target_email}...")
    conn = GameConnection(acc)
    if not await conn.connect():
        print("❌ فشل الاتصال بالسيرفر!")
        return

    config = {
        "check_only": args.check_only,
        "skills": args.skills
    }

    task = SkillsTask(conn, config)
    res = await task.run()

    print(f"\n📊 النتيجة النهائية: {res.message}\n")
    await conn.close()


if __name__ == "__main__":
    asyncio.run(_cli_main())
