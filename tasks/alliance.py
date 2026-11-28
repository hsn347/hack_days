# -*- coding: utf-8 -*-
"""
tasks/alliance.py — مهمة التحالف: التبرع لعلوم التحالف بالاعتماد الحصري على الذاكرة الحية (Zero-Query)
══════════════════════════════════════════════════════════════════════════════════════

دورة عمل المهمة (صفر استعلامات شبكية للقراءة — لا يُرسل إلا أمر التبرع الفعلي 1010/48):
  1. التحقق من عضوية التحالف ومهلة الانضمام للتحالف الجديد (منع كود 7031).
  2. قراءة قائمة علوم التحالف من الذاكرة الحية ومطابقتها مع جدول الـ 50 تقنية في سورس اللعبة:
     - استبعاد أي تقنية وصلت لسقف مستواها الحقيقي (منع كود 7037) أو امتلأت نجومها (منع كود 7036)
       أو قيد البحث النشط (منع كود 7039)، مع التبديل التلقائي أثناء الحلقة فور امتلاء النجوم.
  3. تنفيذ التبرعات المجانية المتاحة مع فحص التجدد الزمني بالوقت الحي وكفاية المورد المطلوب (منع كود 2).
  4. تنفيذ التبرع بالذهب بحد أقصى يومي يخصم ما نُفذ اليوم ويفحص كفاية الذهب لتكلفة الضغطة القادمة (منع كود 3).

الاستخدام كملف مستقل:
    python tasks/alliance.py --email "fadeag422@gmail.com"
    python tasks/alliance.py --email "johan2003@yopmail.com" --gold 2
    python tasks/alliance.py --email "sumo-1234@hotmil.com" --gold 3 --sciid 33015
"""

from __future__ import annotations

import sys
import os

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

import asyncio
import logging
import random
import threading
import time
from typing import Any, Dict, Optional, Set, Tuple

from tasks.base_task import BaseTask, TaskResult
from game_client import GameConnection


# ════════════════════════════════════════════════════════════════════
#  ثوابت التبرع وجدول علوم التحالف (مطابق لـ alliance_science_info.lua & alliance_science_lv.lua)
# ════════════════════════════════════════════════════════════════════

DONATE_TYPE_GOLD = 1     # التبرع بالذهب
DONATE_TYPE_FREE = 2     # التبرع المجاني بالموارد العادية
DONATE_DELAY_RANGE = (1.6, 2.9)  # فاصل بشري عشوائي بين طلبات التبرع لمنع رصد البوت

MAX_FREE_DONATE_CHARGES = 20
DONATE_RECHARGE_INTERVAL_SEC = 720       # 12 دقيقة لكل فرصة (allianceDef.lua: ALLIACE_DANTE_POINT_TIME)
JOIN_DONATE_COOLDOWN_SEC = 1800          # 30 دقيقة للتحالف الجديد (constant.lua: JOIN_ALLIANCE_DONATE_COOL_TIME)
LEGACY_JOIN_DONATE_COOLDOWN_SEC = 14400  # 4 ساعات احتياطية إذا رد السيرفر بكود 7031

