# -*- coding: utf-8 -*-
"""
أداة رحلات وتكليف الأبطال (Hero Voyage & Consign)
CMD: 3148
  - Subcmd 1: اختيار البطل للترحال (Choose Hero) -> {"cId": int}
  - Subcmd 3: إطلاق الترحال (Voyage Travel) -> {"isItem": 0, "isGuide": false, "amount": 1}
  - Subcmd 4: بدء مهمة تكليف (Start Consign) -> {"index": int, "heroIds": [id1, id2, ...]}
  - Subcmd 5: استلام جائزة مهمة مكتملة (Award Consign) -> {"index": int}
  - Subcmd 7: استلام صندوق الهدايا التراكمي (15 مهمة)
 python tasks/hero_consign.py --email burcudemr@gmail.com --execute
الحد اليومي: 5 مهام يومياً
"""

import asyncio
import argparse
import json
import os
import random
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

from core.session_manager import SessionManager
from game_client import GameConnection
from tasks.base_task import BaseTask, TaskResult

# -------------------------------------------------------------
# جداول الشروط وقواعد اللعبة (مستخرجة مباشرة من ملفات اللعبة)
# -------------------------------------------------------------

# شروط المهام الـ 15: condition_id -> (spot, [requireIDs])
TASK_CONDITIONS = {
    1:  (3, [50011, 50017, 50023]),
    2:  (3, [50012, 50018, 50024]),
    3:  (3, [50013, 50019, 50025]),
    4:  (3, [50014, 50020, 50026]),
    5:  (3, [50015, 50021, 50027]),
    6:  (3, [50016, 50022, 50028]),
    7:  (4, [50029, 50035, 50041]),
    8:  (4, [50030, 50036, 50042]),
    9:  (4, [50031, 50037, 50043]),
    10: (4, [50032, 50038, 50044]),
    11: (4, [50033, 50039, 50045]),
    12: (4, [50034, 50040, 50046]),
    13: (5, [50047, 50050]),
    14: (5, [50048, 50051]),
    15: (5, [50049, 50052]),
}

# تفاصيل متطلبات الأبطال: requireID -> (heroNum, min_lv, min_star, min_quality, heroType)
# Quality: 3=أزرق, 4=بنفسجي, 5=ذهبي/برتقالي, 6=أحمر
# Type: 1=حرب, 2=تطوير, 3=مساعد, 0=أي نوع
REQUIREMENTS = {
    50011: (1, 0, 0, 0, 2),
    50012: (2, 0, 0, 0, 2),
    50013: (1, 0, 0, 0, 3),
    50014: (2, 0, 0, 0, 3),
    50015: (1, 0, 0, 0, 1),
    50016: (2, 0, 0, 0, 1),
    50017: (2, 0, 0, 3, 0),
    50018: (2, 0, 0, 3, 0),
    50019: (2, 0, 0, 3, 0),
    50020: (2, 0, 0, 3, 0),
    50021: (2, 0, 0, 3, 0),
    50022: (2, 0, 0, 3, 0),
    50023: (2, 0, 1, 0, 0),
    50024: (2, 0, 1, 0, 0),
    50025: (2, 0, 1, 0, 0),
    50026: (2, 0, 1, 0, 0),
    50027: (2, 0, 1, 0, 0),
    50028: (2, 0, 1, 0, 0),
    50029: (2, 0, 0, 0, 2),
    50030: (2, 0, 0, 0, 2),
    50031: (2, 0, 0, 0, 3),
    50032: (2, 0, 0, 0, 3),
    50033: (2, 0, 0, 0, 1),
    50034: (2, 0, 0, 0, 1),
    50035: (3, 0, 0, 4, 0),
    50036: (4, 0, 0, 4, 0),
    50037: (3, 0, 0, 4, 0),
    50038: (4, 0, 0, 4, 0),
    50039: (3, 0, 0, 4, 0),
    50040: (4, 0, 0, 4, 0),
    50041: (3, 0, 2, 0, 0),
    50042: (3, 0, 2, 0, 0),
    50043: (3, 0, 2, 0, 0),
    50044: (3, 0, 2, 0, 0),
    50045: (3, 0, 2, 0, 0),
    50046: (3, 0, 2, 0, 0),
    50047: (5, 0, 0, 5, 0),
    50048: (2, 0, 0, 6, 0),
    50049: (1, 0, 0, 6, 0),
    50050: (5, 0, 3, 0, 0),
    50051: (5, 0, 3, 0, 0),
    50052: (5, 0, 3, 0, 0),
}

QUALITY_NAMES = {3: "أزرق", 4: "بنفسجي", 5: "برتقالي", 6: "أحمر"}
TYPE_NAMES = {1: "حرب", 2: "تطوير", 3: "مساعد"}


def describe_req(req):
    """وصف مقروء للمتطلب بالعربية"""
    num, min_lv, min_star, min_qual, req_type = req
    parts = [f"{num} أبطال"]
    if min_qual > 0:
        parts.append(f"جودة {QUALITY_NAMES.get(min_qual, str(min_qual))}+")
    if min_star > 0:
        parts.append(f"نجوم {min_star}+")
    if min_lv > 0:
        parts.append(f"مستوى {min_lv}+")
    if req_type > 0:
        parts.append(f"نوع {TYPE_NAMES.get(req_type, str(req_type))}")
    return " | ".join(parts)


