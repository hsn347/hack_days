# -*- coding: utf-8 -*-
"""
tasks/base_task.py — العقد المشترك لجميع مهام البوت
════════════════════════════════════════════════════

كل مهمة في مجلد tasks/ ترث من BaseTask وتُنفِّذ:
    - run()   : تنفيذ المهمة مرة واحدة، يعيد TaskResult
    - stop()  : إيقاف آمن للمهمة
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict,Iterable, List, Optional, Tuple ,Set

if TYPE_CHECKING:
    from game_client import GameConnection


# ════════════════════════════════════════════════════════════════════
#  نتيجة المهمة (TaskResult)
# ════════════════════════════════════════════════════════════════════

@dataclass
class TaskResult:
    """نتيجة تنفيذ مهمة واحدة — موحدة لكل المهام."""
    success:      bool
    message:      str
    data:         Dict[str, Any] = field(default_factory=dict)
    should_retry: bool = False
    retry_after:  int  = 0    # ثواني قبل إعادة المحاولة
    action:       Optional[str] = None

    @classmethod
    def ok(cls, message: str = "✅ تم بنجاح", action: Optional[str] = None, **data) -> "TaskResult":
        act = action or data.get("action")
        if act:
            data["action"] = act
        return cls(success=True, message=message, data=data, action=act)

    @classmethod
    def fail(cls, message: str, retry_after: int = 0, action: Optional[str] = None, **data) -> "TaskResult":
        act = action or data.get("action")
        if act:
            data["action"] = act
        return cls(success=False, message=message, data=data,
                   should_retry=retry_after > 0, retry_after=retry_after, action=act)

    @property
    def error(self) -> str:
        return "" if self.success else self.message

    @classmethod
    def queue_full(cls) -> "TaskResult":
        return cls(
            success=True,
            message="🛑 الطوابير ممتلئة",
            data={"reason": "queue_full", "queue_full": True, "stop_reason": "QUEUE_FULL", "sent": 0},
        )

    @classmethod
    def no_heroes(cls) -> "TaskResult":
        return cls(success=False, message="⚠️ لا يوجد أبطال متاحون", data={"reason": "no_heroes"},
                   should_retry=True, retry_after=300)

    def __bool__(self):
        return self.success


# ── المعرفات الرسمية لمهام الهيبة اليومية (meritoriousTaskCtrl / daily_task_new.lua) ──
PRESTIGE_QUEST_IDS: Dict[str, int] = {
    # مهام المسيرات الخارجية
    "invaders":        4112004,  # قتل غزاة الهيبة (dailyTime=5, unlockLv=1)
    "stronghold":      4112030,  # احتلال المعقل (dailyTime=2, unlockLv=5)
    "gather":          4112000,  # مرجع جمع موارد الهيبة الافتراضي (القمح)
    "gather_food":     4112000,  # جمع القمح (5000 × 5, unlockLv=5)
    "gather_wood":     4112001,  # جمع الخشب (5000 × 5, unlockLv=5)
    "gather_iron":     4112002,  # جمع الحديد (800 × 5, unlockLv=6)
    "gather_mithril":  4112003,  # جمع الفضة/الكوارنز (400 × 5, unlockLv=6)
    "gather_silver":   4112003,  # اسم بديل للكوارنز
    # مهام داخل المدينة
    "smuggler":        4112022,  # متجر المهربين (dailyTime=10, unlockLv=5)
    "watermill":       4112027,  # تعزيز إنتاج الساقية (dailyTime=8, unlockLv=6)
    "badge_exchange":  4112024,  # استبدال وسام الحرب (dailyTime=1, unlockLv=5)
    "train":           4112010,  # تدريب الجنود (المشاة كمرجع افتراضي)
    "train_infantry":  4112010,  # تدريب المشاة (250 وحدة)
    "train_cavalry":   4112011,  # تدريب الفرسان (250 وحدة)
    "train_archers":   4112012,  # تدريب الرماة (250 وحدة)
    "train_chariots":  4112013,  # تدريب العربات (250 وحدة)
    "fortress":        4112014,  # تصنيع فخاخ حصن الحرب (250 وحدة)
    "alliance_donate": 4112019,  # تبرع التحالف (dailyTime=20, unlockLv=2)
    "tech_research":   4112006,  # البحث العلمي (dailyTime=1, unlockLv=3)
    "harbor_ship":     4112015,  # سفينة الميناء (dailyTime=1, unlockLv=4)
}

DAILY_PRESTIGE_QUEST_SPECS: Dict[int, Dict[str, int]] = {
    4112000: {"daily_time": 5, "per_num": 5000, "unlock_lv": 5},
    4112001: {"daily_time": 5, "per_num": 5000, "unlock_lv": 5},
    4112002: {"daily_time": 5, "per_num": 800,  "unlock_lv": 6},
    4112003: {"daily_time": 5, "per_num": 400,  "unlock_lv": 6},
    4112004: {"daily_time": 5, "per_num": 1,    "unlock_lv": 1},
    4112030: {"daily_time": 2, "per_num": 1,    "unlock_lv": 5},
}


# ════════════════════════════════════════════════════════════════════
#  سعات حقول ومناجم الموارد على الخريطة وفق كود اللعبة الأصلي
#  (E:\osmanli\game file\lua_src\src\src\app\localtb\config_server\resource.lua)
# ════════════════════════════════════════════════════════════════════

RESOURCE_NODE_CAPACITIES: Dict[int, Dict[int, int]] = {
    # 🪙 1. الذهب (Gold / Mithril) [subType = 1 | outputId = 1001]
    1: {1: 12, 2: 22, 3: 35, 4: 55, 5: 75, 6: 105, 7: 135, 8: 170, 9: 205, 10: 250},
    # 🌾 2. مزارع القمح (Food) [subType = 2 | outputId = 1002]
    2: {1: 126000, 2: 252000, 3: 378000, 4: 504000, 5: 630000, 6: 756000, 7: 882000, 8: 1008000, 9: 1134000, 10: 1260000},
    # 🪵 3. مناشر الخشب (Wood) [subType = 3 | outputId = 1003]
    3: {1: 126000, 2: 252000, 3: 378000, 4: 504000, 5: 630000, 6: 756000, 7: 882000, 8: 1008000, 9: 1134000, 10: 1260000},
    # ⛏️ 4. مناجم الحديد (Iron) [subType = 4 | outputId = 1004]
    4: {1: 21000, 2: 42000, 3: 63000, 4: 84000, 5: 105000, 6: 126000, 7: 147000, 8: 168000, 9: 189000, 10: 210000},
    # 💎 5. مناجم الكوارنز / الفضة (Silver / Mithril) [subType = 5 | outputId = 1005]
    5: {1: 5250, 2: 10500, 3: 15750, 4: 21000, 5: 26250, 6: 31500, 7: 36750, 8: 42000, 9: 47250, 10: 52500},
}


# ════════════════════════════════════════════════════════════════════
#  استثناء قاطع الاتصال وجداول صناديق الموارد الرسمية للعبة (item.lua)
# ════════════════════════════════════════════════════════════════════

class ConnectionCircuitBreakerError(Exception):
    """
    استثناء قاطع الاتصال (Connection Circuit Breaker Exception):
    يُطلق فور رصد انقطاع الاتصال بالسيرفر أو موت المقبس لمنع تكرار
    الاستعلامات الفاشلة على مقبس ميت وحماية الحساب.
    """
    pass


RESOURCE_KEY_MAP: Dict[str | int, str] = {
    # 1. القمح (Food)
    "food": "food", "wheat": "food", "قمح": "food", "القمح": "food", "1002": "food", 1002: "food",
    # 2. الخشب (Wood)
    "wood": "wood", "خشب": "wood", "الخشب": "wood", "1003": "wood", 1003: "wood",
    # 3. الحديد (Iron)
    "iron": "iron", "حديد": "iron", "الحديد": "iron", "1004": "iron", 1004: "iron",
    # 4. الفضة / الكوارتز / الألماس (Silver / Mithril)
    "silver": "silver", "فضة": "silver", "الفضة": "silver", "mithril": "silver",
    "quartz": "silver", "كوارتز": "silver", "الكوارتز": "silver", "diamond": "silver",
    "ألماس": "silver", "الماس": "silver", "1005": "silver", 1005: "silver",
    # 5. البلور / الكريستال (Crystal)
    "crystal": "crystal", "بلور": "crystal", "البلور": "crystal", "كريستال": "crystal",
    "1027": "crystal", 1027: "crystal",
}

# جداول صناديق الموارد الرسمية المستخرجة حرفياً من item.lua للعبة العثمانية:
# كل عنصر: (item_id, amount, min_castle_lv) مرتبة تنازلياً حسب القيمة
# تقتصر الأولوية على: العادية ← الآمنة ← الاختيارية (809601–809605، آخر مصدر، تغطي العجز الأساسي فقط)
# الصناديق الاختيارية CHOISE_GIFT (resultType 39) تُفتح عبر optionalPropsView بـ extra={group: ترتيب الخيار}
# ترتيب الخيار حسب result في item.lua {1023,1022,1024,1025}: خشب=1، قمح=2، حديد=3، كوارتز=4
RESOURCE_CATALOG: Dict[str, Dict[str, Any]] = {
    "food": {
        "name_ar": "القمح",
        "res_id": "1002",
        "unlock_level": 1,
        "normal_boxes": [
            (100308, 5_000_000, 20),
            (100307, 1_500_000, 15),
            (100306, 500_000, 10),
            (100305, 150_000, 1),
            (100304, 50_000, 1),
            (100303, 30_000, 1),
            (100302, 10_000, 1),
            (100301, 1_000, 1),
        ],
        "safe_boxes": [
            (110106, 5_000_000, 1),
            (110105, 1_500_000, 1),
            (110104, 500_000, 1),
            (110103, 150_000, 1),
            (110102, 50_000, 1),
            (110108, 30_000, 1),
            (110101, 10_000, 1),
            (110107, 1_000, 1),
        ],
        "optional_group": 2,
        "optional_boxes": [
            (809605, 5_000_000, 1),
            (809604, 1_500_000, 1),
            (809603, 500_000, 1),
            (809602, 150_000, 1),
            (809601, 50_000, 1),
        ],
    },
    "wood": {
        "name_ar": "الخشب",
        "res_id": "1003",
        "unlock_level": 1,
        "normal_boxes": [
            (100208, 5_000_000, 20),
            (100207, 1_500_000, 15),
            (100206, 500_000, 10),
            (100205, 150_000, 1),
            (100204, 50_000, 1),
            (100203, 30_000, 1),
            (100202, 10_000, 1),
            (100201, 1_000, 1),
        ],
        "safe_boxes": [
            (110006, 5_000_000, 1),
            (110005, 1_500_000, 1),
            (110004, 500_000, 1),
            (110003, 150_000, 1),
            (110002, 50_000, 1),
            (110008, 30_000, 1),
            (110001, 10_000, 1),
            (110007, 1_000, 1),
        ],
        "optional_group": 1,
        "optional_boxes": [
            (809605, 5_000_000, 1),
            (809604, 1_500_000, 1),
            (809603, 500_000, 1),
            (809602, 150_000, 1),
            (809601, 50_000, 1),
        ],
    },
    "iron": {
        "name_ar": "الحديد",
        "res_id": "1004",
        "unlock_level": 10,
        "normal_boxes": [
            (100508, 800_000, 20),
            (100507, 250_000, 15),
            (100506, 80_000, 10),
            (100505, 25_000, 10),
            (100504, 8_000, 10),
            (100503, 5_000, 10),
            (100502, 1_600, 10),
            (100501, 150, 10),
        ],
        "safe_boxes": [
            (110206, 800_000, 10),
            (110205, 250_000, 10),
            (110204, 80_000, 10),
            (110203, 25_000, 10),
            (110202, 8_000, 10),
            (110208, 5_000, 10),
            (110201, 1_600, 10),
            (110207, 150, 10),
        ],
        "optional_group": 3,
        "optional_boxes": [
            (809605, 800_000, 1),
            (809604, 250_000, 1),
            (809603, 80_000, 1),
            (809602, 25_000, 1),
            (809601, 8_000, 1),
        ],
    },
    "silver": {
        "name_ar": "الكوارتز/الفضة",
        "res_id": "1005",
        "unlock_level": 15,
        "normal_boxes": [
            (100608, 200_000, 20),
            (100607, 62_500, 15),
            (100606, 20_000, 15),
            (100605, 6_250, 15),
            (100604, 2_000, 15),
            (100603, 400, 15),
            (100602, 160, 15),
            (100601, 80, 15),
            (100600, 40, 15),
        ],
        "safe_boxes": [
            (110306, 200_000, 15),
            (110305, 62_500, 15),
            (110304, 20_000, 15),
            (110303, 6_250, 15),
            (110302, 2_000, 15),
            (110301, 400, 15),
            (110309, 160, 15),
            (110308, 80, 15),
            (110307, 40, 15),
        ],
        "optional_group": 4,
        "optional_boxes": [
            (809605, 200_000, 1),
            (809604, 62_500, 1),
            (809603, 20_000, 1),
            (809602, 6_250, 1),
            (809601, 2_000, 1),
        ],
    },
    "crystal": {
        "name_ar": "البلور",
        "res_id": "1027",
        "unlock_level": 60,
        "normal_boxes": [
            (102706, 50_000, 60),
            (102705, 15_000, 60),
            (102704, 5_000, 60),
            (102703, 1_500, 60),
            (102702, 500, 60),
            (102701, 100, 60),
        ],
        "safe_boxes": [],
    },
}

# سقف عدد الصناديق الاختيارية في الطلب الواحد = useMax في item.lua
OPTIONAL_BOX_USE_CAP: Dict[int, int] = {809601: 99999, 809602: 9999, 809603: 9999, 809604: 9999, 809605: 9999}


# ════════════════════════════════════════════════════════════════════
#  الـ interface المشترك لجميع المهام (BaseTask)
# ════════════════════════════════════════════════════════════════════

class BaseTask(ABC):
    """
    الكلاس الأساسي لكل مهمة في مجلد tasks/.

    الاستخدام:
        class GatherTask(BaseTask):
            name = "gather"

            async def run(self) -> TaskResult:
                # منطق الجمع هنا
                return TaskResult.ok("تم إرسال المسيرة")
    """

    #: اسم المهمة (يجب تعريفه في كل subclass)
    name: str = "base"

    def __init__(self, conn: "GameConnection", config: Optional[Dict[str, Any]] = None):
        self.conn   = conn
        self.config = config or {}
        self.email  = conn.account.email
        self.uid    = conn.uid
        self.log    = logging.getLogger(f"task.{self.name}[{self.email}]")

        self._stop_event : asyncio.Event   = asyncio.Event()

    # ── الواجهة الإلزامية ─────────────────────────────────────────

    @abstractmethod
    async def run(self) -> TaskResult:
        """تنفيذ المهمة مرة واحدة — يجب تنفيذها في كل subclass."""
        ...

    # ── الواجهة الاختيارية ────────────────────────────────────────

    async def on_start(self):
        """يُستدعى مرة واحدة عند أول تشغيل للمهمة (للتهيئة)."""
        pass

    # ── الإيقاف ───────────────────────────────────────────────────

    async def stop(self):
        """إيقاف المهمة بشكل آمن."""
        self._stop_event.set()
        self.log.info(f"🛑 تم إيقاف مهمة [{self.name}]")

    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    @property
    def is_connected(self) -> bool:
        """التحقق هل اتصال السيرفر ما زال نشطاً وقائماً."""
        return self.conn is not None and getattr(self.conn, "is_connected", False)

    async def get_active_marches_count(self, force_sync: bool = False) -> int:
        """
        حساب عدد الفيالق والمسيرات النشطة حالياً خارج القلعة بدقة بالاعتماد على الذاكرة الحية (LiveMemory):
        - قراءة فورية خالية من الاستعلامات (Zero-Request) عبر محرك LiveMemoryEngine.
        - استعلام مزامنة 1007/1000 لمرة واحدة فقط إذا لم تُزامن الذاكرة بعد، مع ختم المزامنة حتى لو كانت القلعة بـ 0 مسيرات.
        - استثناء قوافل الزيارة غير القتالية (GuestVisit: moveLineType=19 / queueType=48) طبقاً لـ gameFunctions_dec.lua.
        - منع الازدواج اللحظي (orgQueueId) عند التفاف المسيرة وعزل مسيرات التحالف واللاعبين الآخرين.
        """
        queues = await self._ensure_local_queues_synced(force_sync=force_sync)
        my_uid = str(getattr(self, "uid", "") or "").strip()
        return len(self._filter_own_active_queues(queues, my_uid))

    async def get_max_marches_capacity(self, allow_network: bool = True) -> int:
        """
        حساب سعة الفيالق والمسيرات القصوى المسموح بها للقلعة بدقة طبقاً لكود اللعبة:
        1. السقف الأساسي لجميع القلاع = 1 (DEFAULT_EXP_ARMY_QUEUE).
        2. أبحاث معهد العلوم (technologyCtrl - EXPEDITION_TROOPS):
           - #24011 (فيلق البعثة I): +1
           - #24017 (فيلق البعثة II): +1
           - #24033 (فيلق البعثة III): +1
           (الحد الأقصى لزيادة الأبحاث = +3).
        3. ميزة الـ VIP (vipCtrl - buffType 30 / MARCH_TROOP_TOTAL_BOOST):
           - المستويات من VIP 4 إلى VIP 9: تمنح +1 طابور مسيرة إضافي.
           - المستويات من VIP 10 إلى VIP 18: تمنح +2 طابور مسيرة إضافي.
        4. مراعاة السقف الأقصى العام للعبة (MAX_MARCH_TROOP = 6) أو التقييد اليدوي في config.max_queues إن وُجد.
        """
        capacity = 1

        init_data = getattr(self.conn, 'init_data', {}) if hasattr(self, 'conn') and self.conn else {}

        # 1. استخراج بيانات التقنيات من الذاكرة الحية أولاً (حتى لو كان technologyCtrl قاموساً فارغاً {} في القلاع الضعيفة)
        tech_data: Dict[str, Any] = {}
        has_tech_loaded = False
        if isinstance(init_data, dict) and 'technologyCtrl' in init_data:
            raw_tech = init_data.get('technologyCtrl')
            if isinstance(raw_tech, dict):
                tech_data = raw_tech
                has_tech_loaded = True

        if not has_tech_loaded and hasattr(self, 'conn') and self.conn:
            cached = getattr(self.conn, 'cached_packets', {})
            resp_cached = cached.get(('1017', '1')) or cached.get(('1017', 1)) or cached.get((1017, 1))
            if isinstance(resp_cached, dict) and str(resp_cached.get('err', '')) == '0':
                raw_d = resp_cached.get('data')
                tech_data = raw_d if isinstance(raw_d, dict) else {}
                has_tech_loaded = True

        if not has_tech_loaded and allow_network and getattr(self, 'is_connected', False):
            try:
                resp = await self.conn.query('1017', '1', {}, timeout=4)
                if isinstance(resp, dict) and str(resp.get('err', '')) == '0':
                    raw_d = resp.get('data')
                    tech_data = raw_d if isinstance(raw_d, dict) else {}
                    if isinstance(init_data, dict):
                        init_data['technologyCtrl'] = tech_data
            except Exception:
                pass

        # فحص تقنيات فيالق البعثة العسكرية الثلاثة (24011, 24017, 24033)
        for tid in ('24011', '24017', '24033'):
            val = tech_data.get(tid) if tid in tech_data else tech_data.get(int(tid))
            if val is not None:
                lv = 0
                if isinstance(val, (list, tuple)):
                    if len(val) > 1:
                        try:
                            lv = int(val[1] or 0)
                        except (ValueError, TypeError):
                            lv = 0
                    elif len(val) == 1:
                        try:
                            lv = int(val[0] or 0)
                        except (ValueError, TypeError):
                            lv = 0
                elif isinstance(val, dict):
                    lv = int(val.get('level', val.get('lv', 0)) or 0)
                else:
                    try:
                        lv = int(val or 0)
                    except (ValueError, TypeError):
                        lv = 0
                if lv > 0:
                    capacity += 1

        # 2. احتساب طوابير الـ VIP طبقاً لكود اللعبة (VIP 4..9 -> +1, VIP 10+ -> +2)
        vip_lv = 0
        if isinstance(init_data, dict):
            vip_ctrl = init_data.get('vipCtrl', {})
            if isinstance(vip_ctrl, dict):
                try:
                    vip_lv = int(vip_ctrl.get('vipLv', 0) or 0)
                except (ValueError, TypeError):
                    vip_lv = 0

        if vip_lv >= 10:
            capacity += 2
        elif vip_lv >= 4:
            capacity += 1

        # 3. سقف اللعبة الأقصى 6 مسيرات (MAX_MARCH_TROOP = 6)
        capacity = min(6, max(1, capacity))

        # مراعاة التقييد اليدوي config.max_queues إن وُجد
        if hasattr(self, 'config') and isinstance(self.config, dict):
            cfg_max = self.config.get('max_queues')
            if cfg_max is not None:
                try:
                    c_val = int(cfg_max)
                    if c_val > 0:
                        capacity = min(capacity, c_val)
                except (ValueError, TypeError):
                    pass

        return capacity

    async def get_available_marches_count(self, force_sync: bool = False, allow_network: bool = True) -> int:
        """
        حساب عدد الفيالق المتاحة والشاغرة للإرسال حالياً:
        الفارق بين سعة الفيالق القصوى للقلعة (get_max_marches_capacity)
        وعدد الفيالق النشطة بالخارج حالياً (get_active_marches_count).
        """
        max_cap = await self.get_max_marches_capacity(allow_network=allow_network)
        active = await self.get_active_marches_count(force_sync=force_sync)
        return max(0, max_cap - active)

    async def get_active_gather_resource_types(self, force_sync: bool = False) -> Set[int]:
        """
        فحص أنواع الموارد التي تجمعها مسيرات نشطة بالخارج حالياً لقلعة هذا الحساب
        (1=ذهب, 2=قمح, 3=خشب, 4=حديد, 5=فضة):
        - قراءة فورية من الذاكرة الحية (LiveMemoryEngine) دون أي استعلام شبكي متكرر (Zero-Request).
        - استعلام 1007/1000 لمرة واحدة فقط إذا لم تُزامن الذاكرة بعد أو عند طلب force_sync=True.
        - فلترة صارمة لمعرّف القلعة (uid) لضمان عدم احتساب مسيرات لاعبين آخرين.
        """
        queues = await self._ensure_local_queues_synced(force_sync=force_sync)
        my_uid = str(getattr(self, "uid", "") or "").strip()
        own_queues = self._filter_own_active_queues(queues, my_uid)
        active: Set[int] = set()

        for q in own_queues:
            res_sub = None
            for loc_key in ("to", "from"):
                info = q.get(loc_key, {})
                if isinstance(info, dict) and info.get("mapType") == 5:
                    res_sub = info.get("subMapType")
                    if not res_sub:
                        parts = str(info.get("id", "")).split("-")
                        if len(parts) >= 4 and parts[2] == "5" and parts[3].isdigit():
                            res_sub = int(parts[3])
                if res_sub:
                    break

            if not res_sub:
                data_obj = q.get("data", {})
                if isinstance(data_obj, dict):
                    code = data_obj.get("resourceType")
                    if code:
                        try:
                            res_sub = {1001: 1, 1002: 2, 1003: 3, 1004: 4, 1005: 5}.get(int(code))
                        except (TypeError, ValueError):
                            res_sub = None

            if res_sub:
                try:
                    r_int = int(res_sub)
                    if r_int in (1, 2, 3, 4, 5):
                        active.add(r_int)
                except (TypeError, ValueError):
                    pass

        return active

    async def _get_active_gather_types(self, force_sync: bool = False) -> Set[int]:
        """اسم بديل للتوافق مع المهام القائمة."""
        return await self.get_active_gather_resource_types(force_sync=force_sync)

    async def is_ruins_march_active(self, force_sync: bool = False) -> bool:
        """
        فحص هل يوجد فيلق مشغول باستكشاف الأطلال حالياً (سواء في الذهاب أو الاستكشاف أو العودة):
        - قراءة فورية من الذاكرة الحية (LiveMemoryEngine) دون أي استعلام شبكي متكرر (Zero-Request).
        - استعلام مزامنة 1007/1000 لمرة واحدة فقط إذا لم تُزامن الذاكرة بعد أو عند طلب force_sync=True.
        - فلترة صارمة لمعرّف القلعة (uid) لضمان احتساب مسيرات هذا الحساب فقط.
        - التحقق من نوع المسار (moveLineType = 4) أو نوع خريطة الأطلال (mapType = 7) في الهدف (to) أو نقطة الانطلاق (from).
        """
        queues = await self._ensure_local_queues_synced(force_sync=force_sync)
        my_uid = str(getattr(self, "uid", "") or "").strip()
        own_queues = self._filter_own_active_queues(queues, my_uid)

        for q in own_queues:
            if q.get("moveLineType") == 4:
                return True

            for loc_key in ("to", "from"):
                info = q.get(loc_key, {})
                if isinstance(info, dict):
                    if info.get("mapType") == 7:
                        return True
                    raw_id = str(info.get("id") or "")
                    parts = raw_id.split("-")
                    if len(parts) >= 3 and parts[2] == "7":
                        return True

        return False

    async def has_active_ruins_march(self, force_sync: bool = False) -> bool:
        """اسم بديل للدالة للتوافق مع مختلف التسميات."""
        return await self.is_ruins_march_active(force_sync=force_sync)

    def get_lord_stamina(self) -> int:
        """
        جلب رصيد طاقة اللورد الحالي من بيانات القلعة المحملة بالذاكرة الحية (Zero-Request / 0ms):
        lordInfoCtrl -> base -> health
        أو loginDataInitCtrl -> base -> health
        """
        try:
            if not hasattr(self, 'conn') or not self.conn or not getattr(self.conn, 'init_data', None):
                return 100
            init = self.conn.init_data
            base = (
                init.get('lordInfoCtrl', {}).get('base', {})
                or init.get('loginDataInitCtrl', {}).get('base', {})
            )
            val = base.get('health')
            if val is not None:
                return int(float(val))
            return 100
        except Exception:
            return 100

    @staticmethod
    def extract_castle_level_from_init(init_data: Any) -> int:
        """
        استخراج المستوى الحقيقي للقلعة (Castle Level - bid 101) من قاموس الذاكرة الحية (Zero-Request / 0ms):
        cityCtrl -> blist -> (binfo أو الجذر) -> bid == 101 -> lv.
        يعيد 0 إذا لم تصل بيانات cityCtrl.blist إلى الذاكرة الحية بعد (لتمييزها عن القلعة الحقيقية مستوى 1).
        """
        if not isinstance(init_data, dict):
            return 0
        city_ctrl = init_data.get("cityCtrl")
        blist = city_ctrl.get("blist", []) if isinstance(city_ctrl, dict) else []
        if not isinstance(blist, list):
            return 0
        castle_lv = 0
        for b in blist:
            if not isinstance(b, dict):
                continue
            binfo = b.get("binfo") if isinstance(b.get("binfo"), dict) else b
            if isinstance(binfo, dict) and str(binfo.get("bid", "")).strip() == "101":
                try:
                    lv = int(binfo.get("lv", 0) or 0)
                    if lv > castle_lv:
                        castle_lv = lv
                except (TypeError, ValueError):
                    pass
        return castle_lv

    def has_castle_level_data(self) -> bool:
        """التحقق من وصول مستوى القلعة الحقيقي (bid 101) إلى الذاكرة الحية فعلياً (0ms)."""
        init_data = getattr(self.conn, "init_data", None) if hasattr(self, "conn") and self.conn else None
        return self.extract_castle_level_from_init(init_data) >= 1

    def get_castle_level(self) -> int:
        """
        استخراج المستوى الحقيقي للقلعة (Castle Level - bid 101) من بيانات الذاكرة الحية (Zero-Request / 0ms):
        cityCtrl -> blist -> bid == 101 -> lv (يعيد 1 كقيمة توافقية افتراضية عند عدم التحميل).
        """
        init_data = getattr(self.conn, 'init_data', None) if hasattr(self, 'conn') and self.conn else None
        lv = self.extract_castle_level_from_init(init_data)
        return lv if lv > 0 else 1

    def _get_castle_level(self) -> int:
        """اسم بديل للتوافق مع المهام القائمة."""
        return self.get_castle_level()

    def get_building_level(self, bid: int | str) -> int:
        """
        استخراج أعلى مستوى لمبنى محدد داخل المدينة من الذاكرة الحية (Zero-Request / 0ms):
        cityCtrl -> blist -> bid == <bid> -> lv (يعيد 0 إذا لم يكن المبنى مشيّداً).
        أمثلة: 101=القلعة، 105=المستودع (DEPOT)، 111=السفارة.
        """
        target_bid = str(bid).strip()
        if not target_bid:
            return 0
        init_data = getattr(self.conn, "init_data", None) if hasattr(self, "conn") and self.conn else None
        if not isinstance(init_data, dict):
            return 0
        city_ctrl = init_data.get("cityCtrl")
        blist = city_ctrl.get("blist", []) if isinstance(city_ctrl, dict) else []
        if not isinstance(blist, list):
            return 0
        max_lv = 0
        for b in blist:
            if not isinstance(b, dict):
                continue
            binfo = b.get("binfo") if isinstance(b.get("binfo"), dict) else b
            if str(binfo.get("bid", "")).strip() == target_bid:
                lv = self._safe_int(binfo.get("lv"), 0)
                if lv > max_lv:
                    max_lv = lv
        return max_lv

    def get_building_info(self, bid: int | str) -> Tuple[int, int]:
        """استخراج (المستوى، الحالة) لمبنى محدد من الذاكرة الحية (cityCtrl.blist) بصفر طلبات."""
        city_ctrl = self.conn.init_data.get("cityCtrl", {}) if self.conn else {}
        blist = city_ctrl.get("blist", []) if isinstance(city_ctrl, dict) else []
        target = str(bid)
        for b in blist:
            if not isinstance(b, dict):
                continue
            binfo = b.get("binfo", {}) if isinstance(b.get("binfo"), dict) else b
            if str(binfo.get("bid", "")) == target:
                try:
                    return int(binfo.get("lv", 0) or 0), int(binfo.get("state", 0) or 0)
                except (ValueError, TypeError):
                    return 0, 0
        return 0, 0

    def get_tech_level(self, tech_id: int | str) -> int:
        """استخراج مستوى بحث محدد من الذاكرة الحية (technologyCtrl) مع دعم صيغة القائمة [id, lv]."""
        tech_ctrl = self.conn.init_data.get("technologyCtrl", {}) if self.conn else {}
        if not isinstance(tech_ctrl, dict):
            return 0
        tdata = tech_ctrl.get(str(tech_id))
        if tdata is None and str(tech_id).isdigit():
            tdata = tech_ctrl.get(int(tech_id))
        try:
            if isinstance(tdata, list) and len(tdata) >= 2:
                return int(tdata[1] or 0)
            if isinstance(tdata, dict):
                return int(tdata.get("lv", 0) or 0)
            if isinstance(tdata, (int, float, str)) and not isinstance(tdata, bool):
                return int(float(tdata))
        except (ValueError, TypeError):
            pass
        return 0


    def get_alliance_info(self) -> Dict[str, int]:
        """
        استخراج بيانات عضوية التحالف من الذاكرة الحية (Zero-Request / 0ms):
        يعيد قاموساً: {"aid": int, "join_time": int, "first_join_time": int}.
        يدعم الأعضاء العاديين (memberinfo) والقادة (ownermemberinfo) مع السقوط إلى allianceInfo و lord.
        """
        aid = 0
        join_time = 0
        first_join_time = 0

        init_data = getattr(self.conn, "init_data", None) if hasattr(self, "conn") and self.conn else None
        if not isinstance(init_data, dict):
            return {"aid": 0, "join_time": 0, "first_join_time": 0}

        alliance_ctrl = init_data.get("allianceCtrl")
        if isinstance(alliance_ctrl, dict) and alliance_ctrl:
            member_obj = alliance_ctrl.get("memberinfo") or alliance_ctrl.get("ownermemberinfo") or {}
            minfo = member_obj.get("minfo", {}) if isinstance(member_obj, dict) else {}
            if isinstance(minfo, dict):
                aid = self._safe_int(minfo.get("aid"), 0)
                join_time = self._safe_int(minfo.get("joinTime"), 0)
                first_join_time = self._safe_int(minfo.get("firstJoinTime"), 0)

            if aid <= 0:
                ainfo = alliance_ctrl.get("allianceInfo")
                if isinstance(ainfo, dict):
                    prop = ainfo.get("property") if isinstance(ainfo.get("property"), dict) else {}
                    aid = self._safe_int(ainfo.get("aid") or prop.get("aid"), 0)

        if aid <= 0:
            lord_data = init_data.get("lord")
            if isinstance(lord_data, dict):
                aid = self._safe_int(lord_data.get("alliance"), 0)

        return {
            "aid": max(0, aid),
            "join_time": max(0, join_time),
            "first_join_time": max(0, first_join_time),
        }

    def is_in_cross_kingdom_war(self) -> bool:
        """
        التحقق من تواجد القلعة في حرب ممالك أو هجرة حرب (Zero-Request / 0ms):
        يطابق سورس Lua:
          - conquestWarCtrl:isPlayerConquestWarMigration() -> lordInfoCtrl.base.sourceKid > 0
          - worldMapDefine.isInWar() -> kingdomMapCtrl.mapId > 9999 (GAME_KINGDOM_ID_ASSIGN.GAME.END)
        """
        init_data = getattr(self.conn, "init_data", None) if hasattr(self, "conn") and self.conn else None
        if not isinstance(init_data, dict):
            return False

        lord_ctrl = init_data.get("lordInfoCtrl")
        base = lord_ctrl.get("base") if isinstance(lord_ctrl, dict) else None
        if isinstance(base, dict):
            source_kid = self._safe_int(base.get("sourceKid"), 0)
            if source_kid > 0:
                return True

        km_ctrl = init_data.get("kingdomMapCtrl")
        raw_map_id = None
        if isinstance(km_ctrl, dict):
            raw_map_id = km_ctrl.get("mapId")
            if raw_map_id in (None, "", 0, "0"):
                raw_map_id = km_ctrl.get("kingdomId")
        if raw_map_id in (None, "", 0, "0") and isinstance(base, dict):
            raw_map_id = base.get("partition")

        map_id = self._safe_int(raw_map_id, 0)
        return map_id > 9999

    def has_lord_gold_data(self) -> bool:
        """
        التحقق من وصول بيانات رصيد الذهب فعلياً إلى الذاكرة الحية (Zero-Request / 0ms):
        lordInfoCtrl -> base -> gold أو loginDataInitCtrl -> base -> gold
        """
        try:
            init = getattr(self.conn, 'init_data', None) if hasattr(self, 'conn') and self.conn else None
            if not isinstance(init, dict):
                return False
            for ctrl_key in ('lordInfoCtrl', 'loginDataInitCtrl'):
                ctrl = init.get(ctrl_key)
                if isinstance(ctrl, dict):
                    base = ctrl.get('base')
                    if isinstance(base, dict) and base.get('gold') is not None:
                        return True
            return False
        except Exception:
            return False

    def get_lord_gold(self) -> int:
        """
        جلب رصيد الذهب الحالي للقلعة من الذاكرة الحية دون أي طلب استعلام شبكي (Zero-Request / 0ms):
        lordInfoCtrl -> base -> gold أو loginDataInitCtrl -> base -> gold
        """
        try:
            init = getattr(self.conn, 'init_data', None) if hasattr(self, 'conn') and self.conn else None
            if not isinstance(init, dict):
                return 0
            for ctrl_key in ('lordInfoCtrl', 'loginDataInitCtrl'):
                ctrl = init.get(ctrl_key)
                if isinstance(ctrl, dict):
                    base = ctrl.get('base')
                    if isinstance(base, dict) and base.get('gold') is not None:
                        return max(0, int(float(base.get('gold'))))
            return 0
        except Exception:
            return 0

    def _get_lord_gold(self) -> int:
        """اسم بديل للتوافق مع المهام القائمة."""
        return self.get_lord_gold()

    def get_vip_level(self) -> int:
        """
        جلب مستوى الـ VIP الحالي من الذاكرة الحية (Zero-Request / 0ms):
        vipCtrl -> vipLv
        """
        try:
            init = getattr(self.conn, 'init_data', None) if hasattr(self, 'conn') and self.conn else None
            if isinstance(init, dict):
                vip_ctrl = init.get('vipCtrl')
                if isinstance(vip_ctrl, dict) and vip_ctrl.get('vipLv') is not None:
                    return max(0, int(float(vip_ctrl.get('vipLv'))))
            return 0
        except Exception:
            return 0

    def get_vip_points(self) -> int:
        """
        جلب إجمالي نقاط الـ VIP الحالية من الذاكرة الحية (Zero-Request / 0ms):
        vipCtrl -> vipPoint
        """
        try:
            init = getattr(self.conn, 'init_data', None) if hasattr(self, 'conn') and self.conn else None
            if isinstance(init, dict):
                vip_ctrl = init.get('vipCtrl')
                if isinstance(vip_ctrl, dict) and vip_ctrl.get('vipPoint') is not None:
                    return max(0, int(float(vip_ctrl.get('vipPoint'))))
            return 0
        except Exception:
            return 0

    def get_live_kingdom_id(self) -> int:
        """
        جلب معرف المملكة (kingdom_id / partition) من الذاكرة الحية حصراً دون أي طلب شبكي (Zero-Request / 0ms).
        """
        try:
            kid = getattr(self.conn, 'kingdom_id', None) if hasattr(self, 'conn') and self.conn else None
            if kid is not None and str(kid).strip().isdigit() and int(str(kid).strip()) > 0:
                return int(str(kid).strip())
            init = getattr(self.conn, 'init_data', None) if hasattr(self, 'conn') and self.conn else None
            if isinstance(init, dict):
                lord_ctrl = init.get('lordInfoCtrl')
                if isinstance(lord_ctrl, dict):
                    base = lord_ctrl.get('base')
                    part = (
                        (base.get('partition') if isinstance(base, dict) else None)
                        or lord_ctrl.get('partition')
                        or lord_ctrl.get('kingdomId')
                    )
                    if part is not None and str(part).strip().isdigit() and int(str(part).strip()) > 0:
                        return int(str(part).strip())
            return 0
        except Exception:
            return 0

    def get_server_now(self) -> int:
        """
        جلب التوقيت الحالي المتزامن مع خادم اللعبة من الذاكرة الحية (Zero-Request / 0ms):
        memory_engine.get_server_now() -> timeCtrl -> time.time()
        """
        try:
            mem_engine = getattr(self.conn, 'memory_engine', None) if hasattr(self, 'conn') and self.conn else None
            if mem_engine is not None and hasattr(mem_engine, 'get_server_now'):
                srv_ts = mem_engine.get_server_now()
                if isinstance(srv_ts, (int, float)) and srv_ts > 1_000_000_000:
                    return int(srv_ts)
            init = getattr(self.conn, 'init_data', None) if hasattr(self, 'conn') and self.conn else None
            if isinstance(init, dict):
                t_ctrl = init.get('timeCtrl')
                if isinstance(t_ctrl, (int, float)) and t_ctrl > 1_000_000_000:
                    return int(t_ctrl)
                if isinstance(t_ctrl, dict):
                    for t_key in ('serverTime', 'time', 'now'):
                        t_val = t_ctrl.get(t_key)
                        if isinstance(t_val, (int, float)) and t_val > 1_000_000_000:
                            return int(t_val)
        except Exception:
            pass
        return int(time.time())

    def get_prestige_quest_info(self, quest_key_or_id: str | int) -> Dict[str, Any]:
        """
        جلب تفاصيل وحالة مهمة الهيبة اليومية من الذاكرة الحية (Zero-Request / 0ms):
        - يبحث في meritoriousTaskCtrl -> daily_task و taskData و tasks مع مراعاة nextDayTime
        - يطابق meritCtrl_dec.lua و daily_task_new.lua لتكرار المهام اليومية
        """
        qid = quest_key_or_id if isinstance(quest_key_or_id, int) else PRESTIGE_QUEST_IDS.get(str(quest_key_or_id).strip().lower(), 0)
        merit_ctrl = getattr(self.conn, 'init_data', {}).get("meritoriousTaskCtrl", {}) if hasattr(self, 'conn') and self.conn else {}
        if not isinstance(merit_ctrl, dict):
            return {"found": False, "task_id": qid, "c_num": 0, "l_num": 0, "status": 0, "is_done": False, "remaining": 0}

        try:
            next_day_ts = int(merit_ctrl.get("nextDayTime", 0) or 0)
        except (TypeError, ValueError):
            next_day_ts = 0
        day_reset_passed = (next_day_ts > 0 and time.time() >= next_day_ts)

        task_data = merit_ctrl.get("taskData", {})
        daily_task = merit_ctrl.get("daily_task", {})
        spec = DAILY_PRESTIGE_QUEST_SPECS.get(qid)

        if spec is not None:
            daily_time = spec["daily_time"]
            per_num = spec["per_num"]
            in_daily = isinstance(daily_task, dict) and str(qid) in daily_task
            t_obj = task_data.get(str(qid)) if isinstance(task_data, dict) else None
            in_task = isinstance(t_obj, dict)

            if in_daily or in_task:
                completed_rounds = 0 if day_reset_passed else (int(daily_task.get(str(qid), 0) or 0) if in_daily else 0)
                cur_c = 0
                status = 2
                if in_task and not day_reset_passed:
                    cur_c = int(t_obj.get("cNum", t_obj.get("cnum", t_obj.get("c_num", 0))) or 0)
                    status = int(t_obj.get("status", 2) or 2)

                is_done = completed_rounds >= daily_time
                remaining_rounds = max(0, daily_time - completed_rounds)
                total_target = daily_time * per_num
                partial_c = min(per_num, max(0, cur_c)) if (not is_done and status not in (3, 4, 5)) else 0
                total_done = min(total_target, completed_rounds * per_num + partial_c)
                remaining = max(0, total_target - total_done)

                return {
                    "found": True,
                    "task_id": qid,
                    "c_num": completed_rounds if per_num == 1 else total_done,
                    "l_num": daily_time if per_num == 1 else total_target,
                    "status": 4 if is_done else status,
                    "is_done": is_done,
                    "remaining": remaining,
                    "completed_rounds": completed_rounds,
                    "daily_time": daily_time,
                    "remaining_rounds": remaining_rounds,
                    "unlock_lv": spec["unlock_lv"],
                }

        # 1. فحص taskData (القاموس الأساسي لمهام الهيبة اليومية)
        if isinstance(task_data, dict) and str(qid) in task_data and not day_reset_passed:
            t = task_data[str(qid)]
            if isinstance(t, dict):
                c = int(t.get("cNum", t.get("cnum", t.get("c_num", 0))) or 0)
                l = int(t.get("lNum", t.get("l_num", 0)) or 0)
                s = int(t.get("status", 0) or 0)
                # gTaskStatus (wholeDefine.lua): 1=PREAPER, 2=PROCESS, 3=COMPLETE, 4=REWARD, 5=OVER
                is_done = (s in (3, 4, 5)) or (l > 0 and c >= l)
                remaining = max(0, l - c) if l > 0 else 0
                return {"found": True, "task_id": qid, "c_num": c, "l_num": l, "status": s,
                        "is_done": is_done, "remaining": remaining}

        # 2. فحص قائمة tasks
        tasks = merit_ctrl.get("tasks", [])
        if isinstance(tasks, dict):
            tasks = list(tasks.values())
        if isinstance(tasks, list) and not day_reset_passed:
            for t in tasks:
                if isinstance(t, dict):
                    t_id = t.get("id") or t.get("taskId")
                    if t_id and int(t_id) == qid:
                        c = int(t.get("cNum", t.get("cnum", t.get("c_num", 0))) or 0)
                        l = int(t.get("lNum", t.get("l_num", 0)) or 0)
                        s = int(t.get("status", 0) or 0)
                        is_finish = int(t.get("is_finish", t.get("isFinish", 0)) or 0)
                        is_done = (s in (3, 4, 5)) or (is_finish == 1) or (l > 0 and c >= l)
                        remaining = max(0, l - c) if l > 0 else 0
                        return {"found": True, "task_id": qid, "c_num": c, "l_num": l, "status": s,
                                "is_done": is_done, "remaining": remaining}

        # 3. فحص daily_task (العدادات اليومية) للمهام غير المدرجة في الجدول التفصيلي
        if isinstance(daily_task, dict) and str(qid) in daily_task and not day_reset_passed:
            c = int(daily_task[str(qid)] or 0)
            return {"found": True, "task_id": qid, "c_num": c, "l_num": 1, "status": 3 if c >= 1 else 2,
                    "is_done": c >= 1, "remaining": 0 if c >= 1 else 1}

        return {"found": False, "task_id": qid, "c_num": 0, "l_num": 0, "status": 0, "is_done": False, "remaining": 0}

    async def refresh_prestige_data(self, force: bool = False, min_interval: float = 30.0) -> bool:
        """
        التحقق من توفر بيانات مهام الهيبة اليومية (meritoriousTaskCtrl) في الذاكرة الحية (Zero-Request):
        - تصل البيانات تلقائياً عند تسجيل الدخول الأولي (1000/1) وتتحدث لحظياً عبر إشعاري
          NOTIFY_MERITORIOUS_TASK (1070) و NOTIFY_UNIVERSAL_TASK (1025) دون إعادة إرسال 1000/1 أبداً.
        """
        if not hasattr(self, 'conn') or not self.conn or not getattr(self.conn, 'is_connected', False):
            return False

        init_data = getattr(self.conn, 'init_data', {})
        if isinstance(init_data, dict) and isinstance(init_data.get("meritoriousTaskCtrl"), dict):
            return True

        # انتظار قصير فقط إن كان الاتصال في ثوانيه الأولى ولم يصل تدفق الدخول بعد
        for _ in range(5):
            await asyncio.sleep(0.3)
            init_data = getattr(self.conn, 'init_data', {})
            if isinstance(init_data, dict) and isinstance(init_data.get("meritoriousTaskCtrl"), dict):
                return True

        return False

    async def get_castle_coords(self, allow_network: bool = True) -> Tuple[int, int]:
        """
        جلب إحداثيات القلعة (x, y) المركزية بأعلى سرعة وأمان:
        1. من إعدادات المهمة config (center_x/center_y أو x/y) إن حُددت.
        2. من الذاكرة الحية (cityCtrl -> cinfo -> pos) بسرعة 0ms (Zero-Request).
        3. مسار احتياطي عبر استعلام 1006/25 (REQ_GET_CASTLE_MAP_INFO) في حال عدم توفرها بالذاكرة.
        """
        # 1. فحص الإعدادات المباشرة للمهمة
        if isinstance(getattr(self, 'config', None), dict):
            cx = self.config.get('center_x') if self.config.get('center_x') is not None else self.config.get('x')
            cy = self.config.get('center_y') if self.config.get('center_y') is not None else self.config.get('y')
            if cx is not None and cy is not None:
                try:
                    return int(cx), int(cy)
                except (ValueError, TypeError):
                    pass

        # 2. فحص الذاكرة الحية (0ms)
        init_data = getattr(self.conn, 'init_data', {}) if hasattr(self, 'conn') and self.conn else {}
        if isinstance(init_data, dict):
            pos = init_data.get('cityCtrl', {}).get('cinfo', {}).get('pos', {})
            if isinstance(pos, dict) and 'x' in pos and 'y' in pos:
                try:
                    return int(pos['x']), int(pos['y'])
                except (ValueError, TypeError):
                    pass

        # 3. مسار احتياطي شبكي عبر استعلام 1006/25
        if allow_network and self.conn and getattr(self.conn, 'is_connected', False):
            try:
                uid_val = getattr(self, 'uid', 0)
                uid_int = int(uid_val) if str(uid_val).isdigit() else uid_val
                r_castle = await self.conn.query('1006', '25', {"uid": uid_int}, timeout=3.0)
                if r_castle and isinstance(r_castle, dict):
                    ret_data = r_castle.get('retData', {})
                    if isinstance(ret_data, dict) and 'x' in ret_data and 'y' in ret_data:
                        cx, cy = int(ret_data['x']), int(ret_data['y'])
                        # حفظها بالذاكرة الحية لتجنب تكرار الطلب مستقبلاً
                        if isinstance(init_data, dict):
                            init_data.setdefault('cityCtrl', {}).setdefault('cinfo', {})['pos'] = {"x": cx, "y": cy}
                        return cx, cy
            except Exception as e:
                self.log.debug(f"استعلام إحداثيات القلعة 1006/25: {e}")

        return 0, 0

    async def get_kingdom_id(self, allow_network: bool = True) -> int:
        """
        جلب معرف المملكة (kingdom_id / partition) بدقة وسرعة:
        1. من كائن الاتصال self.conn.kingdom_id إذا تم تعيينه مسبقاً (0ms).
        2. من الذاكرة الحية (lordInfoCtrl -> base -> partition) بسرعة 0ms (Zero-Request).
        3. مسار احتياطي عبر استعلام 1002/7 (REQ_USER_INFO) في حال عدم توفره بالذاكرة.
        """
        # 1. فحص كائن الاتصال
        kid = getattr(self.conn, 'kingdom_id', None)
        if kid and str(kid).isdigit() and int(kid) > 0:
            return int(kid)

        # 2. فحص الذاكرة الحية lordInfoCtrl (0ms)
        init_data = getattr(self.conn, 'init_data', {}) if hasattr(self, 'conn') and self.conn else {}
        if isinstance(init_data, dict):
            lord_ctrl = init_data.get('lordInfoCtrl', {})
            if isinstance(lord_ctrl, dict):
                part = (
                    lord_ctrl.get('base', {}).get('partition')
                    or lord_ctrl.get('partition')
                    or lord_ctrl.get('kingdomId')
                )
                if part and str(part).isdigit() and int(part) > 0:
                    kid_val = int(part)
                    if hasattr(self.conn, 'kingdom_id'):
                        try:
                            self.conn.kingdom_id = kid_val
                        except Exception:
                            pass
                    return kid_val

        # 3. مسار احتياطي شبكي عبر استعلام 1002/7
        if allow_network and self.conn and getattr(self.conn, 'is_connected', False):
            try:
                uid_val = getattr(self, 'uid', 0)
                uid_int = int(uid_val) if str(uid_val).isdigit() else uid_val
                r_player = await self.conn.query('1002', '7', {"uid": uid_int}, timeout=3.0)
                if r_player and isinstance(r_player, dict):
                    part = r_player.get('data', {}).get('base', {}).get('partition')
                    if part and str(part).isdigit() and int(part) > 0:
                        kid_val = int(part)
                        if hasattr(self.conn, 'kingdom_id'):
                            try:
                                self.conn.kingdom_id = kid_val
                            except Exception:
                                pass
                        return kid_val
            except Exception as e:
                self.log.debug(f"استعلام معرف المملكة 1002/7: {e}")

        return int(kid) if (kid and str(kid).isdigit()) else 0

    def snapshot_raw_total_army(self) -> Dict[str, str]:
        """أخذ لقطة لخريطة armyCtrl.totalArmy الخام بالذاكرة الحية لكشف وصول إشعار NOTIFY_ARMY (15)."""
        init_data = getattr(self.conn, 'init_data', {}) if hasattr(self, 'conn') and self.conn else {}
        if not isinstance(init_data, dict):
            return {}
        raw_total = init_data.get('armyCtrl', {}).get('totalArmy', {})
        if not isinstance(raw_total, dict):
            return {}
        return {str(k): str(v) for k, v in raw_total.items()}

    def record_dispatched_army(
        self,
        army_list: List[Dict[str, Any]],
        pre_snapshot: Optional[Dict[str, str]] = None,
    ) -> None:
        """
        تسجيل الجيش المنطلق بأمان دون خصم مزدوج:
        - إذا تغيّرت لقطة totalArmy عن pre_snapshot فهذا يعني أن NOTIFY_ARMY (15) وصل وخصم الجيش فعلاً،
          لذا نمسح self._used_army ولا نكرر الخصم.
        - وإلا (تأخر الإشعار لحظياً) نسجل الفارق مؤقتاً مع حفظ اللقطة لمسحه فور وصول الإشعار.
        """
        if not hasattr(self, '_used_army') or not isinstance(self._used_army, dict):
            return
        cur_snapshot = self.snapshot_raw_total_army()
        if pre_snapshot and cur_snapshot != pre_snapshot:
            self._used_army.clear()
            self._used_army_base_snapshot = None
            return
        self._used_army_base_snapshot = cur_snapshot
        for item in army_list or []:
            if isinstance(item, dict) and item.get('id') is not None:
                try:
                    tid = int(item['id'])
                    num = int(item.get('num', 0) or 0)
                    if num > 0:
                        self._used_army[tid] = self._used_army.get(tid, 0) + num
                except (TypeError, ValueError):
                    pass

    async def get_available_troops(
        self,
        exclude_used: Optional[Dict[int, int]] = None,
        allow_network: bool = True
    ) -> Dict[int, int]:
        """
        جلب القوات المتوفرة بالقلعة والجاهزة للمسيرات (غير المشغولة):
        1. قراءة totalArmy من الذاكرة الحية (armyCtrl -> totalArmy) بسرعة 0ms (Zero-Request).
        2. استبعاد فخاخ الجدار (800-899) تلقائياً والإبقاء على القوات القتالية فقط.
        3. مسار احتياطي عبر استعلام 1005/1 (REQ_GET_ARMY_INFO) في حال عدم توفر القوات بالذاكرة.
        4. خصم القوات المحجوزة تلقائياً من self._used_army أو المعطاة في exclude_used.
        """
        available: Dict[int, int] = {}

        # 1. القراءة من الذاكرة الحية (0ms)
        init_data = getattr(self.conn, 'init_data', {}) if hasattr(self, 'conn') and self.conn else {}
        if isinstance(init_data, dict):
            army_ctrl = init_data.get('armyCtrl', {})
            if isinstance(army_ctrl, dict):
                for k, v in army_ctrl.get('totalArmy', {}).items():
                    if str(k).isdigit() and str(v).isdigit():
                        tid, cnt = int(k), int(v)
                        # استبعاد فخاخ الجدار (800-899)
                        if not (800 <= tid < 900) and cnt > 0:
                            available[tid] = cnt

        # 2. مسار احتياطي شبكي عبر استعلام 1005/1
        if not available and allow_network and self.conn and getattr(self.conn, 'is_connected', False):
            try:
                r_army = await self.conn.query('1005', '1', {}, timeout=3.0)
                if r_army and isinstance(r_army, dict):
                    data = r_army.get('data', {})
                    if isinstance(data, dict):
                        raw_total = data.get('totalArmy', {})
                        if isinstance(raw_total, dict):
                            if isinstance(init_data, dict):
                                init_data.setdefault('armyCtrl', {})['totalArmy'] = raw_total
                            for k, v in raw_total.items():
                                if str(k).isdigit() and str(v).isdigit():
                                    tid, cnt = int(k), int(v)
                                    if not (800 <= tid < 900) and cnt > 0:
                                        available[tid] = cnt
            except Exception as e:
                self.log.debug(f"استعلام قوات القلعة 1005/1: {e}")

        # 3. مسح الحجز المؤقت تلقائياً إذا تم تحديث totalArmy عبر NOTIFY_ARMY (15)
        if exclude_used is None and hasattr(self, '_used_army') and isinstance(self._used_army, dict) and self._used_army:
            base_snap = getattr(self, '_used_army_base_snapshot', None)
            if base_snap is not None and self.snapshot_raw_total_army() != base_snap:
                self._used_army.clear()
                self._used_army_base_snapshot = None

        # 4. خصم القوات المشغولة في المسيرات (إذا لم يصل التحديث الشبكي بعد)
        used_map: Dict[int, int] = {}
        if isinstance(exclude_used, dict):
            used_map.update(exclude_used)
        elif hasattr(self, '_used_army') and isinstance(self._used_army, dict):
            used_map.update(self._used_army)

        for tid, used_cnt in used_map.items():
            if tid in available:
                available[tid] = max(0, available[tid] - used_cnt)

        return available

    async def get_formation(
        self,
        formation_id: int = 1,
        allow_network: bool = True
    ) -> Tuple[List[Any], List[Any], List[Any], Dict[str, Any]]:
        """
        جلب بيانات التشكيلة المحفوظة (أبطال، حيوانات، رونات، جيش) بدقة وسرعة:
        1. من الذاكرة الحية armyCtrl (compileHeros, compilePets, compileRunePages, compileArmy) بسرعة 0ms (Zero-Request).
        2. مسار احتياطي عبر استعلام 1005/7 في حال عدم توفر التشكيلة بالذاكرة الحية.
        """
        form_heroes: List[Any] = []
        form_pets: List[Any] = []
        form_rune_pages: List[Any] = []
        form_army_dict: Dict[str, Any] = {}

        if not formation_id or formation_id <= 0:
            return form_heroes, form_pets, form_rune_pages, form_army_dict

        fid_str = str(formation_id)
        init_data = getattr(self.conn, 'init_data', {}) if hasattr(self, 'conn') and self.conn else {}
        if isinstance(init_data, dict):
            army_ctrl = init_data.get('armyCtrl', {})
            if isinstance(army_ctrl, dict):
                c_heroes = army_ctrl.get('compileHeros', {})
                if isinstance(c_heroes, dict) and fid_str in c_heroes:
                    form_heroes = c_heroes[fid_str]

                c_pets = army_ctrl.get('compilePets', {})
                if isinstance(c_pets, dict) and fid_str in c_pets:
                    form_pets = c_pets[fid_str]

                c_runes = army_ctrl.get('compileRunePages', {})
                if isinstance(c_runes, dict) and fid_str in c_runes:
                    form_rune_pages = c_runes[fid_str]

                c_army = army_ctrl.get('compileArmy', {})
                if isinstance(c_army, dict) and fid_str in c_army:
                    form_army_dict = c_army[fid_str]

        # مسار احتياطي عبر استعلام 1005/7 إذا كانت فارغة بالذاكرة
        if not form_heroes and not form_army_dict and allow_network and self.conn and getattr(self.conn, 'is_connected', False):
            try:
                r_form = await self.conn.query('1005', '7', {"compiletype": formation_id}, timeout=3.0)
                if r_form and isinstance(r_form, dict) and 'data' in r_form:
                    f_data = r_form['data']
                    form_heroes     = f_data.get('compileHeros', [])
                    form_pets       = f_data.get('compilePets', [])
                    form_rune_pages = f_data.get('compileRunePages', [1])
                    form_army_dict  = f_data.get('compileArmy', {})
            except Exception as e:
                self.log.debug(f"استعلام التشكيلة 1005/7: {e}")

        clean_runes = self.get_rune_pages(form_rune_pages)
        return form_heroes, form_pets, clean_runes, form_army_dict

    def get_rune_pages(self, form_rune_pages: Optional[Any] = None) -> List[int]:
        """
        استخراج وتنظيف صفحات الرونات (Rune Pages) المطلوبة لأمر المسير (1007/2):
        1. إذا كانت قائمة: استخراج الأرقام الصالحة منها.
        2. إذا كانت قاموساً: استخراج أول قيمة عددية صالحة منه.
        3. إذا كانت رقماً منفرداً: تحويله إلى قائمة [int].
        4. في حال خلوها أو فشل الاستخراج: إعادة القيمة الافتراضية القياسية [1] لمنع رفض السيرفر.
        """
        if isinstance(form_rune_pages, list) and form_rune_pages:
            res = [int(x) for x in form_rune_pages if str(x).isdigit() and int(x) > 0]
            if res:
                return res

        if isinstance(form_rune_pages, dict) and form_rune_pages:
            for v in form_rune_pages.values():
                if isinstance(v, list) and v:
                    res = [int(x) for x in v if str(x).isdigit() and int(x) > 0]
                    if res:
                        return res
                elif str(v).isdigit() and int(v) > 0:
                    return [int(v)]

        if form_rune_pages is not None and str(form_rune_pages).isdigit() and int(form_rune_pages) > 0:
            return [int(form_rune_pages)]

        return [1]

    async def get_combat_heroes(
        self,
        form_heroes: Optional[Any] = None,
        max_count: int = 2,
        exclude_busy: Optional[Set[int]] = None
    ) -> List[int]:
        """
        فحص أبطال التشكيلة واستبدال المشغولين منهم بأفضل أبطال قتال وهجوم متاحين:
        1. فحص أبطال التشكيلة (form_heroes): هل هم متوفرون بالقلعة (state == 0) وغير محجوزين؟
        2. إذا كان أي منهم مشغولاً أو ناقصاً:
           - اختيار أفضل أبطال قتال وحرب (5501xxx) يمتلكون مهارات قتالية وهجومية نشطة (5610xxx / 5640xxx).
           - الأولوية للأعلى مستوى ونجوماً (lv * 10 + star * 50).
           - استبعاد أبطال الجمع (5502xxx) وأبطال الدعم (5503xxx) تماماً من القتال.
        """
        # 1. تجميع قائمة المشغولين (شاملة أبطال المسيرات النشطة في الذاكرة الحية لحظياً لمنع 9007020)
        busy: Set[int] = await self.get_live_busy_hero_ids()
        if isinstance(exclude_busy, (set, list, tuple)):
            busy.update(int(x) for x in exclude_busy if str(x).isdigit())
        if hasattr(self, '_busy') and isinstance(self._busy, (set, list)):
            busy.update(int(x) for x in self._busy if str(x).isdigit())
        if hasattr(self, '_busy_heroes') and isinstance(self._busy_heroes, (set, list)):
            busy.update(int(x) for x in self._busy_heroes if str(x).isdigit())
            
        # 2. جلب بيانات أبطال الحساب
        account_heroes: List[Dict[str, Any]] = []
        init_data = getattr(self.conn, 'init_data', {}) if hasattr(self, 'conn') and self.conn else {}
        if isinstance(init_data, dict):
            h_ctrl = init_data.get('heroCtrl')
            if isinstance(h_ctrl, list):
                account_heroes = h_ctrl
            elif isinstance(h_ctrl, dict):
                account_heroes = list(h_ctrl.values())

        if not account_heroes and hasattr(self, '_heroes') and isinstance(self._heroes, list):
            account_heroes = self._heroes

        # في حال لم تكن محملة بالذاكرة بعد، محاولة جلبها من GateClient
        if not account_heroes and self.conn and hasattr(self.conn, '_gate') and self.conn._gate:
            gate_heroes = getattr(self.conn._gate, 'heroes', None)
            if isinstance(gate_heroes, list) and gate_heroes:
                account_heroes = gate_heroes

        # خريطة سريعة للأبطال لتسهيل الفحص بالـ ID (0ms)
        hero_map: Dict[int, Dict[str, Any]] = {}
        for h in account_heroes:
            if isinstance(h, dict) and h.get('id') and str(h['id']).isdigit():
                hero_map[int(h['id'])] = h

        chosen_heroes: List[int] = []

        # 3. فحص أبطال التشكيلة المعطاة (form_heroes)
        if form_heroes:
            flat_form: List[int] = []
            if isinstance(form_heroes, list):
                for item in form_heroes:
                    if isinstance(item, list):
                        flat_form.extend([int(x) for x in item if str(x).isdigit()])
                    elif str(item).isdigit():
                        flat_form.append(int(item))
            elif isinstance(form_heroes, dict):
                for val in form_heroes.values():
                    if isinstance(val, list):
                        flat_form.extend([int(x) for x in val if str(x).isdigit()])
                    elif str(val).isdigit():
                        flat_form.append(int(val))

            for hid in flat_form:
                if hid in busy or hid in chosen_heroes:
                    continue
                h_data = hero_map.get(hid)
                # فحص حالة البطل طبقاً لـ heroDef.lua: فقط state == 1 (battle) محظور؛ الحراسة (2) والخمول (0) متاحان
                if h_data:
                    state = h_data.get('status', {}).get('state', 0)
                    if str(state) != '1':
                        chosen_heroes.append(hid)
                        busy.add(hid)
                else:
                    # إذا لم يتوفر كائن البطل بالذاكرة، اعتماده إذا لم يكن مشغولاً
                    chosen_heroes.append(hid)
                    busy.add(hid)

                if len(chosen_heroes) >= max_count:
                    break

        # 4. إذا اكتمل العدد من التشكيلة، إرجاعهم مباشرة
        if len(chosen_heroes) >= max_count:
            return chosen_heroes[:max_count]

        # 5. استبدال المشغولين أو إكمال النقص بأبطال قتال وهجوم يمتلكون مهارات حربية
        tier1: List[Tuple[int, int]] = []  # 5501 حرب + مهارات قتال وهجوم (5610 / 5640)
        tier2: List[Tuple[int, int]] = []  # 5501 حرب متاح
        tier3: List[Tuple[int, int]] = []  # أبطال آخرون متاحون

        for h in account_heroes:
            if not isinstance(h, dict):
                continue
            hid_raw = h.get('id')
            if not hid_raw or not str(hid_raw).isdigit():
                continue
            hid = int(hid_raw)
            if hid in busy or hid in chosen_heroes:
                continue

            # استبعاد المشغولين بمسيرة قتال فقط (state == 1)
            state = h.get('status', {}).get('state', 0)
            if str(state) == '1':
                continue

            hid_str = str(hid)
            # استبعاد أبطال الجمع 5502 والدعم 5503 من مسيرات القتال
            if hid_str.startswith('5502') or hid_str.startswith('5503'):
                continue

            # فحص مهارات القتال والهجوم (5610xxx / 5640xxx)
            skills = h.get('skillList', {})
            has_combat_skills = False
            if isinstance(skills, dict):
                has_combat_skills = any(
                    str(s.get('id', '')).startswith('5610') or str(s.get('id', '')).startswith('5640')
                    for s in skills.values() if isinstance(s, dict)
                )

            lv = int(h.get('lv', 1) or 1)
            star = int(h.get('star', 1) or 1)
            score = lv * 10 + star * 50

            if hid_str.startswith('5501'):
                if has_combat_skills:
                    tier1.append((hid, score))
                else:
                    tier2.append((hid, score))
            else:
                tier3.append((hid, score))

        tier1.sort(key=lambda x: x[1], reverse=True)
        tier2.sort(key=lambda x: x[1], reverse=True)
        tier3.sort(key=lambda x: x[1], reverse=True)

        for hid, _ in tier1 + tier2 + tier3:
            chosen_heroes.append(hid)
            busy.add(hid)
            if len(chosen_heroes) >= max_count:
                break

        # خطة طوارئ أخيرة: أي بطل متاح في القلعة في حال خلو الحساب من أبطال حرب
        if len(chosen_heroes) < max_count:
            for h in account_heroes:
                if isinstance(h, dict):
                    hid_raw = h.get('id')
                    if hid_raw and str(hid_raw).isdigit():
                        hid = int(hid_raw)
                        if hid not in busy and hid not in chosen_heroes:
                            if str(h.get('status', {}).get('state', 0)) != '1':
                                chosen_heroes.append(hid)
                                busy.add(hid)
                                if len(chosen_heroes) >= max_count:
                                    break

        return chosen_heroes[:max_count]

    async def select_combat_pet(self, exclude_busy: Optional[Set[int]] = None) -> List[int]:
        """
        اختيار أفضل حيوان قتالي متاح في القلعة عند عدم وجود حيوان في التشكيلة:
        1. قراءة بيانات الحيوانات من الذاكرة الحية petCtrl.pets بسرعة 0ms (Zero-Request).
        2. استبعاد الحيوانات المشغولة أو المحجوزة في exclude_busy أو self._used_pets.
        3. ترتيب الحيوانات تنازلياً وفق:
           - الرتبة والتطور (step) أولاً
           - المستوى (lv) ثانياً
           - نقاط الخبرة (exp) ثالثاً
        4. تسجيل الحيوان المختار في self._used_pets لمنع تكرار إرساله بالفيالق المتتالية.
        5. إرجاع قائمة [chosen_pet_id] أو [] إذا لم يتوفر أي حيوان.
        """
        busy: Set[int] = set()
        if isinstance(exclude_busy, (set, list, tuple)):
            busy.update(int(x) for x in exclude_busy if str(x).isdigit())
        if hasattr(self, '_used_pets') and isinstance(self._used_pets, (set, list)):
            busy.update(int(x) for x in self._used_pets if str(x).isdigit())

        init_data = getattr(self.conn, 'init_data', {}) if hasattr(self, 'conn') and self.conn else {}
        pets_data = init_data.get('petCtrl', {}).get('pets', {}) if isinstance(init_data, dict) else {}
        if not isinstance(pets_data, dict) or not pets_data:
            return []

        available_pets = []
        for pid_raw, pinfo in pets_data.items():
            if not isinstance(pinfo, dict):
                continue
            try:
                pid = int(pinfo.get('id', pid_raw))
                if pid <= 0 or pid in busy:
                    continue
                step = int(pinfo.get('step', 1) or 1)
                lv   = int(pinfo.get('lv', 1) or 1)
                exp  = int(pinfo.get('exp', 0) or 0)
                available_pets.append((pid, step, lv, exp))
            except Exception:
                continue

        if not available_pets:
            return []

        # الترتيب: الرتبة (step) ثم المستوى (lv) ثم الخبرة (exp) تنازلياً
        available_pets.sort(key=lambda x: (x[1], x[2], x[3]), reverse=True)
        chosen_pet = available_pets[0][0]

        # تحديث قائمة الحيوانات المحجوزة للمهمة
        if hasattr(self, '_used_pets') and isinstance(self._used_pets, set):
            self._used_pets.add(chosen_pet)
        elif hasattr(self, '_used_pets') and isinstance(self._used_pets, list):
            self._used_pets.append(chosen_pet)

        best_step = available_pets[0][1]
        best_lv = available_pets[0][2]
        self.log.info(f"🐾 [حيوان بديل] تم اختيار الحيوان #{chosen_pet} (رتبة {best_step} | لفل {best_lv}) لغيابه عن التشكيلة.")
        return [chosen_pet]

    async def get_march_army(
        self,
        form_army_dict: Optional[Dict[str, Any]] = None,
        formation_id: int = 1,
        available_troops: Optional[Dict[int, int]] = None,
        fallback_count: int = 0,
        max_capacity: Optional[int] = None
    ) -> List[Dict[str, int]]:
        """
        تجهيز جيش المسيرة بدقة صارمة وفق التشكيلة المحددة:
        1. الالتزام الصارم بعدد جنود التشكيلة وعدم زيادة أي جندي من تلقاء النفس.
        2. جلب كل صنف من أصناف التشكيلة وفق رقمه المحدد بالضبط.
        3. في حال وجود نقص في أي صنف، يتم تعويض النقص بما يعادل القوة القتالية المفقودة
           (لا بالعدد الحرفي) من أفضل القوات القتالية المتوفرة، دون أي زيادة فوق السقف.
        4. استبعاد فخاخ الجدار (800-899) تلقائياً لمنع خطأ 8062.
        """
        # 1. القوات المتاحة بالقلعة
        available: Dict[int, int] = {}
        if isinstance(available_troops, dict):
            available = {int(k): int(v) for k, v in available_troops.items() if not (800 <= int(k) < 900) and int(v) > 0}
        else:
            available = await self.get_available_troops()

        # 2. جلب تشكيلة الجيش إن لم تُمرر مباشرة
        target_form: Dict[int, int] = {}
        raw_form = form_army_dict
        if (not raw_form or not isinstance(raw_form, dict)) and formation_id > 0:
            _, _, _, raw_form = await self.get_formation(formation_id)

        if isinstance(raw_form, dict):
            for k, v in raw_form.items():
                if str(k).isdigit() and str(v).isdigit():
                    tid = int(k)
                    cnt = int(v)
                    # استبعاد فخاخ الجدار 800-899
                    if not (800 <= tid < 900) and cnt > 0:
                        target_form[tid] = cnt

        # في حال عدم وجود تشكيلة نهائياً، استخدام خطة الاحتياط المحددة بـ fallback_count
        if not target_form:
            if fallback_count > 0:
                needed = fallback_count
                if max_capacity and max_capacity > 0:
                    needed = min(needed, max_capacity)
                return self._pick_balanced_combat_troops(available, needed_power=float(needed), cap=needed)
            return []

        # 3. حساب إجمالي جنود التشكيلة المطلوب (سقف صارم لا يمكن تجاوزه)
        target_total = sum(target_form.values())

        # صمام أمان السقف الأقصى لسعة مسيرة اللورد (إن حُددت وكانت التشكيلة أكبر منها)
        scale = 1.0
        if max_capacity and max_capacity > 0 and target_total > max_capacity:
            scale = float(max_capacity) / float(target_total)
            target_total = max_capacity
            self.log.info(
                f"🛡️ جنود التشكيلة ({sum(target_form.values()):,}) يتجاوزون سعة مسيرة اللورد ({max_capacity:,}) — "
                f"تم ضبط السقف لـ {target_total:,} جندي لمنع خطأ 8035"
            )

        # 4. جلب جنود التشكيلة المطلوبين بالضبط وحساب القوة القتالية المفقودة
        army_map: Dict[int, int] = {}
        lost_power = 0.0

        for tid, req_raw in target_form.items():
            req = max(1, int(req_raw * scale)) if scale < 1.0 else req_raw
            avail = available.get(tid, 0)
            take = min(req, avail)
            if take > 0:
                army_map[tid] = army_map.get(tid, 0) + take
                available[tid] -= take

            if take < req:
                lost_power += (req - take) * self._get_unit_combat_power(tid)

        # 5. تعويض النقص بما يعادل القوة القتالية المفقودة (لا العدد الحرفي)
        if lost_power > 0.5:
            army_so_far  = sum(army_map.values())
            comp_cap     = target_total - army_so_far   # لا تتجاوز السقف الكلي
            self.log.info(
                f"ℹ️ قوة قتالية مفقودة من التشكيلة ≈ {lost_power:.1f} — "
                f"جاري التعويض بقوات مكافئة (سقف {comp_cap:,} جندي، موجود قبل التعويض: {army_so_far:,})..."
            )
            compensation = self._pick_balanced_combat_troops(available, needed_power=lost_power, cap=comp_cap)
            for item in compensation:
                c_tid = item['id']
                c_num = item['num']
                if c_num > 0:
                    army_map[c_tid] = army_map.get(c_tid, 0) + c_num

        # 6. صمام أمان رياضي نهائي: ضمان ألا يتجاوز المجموع النهائي target_total تحت أي ظرف
        final_total = sum(army_map.values())
        if final_total > target_total:
            excess = final_total - target_total
            for tid in sorted(army_map.keys(), reverse=True):
                if excess <= 0:
                    break
                trim = min(excess, army_map[tid])
                if trim > 0:
                    army_map[tid] -= trim
                    available[tid] = available.get(tid, 0) + trim
                    excess -= trim

        # 7. فحص القوة القتالية الفعلية مقابل 50% من قوة التشكيلة المطلوبة
        target_power = sum(
            (max(1, int(req * scale)) if scale < 1.0 else req) * self._get_unit_combat_power(tid)
            for tid, req in target_form.items()
        )
        actual_power = sum(
            count * self._get_unit_combat_power(tid)
            for tid, count in army_map.items() if count > 0
        )
        actual_pct = (actual_power / target_power * 100) if target_power > 0 else 0
        if target_power > 0 and actual_power < target_power * 0.5:
            self.log.warning(
                f"⚠️ [ضعيف_الجيش] نفدت القوات — الجيش المتاح ({actual_power:.0f} قوة = {actual_pct:.0f}%) "
                f"أقل من 50% من قوة التشكيلة ({target_power:.0f}) — رفض الإرسال."
            )
            raise RuntimeError(
                f"WEAK_ARMY: قوة الجيش ({actual_power:.0f} = {actual_pct:.0f}%) دون 50% من التشكيلة ({target_power:.0f})"
            )

        # ملاحظة: يتم تسجيل القوات المنطلقة عبر record_dispatched_army() بعد نجاح 1007/2 فقط لتجنب الخصم المزدوج.
        return [{"id": tid, "num": num} for tid, num in army_map.items() if num > 0]

    def _get_unit_combat_power(self, tid: int) -> float:
        """قوة القتال لكل جندي حسب نوعه ورتبته (tid % 100 = الرتبة)."""
        rank = (tid % 100) * 0.05
        if 400 <= tid < 500:
            return 1.00 + rank   # مشاة
        if 500 <= tid < 600:
            return 1.10 + rank   # فرسان (أقوى بطبيعتهم)
        if 600 <= tid < 700:
            return 1.00 + rank   # رماة
        if 700 <= tid < 800:
            return 0.50 + rank   # عربات حصار
        return 0.50

    def _pick_balanced_combat_troops(
        self,
        available: Dict[int, int],
        needed_power: float,
        cap: int = 0,
    ) -> List[Dict[str, int]]:
        """
        اختيار قوات قتالية متوازنة بما يعادل needed_power قوة قتالية بالضبط.
        cap: سقف اختياري لعدد الجنود الكلي (0 = لا سقف).
        الأولوية: مشاة ← فرسان ← رماة ← عربات (بالرتبة الأعلى أولاً).
        """
        if needed_power <= 0 or not available:
            return []

        infantry, cavalry, archers, carts = [], [], [], []
        for tid, count in available.items():
            if count <= 0 or (800 <= tid < 900):
                continue
            if 400 <= tid < 500:
                infantry.append((tid, count))
            elif 500 <= tid < 600:
                cavalry.append((tid, count))
            elif 600 <= tid < 700:
                archers.append((tid, count))
            elif 700 <= tid < 800:
                carts.append((tid, count))

        for lst in (infantry, cavalry, archers, carts):
            lst.sort(key=lambda x: x[0], reverse=True)

        combat_branches = [b for b in [infantry, cavalry, archers] if b]
        if not combat_branches:
            combat_branches = [carts] if carts else []
        if not combat_branches:
            return []

        army_map: Dict[int, int] = {}
        remaining_power = needed_power

        # جولة 1: توزيع متساوٍ بالقوة بين الأصناف
        branch_power = remaining_power / len(combat_branches)
        for branch in combat_branches:
            bp_left = branch_power
            for tid, _count in branch:
                if bp_left <= 0 or remaining_power <= 0:
                    break
                avail = available.get(tid, 0)
                if avail <= 0:
                    continue
                unit_pow = self._get_unit_combat_power(tid)
                max_take_by_power = int(min(bp_left, remaining_power) / unit_pow)
                if cap > 0:
                    taken_so_far = sum(army_map.values())
                    max_take_by_power = min(max_take_by_power, cap - taken_so_far)
                take = min(avail, max_take_by_power)
                if take <= 0:
                    continue
                army_map[tid] = army_map.get(tid, 0) + take
                available[tid] -= take
                power_taken = take * unit_pow
                bp_left        -= power_taken
                remaining_power -= power_taken

        # جولة 2: استكمال أي فجوة قوة متبقية
        if remaining_power > 0.5:
            all_branches = combat_branches + ([carts] if carts else [])
            for branch in all_branches:
                for tid, _count in branch:
                    if remaining_power <= 0:
                        break
                    avail = available.get(tid, 0)
                    if avail <= 0:
                        continue
                    unit_pow = self._get_unit_combat_power(tid)
                    max_take = int(remaining_power / unit_pow)
                    if cap > 0:
                        taken_so_far = sum(army_map.values())
                        max_take = min(max_take, cap - taken_so_far)
                    take = min(avail, max_take)
                    if take <= 0:
                        continue
                    army_map[tid] = army_map.get(tid, 0) + take
                    available[tid] -= take
                    remaining_power -= take * unit_pow
                if remaining_power <= 0:
                    break

        return [{"id": tid, "num": num} for tid, num in army_map.items() if num > 0]

    async def check_target_busy_or_marched(
        self,
        target_id: Any,
        tx: int,
        ty: int,
        kingdom_id: int = 0,
        is_stronghold: bool = False
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        فحص أمني دقيق وشامل ومباشر للهدف (مورد أو معقل) على الخريطة قبل إرسال المسيرة:
        1. فحص استعلام 1006/22 المباشر (currentCollectNum, collectSpeed, marchId, remainSourceNum).
        2. مزامنة الخريطة 1006/1000 واعتراض إشعارات 1009/201 (NOTIFY_MAP_SYNC):
           - فحص طوابير التحرك (11, 12, 14): هل توجد مسيرة متجهة نحو هذا الهدف (سواء من قلعتنا أو لاعب آخر).
           - فحص قطع الخريطة (1): هل كائن الهدف مسجل كشاغل للاعب آخر.

        يعيد:
            (is_busy: bool, reason: str, node_data: Dict[str, Any])
        """
        parts = str(target_id).split('-')
        gx = int(parts[0]) if len(parts) > 0 and parts[0].isdigit() else tx
        gy = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else ty
        node_data: Dict[str, Any] = {}

        # 1. فحص 1006/22 المباشر
        try:
            r22 = await self.conn.query('1006', '22', {"x": tx, "y": ty, "id": str(target_id)}, timeout=3.0)
            if r22 and isinstance(r22, dict):
                ret22 = r22.get('retData', {})
                if isinstance(ret22, dict):
                    node_data = ret22
                    c_num = int(ret22.get('currentCollectNum', 0))
                    c_spd = float(ret22.get('collectSpeed', 0))
                    active_march = ret22.get('marchId') or ret22.get('battleId')

                    if c_num > 0 or c_spd > 0:
                        return True, f"لاعب آخر يشغل الهدف حالياً (currentCollectNum={c_num}, collectSpeed={c_spd})", node_data
                    if is_stronghold and active_march:
                        return True, f"المعقل مشغول بمعركة نشطة حالياً (marchId={active_march})", node_data
                    if not is_stronghold:
                        fresh_rem = int(ret22.get('remainSourceNum', -1))
                        if fresh_rem == 0:
                            return True, "رصيد موارد الحقل نفد تماماً (remainSourceNum=0)", node_data
        except Exception as e:
            self.log.debug(f"استعلام 1006/22 للهدف {target_id}: {e}")

        # 2. مزامنة الخريطة 1006/1000 واعتراض إشعارات 1009/201
        target_kid = int(kingdom_id or getattr(self.conn, 'kingdom_id', 0) or 0)
        sync_packets = []
        def _capture_sync(cmd, sub, content):
            if str(cmd) == '1009' and str(sub) == '201':
                sync_packets.append(content)

        self.conn.add_packet_listener(_capture_sync)
        try:
            await self.conn.query('1006', '1000', {
                'centerX': tx,
                'centerY': ty,
                'centerKid': target_kid
            }, timeout=3.0)
            await asyncio.sleep(0.7)
        except Exception as e:
            self.log.debug(f"استعلام 1006/1000 للهدف {target_id}: {e}")
        finally:
            self.conn.remove_packet_listener(_capture_sync)

        cached_sync = getattr(self.conn, 'cached_packets', {}).get(('1009', '201'))
        if cached_sync and cached_sync not in sync_packets:
            sync_packets.append(cached_sync)

        our_uid_str = str(self.uid)
        target_id_str = str(target_id)

        for pkt in sync_packets:
            if not isinstance(pkt, dict):
                continue
            p_data = pkt.get('data')
            if isinstance(p_data, dict):
                notify_list = p_data.get('notifyData', [])
            elif isinstance(p_data, list):
                notify_list = p_data
            else:
                notify_list = []

            if not isinstance(notify_list, list):
                continue

            for msg in notify_list:
                if not isinstance(msg, dict):
                    continue
                m_type = msg.get('msgType')
                m_data = msg.get('data')

                # طوابير ومسيرات التحرك (11, 12, 14)
                if m_type in (11, 12, 14):
                    q_items = []
                    if isinstance(m_data, dict):
                        for k, v in m_data.items():
                            if isinstance(v, list):
                                q_items.extend([x for x in v if isinstance(x, dict)])
                            elif isinstance(v, dict):
                                for qid, qd in v.items():
                                    if isinstance(qd, dict):
                                        q_items.append(qd)
                                if 'to' in v:
                                    q_items.append(v)
                    elif isinstance(m_data, list):
                        q_items.extend([x for x in m_data if isinstance(x, dict)])

                    for q in q_items:
                        to_info = q.get('to', {})
                        q_to_x = to_info.get('x')
                        q_to_y = to_info.get('y')
                        q_to_id = to_info.get('id') or to_info.get('mapObjId')
                        q_uid = q.get('playerID') or q.get('uid') or q.get('from', {}).get('uid')
                        p_name = q.get('playerName', '')

                        is_target = False
                        if q_to_id and str(q_to_id) == target_id_str:
                            is_target = True
                        elif q_to_x is not None and q_to_y is not None:
                            try:
                                qx, qy = int(q_to_x), int(q_to_y)
                                if (qx, qy) in ((tx, ty), (gx, gy), (tx + 1, ty + 1), (gx - 1, gy - 1)):
                                    is_target = True
                            except Exception:
                                pass

                        if is_target:
                            if q_uid and str(q_uid) == our_uid_str:
                                return True, "قلعتك متجهة بالفعل نحو هذا الهدف حالياً (مسيرة نشطة لك)", node_data
                            elif q_uid:
                                return True, f"مسيرة نشطة للاعب آخر ({p_name or q_uid}) متجهة نحو هذا الهدف حالياً على الخريطة", node_data
                            else:
                                return True, "توجد مسيرة نشطة متجهة نحو هذا الهدف حالياً على الخريطة", node_data

                # كائنات قطع الخريطة (1)
                elif m_type == 1:
                    if isinstance(m_data, dict):
                        for kid_k, p_dict in m_data.items():
                            if isinstance(p_dict, dict):
                                for piece_id, objs in p_dict.items():
                                    if isinstance(objs, list):
                                        for obj in objs:
                                            if isinstance(obj, dict) and str(obj.get('id')) == target_id_str:
                                                res_obj = obj.get('resource', {})
                                                r_uid = res_obj.get('uid') or res_obj.get('playerID')
                                                occupier = res_obj.get('occupier') or obj.get('occupier') or obj.get('user')
                                                occ = occupier or r_uid
                                                if occ:
                                                    if str(occ) == our_uid_str:
                                                        return True, "قلعتك تشغل هذا الهدف حالياً", node_data
                                                    else:
                                                        return True, f"الهدف مسجل كشاغل للاعب آخر ({occ})", node_data

        return False, "", node_data

    # ════════════════════════════════════════════════════════════════
    #  دوال التعامل مع ذاكرة الحية حق المسيرات
    # ════════════════════════════════════════════════════════════════

    @staticmethod
    def _read_live_local_queues(conn: Any) -> List[Any]:
        """قراءة طوابير المسيرات الحالية من مراجع الذاكرة الحية دون استعلام شبكي."""
        if conn is None:
            return []
        queues = getattr(conn, "local_queues", None)
        if queues:
            return list(queues)
        init_data = getattr(conn, "init_data", None)
        if isinstance(init_data, dict) and init_data.get("local_queues"):
            return list(init_data["local_queues"])
        mem_engine = getattr(conn, "memory_engine", None)
        if mem_engine is not None and hasattr(mem_engine, "get_own_local_queues"):
            own_queues = mem_engine.get_own_local_queues()
            if own_queues:
                return list(own_queues)
        return []

    @classmethod
    def _filter_own_active_queues(cls, queues: Iterable[Any], my_uid: Any = None) -> List[Dict[str, Any]]:
        """
        تصفية موحدة لمسيرات القلعة النشطة حصراً:
        - عزل مسيرات اللاعبين الآخرين عبر is_own_march_queue (فحص uid و from.uid وبادئة <uid>-<seq>).
        - استثناء قوافل الزيارة غير الاستكشافية (GuestVisit: moveLineType=19 / queueType=48).
        - إزالة ازدواجية orgQueueId اللحظية عند تحوّل المسيرة للعودة ومنع تكرار نفس المعرّف.
        """
        from core.live_memory import is_own_march_queue

        my_uid_s = str(my_uid).strip() if my_uid not in (None, "", 0, "0") else ""
        active_statuses = (0, 1, 2, 3, 4, 7)

        candidates: List[Dict[str, Any]] = []
        replaced_org_ids: Set[str] = set()

        for q in queues or ():
            if not isinstance(q, dict):
                continue
            if not is_own_march_queue(q, my_uid_s):
                continue

            # استثناء المسيرات غير الحاجزة للخانة طبقاً لـ SoraDEnoughTroops (gameFunctions_dec.lua:1764-1795)
            try:
                ml_type = int(q.get("moveLineType") or 0)
                mx_type = int(q.get("matrixType") or 0)
                q_type = q.get("queueType") if q.get("queueType") is not None else q.get("type")
                q_status = int(q.get("status")) if q.get("status") is not None else -1
                if mx_type == 14 or ml_type in (19, 20) or (q_type is not None and int(q_type) == 48):
                    continue
                if q_status == 1 and mx_type in (12, 13):
                    continue
            except (TypeError, ValueError):
                pass

            raw_status = q.get("status")
            if raw_status is None:
                continue
            try:
                status = int(raw_status)
            except (TypeError, ValueError):
                continue
            if status not in active_statuses:
                continue

            qid = str(q.get("id") or q.get("queueId") or "").strip()
            raw_org = q.get("orgQueueId") or q.get("orgId")
            org_id = str(raw_org).strip() if raw_org not in (None, "", 0, "0") else ""
            if org_id and org_id != qid:
                replaced_org_ids.add(org_id)

            candidates.append(q)

        result: List[Dict[str, Any]] = []
        seen_ids: Set[str] = set()
        for q in candidates:
            qid = str(q.get("id") or q.get("queueId") or "").strip()
            if qid:
                if qid in replaced_org_ids or qid in seen_ids:
                    continue
                seen_ids.add(qid)
            result.append(q)

        return result

    @classmethod
    def extract_live_march_queues(cls, conn: Any, my_uid: Any = None) -> List[Dict[str, Any]]:
        """استخراج قائمة مسيرات القلعة النشطة والمفلترة لحظياً من الذاكرة الحية دون أي استعلام شبكي."""
        if conn is None:
            return []
        resolved_uid = my_uid
        if resolved_uid in (None, "", 0, "0"):
            resolved_uid = getattr(conn, "uid", None)
        if resolved_uid in (None, "", 0, "0"):
            mem_engine = getattr(conn, "memory_engine", None)
            if mem_engine is not None:
                resolved_uid = getattr(mem_engine, "owner_uid", None)
        raw_queues = cls._read_live_local_queues(conn)
        return cls._filter_own_active_queues(raw_queues, resolved_uid)

    @staticmethod
    def extract_queue_hero_ids(queue_item: Any, my_uid: Any = None) -> Set[int]:
        """
        استخراج معرّفات الأبطال المشاركين في المسيرة من كافة الحقول المحتملة:
        - heros المباشر
        - data.heros
        - from.heros (سواء كانت قائمة أو قاموساً مفهرساً بـ uid كما في kingdomQueueObjCell_dec.lua:289)
        """
        heroes_out: Set[int] = set()
        if not isinstance(queue_item, dict):
            return heroes_out

        my_uid_s = str(my_uid).strip() if my_uid not in (None, "", 0, "0") else ""

        def _collect(container: Any) -> None:
            if container is None:
                return
            if isinstance(container, int) and not isinstance(container, bool):
                if container > 0:
                    heroes_out.add(container)
            elif isinstance(container, str):
                s = container.strip()
                if s.isdigit() and int(s) > 0:
                    heroes_out.add(int(s))
            elif isinstance(container, (list, tuple, set)):
                for elem in container:
                    _collect(elem)
            elif isinstance(container, dict):
                # إذا كان القاموس يمثل كائن بطل مفرد (له id أو heroId)
                raw_hid = container.get("id") if container.get("id") is not None else container.get("heroId")
                if raw_hid is not None and not isinstance(raw_hid, (dict, list)):
                    _collect(raw_hid)
                    return
                # قاموس مفهرس بمعرّفات اللاعبين مثل from.heros = {"10939063": [{"id": 5501001}]}
                if my_uid_s and my_uid_s in container:
                    _collect(container[my_uid_s])
                    return
                for k, v in container.items():
                    k_str = str(k).strip()
                    if my_uid_s and k_str.isdigit() and k_str != my_uid_s:
                        continue
                    _collect(v)

        _collect(queue_item.get("heros"))
        data_obj = queue_item.get("data")
        if isinstance(data_obj, dict):
            _collect(data_obj.get("heros"))
        from_obj = queue_item.get("from")
        if isinstance(from_obj, dict):
            _collect(from_obj.get("heros"))

        return heroes_out

    @staticmethod
    def extract_queue_pet_ids(queue_item: Any, my_uid: Any = None) -> Set[int]:
        """
        استخراج معرّفات الحيوانات الأليفة في المسيرة طبقاً لـ kingdomQueueObjCell:getPetId (خط 299):
        - pets المباشر
        - data.pets
        - from.pets[my_uid]
        """
        pets_out: Set[int] = set()
        if not isinstance(queue_item, dict):
            return pets_out

        my_uid_s = str(my_uid).strip() if my_uid not in (None, "", 0, "0") else ""

        def _collect(container: Any) -> None:
            if container is None:
                return
            if isinstance(container, int) and not isinstance(container, bool):
                if container > 0:
                    pets_out.add(container)
            elif isinstance(container, str):
                s = container.strip()
                if s.isdigit() and int(s) > 0:
                    pets_out.add(int(s))
            elif isinstance(container, (list, tuple, set)):
                for elem in container:
                    _collect(elem)
            elif isinstance(container, dict):
                raw_pid = container.get("id") if container.get("id") is not None else container.get("petId")
                if raw_pid is not None and not isinstance(raw_pid, (dict, list)):
                    _collect(raw_pid)
                    return
                if my_uid_s and my_uid_s in container:
                    _collect(container[my_uid_s])
                    return
                for k, v in container.items():
                    k_str = str(k).strip()
                    if my_uid_s and k_str.isdigit() and k_str != my_uid_s:
                        continue
                    _collect(v)

        _collect(queue_item.get("pets"))
        data_obj = queue_item.get("data")
        if isinstance(data_obj, dict):
            _collect(data_obj.get("pets"))
        from_obj = queue_item.get("from")
        if isinstance(from_obj, dict):
            _collect(from_obj.get("pets"))

        return pets_out

    async def _ensure_local_queues_synced(
        self,
        force_sync: bool = False,
        allow_network: bool = True,
        timeout: float = 6.0,
    ) -> List[Any]:
        """
        بوابة المزامنة الموحدة لطوابير المسيرات (1007/1000):
        - إذا كانت الذاكرة مزامَنة مسبقاً (local_queues_synced=True) ولم تُطلب force_sync، تعيد القوائم فوراً (0 طلب شبكي).
        - عند أول تهيئة (أو force_sync)، ترسل 1007/1000 مرة واحدة محمية بقفل لمنع التوازي.
        - تنتظر حتى 0.4 ثانية لوصول بث NOTIFY_LOCAL_QUEUE_SYNC (202)؛ وإذا اكتملت النافذة مع err=='0'
          دون وصول إشعار (أي القلعة لديها 0 مسيرات نشطة)، تختم local_queues_synced=True لمنع تكرار الطلب مستقبلاً.
        """
        conn = getattr(self, "conn", None)
        if conn is None:
            return []

        queues = self._read_live_local_queues(conn)
        mem_engine = getattr(conn, "memory_engine", None)
        is_synced = bool(getattr(mem_engine, "local_queues_synced", False))

        need_sync = force_sync or not is_synced
        if not (need_sync and allow_network and getattr(conn, "is_connected", False) and hasattr(conn, "query")):
            return queues

        # قفل خاص بالاتصال والحلقة الحالية لمنع إرسال 1007/1000 مرتين بالتوازي
        sync_lock: Optional[asyncio.Lock] = None
        try:
            cur_loop = asyncio.get_running_loop()
            lock_pair = getattr(conn, "_qsync_lock_pair", None)
            if not (isinstance(lock_pair, tuple) and len(lock_pair) == 2 and lock_pair[0] is cur_loop):
                lock_pair = (cur_loop, asyncio.Lock())
                setattr(conn, "_qsync_lock_pair", lock_pair)
            sync_lock = lock_pair[1]
        except Exception:
            sync_lock = None

        async def _do_sync() -> List[Any]:
            cur_queues = self._read_live_local_queues(conn)
            cur_synced = bool(getattr(mem_engine, "local_queues_synced", False))
            if not force_sync and cur_synced:
                return cur_queues

            sync_reason = "force_sync=True (طلب مزامنة إجباري)" if force_sync else "local_queues غير مزامنة بعد (تهيئة أولى)"
            self.log.info(f"🔄 [QUEUE_SYNC] استعلام مزامنة طوابير الفيالق 1007/1000 من السيرفر | السبب: {sync_reason}")

            # تسجيل مستمع مؤقت لالتقاط إشعار NOTIFY_LOCAL_QUEUE_SYNC (202) الخاص بهذا الاستعلام حصراً
            # (GateClient._dispatch يحدّث LiveMemoryEngine و local_queues قبل استدعاء المستمعين)
            sync_202_event = asyncio.Event()
            has_listener_api = (
                hasattr(conn, "add_packet_listener")
                and hasattr(conn, "remove_packet_listener")
                and callable(conn.add_packet_listener)
                and callable(conn.remove_packet_listener)
            )
            mutating_msg_types = {"1", "2", "3", "4", "5", "ADD", "REMOVE", "UPDATE", "ADD_ALL", "REMOVE_ALL"}

            def _on_queue_sync_pkt(cmd: Any, sub: Any, content: Any) -> None:
                if not isinstance(content, dict):
                    return
                nid = content.get("notifyID")
                ndata = content.get("notifyData")
                if nid is None and isinstance(content.get("data"), dict):
                    nid = content["data"].get("notifyID")
                    ndata = content["data"].get("notifyData")
                if str(nid or "").strip().upper() not in ("202", "LOCAL_QUEUE_SYNC", "NOTIFY_LOCAL_QUEUE_SYNC"):
                    return

                # تمييز إشعارات مزامنة الطوابير الفعلية عن إشعارات ACK (msgType=11/21)
                if isinstance(ndata, list):
                    entries = [m for m in ndata if isinstance(m, dict)]
                elif isinstance(ndata, dict):
                    if "msgType" in ndata:
                        entries = [ndata]
                    else:
                        entries = [v for v in ndata.values() if isinstance(v, dict) and "msgType" in v]
                else:
                    entries = []

                if not entries or any(str(e.get("msgType", "")).strip().upper() in mutating_msg_types for e in entries):
                    sync_202_event.set()

            before_len = len(cur_queues)
            if has_listener_api:
                try:
                    conn.add_packet_listener(_on_queue_sync_pkt)
                except Exception:
                    has_listener_api = False

            resp = None
            try:
                try:
                    resp = await conn.query("1007", "1000", {}, timeout=timeout)
                except Exception:
                    resp = None

                if has_listener_api:
                    # انتظار لحظي لوصول إشعار 202 الجديد (يستيقظ فوراً خلال مللي ثانية عند وصوله، وبحد أقصى 1.5ث)
                    if resp is not None and not sync_202_event.is_set():
                        try:
                            await asyncio.wait_for(sync_202_event.wait(), timeout=1.5)
                        except asyncio.TimeoutError:
                            pass
                    cur_queues = self._read_live_local_queues(conn)
                else:
                    # بديل احتياطي لبيئات الاختبار التي لا تدعم add_packet_listener
                    for _ in range(8):
                        cur_queues = self._read_live_local_queues(conn)
                        if force_sync:
                            if cur_queues and (len(cur_queues) != before_len or before_len == 0):
                                break
                        elif cur_queues or bool(getattr(mem_engine, "local_queues_synced", False)):
                            break
                        await asyncio.sleep(0.05)
            finally:
                if has_listener_api:
                    try:
                        conn.remove_packet_listener(_on_queue_sync_pkt)
                    except Exception:
                        pass

            if not cur_queues and isinstance(resp, dict) and isinstance(resp.get("data"), list):
                cur_queues = list(resp["data"])

            # إذا نجح الاستعلام (err == '0') وانتهت نافذة الانتظار دون إشعار 202، فالقلعة مؤكدة بـ 0 مسيرات
            if isinstance(resp, dict) and str(resp.get("err", "")) == "0" and mem_engine is not None:
                if not getattr(mem_engine, "local_queues_synced", False):
                    mem_engine.local_queues_synced = True
                    if isinstance(getattr(mem_engine, "init_data", None), dict) and "local_queues" not in mem_engine.init_data:
                        mem_engine.init_data["local_queues"] = []

            return cur_queues

        if sync_lock is not None:
            async with sync_lock:
                return await _do_sync()
        return await _do_sync()

    async def get_live_busy_hero_ids(self, force_sync: bool = False) -> Set[int]:
        """
        استخراج كافة معرّفات الأبطال المشغولين حالياً للقلعة من الذاكرة الحية:
        1. أبطال المسيرات النشطة بالخارج (بما في ذلك from.heros ومسيرات العودة والحشد).
        2. أبطال القلعة ذوي الحالة غير المتاحة في heroCtrl (status.state != 0).
        """
        queues = await self._ensure_local_queues_synced(force_sync=force_sync)
        my_uid = str(getattr(self, "uid", "") or "").strip()
        own_queues = self._filter_own_active_queues(queues, my_uid)

        busy: Set[int] = set()
        for q in own_queues:
            busy.update(self.extract_queue_hero_ids(q, my_uid))

        conn = getattr(self, "conn", None)
        init_data = getattr(conn, "init_data", None) if conn is not None else None
        hctrl = init_data.get("heroCtrl") if isinstance(init_data, dict) else None
        hero_list = hctrl if isinstance(hctrl, list) else (
            hctrl.get("heroes", []) if isinstance(hctrl, dict) else []
        )
        for h in hero_list:
            if isinstance(h, dict):
                hid = h.get("id")
                st_obj = h.get("status")
                state = st_obj.get("state", 0) if isinstance(st_obj, dict) else 0
                # فقط حالة 1 (battle) تعني أن البطل مشغول بمسيرة؛ حالة 2 (garrison على السور) وحالة 0 (idle) متاحتان
                if hid is not None and str(hid).isdigit() and str(state) == "1":
                    busy.add(int(hid))

        return busy

    async def get_live_busy_pet_ids(self, force_sync: bool = False) -> Set[int]:
        """استخراج معرّفات الحيوانات الأليفة المرسلة في المسيرات النشطة حالياً من الذاكرة الحية."""
        queues = await self._ensure_local_queues_synced(force_sync=force_sync)
        my_uid = str(getattr(self, "uid", "") or "").strip()
        own_queues = self._filter_own_active_queues(queues, my_uid)

        busy_pets: Set[int] = set()
        for q in own_queues:
            busy_pets.update(self.extract_queue_pet_ids(q, my_uid))
        return busy_pets

    async def wait_for_march_sync_after_dispatch(self, prev_count: int, timeout: float = 0.4) -> int:
        """
        انتظار خفيف بدون أي طلب شبكي عقب نجاح إرسال مسيرة (1007/2) حتى يصل إشعار ADD (202)
        إلى الذاكرة الحية، لمنع سباق القراءة الفورية قبل استلام دفعة السوكيت.
        """
        conn = getattr(self, "conn", None)
        if conn is None:
            return prev_count
        my_uid = str(getattr(self, "uid", "") or "").strip()
        steps = max(1, int(timeout / 0.05))
        cur_count = len(self.extract_live_march_queues(conn, my_uid))
        for _ in range(steps):
            if cur_count > prev_count:
                return cur_count
            await asyncio.sleep(0.05)
            cur_count = len(self.extract_live_march_queues(conn, my_uid))
        return cur_count

    async def get_active_march_targets(
        self,
        force_sync: bool = False,
        allow_network: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        قراءة الأهداف التي تسير إليها أو تتعامل معها فيالق الحساب من الذاكرة الحية،
        مع إرسال استعلام مزامنة (1007/1000) لمرة واحدة فقط إذا لم تُزامن الذاكرة بعد.
        """
        queues = await self._ensure_local_queues_synced(
            force_sync=force_sync,
            allow_network=allow_network,
            timeout=3.0,
        )
        if not queues:
            return []

        my_uid = str(getattr(self, "uid", "") or "").strip()
        own_queues = self._filter_own_active_queues(queues, my_uid)
        targets_by_id: Dict[str, float] = {}

        for q in own_queues:
            status = int(q.get("status"))
            loc_order = (q.get("from"), q.get("to")) if status == 3 else (q.get("to"), q.get("from"))
            tid = ""
            for loc in loc_order:
                if not isinstance(loc, dict) or loc.get("mapType") == 4:
                    continue
                raw_id = str(loc.get("id") or "").strip()
                if not raw_id or (my_uid and raw_id.endswith(f"-{my_uid}")):
                    continue
                tid = raw_id
                break
            if not tid:
                continue

            raw_ts = q.get("createTime") or q.get("startTime") or q.get("statusStartTime")
            try:
                ts = float(raw_ts) if raw_ts else time.time()
            except (TypeError, ValueError):
                ts = time.time()
            if ts <= 0:
                ts = time.time()

            prev_ts = targets_by_id.get(tid)
            if prev_ts is None or ts > prev_ts:
                targets_by_id[tid] = ts

        return [
            {"id": tid, "ts": ts}
            for tid, ts in sorted(targets_by_id.items(), key=lambda item: item[1])
        ]

    # ════════════════════════════════════════════════════════════════
    #  الدوال التأسيسية للذاكرة الحية و VIP والشبكة وتأمين الموارد
    # ════════════════════════════════════════════════════════════════

    @staticmethod
    def _safe_int(v: Any, default: int = 0) -> int:
        """تحويل آمن إلى عدد صحيح مع معالجة النصوص والقيم غير الصالحة دون استثناءات."""
        if v is None or isinstance(v, bool):
            return default
        try:
            if isinstance(v, str):
                s = v.strip()
                return int(float(s)) if s else default
            return int(v)
        except (ValueError, TypeError, OverflowError):
            return default

    @staticmethod
    def _safe_float(v: Any, default: float = 0.0) -> float:
        """تحويل آمن إلى عدد عشري مع معالجة النصوص والقيم غير الصالحة دون استثناءات."""
        if v is None or isinstance(v, bool):
            return default
        try:
            if isinstance(v, str):
                s = v.strip()
                return float(s) if s else default
            return float(v)
        except (ValueError, TypeError, OverflowError):
            return default

    @staticmethod
    def _is_resp_ok(resp: Any) -> bool:
        """التحقق الموحّد من نجاح استجابة السيرفر (err == '0')."""
        return isinstance(resp, dict) and str(resp.get("err", "-1")) == "0"

    @property
    def init_data(self) -> Dict[str, Any]:
        """الوصول الآمن إلى قاموس الذاكرة الحية init_data (0-Network)."""
        if self.conn and hasattr(self.conn, "init_data") and isinstance(self.conn.init_data, dict):
            return self.conn.init_data
        return {}

    def get_ctrl(self, name: str) -> Any:
        """
        جلب بيانات متحكم معين بأمان من الذاكرة الحية بدون استثناءات (0-Network).
        يدعم القواميس والمصفوفات ويعيد {} إذا لم يتوفر المتحكم.
        """
        if not self.conn:
            return {}
        if hasattr(self.conn, "get_ctrl") and callable(self.conn.get_ctrl):
            c = self.conn.get_ctrl(name)
            if isinstance(c, (dict, list)):
                return c
        val = self.init_data.get(name)
        if isinstance(val, (dict, list)):
            return val
        return {}

    @property
    def castle_level(self) -> int:
        """مستوى القلعة الحالي من الذاكرة الحية (0-Network)."""
        city = self.get_ctrl("cityCtrl")
        if isinstance(city, dict):
            c_lv = self._safe_int(city.get("level"), 0)
            if c_lv > 0:
                return c_lv
        return self.get_castle_level()

    @property
    def resources(self) -> Dict[str, Any]:
        """قاموس أرصدة الموارد الحالية بالقلعة من cityCtrl (0-Network)."""
        city = self.get_ctrl("cityCtrl")
        if isinstance(city, dict):
            res = city.get("reslist")
            if isinstance(res, dict) and res:
                return res
            res_alt = city.get("resList")
            if isinstance(res_alt, dict):
                return res_alt
            if isinstance(res, dict):
                return res
        return {}

    def get_backpack_item_count(self, item_id: int | str) -> int:
        """
        قراءة رصيد عنصر محدد من الحقيبة في الذاكرة الحية (0-Network).
        يدعم جميع صيغ backpackCtrl: dict-of-dicts، dict-of-ints، أو list-of-dicts.
        """
        bag = self.get_ctrl("backpackCtrl")
        s_id = str(item_id).strip()
        if not s_id:
            return 0
        if isinstance(bag, dict):
            entry = bag.get(s_id)
            if entry is None and s_id.isdigit():
                entry = bag.get(int(s_id))
            if isinstance(entry, dict):
                return max(0, self._safe_int(entry.get("count"), 0))
            return max(0, self._safe_int(entry, 0))
        if isinstance(bag, list):
            for entry in bag:
                if isinstance(entry, dict) and str(entry.get("id", entry.get("itemID", ""))).strip() == s_id:
                    return max(0, self._safe_int(entry.get("count"), 0))
        return 0

    @property
    def vip_level(self) -> int:
        """
        مستوى الـ VIP الفعلي للحساب من الذاكرة الحية (0-Network):
        يقرأ من vipCtrl.vipLv أولاً (المرجع الرسمي في العثمانية vipCtrl_dec.lua)
        ثم يسقط إلى lordInfoCtrl.vip احتياطياً.
        """
        vip_ctrl = self.get_ctrl("vipCtrl")
        if isinstance(vip_ctrl, dict):
            lv = self._safe_int(vip_ctrl.get("vipLv", vip_ctrl.get("level", 0)), 0)
            if lv > 0:
                return lv
        lord = self.get_ctrl("lordInfoCtrl")
        if isinstance(lord, dict):
            vip_obj = lord.get("vip")
            if isinstance(vip_obj, dict):
                return self._safe_int(vip_obj.get("level", vip_obj.get("vipLv", 0)), 0)
            if isinstance(vip_obj, (list, tuple)) and len(vip_obj) >= 1:
                return self._safe_int(vip_obj[0], 0)
        return 0

    @property
    def vip_end_time(self) -> float:
        """
        وقت انتهاء VIP (Unix timestamp بالثواني) إن وُجد مؤقت صريح في الذاكرة الحية (0-Network):
        يفحص vipCtrl.vipEndTime ثم طابور 1219 (vip_time) في queueCtrl ثم lordInfoCtrl.vip.vipEndTime.
        يعيد 0.0 إذا كان الحساب يعمل بنظام VIP V2 الدائم (بدون مؤقت انتهاء).
        """
        end_times: List[float] = []

        # 1. vipCtrl
        vip_ctrl = self.get_ctrl("vipCtrl")
        if isinstance(vip_ctrl, dict):
            v = self._safe_float(vip_ctrl.get("vipEndTime", vip_ctrl.get("endTime")), 0.0)
            if v > 1e11:
                v /= 1000.0
            if v > 0:
                end_times.append(v)

        # 2. queueCtrl (طابور 1219 - gQueueTypeDef.vip_time)
        queue_ctrl = self.get_ctrl("queueCtrl")
        raw_queues: List[Dict[str, Any]] = []
        if isinstance(queue_ctrl, dict):
            for qk, qv in queue_ctrl.items():
                if isinstance(qv, dict):
                    q_item = dict(qv)
                    q_item.setdefault("qtype", qk)
                    raw_queues.append(q_item)
                elif isinstance(qv, list) and qk in ("queues", "list"):
                    raw_queues.extend([q for q in qv if isinstance(q, dict)])
        elif isinstance(queue_ctrl, list):
            raw_queues.extend([q for q in queue_ctrl if isinstance(q, dict)])

        for q in raw_queues:
            qtype = str(q.get("qtype") or q.get("queueType") or q.get("type") or "")
            if qtype == "1219":
                st = self._safe_float(q.get("starttime") or q.get("beginTime"), 0.0)
                tot = self._safe_float(q.get("totaltime") or q.get("time"), 0.0)
                q_data = q.get("data") if isinstance(q.get("data"), dict) else {}
                explicit_end = self._safe_float(q.get("finishTime") or q.get("endTime") or q_data.get("endtime"), 0.0)
                raw_ot = self._safe_float(q.get("ottime"), 0.0)
                if explicit_end > 1e11:
                    explicit_end /= 1000.0
                if st > 1e11:
                    st /= 1000.0
                if explicit_end > 1e9:
                    end_ts = explicit_end
                elif st > 0 and tot > 0:
                    end_ts = st + tot
                elif raw_ot > 1e9:
                    end_ts = raw_ot / 1000.0 if raw_ot > 1e11 else raw_ot
                else:
                    end_ts = 0.0
                if end_ts > 0:
                    end_times.append(end_ts)

        # 3. lordInfoCtrl.vip
        lord = self.get_ctrl("lordInfoCtrl")
        if isinstance(lord, dict):
            vip_obj = lord.get("vip")
            if isinstance(vip_obj, dict):
                v = self._safe_float(vip_obj.get("vipEndTime"), 0.0)
                if v > 1e11:
                    v /= 1000.0
                if v > 0:
                    end_times.append(v)
            elif isinstance(vip_obj, (list, tuple)) and len(vip_obj) >= 2:
                if isinstance(vip_obj[1], (int, float)) and not isinstance(vip_obj[1], bool):
                    v = self._safe_float(vip_obj[1], 0.0)
                    if v > 1e11:
                        v /= 1000.0
                    if v > 0:
                        end_times.append(v)

        return max(end_times) if end_times else 0.0

    @property
    def is_vip_active(self) -> bool:
        """
        التحقق الدقيق من سريان مفعول VIP وفق سورس العثمانية (vipCtrl_dec.lua:241):
        - إذا كان vip_level <= 0 -> False.
        - إذا وُجد مؤقت انتهاء صريح (vip_end_time > 0) -> يتحقق أن vip_end_time > time.time().
        - في نظام VIP V2 الرسمي بالعثمانية (vipCtrl.vipLv > 0 بلا مؤقت انتهاء) -> True دائماً.
        """
        if self.vip_level <= 0:
            return False
        end_ts = self.vip_end_time
        if end_ts > 0:
            return end_ts > time.time()
        return True

    @property
    def vip_remaining_seconds(self) -> int:
        """الثواني المتبقية لانتهاء VIP إن كان بمؤقت، أو 0 لغير النشط أو VIP V2 الدائم."""
        if not self.is_vip_active:
            return 0
        end_ts = self.vip_end_time
        if end_ts <= 0:
            return 0
        return max(0, int(end_ts - time.time()))

    def get_vip_info(self) -> Dict[str, Any]:
        """استخراج معلومات VIP الكاملة من الذاكرة الحية (0-Network)."""
        return {
            "level": self.vip_level,
            "is_active": self.is_vip_active,
            "end_time": self.vip_end_time,
            "remaining_seconds": self.vip_remaining_seconds,
        }

    async def safe_query(
        self,
        cmd: str,
        subcmd: str,
        data: Optional[Dict[str, Any]] = None,
        min_delay: float = 0.3,
        max_delay: float = 0.7,
        timeout: float = 12.0,
    ) -> Optional[Dict[str, Any]]:
        """
        إرسال استعلام للبوابة مع تأخير بشري عشوائي (Human Jitter) وقاطع اتصال (Circuit Breaker)
        لحماية الحساب ومنع إرسال طلبات على اتصال مقطوع.
        """
        if not self.conn or not getattr(self.conn, "is_connected", False):
            self.log.warning("⚡ [قاطع الاتصال] تم اعتراض الاستعلام: الاتصال مقطوع بالبوابة (Connection lost)!")
            raise ConnectionCircuitBreakerError("الاتصال مقطوع بالبوابة (Connection lost)")

        if min_delay > 0:
            hi = max(min_delay, max_delay)
            await asyncio.sleep(random.uniform(min_delay, hi))

        try:
            res = await self.conn.query(str(cmd), str(subcmd), data or {}, timeout=timeout)
            if not getattr(self.conn, "is_connected", False):
                self.log.warning(f"⚡ [قاطع الاتصال] انقطع الاتصال أثناء الاستعلام ({cmd}/{subcmd}).")
                raise ConnectionCircuitBreakerError(f"انقطع الاتصال بالخادم أثناء الاستعلام ({cmd}/{subcmd})")
            return res
        except ConnectionCircuitBreakerError:
            raise
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, ConnectionError) as e:
            self.log.warning(f"⚡ [قاطع الاتصال] انقطاع شبكي ({type(e).__name__}) أثناء ({cmd}/{subcmd}): {e}")
            raise ConnectionCircuitBreakerError(f"انقطاع شبكي أثناء الاستعلام: {e}") from e
        except (asyncio.TimeoutError, TimeoutError) as e:
            if not self.conn or not getattr(self.conn, "is_connected", False):
                raise ConnectionCircuitBreakerError(f"انتهت المهلة والاتصال مقطوع أثناء ({cmd}/{subcmd})") from e
            self.log.warning(f"⏰ انتهت مهلة الاستعلام ({cmd}/{subcmd}): {e}")
            return None
        except Exception as e:
            self.log.warning(f"❌ خطأ أثناء إرسال الاستعلام ({cmd}/{subcmd}): {e}")
            return None

    async def ensure_resources(
        self,
        requirements: Dict[str | int, int],
        multiplier: int = 1,
        force_open: bool = False,
        check_balance: bool = False,
        buffer_pct: float = 0.30,
        min_delay: float = 1.2,
        max_delay: float = 2.4,
    ) -> Dict[str, Any]:
        """
        محرك تأمين الموارد المركزي من الذاكرة الحية (Zero-Query Pre-flight):
          - عند check_balance=True: يحسب العجز الأساسي = max(0, المطلوب * multiplier - الرصيد الحالي)
            ويتوقف بصفر طلبات إن كان الرصيد كافياً (ما لم يُمرر force_open=True).
          - عند check_balance=False (الافتراضي المتوافق مع تمرير missing_res جاهزاً):
            يعتبر المطلوب الأساسي = req_val * multiplier.
          - نسبة الزيادة الاحتياطية (buffer_pct، افتراضياً 0.30 = +30%):
            يستهدف جلب (المطلوب الأساسي × 1.30) إذا توفرت صناديق؛ وتُعد العملية ناجحة
            طالما تم استيفاء المطلوب الأساسي (100%) حتى لو لم تكفِ الصناديق لكامل الزيادة الاختيارية.
          - أمان بشري (Human Jitter): فاصل عشوائي (min_delay..max_delay، افتراضياً 1.2–2.4ث)
            قبل كل طلب فتح صندوق (1004/2).
          - يتحقق من فك قفل المورد ومستوى القلعة المطلوب لكل صندوق (item.lua: castleLevel).
          - الأولوية 1: الصناديق العادية (1002xx..1006xx / 1027xx).
          - الأولوية 2: الصناديق الآمنة (1100xx..1103xx) فقط عند نفاد العادية.
          - الأولوية 3 (آخر مصدر): الصناديق الاختيارية (809601..809605) للعجز الأساسي فقط (بدون الزيادة).
        """
        results: Dict[str, Any] = {}
        all_satisfied = True

        if not isinstance(requirements, dict) or not requirements:
            return {"success": True, "results": {}, "all_satisfied": True, "message": "لا توجد متطلبات موارد محددة."}

        c_lv = self.castle_level
        safe_buffer = max(0.0, self._safe_float(buffer_pct, 0.30))
        req_min_delay = max(0.0, self._safe_float(min_delay, 1.2))
        req_max_delay = max(req_min_delay, self._safe_float(max_delay, 2.4))
        unnotified_used: Dict[int, int] = {}

        def _avail_box_count(box_id: int) -> int:
            live_cnt = self.get_backpack_item_count(box_id)
            return max(0, live_cnt - unnotified_used.get(box_id, 0))

        for raw_key, req_amount in requirements.items():
            req_val = self._safe_int(req_amount, 0)
            if req_val <= 0:
                continue

            k_raw = str(raw_key).strip()
            k_clean = k_raw[2:] if k_raw.startswith("ال") and len(k_raw) > 2 else k_raw
            norm_key = (
                RESOURCE_KEY_MAP.get(raw_key)
                or RESOURCE_KEY_MAP.get(k_raw.lower())
                or RESOURCE_KEY_MAP.get(k_clean.lower())
                or RESOURCE_KEY_MAP.get(k_clean)
            )
            if not norm_key or norm_key not in RESOURCE_CATALOG:
                self.log.warning(f"⚠️ [ensure_resources] نوع المورد غير معروف: {raw_key}")
                all_satisfied = False
                results[str(raw_key)] = {"satisfied": False, "error": f"نوع مورد غير معروف: {raw_key}"}
                continue

            meta = RESOURCE_CATALOG[norm_key]
            res_name = meta["name_ar"]
            res_id = meta["res_id"]

            # 1. التحقق من فك قفل المورد بحسب مستوى القلعة
            unlock_lv = int(meta.get("unlock_level", 1))
            if c_lv < unlock_lv:
                self.log.warning(
                    f"⚠️ [ensure_resources] مورد {res_name} غير مفتوح للقلعة "
                    f"(يتطلب قلعة Lv.{unlock_lv}، الحالي: Lv.{c_lv}) — تم التخطي."
                )
                all_satisfied = False
                results[norm_key] = {
                    "resource": norm_key,
                    "name": res_name,
                    "res_id": res_id,
                    "satisfied": False,
                    "error": f"المورد غير مفتوح (يتطلب قلعة Lv.{unlock_lv}، الحالي: Lv.{c_lv})",
                }
                break

            res_list = self.resources
            current_balance = self._safe_int(res_list.get(res_id, 0), 0)
            target_total = req_val * max(1, int(multiplier))

            if check_balance and not force_open:
                base_deficit = max(0, target_total - current_balance)
            else:
                base_deficit = target_total

            buffered_target = math.ceil(base_deficit * (1.0 + safe_buffer)) if base_deficit > 0 else 0
            deficit = buffered_target

            res_report: Dict[str, Any] = {
                "resource": norm_key,
                "name": res_name,
                "res_id": res_id,
                "requested": req_val,
                "base_target": base_deficit,
                "buffer_pct": round(safe_buffer * 100, 1),
                "target_to_provide": buffered_target,
                "initial_balance": current_balance,
                "provided": 0,
                "opened": [],
                "base_deficit_remaining": base_deficit,
                "deficit_remaining": deficit,
                "satisfied": base_deficit == 0,
            }

            if base_deficit <= 0:
                res_report["final_balance"] = current_balance
                results[norm_key] = res_report
                continue

            if safe_buffer > 0:
                self.log.info(
                    f"📦 [ensure_resources] تأمين {buffered_target:,} من {res_name} "
                    f"(المطلوب: {base_deficit:,} + زيادة {int(round(safe_buffer * 100))}%) بفتح الصناديق..."
                )
            else:
                self.log.info(f"📦 [ensure_resources] تأمين {base_deficit:,} من {res_name} بفتح الصناديق...")
            total_opened = 0

            async def _use_box(box_id: int, box_val: int, use_count: int, box_kind: str, extra: Optional[Dict[str, Any]] = None) -> bool:
                nonlocal deficit, total_opened
                if use_count <= 0:
                    return False
                before_cnt = self.get_backpack_item_count(box_id)
                payload: Dict[str, Any] = {"itemID": int(box_id), "count": int(use_count)}
                if extra:
                    payload["extra"] = extra
                # backpackCtrl:reqUseItem: useSign = itemSignCtrl:getSign(itemID) من الذاكرة الحية
                signs = self.conn.init_data.get("item_sign") if self.conn and isinstance(getattr(self.conn, "init_data", None), dict) else None
                if isinstance(signs, dict) and signs.get(str(box_id)) is not None:
                    payload["useSign"] = signs.get(str(box_id))
                resp = await self.safe_query(
                    "1004",
                    "2",
                    payload,
                    min_delay=req_min_delay,
                    max_delay=req_max_delay,
                )
                if isinstance(resp, dict) and isinstance(resp.get("data"), dict):
                    new_sign = resp["data"].get("sign")
                    if isinstance(new_sign, (int, float)) and not isinstance(new_sign, bool):
                        if not isinstance(signs, dict):
                            signs = {}
                            self.conn.init_data["item_sign"] = signs
                        signs[str(box_id)] = int(new_sign)
                if not self._is_resp_ok(resp):
                    err = resp.get("err") if isinstance(resp, dict) else "timeout"
                    self.log.warning(f"⚠️ [ensure_resources] رفض فتح صندوق {box_id} ({box_kind}) — كود {err}")
                    return False
                if self._is_resp_ok(resp):
                    after_cnt = self.get_backpack_item_count(box_id)
                    if after_cnt == before_cnt:
                        unnotified_used[box_id] = unnotified_used.get(box_id, 0) + use_count
                    gained = use_count * box_val
                    total_opened += gained
                    deficit = max(0, deficit - gained)
                    res_report["opened"].append({"itemID": box_id, "count": use_count, "gained": gained, "kind": box_kind})
                    self.log.info(
                        f"✅ [ensure_resources] استهلاك {use_count}x صندوق {res_name} ({box_kind}) "
                        f"[ID: {box_id} | +{gained:,}] | متبقي للهدف: {deficit:,}"
                    )
                    return True
                return False

            async def _consume_tier(boxes: List[Tuple[int, int, int]], is_safe: bool) -> None:
                nonlocal deficit
                if deficit <= 0 or not boxes:
                    return
                box_kind = "آمنة" if is_safe else "عادية"
                eligible = [(bid, val) for bid, val, min_clv in boxes if c_lv >= min_clv]
                if not eligible:
                    return

                # تمريرة 1: Floor Greedy من الأكبر للأصغر (صفر هدر)
                for box_id, box_val in eligible:
                    if deficit <= 0:
                        break
                    avail = _avail_box_count(box_id)
                    if avail <= 0:
                        continue
                    needed = deficit // box_val
                    if needed <= 0:
                        continue
                    await _use_box(box_id, box_val, min(avail, needed), box_kind)

                # تمريرة 2: تغطية الذيل بأصغر صندوق متوفر >= deficit لتقليل الهدر لأدنى حد
                if deficit > 0:
                    for box_id, box_val in reversed(eligible):
                        if deficit <= 0:
                            break
                        avail = _avail_box_count(box_id)
                        if avail > 0 and box_val >= deficit:
                            if await _use_box(box_id, box_val, 1, box_kind):
                                break

                # تمريرة 3: إذا لم يوجد صندوق مفرد >= deficit، استهلاك المتوفر من الأكبر للأصغر
                if deficit > 0:
                    for box_id, box_val in eligible:
                        if deficit <= 0:
                            break
                        avail = _avail_box_count(box_id)
                        if avail <= 0:
                            continue
                        needed = math.ceil(deficit / box_val)
                        await _use_box(box_id, box_val, min(avail, needed), box_kind)

            # الأولوية 1: صناديق الموارد العادية
            await _consume_tier(meta["normal_boxes"], is_safe=False)

            # الأولوية 2: الصناديق الآمنة فقط إذا بقي عجز بعد نفاد العادية
            if deficit > 0 and meta["safe_boxes"]:
                self.log.info(f"🛡️ [ensure_resources] الاستعانة بالصناديق الآمنة لتغطية المتبقي ({deficit:,}) من {res_name}...")
                await _consume_tier(meta["safe_boxes"], is_safe=True)

            # الأولوية 3 (آخر مصدر): الصناديق الاختيارية — تغطي العجز الأساسي فقط (بدون الزيادة الاحتياطية)
            opt_boxes = meta.get("optional_boxes") or []
            opt_group = meta.get("optional_group")
            if opt_boxes and opt_group and base_deficit - total_opened > 0:
                self.log.info(
                    f"🎁 [ensure_resources] الاستعانة بالصناديق الاختيارية (آخر مصدر) لتغطية "
                    f"{base_deficit - total_opened:,} من {res_name}..."
                )
                opt_eligible = [(bid, val) for bid, val, min_clv in opt_boxes if c_lv >= min_clv]
                opt_failed = False

                async def _open_optional(box_id: int, box_val: int, n: int) -> bool:
                    left = n
                    while left > 0:
                        chunk = min(left, OPTIONAL_BOX_USE_CAP.get(box_id, 9999))
                        ok = await _use_box(
                            box_id, box_val, chunk, "اختيارية",
                            extra={"group": int(opt_group)},
                        )
                        if not ok:
                            return False
                        left -= chunk
                    return True

                def _opt_target() -> int:
                    return max(0, base_deficit - total_opened)

                # تمريرة 1: Floor Greedy من الأكبر للأصغر
                for box_id, box_val in opt_eligible:
                    if opt_failed or _opt_target() <= 0:
                        break
                    avail = _avail_box_count(box_id)
                    needed = _opt_target() // box_val
                    if avail > 0 and needed > 0:
                        if not await _open_optional(box_id, box_val, min(avail, needed)):
                            opt_failed = True

                # تمريرة 2: أصغر صندوق متوفر يغطي الذيل
                if not opt_failed and _opt_target() > 0:
                    for box_id, box_val in reversed(opt_eligible):
                        if _avail_box_count(box_id) > 0 and box_val >= _opt_target():
                            if not await _open_optional(box_id, box_val, 1):
                                opt_failed = True
                            break

                # تمريرة 3: استهلاك المتوفر من الأكبر للأصغر
                if not opt_failed and _opt_target() > 0:
                    for box_id, box_val in opt_eligible:
                        if opt_failed or _opt_target() <= 0:
                            break
                        avail = _avail_box_count(box_id)
                        if avail <= 0:
                            continue
                        needed = math.ceil(_opt_target() / box_val)
                        if not await _open_optional(box_id, box_val, min(avail, needed)):
                            opt_failed = True

                if opt_failed:
                    self.log.warning(
                        f"⚠️ [ensure_resources] رفض السيرفر فتح صندوق اختياري لـ {res_name} — تم إيقاف هذا المصدر."
                    )

            live_res = self.resources
            live_bal = self._safe_int(live_res.get(res_id, current_balance + total_opened), current_balance + total_opened)
            base_remaining = max(0, base_deficit - total_opened)
            is_satisfied = (base_remaining == 0)

            res_report["provided"] = total_opened
            res_report["final_balance"] = live_bal
            res_report["base_deficit_remaining"] = base_remaining
            res_report["deficit_remaining"] = deficit
            res_report["satisfied"] = is_satisfied
            results[norm_key] = res_report

            if not is_satisfied:
                all_satisfied = False
                self.log.warning(
                    f"⚠️ [ensure_resources] لم يكتمل المطلوب الأساسي من {res_name} "
                    f"(تم توفير {total_opened:,}/{base_deficit:,} — متبقي: {base_remaining:,}) "
                    f"— التوقف لمنع هدر صناديق الموارد الأخرى."
                )
                break
            elif deficit > 0:
                self.log.info(
                    f"✅ [ensure_resources] تم استيفاء المطلوب الأساسي من {res_name} "
                    f"({total_opened:,}/{base_deficit:,}) واستنفاد المتاح من زيادة الـ +{int(round(safe_buffer * 100))}%."
                )

        return {
            "success": all_satisfied,
            "all_satisfied": all_satisfied,
            "results": results,
        }