# sci_id -> (max_lv, max_star, res_id, res_cost)
# res_id: 1002 = قمح (Food), 1003 = خشب (Wood), 1005 = فضة/ميثريل (Mithril)
ALLIANCE_SCIENCE_SPECS: Dict[int, Tuple[int, int, int, int]] = {
    # المجموعة 1 (openLv = 0, cost = 3,000)
    31001: (4, 3, 1003, 3000),
    31002: (10, 5, 1002, 3000),
    31003: (5, 2, 1003, 3000),
    31004: (20, 2, 1002, 3000),
    31005: (5, 5, 1002, 3000),
    # المجموعة 2 (openLv = 8, cost = 5,000)
    32001: (20, 5, 1003, 5000),
    32002: (20, 5, 1002, 5000),
    32003: (20, 5, 1003, 5000),
    32004: (20, 5, 1002, 5000),
    32005: (20, 5, 1003, 5000),
    32006: (20, 5, 1002, 5000),
    32007: (20, 5, 1003, 5000),
    32008: (20, 5, 1002, 5000),
    32009: (10, 2, 1003, 5000),
    32010: (10, 5, 1002, 5000),
    32011: (10, 3, 1002, 5000),
    # المجموعة 3 (openLv = 77, cost = 7,000)
    33001: (10, 5, 1003, 7000),
    33002: (10, 3, 1002, 7000),
    33003: (10, 3, 1003, 7000),
    33004: (20, 3, 1002, 7000),
    33005: (20, 4, 1003, 7000),
    33006: (20, 4, 1002, 7000),
    33007: (20, 4, 1003, 7000),
    33008: (20, 4, 1002, 7000),
    33009: (4, 4, 1003, 7000),
    33010: (20, 5, 1002, 7000),
    33011: (5, 5, 1002, 7000),
    33012: (10, 5, 1002, 7000),
    33013: (10, 5, 1003, 7000),
    33014: (10, 5, 1002, 7000),
    33015: (10, 5, 1003, 7000),
    33016: (4, 5, 1002, 7000),
    # المجموعة 4 (openLv = 148, cost = 9,000)
    34001: (10, 4, 1003, 9000),
    34002: (10, 5, 1002, 9000),
    34003: (1, 3, 1003, 9000),
    34004: (10, 4, 1002, 9000),
    34005: (1, 3, 1003, 9000),
    34006: (1, 3, 1002, 9000),
    34007: (10, 3, 1002, 9000),
    # المجموعة 5 (openLv = 210, cost = 11,000)
    35001: (10, 4, 1003, 11000),
    35002: (10, 4, 1002, 11000),
    35003: (10, 5, 1003, 11000),
    35004: (3, 5, 1002, 11000),
    35005: (5, 5, 1002, 11000),
    # المجموعة 6 (openLv = 300, cost = 13,000)
    36001: (20, 5, 1002, 13000),
    36002: (20, 5, 1002, 13000),
    36003: (20, 5, 1002, 13000),
    # المجموعة 7 — التقنيات الخارقة (openLv = 578, cost = 25,000)
    37001: (1, 5, 1002, 25000),
    37002: (1, 5, 1003, 25000),
    37003: (1, 5, 1005, 25000),
}

DEFAULT_SCIENCE_SPEC: Tuple[int, int, int, int] = (20, 5, 1002, 10000)


def get_gold_donate_cost(gold_done_today: int) -> int:
    """
    حساب تكلفة ضغطة التبرع بالذهب القادمة طبقاً لجدول gold_donation.lua:
    الضغطة #1 = 10 ذهب، #2 = 20 ذهب، ...، #15 وما بعدها = 150 ذهب.
    """
    next_idx = max(1, int(gold_done_today or 0) + 1)
    return min(next_idx, 15) * 10


# ── سجلات حراسة محلية عابرة للدورات (دون المساس بـ init_data) ──
_ALLIANCE_STATE_LOCK = threading.Lock()
_JOIN_COOLDOWN_UNTIL: Dict[str, int] = {}
# acct_key -> {"utc_day": int, "raw_minfo": int, "effective": int}
_GOLD_DONATE_TRACKER: Dict[str, Dict[str, int]] = {}
# acct_key -> {"remaining": int, "check_ts": int, "raw_count": int, "raw_check": int}
_FREE_DONATE_TRACKER: Dict[str, Dict[str, int]] = {}


# ════════════════════════════════════════════════════════════════════
#  كلاس المهمة (AllianceTask)
# ════════════════════════════════════════════════════════════════════

