# -*- coding: utf-8 -*-
"""
tasks/building.py — مهمة البناء والتطوير (القلعة ولوازمها + المباني الداعمة)
═════════════════════════════════════════════════════════════════════════════
مبنية على الذاكرة الحية بالكامل ووفق منطق سورس اللعبة الأصلي:
  - buildLogic_dec.lua   : upgrade/build، getIdleBuildQueue، getFreeSpeedUpTime، getUpgradeTime
  - cityCtrl_dec.lua     : 1001/2 بناء، 1001/3 ترقية، 1001/8 حصاد، createBuild
  - queueCtrl_dec.lua    : 1003/2 تسريع بالأدوات {qtype, mode, otherinfo, count, decreaseTime}
  - buildinfo.lua        : bmaxcount / isbuild / maxlv / initlv
  - vip.lua (VIP V2)     : امتياز 221 (وقت البناء المجاني) و 71 (الطابور الثاني المجاني)

القواعد:
  1. القلعة أولاً: حل سلسلة المتطلبات من الأسفل للأعلى (بناء الناقص + ترقية اللوازم) ثم القلعة.
  2. أي طابور فارغ بعدها يُستغل للمباني الداعمة المختارة (الأقل مستوى أولاً).
  3. صفر استعلامات قراءة: لا يُرسل إلا أوامر التنفيذ، وتُحدَّث الذاكرة محلياً بعد كل نجاح.
  4. mode 3 (مجاني فوري) إذا كانت مدة الترقية <= الوقت المجاني، وإلا mode 0. الذهب ممنوع قطعياً.
  5. أدوات التسريع فقط عند تفعيل التسريع وللقلعة ولوازمها فقط.

التشغيل المستقل:
    python tasks/building.py --email shook123@gmail.com --castle --speedup --buildings
"""

from __future__ import annotations

import os
import sys

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

import asyncio
import json
import logging
import math
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from tasks.base_task import BaseTask, TaskResult, ConnectionCircuitBreakerError


# ════════════════════════════════════════════════════════════════════
#  تعريفات المباني
# ════════════════════════════════════════════════════════════════════

BUILDING_INFO: Dict[str, Dict[str, Any]] = {
    "101": {"name": "🏰 القلعة (Castle)", "name_ar": "القلعة", "category": "castle", "harvest": False, "max_lv": 130},
    "102": {"name": "🧱 الأسوار (Walls)", "name_ar": "الأسوار", "category": "walls", "harvest": False, "max_lv": 130},
    "103": {"name": "🛡️ البرج الدفاعي (Turret)", "name_ar": "البرج الدفاعي", "category": "defense", "harvest": False, "max_lv": 130},
    "104": {"name": "🔭 برج المراقبة (Watchtower)", "name_ar": "برج المراقبة", "category": "watchtower", "harvest": False, "max_lv": 30},
    "105": {"name": "📦 المستودع (Depot)", "name_ar": "المستودع", "category": "depot", "harvest": False, "max_lv": 130},
    "107": {"name": "💰 التاجر (Merchant)", "name_ar": "التاجر", "category": "merchant", "harvest": False, "max_lv": 1},
    "108": {"name": "⚓ الميناء (Port)", "name_ar": "الميناء", "category": "port", "harvest": False, "max_lv": 1},
    "111": {"name": "🏛️ السفارة (Embassy)", "name_ar": "السفارة", "category": "embassy", "harvest": False, "max_lv": 130},
    "112": {"name": "⚖️ السوق (Market)", "name_ar": "السوق", "category": "market", "harvest": False, "max_lv": 30},
    "113": {"name": "🎓 المعهد (College)", "name_ar": "المعهد", "category": "college", "harvest": False, "max_lv": 130},
    "114": {"name": "⛲ نافورة الأمنيات (Wishing Well)", "name_ar": "نافورة الأمنيات", "category": "wishing", "harvest": False, "max_lv": 130},
    "115": {"name": "⚒️ الحداد (Blacksmith)", "name_ar": "الحداد", "category": "blacksmith", "harvest": False, "max_lv": 30},
    "116": {"name": "🐎 معسكر الخيالة (Stables)", "name_ar": "معسكر الخيالة", "category": "camp", "harvest": False, "max_lv": 130},
    "117": {"name": "🏹 معسكر الرماة (Range)", "name_ar": "معسكر الرماة", "category": "camp", "harvest": False, "max_lv": 130},
    "118": {"name": "🛡️ معسكر المشاة (Barracks)", "name_ar": "معسكر المشاة", "category": "camp", "harvest": False, "max_lv": 130},
    "119": {"name": "🚜 معسكر العربات (Chariot Plant)", "name_ar": "معسكر العربات", "category": "camp", "harvest": False, "max_lv": 130},
    "120": {"name": "🏰 الحصن (Fortress)", "name_ar": "الحصن", "category": "fortress", "harvest": False, "max_lv": 30},
    "121": {"name": "🎯 ساحة التدريب (Drill Grounds)", "name_ar": "ساحة التدريب", "category": "drill", "harvest": False, "max_lv": 130},
    "122": {"name": "⚔️ قاعة الحرب (Hall of War)", "name_ar": "قاعة الحرب", "category": "warhall", "harvest": False, "max_lv": 130},
    "201": {"name": "🌾 مزرعة القمح (Farm)", "name_ar": "مزرعة القمح", "category": "resource", "harvest": True, "max_lv": 130},
    "202": {"name": "🪵 منشرة الخشب (Sawmill)", "name_ar": "منشرة الخشب", "category": "resource", "harvest": True, "max_lv": 130},
    "203": {"name": "⛏️ منجم الحديد (Iron Mine)", "name_ar": "منجم الحديد", "category": "resource", "harvest": True, "max_lv": 130},
    "204": {"name": "🪙 منجم الكوارتز (Quartz Mine)", "name_ar": "منجم الكوارتز", "category": "resource", "harvest": True, "max_lv": 130},
    "205": {"name": "⛺ الخيمة العسكرية (Military Tent)", "name_ar": "الخيمة العسكرية", "category": "tent", "harvest": False, "max_lv": 130},
    "206": {"name": "🏥 المشفى (Hospital)", "name_ar": "المشفى", "category": "hospital", "harvest": False, "max_lv": 130},
    "207": {"name": "💎 منجم الكريستال (Crystal Mine)", "name_ar": "منجم الكريستال", "category": "crystal", "harvest": True, "max_lv": 80},
    "301": {"name": "🎖️ هيبة السلطان (Sultan's Glory)", "name_ar": "هيبة السلطان", "category": "honor", "harvest": False, "max_lv": 130},
    "302": {"name": "👑 القصر النخبوي (Elite Palace)", "name_ar": "القصر النخبوي", "category": "elite", "harvest": False, "max_lv": 5},
}

# buildinfo.lua: (btype, bmaxcount, isbuild, maxlv, initlv)
BUILD_META: Dict[str, Tuple[int, int, int, int, int]] = {
    "101": (0, 1, 0, 130, 1), "102": (0, 1, 0, 130, 1), "103": (0, 2, 0, 130, 1),
    "104": (0, 1, 0, 30, 1), "105": (0, 1, 0, 130, 1), "111": (0, 1, 0, 130, 1),
    "112": (0, 1, 1, 30, 1), "113": (0, 1, 0, 130, 1), "114": (0, 1, 0, 130, 1),
    "115": (0, 1, 0, 30, 1), "116": (0, 1, 1, 130, 1), "117": (0, 1, 1, 130, 1),
    "118": (0, 1, 1, 130, 1), "119": (0, 1, 1, 130, 1), "120": (0, 1, 1, 30, 1),
    "121": (0, 1, 0, 130, 1), "122": (0, 1, 0, 130, 1),
    "201": (1, 10, 1, 130, 1), "202": (1, 10, 1, 130, 1), "203": (1, 8, 1, 130, 1),
    "204": (1, 8, 1, 130, 1), "205": (1, 8, 1, 130, 1), "206": (1, 8, 1, 130, 1),
    "301": (3, 1, 1, 130, 30), "302": (3, 1, 0, 5, 1), "207": (3, 1, 0, 80, 1),
}

# مفاتيح الواجهة للمباني الداعمة الستة
SUPPORT_KEY_TO_BID: Dict[str, str] = {
    "farm": "201", "sawmill": "202", "iron_mine": "203",
    "quartz_mine": "204", "hospital": "206", "military_tent": "205",
}
DEFAULT_SUPPORT_BIDS: List[str] = ["201", "202", "203", "204", "206", "205"]

# طوابير الأنشطة الداخلية (queueTypeDef_dec.lua) — لا يُرقّى مبنى مشغول بنشاط
INTERNAL_ACTIVITY_QUEUES: Dict[str, str] = {
    "113": "1212",  # أبحاث المعهد
    "116": "1204",  # تدريب الخيالة
    "117": "1205",  # تدريب الرماة
    "118": "1206",  # تدريب المشاة
    "119": "1203",  # تدريب العربات
    "120": "1207",  # تصنيع الفخاخ
    "206": "1202",  # علاج الجرحى
    "115": "1229",  # صناعة العتاد
}