# بيانات الأبطال الثابتة (الجودة والنوع) لضمان العمل التام والمستقل على السيرفر دون الاعتماد على ملفات اللوا
STATIC_HEROES_META = {
    5501001: {'quality': 5, 'type': 1}, 5501002: {'quality': 5, 'type': 1}, 5501003: {'quality': 5, 'type': 1},
    5501004: {'quality': 5, 'type': 1}, 5501005: {'quality': 5, 'type': 1}, 5501006: {'quality': 4, 'type': 1},
    5501007: {'quality': 4, 'type': 1}, 5501008: {'quality': 4, 'type': 1}, 5501009: {'quality': 5, 'type': 1},
    5501010: {'quality': 4, 'type': 1}, 5501011: {'quality': 4, 'type': 1}, 5501012: {'quality': 5, 'type': 1},
    5501013: {'quality': 5, 'type': 1}, 5501014: {'quality': 5, 'type': 1}, 5501015: {'quality': 5, 'type': 1},
    5501016: {'quality': 5, 'type': 1}, 5501017: {'quality': 5, 'type': 3}, 5501018: {'quality': 5, 'type': 1},
    5501019: {'quality': 5, 'type': 1}, 5501020: {'quality': 5, 'type': 1}, 5501021: {'quality': 5, 'type': 1},
    5501022: {'quality': 4, 'type': 1}, 5501023: {'quality': 4, 'type': 1}, 5501024: {'quality': 5, 'type': 1},
    5501025: {'quality': 4, 'type': 1}, 5501026: {'quality': 5, 'type': 1}, 5501027: {'quality': 5, 'type': 1},
    5501028: {'quality': 5, 'type': 1}, 5501029: {'quality': 5, 'type': 1}, 5501030: {'quality': 5, 'type': 1},
    5501031: {'quality': 5, 'type': 1}, 5501032: {'quality': 5, 'type': 1}, 5501033: {'quality': 6, 'type': 1},
    5501034: {'quality': 4, 'type': 1}, 5501035: {'quality': 5, 'type': 1}, 5501036: {'quality': 6, 'type': 1},
    5501037: {'quality': 6, 'type': 1}, 5501038: {'quality': 6, 'type': 1}, 5501039: {'quality': 6, 'type': 1},
    5501040: {'quality': 6, 'type': 1}, 5501041: {'quality': 6, 'type': 1}, 5501042: {'quality': 6, 'type': 1},
    5501043: {'quality': 6, 'type': 1},
    5502001: {'quality': 5, 'type': 2}, 5502002: {'quality': 4, 'type': 2}, 5502003: {'quality': 4, 'type': 2},
    5502004: {'quality': 4, 'type': 2}, 5502005: {'quality': 4, 'type': 2}, 5502006: {'quality': 3, 'type': 2},
    5502007: {'quality': 4, 'type': 2}, 5502008: {'quality': 3, 'type': 2}, 5502009: {'quality': 3, 'type': 2},
    5502010: {'quality': 3, 'type': 2}, 5502011: {'quality': 5, 'type': 2}, 5502012: {'quality': 5, 'type': 2},
    5502013: {'quality': 5, 'type': 2},
    5503001: {'quality': 5, 'type': 3}, 5503002: {'quality': 4, 'type': 3}, 5503003: {'quality': 4, 'type': 3},
    5503004: {'quality': 4, 'type': 3}, 5503005: {'quality': 4, 'type': 3}, 5503006: {'quality': 4, 'type': 3},
    5503007: {'quality': 4, 'type': 3}, 5503008: {'quality': 3, 'type': 3}, 5503009: {'quality': 3, 'type': 3},
    5503010: {'quality': 3, 'type': 3}, 5503011: {'quality': 3, 'type': 3}, 5503012: {'quality': 5, 'type': 3},
    5503013: {'quality': 5, 'type': 3}, 5503014: {'quality': 5, 'type': 3}, 5503015: {'quality': 5, 'type': 3},
    5503016: {'quality': 5, 'type': 3}, 5503017: {'quality': 5, 'type': 3}, 5503018: {'quality': 5, 'type': 3},
    5503019: {'quality': 5, 'type': 3}, 5503020: {'quality': 6, 'type': 3}, 5503021: {'quality': 6, 'type': 3},
    5503022: {'quality': 6, 'type': 3}, 5503023: {'quality': 5, 'type': 2}, 5503024: {'quality': 6, 'type': 3},
    5503025: {'quality': 6, 'type': 3}, 5503026: {'quality': 6, 'type': 3}, 5503027: {'quality': 6, 'type': 3},
}


def load_heroes_meta():
    """تحميل بيانات الأبطال الثابتة (الجودة والنوع) مع دعم ملفات اللوا إن وُجدت محلياً"""
    meta = dict(STATIC_HEROES_META)
    path = os.path.join(_ROOT_DIR, 'lua_src', 'src', 'src', 'app', 'localtb', 'config_client', 'heroinfodes.lua')
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
            pattern = re.compile(r'\[(\d+)\]\s*=\s*\{([^}]+)\}')
            for match in pattern.finditer(content):
                hid = int(match.group(1))
                body = match.group(2)
                q_m = re.search(r'heroQuality\s*=\s*(\d+)', body)
                t_m = re.search(r'heroType\s*=\s*(\d+)', body)
                meta[hid] = {
                    'quality': int(q_m.group(1)) if q_m else 0,
                    'type': int(t_m.group(1)) if t_m else 0
                }
        except Exception:
            pass
    return meta


HEROES_META = load_heroes_meta()


def get_task_duration(task_id: int) -> int:
    """حساب مدة المهمة بالثواني بناءً على معرف المهمة بدقة 100%"""
    tid = int(task_id)
    if tid >= 440000:
        return 21600
    elif tid >= 430000:
        return 18000
    return 14400


def get_task_quality(task_id: int) -> int:
    """
    تعيد رتبة فئة المهمة (aTaskCfg.quality) بناءً على معرّفها (taskID):
      quality=4 → مهام 6 ساعات (440001..440042)
      quality=3 → مهام 5 ساعات (430001..430062)
      quality=2 → مهام 4 ساعات (420001..420041)
    المصدر: hero_consign_task.lua — config_server
    """
    tid = int(task_id)
    if tid >= 440000:
        return 4
    elif tid >= 430000:
        return 3
    elif tid >= 420000:
        return 2
    return 1


def get_task_reward_quality(task_id: int) -> int:
    """
    تعيد رتبة لون الجائزة الفعلي المرسوم على شاشة اللاعب (rewardEventItem.lua:149 & 273-278):
      ملاحظة جوهرية من سورس اللعبة:
        - الشعارات (8060xxxx) تتبع gHeroJunqiQuality: 3=أزرق، 4=بنفسجي، 5=برتقالي
        - الصناديق (709005/709006) تتبع itemDesRead.lua:39-42: itemQuality=4 يرسم commom_color_orange.png (برتقالي!)
          و itemQuality=5 يرسم commom_color_yellow.png (ذهبي/برتقالي أعلى!)
      7 → 🟠 صندوق الشعارات الأسطورية الاختياري (709006): 440042، 430062
      6 → 🟠 شعار أسطوري برتقالي مضمون (80605xxx):       440021..440040، 430041..430060
      5 → 🟠 صندوق الشعارات الاختياري البرتقالي (709005): 440041، 430061، 420041
      4 → 🟣 شعار ملحمي بنفسجي (80604xxx):               440001..440020، 430021..430040، 420021..420040
      3 → 🔵 شعار أزرق (80603xxx):                       430001..430020، 420001..420020
      1 → غير معروف (أدنى أولوية احتياطاً)
    """
    tid = int(task_id)
    if tid in (440042, 430062):
        return 7  # 🟠 صندوق أسطوري اختياري (commom_color_yellow.png)
    if (440021 <= tid <= 440040) or (430041 <= tid <= 430060):
        return 6  # 🟠 شعار برتقالي مضمون (commom_color_orange.png)
    if tid in (440041, 430061, 420041):
        return 5  # 🟠 صندوق اختياري بخلفية برتقالية (commom_color_orange.png)
    if (440001 <= tid <= 440020) or (430021 <= tid <= 430040) or (420021 <= tid <= 420040):
        return 4  # 🟣 بنفسجي (commom_color_purple.png)
    if (430001 <= tid <= 430020) or (420001 <= tid <= 420020):
        return 3  # 🔵 أزرق (commom_color_blue.png)
    if tid >= 450000:
        return 8  # 🔴 احتياط لأي فئة حمراء مستقبلية
    return 1


def _is_resp_ok(resp: Any) -> bool:
    """التحقق الآمن من نجاح استجابة السيرفر وتفادي أخطاء ردود القوائم."""
    return isinstance(resp, dict) and str(resp.get('err', '')) in ('0', 'None', '')


def _get_resp_err(resp: Any) -> str:
    """استخراج كود الخطأ بأمان تام دون افتراض أن الرد قاموس دائماً."""
    if isinstance(resp, dict):
        return str(resp.get('err', 'Unknown'))
    return str(resp) if resp is not None else 'Timeout'


def hero_satisfies_req(hero, req):
    """التحقق مما إذا كان بطل معين يستوفي شرطاً محدداً"""
    num, min_lv, min_star, min_qual, req_type = req
    if min_lv > 0 and hero['lv'] < min_lv:
        return False
    if min_star > 0 and hero['star'] < min_star:
        return False
    if min_qual > 0 and hero['quality'] < min_qual:
        return False
    if req_type > 0 and hero['type'] != req_type:
        return False
    return True