class AllianceTask(BaseTask):
    """
    مهمة التبرع لعلوم التحالف بالاعتماد الحصري على الذاكرة الحية (Zero-Query).
    """
    name = "alliance"

    def __init__(self, conn: GameConnection, config: dict = None):
        super().__init__(conn, config)

    def _get_account_guard_key(self) -> str:
        uid_str = str(getattr(self, "uid", "") or "").strip()
        if uid_str and uid_str != "0":
            return f"uid:{uid_str}"
        return f"email:{str(getattr(self, 'email', '') or '').strip().lower()}"

    def _get_sciencelist_obj(self) -> Optional[Dict[str, Any]]:
        """قراءة كائن sciencelist من الذاكرة الحية دون أي استعلام شبكي."""
        init_data = getattr(self.conn, "init_data", None) if hasattr(self, "conn") and self.conn else None
        if not isinstance(init_data, dict):
            return None
        ac = init_data.get("allianceCtrl")
        if isinstance(ac, dict) and isinstance(ac.get("sciencelist"), dict):
            return ac["sciencelist"]
        for v in init_data.values():
            if isinstance(v, dict) and isinstance(v.get("sciencelist"), dict):
                return v["sciencelist"]
        return None

    def _get_researching_sciid(self, sciencelist_obj: Dict[str, Any], now_ts: int) -> int:
        """استخراج معرف التقنية قيد البحث حالياً (إن وجدت) لمنع كود 7039/7036."""
        queue_map = sciencelist_obj.get("queue")
        if not isinstance(queue_map, dict):
            return 0
        for q_key, q_val in queue_map.items():
            if not isinstance(q_val, dict):
                continue
            q_data = q_val.get("data") if isinstance(q_val.get("data"), dict) else {}
            sci_id = self._safe_int(q_data.get("sciid") or q_val.get("sciid"), 0)
            if sci_id <= 0:
                continue
            start_t = self._safe_int(q_val.get("starttime"), 0)
            total_t = self._safe_int(q_val.get("totaltime"), 0)
            if start_t > 0 and total_t > 0 and now_ts >= start_t + total_t:
                continue
            if str(q_key) in ("SCIENCE_RESEARCH_QUEUE", "1", "research") or sci_id > 0:
                return sci_id
        return 0

    def _read_live_city_resources(self) -> Optional[Dict[int, int]]:
        """
        قراءة أرصدة موارد المدينة القابلة للصرف (reslist + saferes) من الذاكرة الحية.
        يعيد None إذا لم تكن بيانات الموارد متوفرة في cityCtrl بعد.
        """
        init_data = getattr(self.conn, "init_data", None) if hasattr(self, "conn") and self.conn else None
        if not isinstance(init_data, dict):
            return None
        city_ctrl = init_data.get("cityCtrl")
        if not isinstance(city_ctrl, dict):
            return None
        reslist = city_ctrl.get("reslist")
        saferes = city_ctrl.get("saferes")
        if not isinstance(reslist, dict) and not isinstance(saferes, dict):
            return None

        totals: Dict[int, int] = {}
        for res_id in (1002, 1003, 1005):
            k = str(res_id)
            val = 0
            if isinstance(reslist, dict) and reslist.get(k) is not None:
                try:
                    val += max(0, int(float(reslist[k])))
                except (ValueError, TypeError):
                    pass
            if isinstance(saferes, dict) and saferes.get(k) is not None:
                try:
                    val += max(0, int(float(saferes[k])))
                except (ValueError, TypeError):
                    pass
            totals[res_id] = val
        return totals

    @staticmethod
    def _is_science_item_donatable(
        item: Dict[str, Any],
        researching_sciid: int,
        blocked_sciids: Set[int],
        avail_resources: Optional[Dict[int, int]] = None,
    ) -> bool:
        """
        مطابقة فحص اللعبة الأصلي (allianceScienceInfoView.lua:406-413):
          isFull = (maxLv <= scidata.lv) or (maxStar <= scidata.star)
        مع فحص توفر المورد المطلوب عند التبرع المجاني.
        """
        if not isinstance(item, dict):
            return False
        try:
            sci_id = int(item.get("id", 0) or 0)
            lv = int(item.get("lv", 0) or 0)
            star = int(item.get("star", 0) or 0)
        except (ValueError, TypeError):
            return False

        if sci_id <= 0 or sci_id in blocked_sciids:
            return False
        if researching_sciid and sci_id == researching_sciid:
            return False

        max_lv, max_star, res_id, res_cost = ALLIANCE_SCIENCE_SPECS.get(sci_id, DEFAULT_SCIENCE_SPEC)
        if lv >= max_lv:
            return False
        if star >= max_star:
            return False

        if avail_resources is not None:
            if avail_resources.get(res_id, 0) < res_cost:
                return False

        return True

    def _select_donatable_science(
        self,
        now_ts: int,
        blocked_sciids: Set[int],
        preferred_sciid: Optional[int] = None,
        avail_resources: Optional[Dict[int, int]] = None,
    ) -> Optional[int]:
        """
        اختيار أفضل تقنية صالحة للتبرع من المجموعات المفتوحة في الذاكرة الحية:
          0. التقنية المخصصة من الإعدادات (إن كانت مفتوحة وصالحة للتبرع).
          1. التقنية الموصى بها من القائد (recommend=True) إن كانت صالحة وغير مكتملة النجوم.
          2. تقنية قيد التقدم الفعلي (star > 0 أو point > 0) وصالحة للتبرع.
          3. أي تقنية مفتوحة صالحة للتبرع.
        """
        sciencelist_obj = self._get_sciencelist_obj()
        if not isinstance(sciencelist_obj, dict):
            return None
        scilist = sciencelist_obj.get("scilist")
        if not isinstance(scilist, dict) or not scilist:
            return None

        researching_sciid = self._get_researching_sciid(sciencelist_obj, now_ts)

        # ترتيب المجموعات المفتوحة تصاعدياً لثبات السلوك
        sorted_groups = sorted(
            scilist.items(),
            key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 999,
        )

        # 0. التقنية المخصصة من الإعدادات (بشرط أن تكون مفتوحة وصالحة)
        if preferred_sciid and preferred_sciid > 0:
            for _, items in sorted_groups:
                if not isinstance(items, list):
                    continue
                for item in items:
                    if isinstance(item, dict) and self._safe_int(item.get("id"), 0) == preferred_sciid:
                        if self._is_science_item_donatable(item, researching_sciid, blocked_sciids, avail_resources):
                            return preferred_sciid
                        break

        # 1. التقنية الموصى بها من القائد (بشرط عدم امتلاء نجومها أو مستواها)
        for _, items in sorted_groups:
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict) and item.get("recommend"):
                    if self._is_science_item_donatable(item, researching_sciid, blocked_sciids, avail_resources):
                        return int(item["id"])

        # 2. تقنية قيد التقدم النشط (star > 0 أو point > 0)
        for _, items in sorted_groups:
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                if (self._safe_int(item.get("star"), 0) > 0 or self._safe_int(item.get("point"), 0) > 0):
                    if self._is_science_item_donatable(item, researching_sciid, blocked_sciids, avail_resources):
                        return int(item["id"])

        # 3. أي تقنية مفتوحة غير مكتملة
        for _, items in sorted_groups:
            if not isinstance(items, list):
                continue
            for item in items:
                if self._is_science_item_donatable(item, researching_sciid, blocked_sciids, avail_resources):
                    return int(item["id"])

        return None

    def _find_recommended_science(self) -> Optional[int]:
        """للتوافق الخلفي: يعيد أفضل تقنية صالحة للتبرع من الذاكرة الحية."""
        return self._select_donatable_science(
            now_ts=self.get_server_now(),
            blocked_sciids=set(),
        )

    def _compute_free_donations_available(self, acct_key: str, minfo: Dict[str, Any], now_ts: int) -> int:
        """
        حساب التبرعات المجانية المتاحة بالاعتماد على توقيت السيرفر الحي (فرصة كل 720 ثانية حتى 20).
        يراعي تحديثات الذاكرة الحية كما يحفظ حارساً محلياً لمنع التكرار إن لم تتحدث minfo.
        """
        raw_count = max(0, min(MAX_FREE_DONATE_CHARGES, self._safe_int(minfo.get("donateCount"), 0)))
        raw_check = max(0, self._safe_int(minfo.get("donateResCountCheckTime"), 0))

        with _ALLIANCE_STATE_LOCK:
            rec = _FREE_DONATE_TRACKER.get(acct_key)
            if rec is not None and rec.get("raw_count") == raw_count and rec.get("raw_check") == raw_check:
                base_count = rec["remaining"]
                check_ts = rec["check_ts"]
            else:
                base_count = raw_count
                check_ts = raw_check

        if base_count >= MAX_FREE_DONATE_CHARGES:
            return MAX_FREE_DONATE_CHARGES
        if check_ts > 0:
            elapsed = max(0, now_ts - check_ts)
            recharged = elapsed // DONATE_RECHARGE_INTERVAL_SEC
            return min(MAX_FREE_DONATE_CHARGES, base_count + recharged)
        return base_count

    def _compute_gold_donations_done_today(self, acct_key: str, minfo: Dict[str, Any], utc_day: int) -> int:
        """
        حساب عدد تبرعات الذهب المنفذة اليوم مع:
          - احترام عداد السيرفر في minfo.donateGlodCount.
          - تصفير العداد المحلي تلقائياً عند دخول يوم UTC جديد للجلسات المتصلة دون استعلام.
        """
        raw_gold = max(0, self._safe_int(minfo.get("donateGlodCount"), 0))
        with _ALLIANCE_STATE_LOCK:
            rec = _GOLD_DONATE_TRACKER.get(acct_key)
            if rec is None:
                _GOLD_DONATE_TRACKER[acct_key] = {
                    "utc_day": utc_day,
                    "raw_minfo": raw_gold,
                    "effective": raw_gold,
                }
                return raw_gold

            if utc_day > rec["utc_day"]:
                # يوم سيرفر جديد: إذا لم يتغير الرقم الخام منذ الأمس فهو عداد الأمس قبل التصفير
                new_eff = 0 if raw_gold == rec["raw_minfo"] else raw_gold
                _GOLD_DONATE_TRACKER[acct_key] = {
                    "utc_day": utc_day,
                    "raw_minfo": raw_gold,
                    "effective": new_eff,
                }
                return new_eff

            # نفس اليوم: نأخذ الأعلى بين عداد السيرفر الحي والعداد المحلي المؤكد
            if raw_gold != rec["raw_minfo"]:
                eff = max(rec["effective"], raw_gold)
                rec["raw_minfo"] = raw_gold
                rec["effective"] = eff
            return rec["effective"]

    async def run(self) -> TaskResult:
        cfg = self.config
        acct_key = self._get_account_guard_key()
        now_ts = self.get_server_now()
        utc_day = int(now_ts // 86400)

        # 1. التحقق من عضوية التحالف من الذاكرة الحية (صفر استعلامات)
        alliance_info = self.get_alliance_info()
        alliance_id = alliance_info.get("aid", 0)
        join_time = alliance_info.get("join_time", 0)
        first_join_time = alliance_info.get("first_join_time", 0)

        alliance_ctrl = self.conn.init_data.get("allianceCtrl", {}) if isinstance(self.conn.init_data, dict) else {}
        if alliance_id <= 0:
            self.log.info("ℹ️ القلعة ليست عضواً في أي تحالف — تم تجاوز التبرع.")
            return TaskResult.ok(
                "القلعة ليست عضواً في تحالف",
                status="no_alliance",
                retry_after=7200,
            )

        # 2. بوابة مهلة الانضمام للتحالف الجديد (منع كود 7031 — إعفاء أول تحالف في تاريخ القلعة)
        is_first_alliance = (first_join_time > 0 and first_join_time == join_time)
        if not is_first_alliance:
            with _ALLIANCE_STATE_LOCK:
                cd_until = _JOIN_COOLDOWN_UNTIL.get(acct_key, 0)
                if cd_until and now_ts >= cd_until:
                    _JOIN_COOLDOWN_UNTIL.pop(acct_key, None)
                    cd_until = 0

            join_ready_ts = (join_time + JOIN_DONATE_COOLDOWN_SEC) if join_time > 0 else 0
            effective_ready_ts = max(cd_until, join_ready_ts)
            if now_ts < effective_ready_ts:
                wait_sec = max(15, (effective_ready_ts - now_ts) + 10)
                msg = (
                    f"القلعة منضمة حديثاً للتحالف — تأجيل التبرع {wait_sec // 60} دقيقة "
                    f"حتى انتهاء مهلة الانضمام"
                )
                self.log.info(f"⏳ [التحالف] {msg}.")
                return TaskResult.ok(msg, status="join_cooldown", retry_after=wait_sec)

        # 3. التحقق من توفر شجرة علوم التحالف في الذاكرة الحية (صفر استعلامات — منع السقوط الأعمى)
        sciencelist_obj = self._get_sciencelist_obj()
        scilist_map = sciencelist_obj.get("scilist") if isinstance(sciencelist_obj, dict) else None
        if not isinstance(scilist_map, dict) or not scilist_map:
            msg = "بيانات علوم التحالف غير متوفرة بعد في الذاكرة الحية — تم التخطي دون استعلام"
            self.log.info(f"⏭️ [التحالف] {msg}.")
            return TaskResult.ok(msg, status="sync_pending", retry_after=1800)

        member_obj = (
            (alliance_ctrl.get("memberinfo") or alliance_ctrl.get("ownermemberinfo") or {})
            if isinstance(alliance_ctrl, dict)
            else {}
        )
        minfo = member_obj.get("minfo", {}) if isinstance(member_obj, dict) else {}

        free_available = self._compute_free_donations_available(acct_key, minfo, now_ts)
        gold_done = self._compute_gold_donations_done_today(acct_key, minfo, utc_day)
        target_gold_donations = min(10, max(0, self._safe_int(cfg.get("gold_donations"), 0)))
        remaining_gold_donations = max(0, target_gold_donations - gold_done)

        self.log.debug(
            f"📊 التبرع المتاح: {free_available}/{MAX_FREE_DONATE_CHARGES} مجاني | "
            f"ذهب اليوم: {gold_done}/{target_gold_donations}"
        )

        custom_sciid = self._safe_int(cfg.get("sciid"), 0) or None
        blocked_sciids: Set[int] = set()

        total_donated_free = 0
        total_donated_gold = 0
        total_honor_earned = 0
        total_scipoints = 0
        last_used_sciid = 0

        # تتبع محلي مزدوج الحماية للموارد والذهب (في حال تأخر إشعار الخصم لحظياً بين النقرات)
        initial_res_snapshot = self._read_live_city_resources()
        local_res_cap: Optional[Dict[int, int]] = dict(initial_res_snapshot) if initial_res_snapshot is not None else None

        # 4. تنفيذ التبرعات المجانية بالمتاح (donatetype: 2)
        if free_available > 0:
            for i in range(free_available):
                loop_now = self.get_server_now()
                live_res = self._read_live_city_resources()
                if live_res is not None and local_res_cap is not None:
                    eff_res = {k: min(live_res.get(k, 0), local_res_cap.get(k, 0)) for k in (1002, 1003, 1005)}
                else:
                    eff_res = live_res if live_res is not None else local_res_cap

                target_sciid = self._select_donatable_science(
                    now_ts=loop_now,
                    blocked_sciids=blocked_sciids,
                    preferred_sciid=custom_sciid,
                    avail_resources=eff_res,
                )
                if not target_sciid:
                    # نميّز بين امتلاء كل الأبحاث وبين نقص الموارد للأبحاث المفتوحة
                    any_open_without_res = (
                        eff_res is not None
                        and self._select_donatable_science(
                            now_ts=loop_now,
                            blocked_sciids=blocked_sciids,
                            preferred_sciid=custom_sciid,
                            avail_resources=None,
                        ) is not None
                    )
                    if any_open_without_res:
                        self.log.info("⏭️ [التحالف] موارد القلعة غير كافية للتبرع المجاني حالياً — توقف آمن.")
                    else:
                        self.log.info("ℹ️ [التحالف] لا توجد تقنية مفتوحة تقبل التبرع حالياً (النجوم أو المستويات مكتملة).")
                    break

                if target_sciid != last_used_sciid:
                    self.log.info(f"🎯 التقنية المختارة للتبرع: #{target_sciid}")
                    last_used_sciid = target_sciid

                r_donate = await self.conn.query("1010", "48", {
                    "sciid": target_sciid,
                    "donatetype": DONATE_TYPE_FREE,
                }, timeout=8)

                if r_donate and str(r_donate.get("err", "0")) == "0":
                    total_donated_free += 1
                    ret_d = (r_donate.get("data") or {}).get("retdata") or {}
                    get_info = ret_d.get("get") if isinstance(ret_d.get("get"), dict) else {}
                    total_honor_earned += self._safe_int(get_info.get("honor"), 0)
                    total_scipoints += self._safe_int(get_info.get("scipoint"), 0)

                    _, _, res_id, res_cost = ALLIANCE_SCIENCE_SPECS.get(target_sciid, DEFAULT_SCIENCE_SPEC)
                    if local_res_cap is not None:
                        local_res_cap[res_id] = max(0, local_res_cap.get(res_id, 0) - res_cost)

                    # تحديث الحارس المحلي للتبرع المجاني
                    cur_minfo = (
                        ((self.conn.init_data.get("allianceCtrl") or {}).get("memberinfo") or {}).get("minfo")
                        or ((self.conn.init_data.get("allianceCtrl") or {}).get("ownermemberinfo") or {}).get("minfo")
                        or {}
                    )
                    new_rem = max(0, free_available - total_donated_free)
                    with _ALLIANCE_STATE_LOCK:
                        _FREE_DONATE_TRACKER[acct_key] = {
                            "remaining": new_rem,
                            "check_ts": self._safe_int(cur_minfo.get("donateResCountCheckTime"), loop_now) or loop_now,
                            "raw_count": self._safe_int(cur_minfo.get("donateCount"), 0),
                            "raw_check": self._safe_int(cur_minfo.get("donateResCountCheckTime"), 0),
                        }
                else:
                    err_code = str(r_donate.get("err", "unknown")) if r_donate else "timeout"
                    if err_code in ("7036", "7037", "7039", "7030"):
                        # امتلأت النجوم في نفس اللحظة بتبرع عضو آخر — نستبعد التقنية ونكمل لغيرها إن وجدت
                        blocked_sciids.add(target_sciid)
                        self.log.info(f"🔄 التقنية #{target_sciid} امتلأت للتو (كود {err_code}) — البحث عن تقنية بديلة...")
                        continue
                    if err_code == "7031":
                        cd_target = max(loop_now + JOIN_DONATE_COOLDOWN_SEC, join_time + LEGACY_JOIN_DONATE_COOLDOWN_SEC)
                        with _ALLIANCE_STATE_LOCK:
                            _JOIN_COOLDOWN_UNTIL[acct_key] = cd_target
                        msg = "مهلة الانضمام للتحالف الجديد لا تزال سارية — تم تأجيل التبرع"
                        self.log.info(f"⏳ [التحالف] {msg}.")
                        return TaskResult.ok(msg, status="join_cooldown", retry_after=max(60, cd_target - loop_now))
                    if err_code == "7032":
                        with _ALLIANCE_STATE_LOCK:
                            _FREE_DONATE_TRACKER[acct_key] = {
                                "remaining": 0,
                                "check_ts": loop_now,
                                "raw_count": self._safe_int(minfo.get("donateCount"), 0),
                                "raw_check": self._safe_int(minfo.get("donateResCountCheckTime"), 0),
                            }
                    self.log.warning(f"⚠️ توقف التبرع المجاني عند المحاولة {i + 1} (كود: {err_code})")
                    break

                await asyncio.sleep(round(random.uniform(*DONATE_DELAY_RANGE), 2))
        else:
            self.log.info("ℹ️ رصيد التبرعات المجانية مستهلك حالياً (0/20) — بانتظار التجديد.")

        # 5. التبرع بالذهب بحد أقصى يومي ومع فحص رصيد الذهب قبل كل ضغطة (donatetype: 1)
        if remaining_gold_donations > 0:
            if not self.has_lord_gold_data():
                self.log.info("⏭️ [التحالف] بيانات رصيد الذهب غير متوفرة بعد في الذاكرة الحية — تخطي تبرع الذهب.")
            else:
                local_gold_cap = self.get_lord_gold()
                for i in range(remaining_gold_donations):
                    loop_now = self.get_server_now()
                    eff_gold = min(self.get_lord_gold(), local_gold_cap)
                    next_gold_cost = get_gold_donate_cost(gold_done)

                    if eff_gold < next_gold_cost:
                        self.log.info(
                            f"⏭️ [التحالف] رصيد الذهب ({eff_gold:,}) أقل من تكلفة التبرع القادم "
                            f"({next_gold_cost} ذهب) — توقف آمن دون إرسال طلب."
                        )
                        break

                    target_sciid = self._select_donatable_science(
                        now_ts=loop_now,
                        blocked_sciids=blocked_sciids,
                        preferred_sciid=custom_sciid,
                        avail_resources=None,
                    )
                    if not target_sciid:
                        self.log.info("ℹ️ [التحالف] لا توجد تقنية مفتوحة تقبل التبرع بالذهب حالياً.")
                        break

                    r_gdonate = await self.conn.query("1010", "48", {
                        "sciid": target_sciid,
                        "donatetype": DONATE_TYPE_GOLD,
                    }, timeout=8)

                    if r_gdonate and str(r_gdonate.get("err", "0")) == "0":
                        total_donated_gold += 1
                        gold_done += 1
                        local_gold_cap = max(0, eff_gold - next_gold_cost)

                        ret_d = (r_gdonate.get("data") or {}).get("retdata") or {}
                        get_info = ret_d.get("get") if isinstance(ret_d.get("get"), dict) else {}
                        total_honor_earned += self._safe_int(get_info.get("honor"), 0)
                        total_scipoints += self._safe_int(get_info.get("scipoint"), 0)
                        last_used_sciid = target_sciid

                        cur_minfo = (
                            ((self.conn.init_data.get("allianceCtrl") or {}).get("memberinfo") or {}).get("minfo")
                            or ((self.conn.init_data.get("allianceCtrl") or {}).get("ownermemberinfo") or {}).get("minfo")
                            or {}
                        )
                        raw_srv_gold_cnt = self._safe_int(cur_minfo.get("donateGlodCount"), gold_done)
                        gold_done = max(gold_done, raw_srv_gold_cnt)
                        with _ALLIANCE_STATE_LOCK:
                            _GOLD_DONATE_TRACKER[acct_key] = {
                                "utc_day": int(loop_now // 86400),
                                "raw_minfo": self._safe_int(cur_minfo.get("donateGlodCount"), 0),
                                "effective": gold_done,
                            }
                    else:
                        err_code = str(r_gdonate.get("err", "unknown")) if r_gdonate else "timeout"
                        if err_code in ("7036", "7037", "7039", "7030"):
                            blocked_sciids.add(target_sciid)
                            continue
                        if err_code == "7031":
                            cd_target = max(loop_now + JOIN_DONATE_COOLDOWN_SEC, join_time + LEGACY_JOIN_DONATE_COOLDOWN_SEC)
                            with _ALLIANCE_STATE_LOCK:
                                _JOIN_COOLDOWN_UNTIL[acct_key] = cd_target
                            break
                        self.log.warning(f"⚠️ توقف التبرع بالذهب عند المحاولة {i + 1} (كود: {err_code})")
                        break

                    await asyncio.sleep(round(random.uniform(*DONATE_DELAY_RANGE), 2))
        elif target_gold_donations > 0:
            self.log.info(f"ℹ️ اكتمل الحد اليومي المحدد للتبرع بالذهب ({gold_done}/{target_gold_donations}).")

        if total_donated_free == 0 and total_donated_gold == 0:
            any_donatable = self._select_donatable_science(
                now_ts=self.get_server_now(),
                blocked_sciids=blocked_sciids,
                preferred_sciid=custom_sciid,
                avail_resources=None,
            )
            if any_donatable is None:
                return TaskResult.ok(
                    "جميع تقنيات التحالف المتاحة مكتملة النجوم أو المستوى حالياً",
                    status="no_donatable_science",
                    retry_after=1800,
                )

        summary_msg = f"تم إنجاز {total_donated_free} تبرع مجاني + {total_donated_gold} تبرع ذهب (شرف +{total_honor_earned:,})"
        return TaskResult.ok(
            summary_msg,
            status="donated",
            free_donated=total_donated_free,
            gold_donated=total_donated_gold,
            honor_earned=total_honor_earned,
            sci_points=total_scipoints,
            sciid=last_used_sciid,
        )


# ════════════════════════════════════════════════════════════════════
#  التشغيل المباشر كملف مستقل
# ════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Empire Alliance Science Donation Task — مهمة التبرع لعلوم التحالف")
    parser.add_argument("--email", "-e", help="البريد الإلكتروني للحساب")
    parser.add_argument("--gold", "-g", type=int, default=0,
                        help="عدد مرات التبرع بالذهب يومياً [افتراضي: 0 = بدون تبرع بالذهب]")
    parser.add_argument("--sciid", "-s", type=int, default=None,
                        help="معرف التقنية المخصص للتبرع [افتراضي: اكتشاف التقنية الموصى بها تلقائياً]")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s][%(levelname)s] %(message)s",
        datefmt="%H:%M:%S"
    )

    from core.session_manager import SessionManager

    async def _main():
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

        conn = GameConnection(acc)
        if not await conn.connect():
            print("❌ فشل الاتصال بالسيرفر!")
            return

        for _ in range(12):
            await asyncio.sleep(1.0)
            if len(conn.init_data) > 0:
                break

        task_cfg = {
            "gold_donations": args.gold,
            "sciid": args.sciid,
        }

        task = AllianceTask(conn, task_cfg)
        await task.on_start()
        result = await task.run()

        print(f"\n📊 النتيجة النهائية: {result.message} | تفاصيل: {result.data}")
        await conn.close()

    asyncio.run(_main())