BUILD_QUEUES: Tuple[str, str] = ("1200", "1201")  # free_build_queue / charge_build_queue

LOCK_STATE = "8"              # BUILD_STATE.LOCK: مبنى مقفل غير مبني
UNLOCK_EXCLUDED_BIDS = {"207"}  # منجم الكريستال يُفتح تلقائياً عند القلعة 60

# الوقت المجاني للبناء (constant.lua: NEW_FREE_TIME) وامتياز VIP 221 (vip.lua)
DEFAULT_FREE_TIME = 420
VIP_BUILD_FREE_TIME: Dict[int, int] = {
    1: 1800, 2: 1920, 3: 2040, 4: 2160, 5: 2280, 6: 2400, 7: 2520, 8: 2640, 9: 2760,
    10: 2880, 11: 3000, 12: 3300, 13: 3600, 14: 3900, 15: 4200, 16: 4500, 17: 5100, 18: 6000,
}
VIP_SECOND_QUEUE_MIN_LV = 2  # vip.lua: امتياز 71 (FREE_SECOND_BUILD_QUEUE) من VIP 2

# جداول سرعة البناء الرسمية من سورس اللعبة (buildLogic.lua:1129-1147)
MIRACLE_BUILD_SPEED_110005: Dict[int, float] = {
    1: 0.005, 2: 0.010, 3: 0.020, 4: 0.035, 5: 0.050,
}
MIRACLE_BUILD_SPEED_110035: Dict[int, float] = {
    1: 0.005, 2: 0.010, 3: 0.020, 4: 0.035, 5: 0.050,
    6: 0.070, 7: 0.090, 8: 0.120, 9: 0.150, 10: 0.200,
}
CITY_BUILD_SPEED_BUFF_PERMILLE: Dict[int, int] = {
    4008: 50, 4009: 100, 5202: 80, 5211: 50, 5317: 100,
}

# أدوات التسريع (item.lua): البناء (5011xx) أولاً ثم العامة (5006xx)
SPEEDUP_ITEMS: List[Tuple[int, int]] = [
    (501105, 86400), (501104, 43200), (501103, 28800), (501102, 7200),
    (501107, 3600), (501101, 300), (501106, 60),
    (500605, 86400), (500604, 43200), (500603, 28800), (500602, 3600),
    (500601, 300), (500606, 60),
]

# رموز أخطاء السيرفر (errDef_dec.lua)
ERR_RES_NOT_REACH = "2"
ERR_QUEUE_BUSY = "1001"
ERR_CHARGE_QUEUE_TIME = "1002"
ERR_PRECOND = "1003"
ERR_MAX_BUILD = "1004"
ERR_BUILDSTATE = "1005"
ERR_TOOLS = "1008"
ERR_QUEUE_NOT_FOUND = "1010"
ERR_INDEX_HAVE_BUILD = "1020"

# الأمان البشري وحدود الدورة
CMD_MIN_DELAY = 2.5
CMD_MAX_DELAY = 5.0
MAX_SPEEDUP_CYCLES = 7        # دورة التسريع الواحدة = إكمال تسريع مبنى كامل
MAX_SAFETY_REQUESTS = 80      # سقف أمان تقني لمنع الحلقات اللانهائية فقط
SHORT_WAIT_THRESHOLD = 60.0   # انتظار الطابور إذا بقي فيه <= 60 ثانية بدل الخروج وهو يوشك أن يفرغ
MAX_CHAIN_DEPTH = 8

WAR_MEDAL_ID = "301101"

# ════════════════════════════════════════════════════════════════════
#  مواقع الأراضي (mainCityFunctions.lua)
# ════════════════════════════════════════════════════════════════════

FIXED_BUILDING_INDEXES: Dict[str, str] = {
    "101": "1050", "102": "1053", "103": "1052", "104": "1055",
    "108": "1068", "301": "1200", "302": "1201",
}
PREFER_INNER_CITY_INDEXES_STABLES: List[int] = [1064, 1063, 1067, 1061, 1062, 1065, 1058, 1059, 1060]
PREFER_INNER_CITY_INDEXES: List[int] = [1067, 1061, 1062, 1064, 1063, 1065, 1058, 1059, 1060]
PREFER_OUTER_CITY_INDEXES_SPECIAL: Dict[int, List[int]] = {
    201: [1102, 1100, 1101, 1103, 1104],
    202: [1107, 1105, 1106, 1108, 1109],
    205: [1111, 1110, 1112, 1113, 1114],
}
PREFER_OUTER_CITY_INDEXES_GENERAL: List[int] = [1107, 1102, 1104, 1106, 1111, 1103, 1101, 1100, 1108, 1109, 1105]
OPEN_GROUND_AREAS: Dict[int, Tuple[int, int]] = {
    1220: (1115, 1119), 1221: (1120, 1124), 1222: (1125, 1129), 1223: (1130, 1134),
}


def get_can_build_index(bid: str, used_indexes: Set[str], open_areas: Optional[List[int]] = None) -> Optional[str]:
    """اختيار خانة بناء شاغرة طبقاً لخوارزمية اللعبة (mainCityFunctions.lua)."""
    bid_str = str(bid)
    try:
        bid_int = int(bid_str)
    except ValueError:
        return None

    if bid_str in FIXED_BUILDING_INDEXES:
        if bid_str == "103":
            for idx in ("1052", "1054"):
                if idx not in used_indexes:
                    return idx
            return None
        idx = FIXED_BUILDING_INDEXES[bid_str]
        return idx if idx not in used_indexes else None

    candidates: List[int] = []

    def _add(i: int) -> None:
        if i not in candidates:
            candidates.append(i)

    is_inner = bid_int < 200 or bid_int >= 300
    if is_inner:
        for i in (PREFER_INNER_CITY_INDEXES_STABLES if bid_int == 116 else PREFER_INNER_CITY_INDEXES):
            _add(i)
        _add(1051)
        for i in range(1056, 1068):
            _add(i)
    else:
        for i in PREFER_OUTER_CITY_INDEXES_SPECIAL.get(bid_int, []):
            _add(i)
        for i in PREFER_OUTER_CITY_INDEXES_GENERAL:
            _add(i)
        for i in range(1100, 1115):
            _add(i)
        for area_id in open_areas or []:
            if area_id in OPEN_GROUND_AREAS:
                lo, hi = OPEN_GROUND_AREAS[area_id]
                for i in range(lo, hi + 1):
                    _add(i)

    for i in candidates:
        if str(i) not in used_indexes:
            return str(i)
    return None


# ════════════════════════════════════════════════════════════════════
#  جدول المتطلبات والتكاليف (core/buildings_prereqs.json)
# ════════════════════════════════════════════════════════════════════

_PREREQS_CACHE: Optional[Dict[str, Dict[str, Any]]] = None