def _hero_conservation_tier(hero: Dict[str, Any]) -> int:
    """
    شريحة الحفظ التصاعدية للأبطال لمنع استهلاك أبطال المهام العليا (البرتقالية/البنفسجية) في مهام أدنى:
      0: أزرق أو أقل (quality <= 3)
      1: بنفسجي 1★ (quality == 4, star < 2)
      2: بنفسجي 2★+ (quality == 4, star >= 2 — مطلوب لشروط 7..12)
      3: برتقالي <3★ (quality == 5, star < 3)
      4: برتقالي 3★+ (quality == 5, star >= 3 — مطلوب للشرط 13)
      5: أحمر <3★ (quality >= 6, star < 3)
      6: أحمر 3★+ (quality >= 6, star >= 3 — مطلوب للشروط 13..15)
    """
    q = int(hero.get('quality', 0) or 0)
    s = int(hero.get('star', 1) or 1)
    if q <= 3:
        return 0
    if q == 4:
        return 1 if s < 2 else 2
    if q == 5:
        return 3 if s < 3 else 4
    return 5 if s < 3 else 6


def _solve_within_pool(
    candidates: List[Tuple[Dict[str, Any], List[bool]]],
    spot: int,
    targets: List[int],
    n_reqs: int,
) -> Optional[List[int]]:
    """حل سريع ومقلم مسبقاً ضمن شريحة محددة من المرشحين دون تجميد حلقة الأحداث."""
    mask_counts: Dict[Tuple[bool, ...], int] = {}
    pruned: List[Tuple[Dict[str, Any], List[bool]]] = []
    for h, mask in candidates:
        key = tuple(mask)
        cnt = mask_counts.get(key, 0)
        if cnt < spot:
            mask_counts[key] = cnt + 1
            pruned.append((h, mask))

    n_cand = len(pruned)
    if n_cand == 0:
        return None
    for i in range(n_reqs):
        if sum(1 for _, mask in pruned if mask[i]) < targets[i]:
            return None

    suffix_rem = [[0] * n_reqs for _ in range(n_cand + 1)]
    for idx in range(n_cand - 1, -1, -1):
        mask = pruned[idx][1]
        nxt = suffix_rem[idx + 1]
        cur = suffix_rem[idx]
        for i in range(n_reqs):
            cur[i] = nxt[i] + (1 if mask[i] else 0)

    best_team: Optional[List[int]] = None

    def backtrack(idx: int, team: List[int], counts: List[int]) -> bool:
        nonlocal best_team
        if all(counts[i] >= targets[i] for i in range(n_reqs)):
            best_team = list(team)
            return True
        rem_slots = spot - len(team)
        if rem_slots <= 0 or idx >= n_cand:
            return False

        rem_avail = suffix_rem[idx]
        for i in range(n_reqs):
            deficit = targets[i] - counts[i]
            if deficit > rem_slots or deficit > rem_avail[i]:
                return False

        hero, mask = pruned[idx]
        if any(mask[i] and counts[i] < targets[i] for i in range(n_reqs)):
            new_counts = [counts[i] + (1 if mask[i] else 0) for i in range(n_reqs)]
            team.append(hero['id'])
            if backtrack(idx + 1, team, new_counts):
                return True
            team.pop()

        return backtrack(idx + 1, team, counts)

    backtrack(0, [], [0] * n_reqs)
    return best_team


def solve_task(available_heroes, cond_id):
    """
    اختيار فريق أبطال يستوفي جميع شروط المهمة المحددة (بحد أقصى spot)
    مع تدرج صارم في شرائح الندرة لعدم استنزاف الأبطال البرتقاليين أو الحمر في مهام أدنى.
    """
    try:
        cid = int(cond_id)
    except (TypeError, ValueError):
        return None
    if cid not in TASK_CONDITIONS:
        return None

    spot, rids = TASK_CONDITIONS[cid]
    reqs = [REQUIREMENTS[r] for r in rids if r in REQUIREMENTS]
    if not reqs:
        return None

    all_candidates = []
    for h in available_heroes:
        mask = [hero_satisfies_req(h, r) for r in reqs]
        if any(mask):
            all_candidates.append((h, mask, _hero_conservation_tier(h)))

    if not all_candidates:
        return None

    all_candidates.sort(key=lambda x: (x[2], x[0]['quality'], x[0]['star'], x[0]['lv'], x[0]['id']))
    n_reqs = len(reqs)
    targets = [r[0] for r in reqs]

    for max_tier in sorted({x[2] for x in all_candidates}):
        sub = [(x[0], x[1]) for x in all_candidates if x[2] <= max_tier]
        sol = _solve_within_pool(sub, spot, targets, n_reqs)
        if sol is not None:
            return sol
    return None