def load_building_configs() -> Dict[str, Dict[str, Any]]:
    global _PREREQS_CACHE
    if _PREREQS_CACHE is None:
        path = os.path.join(_ROOT_DIR, "core", "buildings_prereqs.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                _PREREQS_CACHE = json.load(f)
        except Exception:
            _PREREQS_CACHE = {}
    return _PREREQS_CACHE


def get_level_config(bid: str, lv: int) -> Dict[str, Any]:
    return load_building_configs().get(str(bid), {}).get(str(int(lv)), {}) or {}


def format_duration(seconds: float) -> str:
    total = int(max(0, seconds or 0))
    d, rem = divmod(total, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    parts = []
    if d:
        parts.append(f"{d}ي")
    if h:
        parts.append(f"{h}س")
    if m:
        parts.append(f"{m}د")
    if s and not d and not h:
        parts.append(f"{s}ث")
    return " ".join(parts) if parts else "0ث"


def bname(bid: str) -> str:
    return BUILDING_INFO.get(str(bid), {}).get("name_ar", f"مبنى #{bid}")


# ════════════════════════════════════════════════════════════════════
#  المهمة
# ════════════════════════════════════════════════════════════════════

class BuildingTask(BaseTask):
    """ترقية القلعة ولوازمها والمباني الداعمة بالاعتماد على الذاكرة الحية."""

    name = "building"

    def __init__(self, conn: Any, config: Optional[Dict[str, Any]] = None):
        super().__init__(conn, config or {})
        cfg = self.config
        self.do_castle = bool(cfg.get("upgrade_castle", cfg.get("castle", True)))
        self.do_support = bool(cfg.get("upgrade_support_buildings", cfg.get("buildings", True)))
        self.do_speedup = bool(cfg.get("speedup_castle", cfg.get("speedup", False)))
        self.commands_used = 0
        self.speedup_cycles_done = 0
        self.speedup_exhausted = False
        self.actions: List[str] = []
        self.blocked: Set[Tuple[str, str]] = set()                    # (bid, index) فشلت هذه الدورة
        self.blocked_bids: Set[str] = set()                           # أنواع مبانٍ تعذر تأمين مواردها هذه الدورة
        self.chain_bids: Set[str] = {"101"}
        self.slot_blocked: Set[str] = set()                           # طوابير مرفوضة هذه الدورة
        self.unfinishable_queues: Set[Tuple[str, str, int]] = set()   # (qtype, bid, lv) تعذر إكمال تسريعها
        self._depleted_tools: Set[int] = set()                        # أدوات تسريع رفضها السيرفر بـ 1008
        self._medals_reported = False

    # ── حالة دائمة على الاتصال (تبقى بين الدورات) ──

    @property
    def _pending(self) -> Dict[Tuple[str, str], Dict[str, Any]]:
        """اكتمالات محلية: (bid, iid) -> {lv, done_at} لمنع ازدواج الزيادة مع إشعارات السيرفر."""
        store = getattr(self.conn, "_building_pending", None)
        if not isinstance(store, dict):
            store = {}
            try:
                setattr(self.conn, "_building_pending", store)
            except Exception:
                pass
        return store

    @property
    def _single_queue_learned(self) -> bool:
        return bool(getattr(self.conn, "_building_single_queue", False))

    def _learn_single_queue(self) -> None:
        try:
            setattr(self.conn, "_building_single_queue", True)
        except Exception:
            pass

    # ── قراءة الذاكرة الحية ──

    def _city(self) -> Dict[str, Any]:
        c = self.get_ctrl("cityCtrl")
        return c if isinstance(c, dict) else {}

    def _queue_ctrl(self) -> Dict[str, Any]:
        q = self.get_ctrl("queueCtrl")
        if isinstance(q, dict):
            return q
        if self.conn is not None and isinstance(getattr(self.conn, "init_data", None), dict):
            self.conn.init_data["queueCtrl"] = {}
            return self.conn.init_data["queueCtrl"]
        return {}

    def _buildings(self) -> List[Dict[str, Any]]:
        out = []
        for b in self._city().get("blist", []) or []:
            if isinstance(b, dict):
                bi = b.get("binfo") if isinstance(b.get("binfo"), dict) else b
                if isinstance(bi, dict) and bi.get("bid") is not None:
                    out.append(bi)
        return out

    def _instances(self, bid: str) -> List[Dict[str, Any]]:
        return [b for b in self._buildings() if str(b.get("bid")) == str(bid)]

    def _open_areas(self) -> List[int]:
        areas = self._city().get("arealist") or self._city().get("areaList") or []
        return [int(a) for a in areas if str(a).isdigit()]

    def _used_indexes(self) -> Set[str]:
        return {str(b.get("index")) for b in self._buildings() if b.get("index") not in (None, "")}

    def _now(self) -> float:
        eng = getattr(self.conn, "memory_engine", None)
        if eng is not None and hasattr(eng, "get_server_time"):
            try:
                return float(eng.get_server_time())
            except Exception:
                pass
        return time.time()

    def _active_queues(self) -> Dict[str, Dict[str, Any]]:
        """طوابير البناء النشطة 1200/1201 من queueCtrl مع مزامنة المنتهي منها محلياً."""
        qctrl = self._queue_ctrl()
        now = self._now()
        active: Dict[str, Dict[str, Any]] = {}
        for qt in BUILD_QUEUES:
            q = qctrl.get(qt)
            if not isinstance(q, dict):
                continue
            data = q.get("data") if isinstance(q.get("data"), dict) else {}
            bid = str(data.get("bid", "") or "")
            st = self._safe_float(q.get("starttime"), 0.0)
            tt = self._safe_float(q.get("totaltime"), 0.0)
            remain = (st + tt) - now if st > 0 else tt
            if not bid:
                continue
            info = {
                "qtype": qt,
                "bid": bid,
                "iid": str(data.get("iid", "0") or "0"),
                "lv": self._safe_int(data.get("lv"), 0),
                "optype": str(data.get("optype", "2")),
                "index": str(data.get("index", "") or ""),
                "remain": remain,
                "estimated": bool(q.get("_bot_estimated")),
            }
            if remain <= 0:
                self._mark_completed(info)
                qctrl.pop(qt, None)
                continue
            active[qt] = info
        return active

    def _target_of_queue(self, info: Dict[str, Any]) -> int:
        if info.get("optype") == "0":
            return BUILD_META.get(info["bid"], (0, 1, 1, 130, 1))[4]
        return int(info.get("lv", 0)) + 1

    def _mark_completed(self, info: Dict[str, Any]) -> None:
        bid_s = str(info["bid"])
        iid_s = str(info.get("iid", "0"))
        idx_s = str(info.get("index", "") or "")
        key = (bid_s, iid_s)
        target = self._target_of_queue(info)
        prev = self._pending.get(key, {}).get("lv", 0)
        self._pending[key] = {"lv": max(prev, target), "done_at": self._now()}
        for b in self._buildings():
            if str(b.get("bid")) == bid_s and (str(b.get("iid", "0")) == iid_s or (idx_s and str(b.get("index", "")) == idx_s)):
                b["state"] = "0"

    def _eff_level(self, b: Dict[str, Any], active: Dict[str, Dict[str, Any]]) -> int:
        """المستوى الفعلي للمبنى: يدمج الاكتمالات المحلية ويعتبر المبنى قيد التشييد بمستوى 0."""
        bid, iid = str(b.get("bid")), str(b.get("iid", "0"))
        lv = self._safe_int(b.get("lv"), 0)
        pend = self._pending.get((bid, iid))
        if pend:
            lv = max(lv, int(pend.get("lv", 0)))
        elif str(b.get("state", "0")) == LOCK_STATE:
            return 0  # مبنى مقفل: لا يُحسب كمتطلب (cityCtrl:getBuildMaxUnlockLv)
        for q in active.values():
            if q["bid"] == bid and q["iid"] == iid and q["optype"] == "0":
                return 0
        return lv

    def _is_in_queue(self, b: Dict[str, Any], active: Dict[str, Dict[str, Any]]) -> bool:
        bid, iid, idx = str(b.get("bid")), str(b.get("iid", "0")), str(b.get("index", ""))
        for q in active.values():
            if q["bid"] == bid and (q["iid"] == iid or (q["index"] and q["index"] == idx)):
                return True
        return False

    def _max_level(self, bid: str, active: Dict[str, Dict[str, Any]]) -> int:
        if str(bid) == "101":
            return self._castle_level(active)
        return max((self._eff_level(b, active) for b in self._instances(bid)), default=0)

    def _castle_level(self, active: Dict[str, Dict[str, Any]]) -> int:
        inst = self._instances("101")
        if inst:
            return max(self._eff_level(b, active) for b in inst)
        return self.castle_level

    def _busy_activity(self, bid: str) -> bool:
        qt = INTERNAL_ACTIVITY_QUEUES.get(str(bid))
        if not qt:
            return False
        q = self._queue_ctrl().get(qt)
        if not isinstance(q, dict):
            return False
        st = self._safe_float(q.get("starttime"), 0.0)
        tt = self._safe_float(q.get("totaltime"), 0.0)
        return (st + tt) > self._now() if st > 0 else tt > 0

    def _query_boe_attr(self, cond: int, target: int, attr: int, value_type: int = 1) -> float:
        """قراءة سمة محددة من boeAttributeCtrl في الذاكرة الحية (Zero-Request)."""
        init_data = getattr(self.conn, "init_data", None) if self.conn else None
        if not isinstance(init_data, dict):
            return 0.0
        boe = init_data.get("boeAttributeCtrl")
        if not isinstance(boe, dict):
            return 0.0
        c_node = boe.get(str(cond))
        t_node = c_node.get(str(target)) if isinstance(c_node, dict) else None
        a_node = t_node.get(str(attr)) if isinstance(t_node, dict) else None
        if isinstance(a_node, dict):
            return self._safe_float(a_node.get(str(value_type)), 0.0)
        return 0.0

    def _free_time(self) -> int:
        """
        buildLogic.getFreeSpeedUpTime (buildLogic.lua:1077-1084):
          max(NEW_FREE_TIME=420, VIP_221) + boeAttributeCtrl:query(18, 44, 54)[2]
        """
        vip = self.vip_level
        vip_val = VIP_BUILD_FREE_TIME.get(min(vip, 18), 0) if vip > 0 else 0
        dec_time_1 = max(DEFAULT_FREE_TIME, vip_val)
        dec_time_2 = max(0, int(self._query_boe_attr(18, 44, 54, value_type=2)))
        return dec_time_1 + dec_time_2

    def _equip_6430000_build_speed_permille(self) -> float:
        """حساب إضافة سرعة البناء لقطعة العتاد 6430000 إن كانت ملبوسة (equipmentCell.lua:53-114)."""
        init_data = getattr(self.conn, "init_data", None) if self.conn else None
        if not isinstance(init_data, dict):
            return 0.0
        eq_ctrl = init_data.get("equipmentCtrl")
        eq_arr = eq_ctrl.get("equipment_array") if isinstance(eq_ctrl, dict) else None
        if not isinstance(eq_arr, list):
            return 0.0
        for item in eq_arr:
            if not isinstance(item, dict) or self._safe_int(item.get("eid"), 0) != 6430000:
                continue
            if not item.get("isWear"):
                continue
            slv = max(0, min(100, self._safe_int(item.get("slv"), 0)))
            rlv = max(0, min(25, self._safe_int(item.get("rlv"), 0)))
            if slv <= 10:
                add_base = 10 * slv
            elif slv <= 30:
                add_base = 100 + 20 * (slv - 10)
            elif slv <= 50:
                add_base = 500 + 40 * (slv - 30)
            elif slv <= 70:
                add_base = 1300 + 60 * (slv - 50)
            elif slv <= 90:
                add_base = 2500 + 80 * (slv - 70)
            else:
                add_base = 4100 + 90 * (slv - 90)
            ref_base = 0 if rlv == 0 else (200 * rlv - 100)
            if rlv == 0:
                skill_val = 120
            elif rlv <= 20:
                skill_val = 120 + 6 * rlv
            else:
                skill_val = 240 + 12 * (rlv - 20)
            all_prop = 100 + add_base + ref_base
            return math.floor((all_prop / 100.0) * skill_val) / 100.0
        return 0.0

    def _build_speed_bonus(self) -> float:
        """
        buildLogic.getUpgradeTimeAddPercent (buildLogic.lua:1129-1147) من الذاكرة الحية:
          skill_add + technologyAdd + allianceAdd + buffValue/1000 + boeAttribute_add/1000
        """
        init_data = getattr(self.conn, "init_data", None) if self.conn else None
        if not isinstance(init_data, dict):
            return 0.0

        # 1. مهارات اللورد النشطة (ACCELERATE_CONSTRUCTION = 30 -> 12001 & 12015)
        skill_add = 0.0
        ls_ctrl = init_data.get("lordSkillCtrl")
        s_list: Dict[str, Any] = {}
        if isinstance(ls_ctrl, dict):
            active_id = str(ls_ctrl.get("activeSetID", "1") or "1")
            set_map = ls_ctrl.get("setListData")
            if isinstance(set_map, dict):
                cur_set = set_map.get(active_id) or (set_map.get(int(active_id)) if active_id.isdigit() else None)
                if isinstance(cur_set, dict) and isinstance(cur_set.get("list"), dict):
                    s_list = cur_set["list"]
        if not s_list:
            sb = ((init_data.get("lordInfoCtrl") or {}).get("skill") or {}).get("skillBasic")
            if isinstance(sb, dict):
                s_list = {str(k): (v[1] if isinstance(v, list) and len(v) > 1 else v) for k, v in sb.items()}
        if isinstance(s_list, dict):
            lv_12001 = max(0, min(5, self._safe_int(s_list.get("12001", s_list.get(12001, 0)), 0)))
            lv_12015 = max(0, min(20, self._safe_int(s_list.get("12015", s_list.get(12015, 0)), 0)))
            skill_add = 0.005 * (lv_12001 + lv_12015)

        # 2. أبحاث المعهد والمعجزة (CONSTRUCTION_SPEED = 14 -> 22004, 22011, 110005, 110035)
        tech_add = 0.0
        researching_lv1_tid = 0
        q_tech = self._queue_ctrl().get("1212")
        if isinstance(q_tech, dict):
            st = self._safe_float(q_tech.get("starttime"), 0.0)
            tt = self._safe_float(q_tech.get("totaltime"), 0.0)
            if (st + tt) > self._now() if st > 0 else tt > 0:
                qd = q_tech.get("data") if isinstance(q_tech.get("data"), dict) else {}
                for qv in qd.values():
                    if isinstance(qv, list) and len(qv) >= 2 and self._safe_int(qv[1], 0) == 1:
                        researching_lv1_tid = self._safe_int(qv[0], 0)
                        break

        raw_tech = init_data.get("technologyCtrl")
        tech_pairs: List[Tuple[int, int]] = []
        if isinstance(raw_tech, dict):
            for tk, tv in raw_tech.items():
                tid = self._safe_int(tk, 0)
                if isinstance(tv, (list, tuple)) and len(tv) >= 2:
                    tid = self._safe_int(tv[0], tid)
                    tlv = self._safe_int(tv[1], 0)
                elif isinstance(tv, dict):
                    tlv = self._safe_int(tv.get("lv", tv.get("level", 0)), 0)
                else:
                    tlv = self._safe_int(tv, 0)
                if tid > 0 and tlv > 0:
                    tech_pairs.append((tid, tlv))
        elif isinstance(raw_tech, list):
            for tv in raw_tech:
                if isinstance(tv, (list, tuple)) and len(tv) >= 2:
                    tech_pairs.append((self._safe_int(tv[0], 0), self._safe_int(tv[1], 0)))

        for tid, tlv in tech_pairs:
            if researching_lv1_tid and tid == researching_lv1_tid and tlv == 1:
                continue
            if tid == 22004:
                tech_add += 0.01 * min(10, tlv)
            elif tid == 22011:
                tech_add += 0.01 * min(15, tlv)
            elif tid == 110005:
                tech_add += MIRACLE_BUILD_SPEED_110005.get(min(5, tlv), 0.0)
            elif tid == 110035:
                tech_add += MIRACLE_BUILD_SPEED_110035.get(min(10, tlv), 0.0)

        # 3. علوم التحالف (BUILDING_UPGRADE_SPEED = 15 -> 31002 & 33001)
        alliance_add = 0.0
        if self.get_alliance_info().get("aid", 0) > 0:
            ac = init_data.get("allianceCtrl")
            scilist = ((ac.get("sciencelist") or {}).get("scilist") if isinstance(ac, dict) else None)
            if isinstance(scilist, dict):
                for grp in scilist.values():
                    if not isinstance(grp, list):
                        continue
                    for s_item in grp:
                        if not isinstance(s_item, dict):
                            continue
                        sid = self._safe_int(s_item.get("id"), 0)
                        if sid in (31002, 33001):
                            slv = max(0, min(10, self._safe_int(s_item.get("lv"), 0)))
                            alliance_add += 0.005 * slv

        # 4. سمات القلعة الشاملة (boeAttributeCtrl: cond=0, target=44, attr=23)
        boe_add = max(0.0, self._query_boe_attr(0, 44, 23, value_type=1) / 1000.0)

        # 5. البفات النشطة والعتاد الملبوس (BUILD_SPEED_BOOST = 18)
        buff_permille = self._equip_6430000_build_speed_permille()
        raw_buffs = init_data.get("buffCtrl")
        buff_items = raw_buffs if isinstance(raw_buffs, list) else (list(raw_buffs.values()) if isinstance(raw_buffs, dict) else [])
        now_ts = self._now()
        for bf in buff_items:
            if not isinstance(bf, dict):
                continue
            b_id = self._safe_int(bf.get("id", bf.get("buffId")), 0)
            if b_id not in CITY_BUILD_SPEED_BUFF_PERMILLE:
                continue
            end_t = self._safe_float(bf.get("endTime"), 0.0)
            if end_t > 0 and now_ts >= end_t:
                continue
            buff_permille += CITY_BUILD_SPEED_BUFF_PERMILLE[b_id]

        return max(0.0, skill_add + tech_add + alliance_add + boe_add + (buff_permille / 1000.0))

    def _calc_upgrade_time(self, raw_time: float) -> Tuple[bool, int]:
        """
        buildLogic.getUpgradeTime (buildLogic.lua:1117-1127):
          يعيد (instant, actual_seconds) بعد طرح الوقت المجاني والقسمة على (1 + سرعة البناء).
        """
        free_time = self._free_time()
        after_free = max(0.0, float(raw_time) - float(free_time))
        if after_free <= 0:
            return True, 0
        add_pct = self._build_speed_bonus()
        actual_sec = int(math.floor(after_free / (1.0 + add_pct)))
        if actual_sec <= 0:
            return True, 0
        return False, actual_sec

    def _second_queue(self, active: Dict[str, Dict[str, Any]]) -> Tuple[bool, Optional[float]]:
        """(متاح، مدة الاستئجار المتبقية أو None بلا حد) — buildLogic.getIdleBuildQueue."""
        if "1201" in active:
            return True, None
        if self._single_queue_learned:
            return False, 0.0
        if self.vip_level >= VIP_SECOND_QUEUE_MIN_LV:
            return True, None
        rent = (self._city().get("queue") or {}).get("1201")
        if isinstance(rent, dict):
            st = self._safe_float(rent.get("starttime"), 0.0)
            tt = self._safe_float(rent.get("totaltime"), 0.0)
            remain = (st + tt) - self._now()
            if remain > 0:
                return True, remain
        return False, 0.0

    def _pick_queue(self, active: Dict[str, Dict[str, Any]], est_time: float) -> Optional[str]:
        if "1200" not in active and "1200" not in self.slot_blocked:
            return "1200"
        ok, rent_left = self._second_queue(active)
        if ok and "1201" not in active and "1201" not in self.slot_blocked:
            if rent_left is None or rent_left >= est_time:
                return "1201"
        return None

    def _max_slots(self, active: Dict[str, Dict[str, Any]]) -> int:
        return 2 if self._second_queue(active)[0] else 1

    # ── المتطلبات ──

    def _missing_items(self, cfg: Dict[str, Any]) -> List[str]:
        out = []
        for item_id, need in {**(cfg.get("costWEs") or {}), **(cfg.get("costTools") or {})}.items():
            need_i = self._safe_int(need, 0)
            if need_i <= 0:
                continue
            have = self.get_backpack_item_count(item_id)
            if have < need_i:
                title = "وسام الحرب" if str(item_id) == WAR_MEDAL_ID else f"أداة #{item_id}"
                out.append(f"{title} ({have}/{need_i})")
        return out

    def _unmet_preconds(self, cfg: Dict[str, Any], active: Dict[str, Dict[str, Any]]) -> List[Tuple[str, int]]:
        out = []
        for p_bid, p_lv in (cfg.get("preCond") or {}).items():
            req = self._safe_int(p_lv, 0)
            if self._max_level(str(p_bid), active) < req:
                out.append((str(p_bid), req))
        return out

    def _cand(self, action: str, bid: str, target: int, inst: Optional[Dict[str, Any]], depth: int, chain: bool) -> Dict[str, Any]:
        return {"action": action, "bid": str(bid), "target_lv": int(target), "instance": inst or {}, "depth": depth, "chain": chain}

    def _collect_chain_bids(self, target_bid: str, target_lv: int, active: Dict[str, Dict[str, Any]]) -> None:
        """تحديث مجموعة chain_bids بكامل شجرة متطلبات القلعة حتى لو كان أحد فروعها قيد الترقية حالياً."""
        visited: Set[Tuple[str, int]] = set()

        def _scan(bid: str, req_lv: int, depth: int) -> None:
            if depth > MAX_CHAIN_DEPTH or (bid, req_lv) in visited:
                return
            visited.add((bid, req_lv))
            self.chain_bids.add(str(bid))
            cur = self._max_level(bid, active)
            if cur >= req_lv:
                return
            for check_lv in {req_lv, cur + 1}:
                cfg = get_level_config(bid, check_lv)
                for p_bid, p_lv in self._unmet_preconds(cfg, active):
                    if p_bid != bid:
                        _scan(p_bid, p_lv, depth + 1)

        _scan(str(target_bid), int(target_lv), 0)

    def find_chain_leaves(self, target_bid: str, target_lv: int, active: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        """تتبع عودي من الأسفل للأعلى لسلسلة المتطلبات واستخراج المباني الجاهزة للتنفيذ الآن."""
        self._collect_chain_bids(target_bid, target_lv, active)
        leaves: List[Dict[str, Any]] = []
        visited: Set[Tuple[str, int]] = set()

        def _walk(bid: str, req_lv: int, depth: int) -> None:
            if depth > MAX_CHAIN_DEPTH or (bid, req_lv) in visited:
                return
            visited.add((bid, req_lv))
            self.chain_bids.add(bid)

            if self._max_level(bid, active) >= req_lv:
                return

            meta = BUILD_META.get(bid)
            instances = self._instances(bid)

            if not instances:
                if not meta or meta[2] != 1:
                    return  # يُفتح تلقائياً بمستوى القلعة (isbuild=0)
                init_lv = meta[4]
                cfg = get_level_config(bid, init_lv)
                unmet = self._unmet_preconds(cfg, active)
                if unmet:
                    for p_bid, p_lv in unmet:
                        if p_bid != target_bid:
                            _walk(p_bid, p_lv, depth + 1)
                    return
                leaves.append(self._cand("construct", bid, init_lv, None, depth, True))
                return

            if any(self._is_in_queue(b, active) for b in instances):
                if depth == 0:
                    # الجذر قيد الترقية: نجهّز متطلبات المستوى الذي يليه مسبقاً
                    cfg_ahead = get_level_config(bid, req_lv)
                    for p_bid, p_lv in self._unmet_preconds(cfg_ahead, active):
                        if p_bid != bid:
                            _walk(p_bid, p_lv, depth + 1)
                return  # الفرع قيد التنفيذ
            if self._busy_activity(bid):
                return

            # مبنى مقفل (state 8): يُفتح بـ 1001/11 بعد استيفاء متطلبات مستواه الأولي
            locked = [b for b in instances if str(b.get("state", "0")) == LOCK_STATE
                      and (bid, str(b.get("iid", "0"))) not in self._pending]
            if locked and len(locked) == len(instances) and bid not in UNLOCK_EXCLUDED_BIDS:
                init_lv = meta[4] if meta else 1
                cfg_u = get_level_config(bid, init_lv)
                unmet_u = self._unmet_preconds(cfg_u, active)
                if unmet_u:
                    for p_bid, p_lv in unmet_u:
                        if p_bid != bid:
                            _walk(p_bid, p_lv, depth + 1)
                    return
                leaves.append(self._cand("unlock", bid, init_lv, locked[0], depth, True))
                return

            best = max(instances, key=lambda b: self._eff_level(b, active))
            cur = self._eff_level(best, active)
            nxt = cur + 1
            max_lv = (meta[3] if meta else BUILDING_INFO.get(bid, {}).get("max_lv", 130))
            if nxt > max_lv:
                return
            cfg = get_level_config(bid, nxt)
            if not cfg:
                return
            unmet = self._unmet_preconds(cfg, active)
            if unmet:
                for p_bid, p_lv in unmet:
                    if p_bid != bid:
                        _walk(p_bid, p_lv, depth + 1)
                return
            leaves.append(self._cand("upgrade", bid, nxt, best, depth, True))

        _walk(str(target_bid), int(target_lv), 0)

        seen: Set[str] = set()
        uniq = []
        for c in sorted(leaves, key=lambda x: x["depth"], reverse=True):
            if c["bid"] in self.blocked_bids:
                continue
            if c["bid"] not in seen and (c["bid"], str(c["instance"].get("index", ""))) not in self.blocked:
                seen.add(c["bid"])
                uniq.append(c)
        return uniq

    def selected_support_bids(self) -> List[str]:
        tb = self.config.get("target_buildings")
        if isinstance(tb, dict) and tb:
            sel = []
            for k, on in tb.items():
                bid = SUPPORT_KEY_TO_BID.get(str(k).lower(), str(k) if str(k) in SUPPORT_KEY_TO_BID.values() else None)
                if on and bid and bid not in sel:
                    sel.append(bid)
            return [b for b in DEFAULT_SUPPORT_BIDS if b in sel]
        return list(DEFAULT_SUPPORT_BIDS)

    def support_candidates(self, active: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        castle_lv = self._castle_level(active)
        cands: List[Dict[str, Any]] = []
        for bid in self.selected_support_bids():
            if bid in self.blocked_bids:
                continue
            meta = BUILD_META.get(bid, (1, 8, 1, 130, 1))
            instances = self._instances(bid)
            if not instances:
                cfg = get_level_config(bid, meta[4])
                if cfg and not self._unmet_preconds(cfg, active) and (bid, "") not in self.blocked:
                    cands.append(self._cand("construct", bid, meta[4], None, 0, False))
                continue
            if self._busy_activity(bid):
                continue
            for b in instances:
                if self._is_in_queue(b, active):
                    continue
                if (bid, str(b.get("index", ""))) in self.blocked:
                    continue
                cur = self._eff_level(b, active)
                nxt = cur + 1
                if nxt > meta[3] or cur >= castle_lv:
                    continue
                cfg = get_level_config(bid, nxt)
                if not cfg or self._unmet_preconds(cfg, active) or self._missing_items(cfg):
                    continue
                cands.append(self._cand("upgrade", bid, nxt, b, 0, False))
        cands.sort(key=lambda c: (0 if c["action"] == "construct" else 1, c["target_lv"]))
        return cands

    # ── مزامنة الذاكرة محلياً ──

    def _sync_start(self, cand: Dict[str, Any], qtype: Optional[str], index: str, iid: str,
                    est_time: float, instant: bool, sent_at: float,
                    resp_data: Optional[Dict[str, Any]] = None) -> None:
        bid = cand["bid"]
        blist = self._city().setdefault("blist", [])
        meta = BUILD_META.get(bid, (0, 1, 1, 130, 1))

        if cand["action"] == "construct":
            blist.append({"binfo": {
                "bid": bid, "index": index, "iid": iid, "lv": str(meta[4]),
                "state": "0" if instant else "1", "curres": "0", "curres_safe": "0",
            }})
            cur_lv = meta[4]
            optype = "0"
        else:
            inst = cand["instance"]
            cur_lv = max(0, int(cand["target_lv"]) - 1)
            if not instant:
                inst["state"] = "2"
            optype = "2"

        if instant:
            key = (bid, iid)
            prev = self._pending.get(key, {}).get("lv", 0)
            self._pending[key] = {"lv": max(prev, cand["target_lv"]), "done_at": self._now()}
            return

        qctrl = self._queue_ctrl()
        existing = qctrl.get(qtype)
        if isinstance(existing, dict) and not existing.get("_bot_estimated"):
            ex_data = existing.get("data") if isinstance(existing.get("data"), dict) else {}
            if str(ex_data.get("bid")) == bid and self._safe_float(existing.get("starttime"), 0) >= sent_at - 15:
                return  # وصل إشعار السيرفر الحقيقي أثناء الانتظار

        # إن أعاد السيرفر مدة الطابور في الرد نعتمدها، وإلا نعتمد معادلة buildLogic.getUpgradeTime الدقيقة
        real_total = 0.0
        if isinstance(resp_data, dict):
            src = resp_data.get("queue") if isinstance(resp_data.get("queue"), dict) else resp_data
            real_total = self._safe_float(src.get("totaltime") or src.get("costtime") or src.get("lefttime"), 0.0)
        qctrl[qtype] = {
            "qtype": qtype,
            "starttime": int(self._now()),
            "totaltime": int(max(1, real_total or est_time)),
            "ottime": int(max(1, real_total or est_time)),
            "_bot_estimated": False,
            "data": {"bid": bid, "iid": iid, "lv": str(cur_lv), "optype": optype, "index": index},
        }

    # ── أوامر التنفيذ ──

    async def _command(self, cmd: str, sub: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        self.commands_used += 1
        return await self.safe_query(cmd, sub, payload, min_delay=CMD_MIN_DELAY, max_delay=CMD_MAX_DELAY)

    async def _harvest(self, inst: Dict[str, Any]) -> None:
        bid = str(inst.get("bid"))
        if not BUILDING_INFO.get(bid, {}).get("harvest") or self._safe_float(inst.get("curres"), 0.0) <= 0:
            return
        resp = await self.safe_query(
            "1001", "8", {"bid": int(bid), "iid": self._safe_int(inst.get("iid"), 0)},
            min_delay=CMD_MIN_DELAY, max_delay=CMD_MAX_DELAY,
        )
        if self._is_resp_ok(resp):
            inst["curres"] = "0"
            self.log.info(f"🌾 حصاد {bname(bid)} قبل الترقية")

    def _new_iid(self, bid: str) -> str:
        meta = BUILD_META.get(bid, (0, 1, 1, 130, 1))
        if meta[0] != 1:
            return "0"
        used = {self._safe_int(b.get("iid"), -1) for b in self._instances(bid)}
        i = 0
        while i in used:
            i += 1
        return str(i)

    def _precond_diag(self, cfg: Dict[str, Any], active: Dict[str, Dict[str, Any]]) -> str:
        """تشخيص رفض 1003: المطلوب/المرئي في الذاكرة لكل متطلب (🔒 إذا المبنى مقفل)."""
        parts = []
        for p_bid, p_lv in (cfg.get("preCond") or {}).items():
            insts = self._instances(str(p_bid))
            seen = max((self._eff_level(b, active) for b in insts), default=0)
            lock = "🔒" if insts and all(str(b.get("state", "0")) == LOCK_STATE for b in insts) else ""
            parts.append(f"{bname(str(p_bid))} {self._safe_int(p_lv, 0)}/{seen}{lock}")
        return f" [{' | '.join(parts)}]" if parts else ""

    async def _unlock(self, cand: Dict[str, Any]) -> Tuple[bool, str, Optional[str]]:
        """فتح مبنى مقفل (1001/11 {index, bid}) — مجاني وبلا طابور (cityCtrl:unlockBuildReq)."""
        bid, inst = cand["bid"], cand["instance"]
        name = bname(bid)
        index = str(inst.get("index", ""))
        if not index:
            return False, f"موقع {name} غير معروف", None
        resp = await self._command("1001", "11", {"index": index, "bid": str(bid)})
        err = str(resp.get("err", "-1")) if isinstance(resp, dict) else "timeout"
        if err != "0" and isinstance(resp, dict):
            # محاولة ثانية بأنواع صحيحة إن رفض السيرفر شكل الحقول
            resp = await self._command("1001", "11", {"index": self._safe_int(index, 0), "bid": self._safe_int(bid, 0)})
            err = str(resp.get("err", "-1")) if isinstance(resp, dict) else "timeout"
        if err == "0":
            inst["state"] = "0"
            msg = f"🔓 فتح {name} (Lv.{cand['target_lv']})"
            self.log.info(msg)
            return True, msg, None
        self.blocked.add((bid, index))
        self.blocked_bids.add(bid)
        return False, f"رفض فتح {name}: كود {err}", None

    async def execute(self, cand: Dict[str, Any], active: Dict[str, Dict[str, Any]]) -> Tuple[bool, str, Optional[str]]:
        """تنفيذ بناء/ترقية: أوسمة ← موارد ← حصاد ← أمر ← مزامنة."""
        bid, target = cand["bid"], cand["target_lv"]
        name = bname(bid)
        if cand["action"] == "unlock":
            return await self._unlock(cand)
        cfg = get_level_config(bid, target)
        if not cfg:
            return False, f"لا توجد بيانات {name} Lv.{target}", None

        missing = self._missing_items(cfg)
        if missing:
            self.blocked_bids.add(bid)
            return False, f"{name} Lv.{target} يحتاج: {', '.join(missing)}", None

        raw_time = self._safe_float(cfg.get("costTime"), 0.0)
        instant, int_est = self._calc_upgrade_time(raw_time)
        est_time = float(int_est)

        qtype = None
        if not instant:
            qtype = self._pick_queue(active, est_time)
            if not qtype:
                return False, "الطوابير مشغولة", None

        inst = cand["instance"]
        if cand["action"] == "construct":
            index = get_can_build_index(bid, self._used_indexes(), self._open_areas())
            if not index:
                self.blocked.add((bid, ""))
                return False, f"لا توجد أرض شاغرة لبناء {name}", None
            iid = self._new_iid(bid)
        else:
            index = str(inst.get("index", ""))
            iid = str(inst.get("iid", "0") or "0")
            if not index:
                return False, f"موقع {name} غير معروف", None

        cost = {str(k): self._safe_int(v, 0) for k, v in (cfg.get("costRes") or {}).items() if self._safe_int(v, 0) > 0}
        if cost:
            res = await self.ensure_resources(cost, multiplier=1, check_balance=True)
            if not res.get("success"):
                self.blocked.add((bid, index if cand["action"] == "upgrade" else ""))
                self.blocked_bids.add(bid)
                return False, f"نقص موارد {name} Lv.{target}", None

        if cand["action"] == "upgrade":
            await self._harvest(inst)

        mode = "3" if instant else "0"
        sub = "2" if cand["action"] == "construct" else "3"
        sent_at = self._now()
        resp = await self._command("1001", sub, {"index": str(index), "bid": str(bid), "mode": mode})
        err = str(resp.get("err", "-1")) if isinstance(resp, dict) else "timeout"

        if err == "0":
            resp_data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
            if resp_data:
                self.log.debug(f"رد {sub}/1001 data keys: {list(resp_data.keys())}")
            self._sync_start(cand, qtype, str(index), iid, est_time, instant, sent_at, resp_data)
            verb = "بناء" if cand["action"] == "construct" else "ترقية"
            if instant:
                msg = f"⚡ {verb} {name} إلى Lv.{target} فوراً (مجاني)"
            else:
                msg = f"🔨 {verb} {name} إلى Lv.{target} (طابور {qtype} ~{format_duration(est_time)})"
            self.log.info(msg)
            return True, msg, qtype

        if err == ERR_QUEUE_BUSY:
            if qtype == "1201":
                self._learn_single_queue()
                self.log.info("ℹ️ السيرفر رفض الطابور الثاني — الحساب بطابور بناء واحد")
            if qtype:
                self.slot_blocked.add(qtype)
            return False, "الطوابير مشغولة لدى السيرفر", None
        if err == ERR_CHARGE_QUEUE_TIME:
            self.slot_blocked.add("1201")
            return False, f"مدة استئجار الطابور الثاني لا تكفي {name}", None
        if err == ERR_INDEX_HAVE_BUILD:
            self._city().setdefault("blist", []).append({"binfo": {"bid": "0", "index": str(index), "lv": "0", "state": "0", "iid": "0"}})
            return False, f"الأرض [{index}] محجوزة", None

        self.blocked.add((bid, index if cand["action"] == "upgrade" else ""))
        reasons = {
            ERR_RES_NOT_REACH: "نقص موارد",
            ERR_PRECOND: "متطلبات غير مكتملة" + self._precond_diag(cfg, active),
            ERR_MAX_BUILD: "الحد الأقصى للعدد",
            ERR_BUILDSTATE: "المبنى مشغول",
            ERR_TOOLS: "نقص أدوات/أوسمة",
        }
        return False, f"رفض {name} Lv.{target}: {reasons.get(err, f'كود {err}')}", None

    def _avail_tool_count(self, item_id: int) -> int:
        if item_id in self._depleted_tools:
            return 0
        return self.get_backpack_item_count(item_id)

    def _total_speedup_seconds_available(self) -> int:
        return sum(self._avail_tool_count(item_id) * sec for item_id, sec in SPEEDUP_ITEMS)

    def _plan_speedup_batch(self, remain: float, estimated: bool) -> List[Tuple[int, int, int]]:
        """تخطيط دفعة أدوات تسريع (البناء 5011xx أولاً ثم العامة 5006xx)."""
        if remain <= SHORT_WAIT_THRESHOLD:
            return []
        ordered = sorted(SPEEDUP_ITEMS, key=lambda x: (-x[1], 0 if str(x[0]).startswith("5011") else 1))
        plan: List[Tuple[int, int, int]] = []
        used: Dict[int, int] = {}

        if estimated:
            # للطابور التقديري: نتقدم بفئة واحدة في كل تمريرة لرصد لحظة انتهاء الطابور عبر NOTIFY_QUEUE بدون هدر
            budget = max(300.0, remain * 0.60) if remain > 1800 else remain
            for item_id, sec in ordered:
                if budget < 60:
                    break
                if sec > remain * 0.85 and remain > 3600:
                    continue
                have = self._avail_tool_count(item_id)
                if have <= 0:
                    continue
                n = min(have, int(budget // sec))
                if sec == 300:
                    n = min(n, 6)
                elif sec >= 7200:
                    n = min(n, max(1, int((remain * 0.60) // sec)))
                if n > 0:
                    plan.append((item_id, sec, n))
                    return plan
            for item_id, sec in sorted(SPEEDUP_ITEMS, key=lambda x: (x[1], 0 if str(x[0]).startswith("5011") else 1)):
                if sec >= remain and sec <= max(remain * 2, 300) and self._avail_tool_count(item_id) > 0:
                    plan.append((item_id, sec, 1))
                    return plan
            return plan

        left = remain
        for item_id, sec in ordered:
            if left < 60:
                break
            have = self._avail_tool_count(item_id)
            n = min(have, int(left // sec))
            if n > 0:
                plan.append((item_id, sec, n))
                used[item_id] = n
                left -= n * sec
        if left > SHORT_WAIT_THRESHOLD:
            for item_id, sec in sorted(SPEEDUP_ITEMS, key=lambda x: (x[1], 0 if str(x[0]).startswith("5011") else 1)):
                if sec >= left and self._avail_tool_count(item_id) - used.get(item_id, 0) > 0:
                    if sec <= max(left * 2, 300):
                        # دمج الأداة الإضافية مع نفس الصنف في دفعة واحدة لتفادي إرسال طلب ثانٍ منفصل
                        merged = False
                        for idx, (p_id, p_sec, p_n) in enumerate(plan):
                            if p_id == item_id:
                                plan[idx] = (p_id, p_sec, p_n + 1)
                                merged = True
                                break
                        if not merged:
                            plan.append((item_id, sec, 1))
                    break
        return plan

    async def _wait_short_queue(self, qtype: str) -> bool:
        """انتظار الطابور إذا كان المتبقي <= 60 ثانية حتى يكتمل فعلياً ويفرغ بدلاً من الخروج مبكراً."""
        active = self._active_queues()
        info = active.get(qtype)
        if not info:
            return True
        remain = float(info["remain"])
        if remain <= 0:
            return True
        if remain > SHORT_WAIT_THRESHOLD:
            return False
        wait_s = min(remain + 1.5, SHORT_WAIT_THRESHOLD + 2.0)
        self.log.info(f"⏳ انتظار {format_duration(remain)} لاكتمال {bname(info['bid'])}...")
        end_at = time.monotonic() + wait_s
        while time.monotonic() < end_at:
            if self.is_stopped():
                return False
            if qtype not in self._queue_ctrl():
                break
            await asyncio.sleep(min(1.0, max(0.1, end_at - time.monotonic())))
        qctrl = self._queue_ctrl()
        if qtype in qctrl:
            self._mark_completed(info)
            qctrl.pop(qtype, None)
        return True

    async def _wait_imminent_queues(self) -> None:
        """انتظار أي طابور بناء بقي على انتهائه <= 60 ثانية لاستغلاله قبل المتابعة أو الخروج."""
        active = self._active_queues()
        for qt, qi in list(active.items()):
            if 0 < qi["remain"] <= SHORT_WAIT_THRESHOLD and not self.is_stopped():
                await self._wait_short_queue(qt)

    async def speedup(self, qtype: str) -> bool:
        """تسريع مبنى واحد بأدوات الحقيبة (بدون ذهب) حتى الاكتمال الكامل. يعيد True عند اكتمال المبنى."""
        active = self._active_queues()
        info = active.get(qtype)
        if not info:
            return False
        name = bname(info["bid"])
        remain = float(info["remain"])
        estimated = bool(info.get("estimated"))

        if remain <= SHORT_WAIT_THRESHOLD:
            done = await self._wait_short_queue(qtype)
            if done:
                self.speedup_cycles_done += 1
                msg = f"⚡ اكتمل {name} بالتسريع ({self.speedup_cycles_done}/{MAX_SPEEDUP_CYCLES})"
                self.log.info(msg)
                self.actions.append(msg)
            return done

        qctrl = self._queue_ctrl()
        used_any = False

        while remain > SHORT_WAIT_THRESHOLD and self.commands_used < MAX_SAFETY_REQUESTS and not self.is_stopped():
            if qtype not in qctrl:
                remain = 0.0
                break
            plan = self._plan_speedup_batch(remain, estimated)
            if not plan:
                break

            progressed_pass = False
            finished_on_server = False
            for item_id, sec, n in plan:
                if self.commands_used >= MAX_SAFETY_REQUESTS or self.is_stopped():
                    break
                if qtype not in qctrl:
                    finished_on_server = True
                    remain = 0.0
                    break
                resp = await self._command("1003", "2", {
                    "qtype": str(qtype), "mode": "2", "otherinfo": str(item_id),
                    "count": int(n), "decreaseTime": "0",
                })
                err = str(resp.get("err", "-1")) if isinstance(resp, dict) else "timeout"
                if err == ERR_QUEUE_NOT_FOUND:
                    finished_on_server = True
                    remain = 0.0
                    break
                if err == ERR_TOOLS:
                    self._depleted_tools.add(item_id)
                    continue
                if err != "0":
                    self.log.info(f"⚠️ رفض تسريع {name} (كود {err})")
                    self.unfinishable_queues.add((qtype, info["bid"], int(info["lv"])))
                    return False

                used_any = True
                progressed_pass = True
                data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
                dec = self._safe_float(data.get("decreaseTime"), float(sec * n))
                await asyncio.sleep(0.25)
                if qtype not in qctrl:
                    finished_on_server = True
                    remain = 0.0
                    self.log.info(f"⚡ تسريع {name}: {n}x أداة #{item_id} (−{format_duration(dec)}) متبقي 0ث")
                    break
                q = qctrl.get(qtype)
                if isinstance(q, dict):
                    q["totaltime"] = max(0, self._safe_float(q.get("totaltime"), 0) - dec)
                    q["ottime"] = q["totaltime"]
                    st_q = self._safe_float(q.get("starttime"), 0.0)
                    remain = max(0.0, (st_q + q["totaltime"]) - self._now()) if st_q > 0 else float(q["totaltime"])
                else:
                    remain = max(0.0, remain - dec)
                self.log.info(
                    f"⚡ تسريع {name}: {n}x أداة #{item_id} (−{format_duration(dec)}) متبقي {format_duration(max(0, remain))}"
                )
                if remain <= SHORT_WAIT_THRESHOLD:
                    break

            if finished_on_server or remain <= 0:
                remain = 0.0
                break
            if not progressed_pass:
                break

        if 0 < remain <= SHORT_WAIT_THRESHOLD and not self.is_stopped():
            if await self._wait_short_queue(qtype):
                remain = 0.0

        if remain <= 0 or qtype not in qctrl:
            self._mark_completed(info)
            qctrl.pop(qtype, None)
            self.speedup_cycles_done += 1
            msg = f"⚡ اكتمل {name} بالتسريع ({self.speedup_cycles_done}/{MAX_SPEEDUP_CYCLES})"
            self.log.info(msg)
            self.actions.append(msg)
            return True

        self.unfinishable_queues.add((qtype, info["bid"], int(info["lv"])))
        if self._total_speedup_seconds_available() < 300:
            self.speedup_exhausted = True
        if not used_any:
            self.log.info(f"⏳ لا توجد أدوات تسريع مناسبة لـ {name} (متبقي {format_duration(remain)})")
        else:
            self.log.info(f"⏳ توقف تسريع {name} لعدم كفاية الأدوات لإكماله (متبقي {format_duration(remain)})")
        return False

    # ── الدورة الرئيسية ──

    async def run(self) -> TaskResult:
        try:
            return await self._run()
        except ConnectionCircuitBreakerError as e:
            return TaskResult.fail(f"انقطع الاتصال: {e}")

    async def _run(self) -> TaskResult:
        if not self._buildings():
            msg = "لا توجد بيانات المدينة في الذاكرة الحية — تخطي"
            self.log.info(f"⏭️ {msg}")
            return TaskResult.ok(msg, skipped=True)

        active = self._active_queues()
        castle_lv = self._castle_level(active)
        slots = self._max_slots(active)
        self.log.info(
            f"🏰 القلعة Lv.{castle_lv} | الطوابير {len(active)}/{slots} | الوقت المجاني {format_duration(self._free_time())}"
        )
        for qi in active.values():
            tag = " (تقديري)" if qi["estimated"] else ""
            self.log.info(f"   ⏳ {qi['qtype']}: {bname(qi['bid'])} — متبقي {format_duration(qi['remain'])}{tag}")

        if self.do_speedup:
            await self._initial_speedup()
        await self._wait_imminent_queues()

        # 1. مسار القلعة ولوازمها: ملء الطوابير ← حتى 5 دورات تسريع مكتملة ← إعادة ملء الطوابير
        if self.do_castle and self._castle_level(self._active_queues()) < 130:
            await self._castle_phase()

        # 2. ضمان عدم الخروج وأي طابور فارغ: متطلبات القلعة أولاً ثم المباني الداعمة إن كانت مفعّلة
        await self._wait_imminent_queues()
        if self.do_castle and self._castle_level(self._active_queues()) < 130:
            await self._fill_castle_queues()
        if self.do_support:
            await self._support_phase()

        # 3. التقرير
        active = self._active_queues()
        slots = self._max_slots(active)
        uniq = list(dict.fromkeys(self.actions))
        positives = [a for a in uniq if not a.startswith(("⚠️", "🎖️"))]
        lead = positives or uniq
        if lead:
            summary = lead[0] + (f" (+{len(uniq) - 1})" if len(uniq) > 1 else "")
        elif len(active) >= slots:
            summary = f"الطوابير مشغولة ({len(active)}/{slots})"
        else:
            summary = "لا توجد ترقيات متاحة حالياً"
        self.log.info(f"🏁 {summary} | الطوابير {len(active)}/{slots}")
        return TaskResult.ok(
            summary,
            castle_level=self._castle_level(active),
            active_queues=len(active),
            speedup_cycles=self.speedup_cycles_done,
            commands=self.commands_used,
            actions=uniq,
        )

    async def _initial_speedup(self) -> None:
        """عند الدخول (والتسريع مفعّل): إنهاء كل مبنى قيد الترقية في الطابورين مهما كان نوعه.
        لوازم القلعة أولاً ثم الداعمة، وداخل كل مجموعة الأقل وقتاً متبقياً أولاً."""
        active = self._active_queues()
        if not active:
            return
        self._collect_chain_bids("101", min(130, self._castle_level(active) + 2), active)
        ordered = sorted(
            active.values(),
            key=lambda q: (0 if q["bid"] in self.chain_bids else 1, q["remain"]),
        )
        self.log.info("⚡ تسريع المباني القائمة عند الدخول")
        for q in ordered:
            if (
                self.commands_used >= MAX_SAFETY_REQUESTS
                or self.is_stopped()
                or self.speedup_exhausted
                or self.speedup_cycles_done >= MAX_SPEEDUP_CYCLES
            ):
                break
            if q["qtype"] not in self._active_queues():
                continue
            await self.speedup(q["qtype"])

    async def _castle_phase(self) -> None:
        """جولات: ملء الطوابير الشاغرة بأوراق السلسلة ← إكمال حتى 5 دورات تسريع ← ملء ما تحرر قبل الخروج."""
        while self.commands_used < MAX_SAFETY_REQUESTS and not self.is_stopped():
            started = await self._fill_castle_queues()
            if not self.do_speedup or self.speedup_exhausted or self.speedup_cycles_done >= MAX_SPEEDUP_CYCLES:
                break
            sped = await self._speedup_chain_queues()
            if not started and not sped:
                break

        if self.commands_used < MAX_SAFETY_REQUESTS and not self.is_stopped():
            await self._wait_imminent_queues()
            await self._fill_castle_queues()

    async def _fill_castle_queues(self) -> int:
        """تنفيذ أوراق سلسلة القلعة على جميع الطوابير الشاغرة (بدون تسريع بالأدوات). يعيد عدد ما بدأ."""
        started = 0
        for _ in range(25):
            if self.commands_used >= MAX_SAFETY_REQUESTS or self.is_stopped():
                break
            active = self._active_queues()
            castle_lv = self._castle_level(active)
            if castle_lv >= 130:
                break
            castle_busy = any(q["bid"] == "101" for q in active.values())
            target = min(130, castle_lv + (2 if castle_busy else 1))
            leaves = self.find_chain_leaves("101", target, active)
            if not leaves:
                break

            progressed = False
            for cand in leaves:
                if self.commands_used >= MAX_SAFETY_REQUESTS or self.is_stopped():
                    return started
                if cand["bid"] == "101" and cand["action"] == "upgrade":
                    missing = self._missing_items(get_level_config("101", cand["target_lv"]))
                    if missing:
                        if not self._medals_reported:
                            msg = f"🎖️ القلعة Lv.{cand['target_lv']} تحتاج {', '.join(missing)} — تجاوز مؤقت"
                            self.log.info(msg)
                            self.actions.append(msg)
                            self._medals_reported = True
                        self.blocked.add(("101", str(cand["instance"].get("index", ""))))
                        continue
                ok, msg, _qtype = await self.execute(cand, active)
                if not ok:
                    if not msg.startswith("الطوابير مشغولة"):
                        self.log.info(f"⚠️ {msg}")
                        self.actions.append(f"⚠️ {msg}")
                    continue
                self.actions.append(msg)
                started += 1
                progressed = True
                break
            if not progressed:
                break
        return started

    async def _speedup_chain_queues(self) -> bool:
        """تسريع طوابير سلسلة القلعة لإكمال مبانٍ كاملة حتى بلوغ MAX_SPEEDUP_CYCLES."""
        completed_any = False
        active = self._active_queues()
        if not active:
            return False
        self._collect_chain_bids("101", min(130, self._castle_level(active) + 2), active)
        for qt in list(active.keys()):
            if (
                self.commands_used >= MAX_SAFETY_REQUESTS
                or self.is_stopped()
                or self.speedup_exhausted
                or self.speedup_cycles_done >= MAX_SPEEDUP_CYCLES
            ):
                break
            info = self._active_queues().get(qt)
            if not info:
                continue
            q_key = (qt, info["bid"], int(info["lv"]))
            if info["bid"] not in self.chain_bids or q_key in self.unfinishable_queues:
                continue
            if await self.speedup(qt):
                completed_any = True
        return completed_any

    async def _support_phase(self) -> None:
        """ملء أي طابور بناء فارغ بالمباني الداعمة المختارة (الأقل مستوى أولاً)."""
        for _ in range(25):
            if self.commands_used >= MAX_SAFETY_REQUESTS or self.is_stopped():
                return
            active = self._active_queues()
            cands = self.support_candidates(active)
            if not cands:
                return
            progressed = False
            for cand in cands:
                if self.commands_used >= MAX_SAFETY_REQUESTS or self.is_stopped():
                    return
                ok, msg, _ = await self.execute(cand, active)
                if ok:
                    self.actions.append(msg)
                    progressed = True
                    break
                if msg.startswith("الطوابير مشغولة"):
                    continue  # قد يوجد مرشح فوري (mode 3) لا يحتاج طابوراً
                self.log.info(f"⚠️ {msg}")
            if not progressed:
                return


# ════════════════════════════════════════════════════════════════════
#  التشغيل المستقل (Live)
# ════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse

    from core.session_manager import SessionManager
    from game_client import GameConnection

    parser = argparse.ArgumentParser(description="مهمة البناء والتطوير (Live)")
    parser.add_argument("--email", "-e", required=True, help="البريد أو جزء منه")
    parser.add_argument("--castle", action="store_true", help="ترقية القلعة ولوازمها")
    parser.add_argument("--speedup", action="store_true", help="أدوات التسريع للقلعة ولوازمها")
    parser.add_argument("--buildings", action="store_true", help="ترقية المباني الداعمة")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("onemt").setLevel(logging.WARNING)

    async def _main() -> None:
        accounts = SessionManager().load()
        q = args.email.strip().lower()
        matches = [e for e in accounts if e.lower() == q] or [e for e in accounts if q in e.lower()]
        if len(matches) != 1:
            print(f"❌ تعذر تحديد الحساب '{args.email}' (المطابقات: {matches[:5]})")
            return
        email = matches[0]
        conn = GameConnection(accounts[email])
        if not await conn.connect():
            print("❌ فشل الاتصال بالسيرفر")
            return
        await conn.wait_for_memory_ready(timeout=15)

        none_selected = not (args.castle or args.buildings)
        cfg = {
            "upgrade_castle": args.castle or none_selected,
            "upgrade_support_buildings": args.buildings or none_selected,
            "speedup_castle": args.speedup,
        }
        task = BuildingTask(conn, cfg)
        res = await task.run()
        print("\n" + "─" * 60)
        print(f"📊 {email}: {res.message}")
        for a in (res.data or {}).get("actions", []):
            print(f"   • {a}")
        print("─" * 60)
        await conn.close()

    asyncio.run(_main())