class HeroConsignTask(BaseTask):
    """
    مهمة رحلات وتكليف الأبطال (Hero Voyage & Consign - CMD 3148):
      1. رحلات الأبطال (Voyage Travel - SUB 3):
         - التحقق من اختيار بطل للترحال (SUB 1) إن لم يكن محدداً.
         - تنفيذ رحلات الترحال المتبقية (حتى 10 يومياً) بفاصل زمني ثانيتين.
      2. استلام جوائز مهام التكليف المنجزة (Award Consign - SUB 5):
         - استعلام وفحص المهام المنتهية واستلام جوائزها بفاصل زمني ثانيتين.
         - إذا لم توجد جوائز، يتم المتابعة مباشرة إلى تكليف الأبطال.
      3. تكليف الأبطال (Hero Consign - SUB 4):
         - فحص المتبقي من الحد اليومي (5 مهام يومياً).
         - حل المهام المتاحة ومطابقتها بأبطال الحساب بذكاء وتوفير الأبطال النادرين.
         - إرسال المهام بفاصل ثانيتين حتى استنفاد الحد اليومي.
         - استلام صندوق الهدايا التراكمي (SUB 7) عند وصول العداد التراكمي إلى 15 مهمة.
    """
    name = "hero_consign"
    DEFAULT_VOYAGE_WISH_LIST = [8009, 8010, 8008]
    MIN_ACTION_STAMINA = 10
    VOYAGE_STAMINA_COST = 10
    CONSIGN_STAMINA_COST = 5
    CLAIM_SAFETY_BUFFER_SEC = 5
    HERO_JUN_QI_BAG_TYPE = "105"
    HERO_JUN_QI_MAX_CAPACITY = 1000
    CONSIGN_STATUS_NONE = 1
    CONSIGN_STATUS_PROGRESS = 2
    CONSIGN_STATUS_AWARD = 3
    CONSIGN_STATUS_FINISH = 4
    BAG_FULL_COOLDOWN_SEC = 1800
    _VOYAGE_BLOCKED_UNTIL: Dict[str, int] = {}
    _BAG_FULL_BLOCKED_UNTIL: Dict[str, int] = {}

    def __init__(self, conn: GameConnection, config: dict = None):
        super().__init__(conn, config or {})

    def _get_server_now(self) -> int:
        """قراءة توقيت السيرفر المرجعي (مطابق لـ timeCtrl:getServerTime في msgCtrl_dec.lua:47-51)."""
        mem_eng = getattr(self.conn, "memory_engine", None) if self.conn else None
        if mem_eng is not None and hasattr(mem_eng, "get_server_time"):
            return int(mem_eng.get_server_time())
        raw_tc = self.conn.init_data.get("timeCtrl", 0) if (self.conn and isinstance(self.conn.init_data, dict)) else 0
        if isinstance(raw_tc, (int, float)) and not isinstance(raw_tc, bool) and raw_tc > 1_000_000_000:
            return int(float(raw_tc))
        return int(time.time())

    def _get_castle_cache_key(self) -> str:
        """مفتاح فريد للقلعة لتخزين التهدئة المؤقتة عند تعذر الترحال أو امتلاء الحقيبة."""
        raw_uid = getattr(self, "uid", None)
        if raw_uid not in (None, "", 0, "0"):
            return str(raw_uid).strip()
        uid = self.get_my_uid() if hasattr(self, "get_my_uid") else ""
        if uid:
            return str(uid)
        email = getattr(self, "email", "")
        if email:
            return str(email)
        return str(id(self.conn))

    def _get_voyage_ctrl(self) -> Dict[str, Any]:
        """استخراج قاموس heroVoyageAgCtrl بأمان من الذاكرة الحية."""
        if not self.conn or not isinstance(self.conn.init_data, dict):
            return {}
        raw_voyage = self.conn.init_data.get("heroVoyageAgCtrl", {})
        if isinstance(raw_voyage, list):
            return raw_voyage[0] if (raw_voyage and isinstance(raw_voyage[0], dict)) else {}
        return raw_voyage if isinstance(raw_voyage, dict) else {}

    def _ensure_live_voyage(self, fallback: Dict[str, Any]) -> Dict[str, Any]:
        """إعادة ربط المرجع الحي لـ heroVoyageAgCtrl بعد أي await في حال وصول إشعار 1000209."""
        live = self._get_voyage_ctrl()
        return live if live else fallback

    def _find_claimable_slots(self, voyage: Dict[str, Any], now_ts: int) -> List[Tuple[int, Dict[str, Any]]]:
        """استخراج الخانات الجاهزة للاستلام حالياً (status==3 أو status==2 المنتهية وقتاً) من consignTasks الحية."""
        ready: List[Tuple[int, Dict[str, Any]]] = []
        for idx_1, t in self._normalize_consign_slots(voyage.get("consignTasks")):
            status = int(t.get("status", self.CONSIGN_STATUS_NONE) or self.CONSIGN_STATUS_NONE)
            start_time = int(float(t.get("startTime", 0) or 0))
            tid = int(t.get("id", 0) or 0)
            if tid <= 0:
                continue
            if status == self.CONSIGN_STATUS_AWARD:
                ready.append((idx_1, t))
            elif status == self.CONSIGN_STATUS_PROGRESS and start_time > 0:
                end_time = int(float(t.get("endTime", 0) or 0))
                finish_ts = end_time if end_time > start_time else (start_time + get_task_duration(tid))
                if now_ts >= (finish_ts + self.CLAIM_SAFETY_BUFFER_SEC):
                    ready.append((idx_1, t))
        return ready

    @classmethod
    def _collect_busy_consign_heroes(cls, consign_slots: List[Tuple[int, Dict[str, Any]]]) -> set:
        """استبعاد أي بطل موجود في heros لأي خانة غير منتهية مطابقة لـ heroObj:getIsDispatchDelegate."""
        busy = set()
        for _, t in consign_slots:
            st = int(t.get("status", cls.CONSIGN_STATUS_NONE) or cls.CONSIGN_STATUS_NONE)
            if st == cls.CONSIGN_STATUS_FINISH:
                continue
            heros = t.get("heros")
            if isinstance(heros, list):
                busy.update(int(x) for x in heros if str(x).isdigit() and int(x) > 0)
            elif isinstance(heros, dict):
                busy.update(int(x) for x in heros.values() if str(x).isdigit() and int(x) > 0)
        return busy

    @staticmethod
    def _extract_heroes_list(raw_heroes: Any) -> List[Dict[str, Any]]:
        """استخراج قائمة الأبطال بأمان سواء كانت heroCtrl قائمة أو قاموساً."""
        if isinstance(raw_heroes, list):
            return [h for h in raw_heroes if isinstance(h, dict)]
        if isinstance(raw_heroes, dict):
            inner = raw_heroes.get("heroes")
            if isinstance(inner, list):
                return [h for h in inner if isinstance(h, dict)]
            return [v for v in raw_heroes.values() if isinstance(v, dict)]
        return []

    @staticmethod
    def _normalize_consign_slots(raw_tasks: Any) -> List[Tuple[int, Dict[str, Any]]]:
        """
        إرجاع خانات التكليف مع الحفاظ الصارم على فهرس الخانة الموضعي (1..15):
          - قائمة: [(1, slot1), (2, slot2), ...]
          - قاموس متفرق بمفاتيح رقمية {"2": slot2}: [(2, slot2)] مرتبة رقمياً دون ضغط الفهارس!
        """
        slots: List[Tuple[int, Dict[str, Any]]] = []
        if isinstance(raw_tasks, list):
            for idx_0, item in enumerate(raw_tasks):
                if isinstance(item, dict):
                    slots.append((idx_0 + 1, item))
        elif isinstance(raw_tasks, dict):
            numeric_items: List[Tuple[int, Dict[str, Any]]] = []
            for k, v in raw_tasks.items():
                if isinstance(v, dict) and str(k).isdigit() and int(str(k)) >= 1:
                    numeric_items.append((int(str(k)), v))
            numeric_items.sort(key=lambda pair: pair[0])
            slots.extend(numeric_items)
        return slots

    @staticmethod
    def _apply_consign_tasks_delta(voyage: Dict[str, Any], fresh_tasks: Any) -> None:
        """تحديث consignTasks موضعياً دون تدمير الخانات الـ 15 ودون إبقاء startTime قديم."""
        if isinstance(fresh_tasks, list):
            voyage["consignTasks"] = [dict(x) for x in fresh_tasks if isinstance(x, dict)]
            return
        if not isinstance(fresh_tasks, dict) or not fresh_tasks:
            return
        if not all(str(k).isdigit() and int(str(k)) >= 1 for k in fresh_tasks.keys()):
            return
        cur = voyage.get("consignTasks")
        if isinstance(cur, list):
            for k, v in fresh_tasks.items():
                slot_idx = int(str(k)) - 1
                if 0 <= slot_idx < len(cur) and isinstance(v, dict):
                    if "id" in v or "condition" in v or not isinstance(cur[slot_idx], dict):
                        cur[slot_idx] = dict(v)
                    else:
                        cur[slot_idx].update(v)
                        try:
                            if int(v.get("status", 0) or 0) == 1:
                                cur[slot_idx].pop("startTime", None)
                                cur[slot_idx].pop("endTime", None)
                        except (TypeError, ValueError):
                            pass
        elif isinstance(cur, dict):
            for k, v in fresh_tasks.items():
                if isinstance(v, dict):
                    cur[str(k)] = dict(v)

    @staticmethod
    def _next_utc_day_ts(now_ts: int) -> int:
        """حساب بداية اليوم التالي (00:00 UTC) كبديل دقيق عن shopRefreshTime (دورة 3 أيام)."""
        if now_ts <= 0:
            now_ts = int(time.time())
        return ((int(now_ts) // 86400) + 1) * 86400

    def _get_junqi_bag_count(self) -> Optional[int]:
        """قراءة العدد الحي لشعارات الأبطال في حقيبة boeBagCtrl['105'] (0-Network)."""
        mem_eng = getattr(self.conn, "memory_engine", None) if self.conn else None
        if mem_eng is not None and hasattr(mem_eng, "get_dynamic_bag_count"):
            cnt = mem_eng.get_dynamic_bag_count(self.HERO_JUN_QI_BAG_TYPE)
            if cnt is not None:
                return cnt
        init_data = self.conn.init_data if (self.conn and isinstance(self.conn.init_data, dict)) else None
        if not isinstance(init_data, dict):
            return None
        boe_bag = init_data.get("boeBagCtrl")
        if not isinstance(boe_bag, dict):
            return None
        entries = boe_bag.get(self.HERO_JUN_QI_BAG_TYPE)
        if entries is None:
            entries = boe_bag.get(int(self.HERO_JUN_QI_BAG_TYPE))
        if isinstance(entries, list):
            return sum(1 for item in entries if isinstance(item, dict))
        if isinstance(entries, dict):
            return sum(1 for item in entries.values() if isinstance(item, dict))
        return 0

    def _is_junqi_bag_full(self) -> Tuple[bool, Optional[int]]:
        """التحقق من بلوغ سقف حقيبة الشعارات (1000 = gHeroMaxJunqiNum في heroDef.lua:149)."""
        cnt = self._get_junqi_bag_count()
        return (cnt is not None and cnt >= self.HERO_JUN_QI_MAX_CAPACITY), cnt

    @staticmethod
    def _get_used_physical_voyages(voyage: Dict[str, Any]) -> int:
        """قراءة عداد رحلات الترحال المنفذة اليوم سواء أرسله السيرفر كقاموس {"1": N} أو قائمة [N]."""
        vc = voyage.get("voyageCount", {}) if isinstance(voyage, dict) else {}
        if isinstance(vc, dict):
            val = vc.get("1", vc.get(1, 0))
            return int(float(val or 0))
        if isinstance(vc, list) and vc:
            return int(float(vc[0] or 0))
        return 0

    @staticmethod
    def _has_valid_wish_list(wish_list: Any) -> bool:
        """التحقق من اكتمال خانات الأمنيات الثلاث قبل إرسال طلب الترحال 3148/3."""
        if isinstance(wish_list, list):
            valid_ids = [x for x in wish_list if isinstance(x, (int, str)) and str(x).isdigit() and int(x) > 0]
            return len(valid_ids) >= 3
        if isinstance(wish_list, dict) and wish_list:
            valid_ids = [v for v in wish_list.values() if isinstance(v, (int, str)) and str(v).isdigit() and int(v) > 0]
            return len(valid_ids) >= 3
        return False

    async def run(self) -> TaskResult:
        if not bool(self.config.get("enabled", True)):
            return TaskResult.ok("⏭️ تم تخطي مهمة رحلات وتكليف الأبطال (معطلة في الإعدادات)")

        # انتظار تحميل حزم التهيئة الأولية
        for _ in range(12):
            if self.conn and 'heroVoyageAgCtrl' in self.conn.init_data and 'heroCtrl' in self.conn.init_data:
                break
            await asyncio.sleep(0.5)

        voyage = self._get_voyage_ctrl()
        if not voyage:
            return TaskResult.ok("⏭️ ميزة رحلات وتكليف الأبطال غير مهيأة أو مقفلة في هذه القلعة")

        castle_lv = self.get_castle_level()
        server_now = self._get_server_now()
        unlock_time = int(float(voyage.get("unlockTime", 0) or 0))
        initial_slots = self._normalize_consign_slots(voyage.get("consignTasks"))

        if (
            castle_lv < 40
            or (unlock_time <= 0 and not initial_slots)
            or (unlock_time > 0 and server_now > 0 and unlock_time > server_now)
        ):
            return TaskResult.ok(f"⏭️ ميزة رحلات وتكليف الأبطال مقفلة (مستوى القلعة {castle_lv}/40)")

        heroes_list = self._extract_heroes_list(self.conn.init_data.get('heroCtrl', []) if self.conn else [])
        player_hero_ids: List[int] = []
        for h in heroes_list:
            raw_hid = h.get('id') or h.get('heroId') or h.get('cId')
            if raw_hid is not None and str(raw_hid).isdigit() and int(raw_hid) > 0:
                player_hero_ids.append(int(raw_hid))

        # ── المرحلة الأولى: رحلات الأبطال (Hero Voyage / Travel - SUB 1, 2, 3) ──
        cur_travel_hero = int(voyage.get('heroId', 0) or 0)
        if cur_travel_hero <= 0 and player_hero_ids:
            target_hero_id = 5502011 if 5502011 in player_hero_ids else player_hero_ids[0]
            self.log.info(f"[*] لم يتم تحديد بطل للترحال، جاري اختيار البطل {target_hero_id}...")
            r_choose = await self.conn.query("3148", "1", {"cId": target_hero_id}, timeout=8.0)
            voyage = self._ensure_live_voyage(voyage)
            if _is_resp_ok(r_choose):
                cur_travel_hero = target_hero_id
                voyage['heroId'] = target_hero_id
                self.log.info(f"    ✓ تم اختيار البطل {target_hero_id} للترحال بنجاح.")
                await asyncio.sleep(random.uniform(1.5, 2.5))
                voyage = self._ensure_live_voyage(voyage)
            else:
                err_c = _get_resp_err(r_choose)
                self.log.warning(f"    ✗ فشل اختيار البطل للترحال: {err_c}")

        used_physical = self._get_used_physical_voyages(voyage)
        max_physical_travels = 10
        remaining_travels = max(0, max_physical_travels - used_physical)

        completed_travels = 0
        castle_key = self._get_castle_cache_key()
        now_s = self._get_server_now()

        junqi_full, junqi_count = self._is_junqi_bag_full()
        if junqi_count is not None and not junqi_full:
            self._BAG_FULL_BLOCKED_UNTIL.pop(castle_key, None)

        blocked_until = self._VOYAGE_BLOCKED_UNTIL.get(castle_key, 0)
        bag_blocked_until = self._BAG_FULL_BLOCKED_UNTIL.get(castle_key, 0)
        stamina_snap = self.get_lord_stamina()
        unnotified_stamina = 0

        def _get_effective_stamina() -> int:
            nonlocal stamina_snap, unnotified_stamina
            live_st = self.get_lord_stamina()
            if live_st != stamina_snap:
                stamina_snap = live_st
                unnotified_stamina = 0
            return max(0, live_st - unnotified_stamina)

        def _record_stamina_spent(cost: int) -> None:
            nonlocal stamina_snap, unnotified_stamina
            live_st = self.get_lord_stamina()
            if live_st == stamina_snap:
                unnotified_stamina += cost
            else:
                stamina_snap = live_st
                unnotified_stamina = 0

        if remaining_travels > 0 and cur_travel_hero > 0:
            if junqi_full:
                self.log.info(
                    f"⏭️ تخطي رحلات الترحال: حقيبة الشعارات ممتلئة ({junqi_count}/{self.HERO_JUN_QI_MAX_CAPACITY}) — منع كود 2001."
                )
            elif bag_blocked_until > now_s:
                self.log.debug("ℹ️ تم تخطي رحلات الترحال مؤقتاً: حقيبة الشعارات ممتلئة (تهدئة منع كود 2001).")
            elif blocked_until > now_s:
                self.log.debug("ℹ️ تم تخطي الترحال مؤقتاً لمنع الطلبات المرفوضة.")
            elif _get_effective_stamina() < self.VOYAGE_STAMINA_COST:
                self.log.info(
                    f"ℹ️ تخطي رحلات الترحال مؤقتاً: طاقة اللورد ({_get_effective_stamina()}) أقل من المطلوب ({self.VOYAGE_STAMINA_COST})."
                )
            else:
                # تهيئة قائمة الأمنيات (SUBCMD_HEROVOYAGE_WISH = 3148/2) إن كانت فارغة؛ وفي حال تعذرها يسمح البروتوكول بالترحال العشوائي
                wish_ready = True
                if not self._has_valid_wish_list(voyage.get('wishList')):
                    r_wish = await self.conn.query(
                        "3148", "2", {"wishList": list(self.DEFAULT_VOYAGE_WISH_LIST)}, timeout=8.0
                    )
                    voyage = self._ensure_live_voyage(voyage)
                    if _is_resp_ok(r_wish):
                        voyage['wishList'] = list(self.DEFAULT_VOYAGE_WISH_LIST)
                        await asyncio.sleep(random.uniform(1.2, 2.0))
                        voyage = self._ensure_live_voyage(voyage)
                    else:
                        err_w = _get_resp_err(r_wish)
                        if err_w == "2001":
                            self._BAG_FULL_BLOCKED_UNTIL[castle_key] = self._get_server_now() + self.BAG_FULL_COOLDOWN_SEC
                            wish_ready = False
                        self.log.warning(f"    ⚠️ تعذر ضبط قائمة أمنيات الترحال ({err_w}) — المتابعة بالترحال الافتراضي.")

                if wish_ready:
                    self.log.info(f"🚀 بدء تنفيذ رحلات الأبطال المتبقية ({remaining_travels} رحلات)...")
                    while remaining_travels > 0:
                        voyage = self._ensure_live_voyage(voyage)
                        live_used = self._get_used_physical_voyages(voyage)
                        remaining_travels = min(remaining_travels, max(0, max_physical_travels - live_used))
                        if remaining_travels <= 0:
                            break

                        junqi_full, junqi_count = self._is_junqi_bag_full()
                        if junqi_full:
                            self.log.info(
                                f"    ⏸️ توقف الترحال استباقياً: حقيبة الشعارات وصلت للحد الأقصى ({junqi_count}/{self.HERO_JUN_QI_MAX_CAPACITY}) — منع كود 2001."
                            )
                            break
                        if _get_effective_stamina() < self.VOYAGE_STAMINA_COST:
                            self.log.info(
                                f"    ⏸️ توقف الترحال استباقياً: طاقة اللورد الحالية ({_get_effective_stamina()}) أقل من {self.VOYAGE_STAMINA_COST}."
                            )
                            break

                        pre_used = self._get_used_physical_voyages(voyage)
                        r_travel = await self.conn.query("3148", "3", {
                            "isItem": 0,
                            "isGuide": False,
                            "amount": 1
                        }, timeout=8.0)
                        voyage = self._ensure_live_voyage(voyage)

                        if _is_resp_ok(r_travel):
                            completed_travels += 1
                            remaining_travels -= 1
                            _record_stamina_spent(self.VOYAGE_STAMINA_COST)
                            v_data = r_travel.get('data', {}) if isinstance(r_travel, dict) else {}
                            if isinstance(v_data, dict) and 'voyageCount' in v_data:
                                voyage['voyageCount'] = v_data['voyageCount']
                            else:
                                cur_used = self._get_used_physical_voyages(voyage)
                                new_used = cur_used if cur_used > pre_used else (pre_used + 1)
                                vc_cur = voyage.get('voyageCount')
                                if isinstance(vc_cur, dict):
                                    vc_cur["1"] = new_used
                                else:
                                    voyage['voyageCount'] = {"1": new_used}
                            self.log.info(f"    ✓ تم تنفيذ رحلة الترحال #{completed_travels} بنجاح.")
                        else:
                            err_t = _get_resp_err(r_travel)
                            now_err = self._get_server_now()
                            if err_t == "2001":
                                self._BAG_FULL_BLOCKED_UNTIL[castle_key] = now_err + self.BAG_FULL_COOLDOWN_SEC
                            elif err_t in ("8032", "10002", "10003"):
                                self._VOYAGE_BLOCKED_UNTIL[castle_key] = now_err + 1800
                            else:
                                self._VOYAGE_BLOCKED_UNTIL[castle_key] = self._next_utc_day_ts(now_err)
                            self.log.warning(f"    ✗ توقف الترحال: {err_t}")
                            break

                        await asyncio.sleep(random.uniform(1.6, 2.8))
        else:
            self.log.debug(f"ℹ️ رحلات الأبطال (الترحال): مكتملة مسبقاً ({used_physical}/10).")

        # ── المرحلة الثانية: استلام جوائز مهام التكليف المنجزة (Award Consign - SUB 5) ──
        voyage = self._ensure_live_voyage(voyage)
        initial_ready = self._find_claimable_slots(voyage, self._get_server_now())

        claimed_count = 0
        if initial_ready:
            junqi_full, junqi_count = self._is_junqi_bag_full()
            if junqi_count is not None and not junqi_full:
                self._BAG_FULL_BLOCKED_UNTIL.pop(castle_key, None)

            if junqi_full:
                self.log.info(
                    f"⏭️ تخطي استلام جوائز التكليف ({len(initial_ready)}): حقيبة الشعارات ممتلئة ({junqi_count}/{self.HERO_JUN_QI_MAX_CAPACITY}) — منع كود 2001."
                )
            elif self._BAG_FULL_BLOCKED_UNTIL.get(castle_key, 0) > self._get_server_now():
                self.log.debug("ℹ️ تم تخطي استلام جوائز التكليف مؤقتاً: حقيبة الشعارات ممتلئة (تهدئة منع كود 2001).")
            else:
                self.log.info(f"🎁 تم العثور على {len(initial_ready)} جوائز مهام منجزة جاهزة للاستلام...")
                seen_claim_sigs: set = set()
                for _ in range(15):
                    voyage = self._ensure_live_voyage(voyage)
                    cur_ready = [
                        (idx_1, t)
                        for idx_1, t in self._find_claimable_slots(voyage, self._get_server_now())
                        if (
                            idx_1,
                            int(t.get('id', 0) or 0),
                            int(float(t.get('startTime', 0) or 0)),
                            int(t.get('status', self.CONSIGN_STATUS_NONE) or self.CONSIGN_STATUS_NONE),
                        ) not in seen_claim_sigs
                    ]
                    if not cur_ready:
                        break

                    junqi_full, junqi_count = self._is_junqi_bag_full()
                    if junqi_full:
                        self.log.info(
                            f"    ⏸️ توقف استلام جوائز التكليف استباقياً: حقيبة الشعارات ممتلئة ({junqi_count}/{self.HERO_JUN_QI_MAX_CAPACITY}) — منع كود 2001."
                        )
                        break

                    idx_1, t = cur_ready[0]
                    sig = (
                        idx_1,
                        int(t.get('id', 0) or 0),
                        int(float(t.get('startTime', 0) or 0)),
                        int(t.get('status', self.CONSIGN_STATUS_NONE) or self.CONSIGN_STATUS_NONE),
                    )
                    seen_claim_sigs.add(sig)

                    pre_consign_num = int(voyage.get('consignNum', 0) or 0)
                    resp = await self.conn.query("3148", "5", {"index": idx_1}, timeout=8.0)
                    voyage = self._ensure_live_voyage(voyage)
                    if _is_resp_ok(resp):
                        claimed_count += 1
                        t['status'] = self.CONSIGN_STATUS_FINISH
                        r_data = resp.get('data', {}) if isinstance(resp, dict) else {}
                        if isinstance(r_data, dict) and 'consignTasks' in r_data:
                            self._apply_consign_tasks_delta(voyage, r_data['consignTasks'])
                        else:
                            for live_idx, live_t in self._normalize_consign_slots(voyage.get('consignTasks')):
                                if (
                                    live_idx == idx_1
                                    and int(live_t.get('id', 0) or 0) == sig[1]
                                    and int(float(live_t.get('startTime', 0) or 0)) == sig[2]
                                    and int(live_t.get('status', 0) or 0) == sig[3]
                                ):
                                    live_t['status'] = self.CONSIGN_STATUS_FINISH
                                    break
                        if isinstance(r_data, dict) and 'consignNum' in r_data:
                            voyage['consignNum'] = r_data['consignNum']
                        elif int(voyage.get('consignNum', 0) or 0) == pre_consign_num:
                            voyage['consignNum'] = pre_consign_num + 1
                        self.log.info(f"    ✓ تم استلام جائزة الخانة #{idx_1} بنجاح.")
                    else:
                        err_c = _get_resp_err(resp)
                        self.log.warning(f"    ✗ تعذر استلام جائزة الخانة #{idx_1}: {err_c}")
                        if err_c == "2001":
                            self._BAG_FULL_BLOCKED_UNTIL[castle_key] = self._get_server_now() + self.BAG_FULL_COOLDOWN_SEC
                            break
                        if err_c == "ERR_CONSIGN_STATUS_ERROR":
                            break

                    await asyncio.sleep(random.uniform(1.5, 2.7))
        else:
            self.log.debug("ℹ️ لا توجد صناديق/جوائز مهام منجزة جاهزة للاستلام حالياً. المتابعة إلى تكليف الأبطال...")

        # ── المرحلة الثالثة: تكليف الأبطال (Hero Consign - SUB 4) ──
        voyage = self._ensure_live_voyage(voyage)
        consign_count = int(voyage.get('consignCount', 0) or 0) if isinstance(voyage, dict) else 0
        daily_limit = 5
        remaining = max(0, daily_limit - consign_count)

        executed_count = 0
        if remaining > 0:
            dispatched_hero_ids: set = set()
            seen_dispatch_sigs: set = set()
            logged_unsolvable_slots: set = set()
            reward_color_labels = {
                8: "🔴 أحمر",
                7: "🟠 برتقالي",
                6: "🟠 برتقالي",
                5: "🟠 برتقالي",
                4: "🟣 بنفسجي",
                3: "🔵 أزرق",
            }

            def _pick_next_solvable(cur_voyage: Dict[str, Any]) -> Optional[Tuple[int, Dict[str, Any], List[int]]]:
                slots = self._normalize_consign_slots(cur_voyage.get('consignTasks'))
                busy_ids = self._collect_busy_consign_heroes(slots) | dispatched_hero_ids
                avail_heroes = []
                for h in heroes_list:
                    raw_hid = h.get('id') or h.get('heroId') or h.get('cId')
                    if raw_hid is None or not str(raw_hid).isdigit():
                        continue
                    hid = int(raw_hid)
                    if hid <= 0 or hid in busy_ids:
                        continue
                    meta = HEROES_META.get(hid, {})
                    avail_heroes.append({
                        'id': hid,
                        'lv': int(h.get('lv', 1) or 1),
                        'star': int(h.get('star', 1) or 1),
                        'quality': meta.get('quality', 0),
                        'type': meta.get('type', 0),
                    })
                candidates = []
                for s_idx, s_task in slots:
                    s_status = int(s_task.get('status', self.CONSIGN_STATUS_NONE) or self.CONSIGN_STATUS_NONE)
                    s_tid = int(s_task.get('id', 0) or 0)
                    raw_cid = s_task.get('condition')
                    s_cid = int(raw_cid) if raw_cid is not None and str(raw_cid).isdigit() else 0
                    if s_status == self.CONSIGN_STATUS_NONE and (s_idx, s_tid, s_cid) not in seen_dispatch_sigs:
                        sol = solve_task(avail_heroes, s_cid)
                        if sol:
                            candidates.append((s_idx, s_task, sol))
                        elif get_task_reward_quality(s_tid) >= 5 and s_idx not in logged_unsolvable_slots:
                            logged_unsolvable_slots.add(s_idx)
                            spot_n, r_ids = TASK_CONDITIONS.get(s_cid, (0, []))
                            reqs_txt = " + ".join(
                                f"({describe_req(REQUIREMENTS[r])})" for r in r_ids if r in REQUIREMENTS
                            ) or f"شرط #{s_cid}"
                            c_lbl = reward_color_labels.get(get_task_reward_quality(s_tid), "برتقالي")
                            self.log.info(
                                f"    ⏭️ تخطي المهمة #{s_idx} [{c_lbl} - {spot_n} خانات]: شروط الأبطال غير مستوفاة ← {reqs_txt}"
                            )
                candidates.sort(
                    key=lambda x: (
                        get_task_reward_quality(x[1].get('id', 0) if isinstance(x[1], dict) else 0),
                        get_task_quality(x[1].get('id', 0) if isinstance(x[1], dict) else 0),
                        -int(x[0]),
                    ),
                    reverse=True,
                )
                return candidates[0] if candidates else None

            first_pick = _pick_next_solvable(voyage)
            if not first_pick:
                self.log.info("ℹ️ لا توجد مهام تكليف جاهزة تتوفر شروطها مع الأبطال المتاحين حالياً.")
            elif _get_effective_stamina() < self.CONSIGN_STAMINA_COST:
                self.log.info(
                    f"ℹ️ تخطي بدء مهام تكليف جديدة: طاقة اللورد ({_get_effective_stamina()}) أقل من المطلوب ({self.CONSIGN_STAMINA_COST}) لتجنب كود 8032."
                )
            else:
                self.log.info(f"🚀 بدء تنفيذ مهام التكليف المتاحة (المتبقي: {remaining})...")
                for _ in range(daily_limit):
                    if remaining <= 0:
                        break
                    if _get_effective_stamina() < self.CONSIGN_STAMINA_COST:
                        self.log.info(
                            f"    ⏸️ توقف بدء مهام التكليف استباقياً: طاقة اللورد ({_get_effective_stamina()}) أقل من {self.CONSIGN_STAMINA_COST}."
                        )
                        break

                    voyage = self._ensure_live_voyage(voyage)
                    cur_cnt = int(voyage.get('consignCount', 0) or 0) if isinstance(voyage, dict) else 0
                    remaining = min(remaining, max(0, daily_limit - cur_cnt))
                    if remaining <= 0:
                        break

                    picked = _pick_next_solvable(voyage)
                    if not picked:
                        break
                    idx_1, t, sol = picked
                    s_tid = int(t.get('id', 0) or 0)
                    raw_cid = t.get('condition')
                    s_cid = int(raw_cid) if raw_cid is not None and str(raw_cid).isdigit() else 0
                    seen_dispatch_sigs.add((idx_1, s_tid, s_cid))

                    pre_consign_cnt = int(voyage.get('consignCount', 0) or 0)
                    resp = await self.conn.query("3148", "4", {
                        "index": idx_1,
                        "heroIds": sol
                    }, timeout=8.0)
                    voyage = self._ensure_live_voyage(voyage)

                    if _is_resp_ok(resp):
                        executed_count += 1
                        remaining -= 1
                        _record_stamina_spent(self.CONSIGN_STAMINA_COST)
                        dispatched_hero_ids.update(sol)
                        now_disp = self._get_server_now()
                        t['status'] = self.CONSIGN_STATUS_PROGRESS
                        t['startTime'] = now_disp
                        t['heros'] = list(sol)
                        r_data = resp.get('data', {}) if isinstance(resp, dict) else {}
                        if isinstance(r_data, dict) and 'consignTasks' in r_data:
                            self._apply_consign_tasks_delta(voyage, r_data['consignTasks'])
                        else:
                            for live_idx, live_t in self._normalize_consign_slots(voyage.get('consignTasks')):
                                if (
                                    live_idx == idx_1
                                    and int(live_t.get('id', 0) or 0) == s_tid
                                    and int(live_t.get('status', self.CONSIGN_STATUS_NONE) or self.CONSIGN_STATUS_NONE) == self.CONSIGN_STATUS_NONE
                                ):
                                    live_t['status'] = self.CONSIGN_STATUS_PROGRESS
                                    live_t['startTime'] = now_disp
                                    live_t['heros'] = list(sol)
                                    break
                        if isinstance(r_data, dict) and 'consignCount' in r_data:
                            voyage['consignCount'] = r_data['consignCount']
                        elif int(voyage.get('consignCount', 0) or 0) <= pre_consign_cnt:
                            voyage['consignCount'] = pre_consign_cnt + 1
                        c_lbl = reward_color_labels.get(get_task_reward_quality(s_tid), "غير معروف")
                        dur_h = get_task_duration(s_tid) // 3600
                        self.log.info(f"    ✓ تم بدء مهمة التكليف #{idx_1} [{c_lbl} - {dur_h}س] بنجاح بالأبطال {sol}")
                    else:
                        err_msg = _get_resp_err(resp)
                        self.log.warning(f"    ✗ فشل تنفيذ المهمة #{idx_1}: {err_msg}")
                        if err_msg == "2001":
                            self._BAG_FULL_BLOCKED_UNTIL[castle_key] = self._get_server_now() + self.BAG_FULL_COOLDOWN_SEC
                        break

                    await asyncio.sleep(random.uniform(1.6, 2.9))
        else:
            self.log.info(f"ℹ️ استنفد الحد اليومي لمهام التكليف ({consign_count}/{daily_limit}).")

        # ── المرحلة الرابعة: فحص صندوق الهدايا التراكمي (SUB 7 — حزمة الشعارات 1407899) ──
        voyage = self._ensure_live_voyage(voyage)
        gift_claimed = False
        consign_num = int(voyage.get('consignNum', 0) or 0) if isinstance(voyage, dict) else 0
        gift_boxes_ready = consign_num // 15
        if gift_boxes_ready > 0:
            junqi_full, junqi_count = self._is_junqi_bag_full()
            if junqi_count is not None and not junqi_full:
                self._BAG_FULL_BLOCKED_UNTIL.pop(castle_key, None)

            lack_gift_space = (
                junqi_count is not None
                and (junqi_count + gift_boxes_ready) > self.HERO_JUN_QI_MAX_CAPACITY
            )
            if junqi_full or lack_gift_space:
                self.log.info(
                    f"⏭️ تخطي استلام صندوق الهدايا التراكمي ({consign_num}/15): حقيبة الشعارات لا تتسع ({junqi_count}/{self.HERO_JUN_QI_MAX_CAPACITY}) — منع كود 2001."
                )
            elif self._BAG_FULL_BLOCKED_UNTIL.get(castle_key, 0) > self._get_server_now():
                self.log.debug("ℹ️ تم تخطي استلام صندوق الهدايا التراكمي مؤقتاً: حقيبة الشعارات ممتلئة (تهدئة منع كود 2001).")
            else:
                for _ in range(max(1, min(gift_boxes_ready, 10))):
                    voyage = self._ensure_live_voyage(voyage)
                    consign_num = int(voyage.get('consignNum', 0) or 0) if isinstance(voyage, dict) else 0
                    boxes_now = consign_num // 15
                    if boxes_now <= 0:
                        break
                    j_full, j_cnt = self._is_junqi_bag_full()
                    if j_full or (j_cnt is not None and (j_cnt + boxes_now) > self.HERO_JUN_QI_MAX_CAPACITY):
                        self.log.info(
                            f"    ⏸️ توقف استلام الصندوق التراكمي استباقياً: حقيبة الشعارات لا تتسع ({j_cnt}/{self.HERO_JUN_QI_MAX_CAPACITY}) — منع كود 2001."
                        )
                        break

                    pre_num = consign_num
                    self.log.info(f"🎁 استلام صندوق الهدايا التراكمي ({consign_num}/15)...")
                    r_gift = await self.conn.query("3148", "7", {}, timeout=6.0)
                    voyage = self._ensure_live_voyage(voyage)
                    if _is_resp_ok(r_gift):
                        gift_claimed = True
                        g_data = r_gift.get('data', {}) if isinstance(r_gift, dict) else {}
                        if isinstance(g_data, dict) and 'consignNum' in g_data:
                            new_num = int(g_data['consignNum'] or 0)
                        else:
                            live_num = int(voyage.get('consignNum', 0) or 0)
                            new_num = live_num if live_num < pre_num else max(0, pre_num - 15)
                        voyage['consignNum'] = new_num
                        self.log.info("    ✓ تم استلام صندوق الهدايا التراكمي بنجاح.")
                        if new_num >= pre_num or (new_num // 15) <= 0:
                            break
                        await asyncio.sleep(random.uniform(1.4, 2.2))
                    else:
                        err_g = _get_resp_err(r_gift)
                        self.log.warning(f"    ✗ تعذر استلام صندوق الهدايا التراكمي: {err_g}")
                        if err_g == "2001":
                            self._BAG_FULL_BLOCKED_UNTIL[castle_key] = self._get_server_now() + self.BAG_FULL_COOLDOWN_SEC
                        break

        msg = (
            f"🧭 اكتملت رحلات وتكليف الأبطال: "
            f"رحلات ترحال: {completed_travels} | جوائز مستلمة: {claimed_count} | مهام تكليف: {executed_count}"
        )
        return TaskResult.ok(
            msg,
            travels=completed_travels,
            claimed_rewards=claimed_count,
            dispatched_tasks=executed_count,
            gift_claimed=gift_claimed
        )


async def _run_cli(email: str) -> None:
    """تشغيل HeroConsignTask مباشرة من CLI — نفس منطق البوت العام بالضبط."""
    sm = SessionManager()
    acc = sm.get_or_login(email)
    if not acc:
        print(f"[!] الحساب غير موجود أو فشل تسجيل الدخول: {email}")
        return

    conn = GameConnection(acc)
    print(f"[*] جاري الاتصال باللعبة للحساب: {email}...")
    if not await conn.connect():
        print("[!] فشل الاتصال بخادم اللعبة.")
        return

    result = await HeroConsignTask(conn, {"enabled": True}).run()
    print(f"\n[✓] النتيجة: {result.message}")
    await conn.close()


def main():
    parser = argparse.ArgumentParser(description="تكليف الأبطال — CLI (يستخدم نفس منطق البوت العام)")
    parser.add_argument("--email", required=True, help="البريد الإلكتروني للحساب")
    # --execute محتفظ به للتوافق مع الأوامر القديمة (لا تأثير، المهمة تُنفَّذ دائماً)
    parser.add_argument("--execute", action="store_true", help="(افتراضي) تنفيذ المهمة")
    args = parser.parse_args()
    asyncio.run(_run_cli(args.email))


if __name__ == '__main__':
    main()

