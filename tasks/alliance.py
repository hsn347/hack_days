# -*- coding: utf-8 -*-
"""
tasks/alliance.py — مهمة التحالف: التبرع لعلوم التحالف ومساعدة الأعضاء
══════════════════════════════════════════════════════════════════════════════════════

دورة عمل المهمة:
  1. التحقق من عضوية التحالف (تجاوز آمن إذا لم تكن القلعة في تحالف).
  2. تقديم المساعدة لطلبات الأعضاء المتاحة (1012/1 و 1012/2).
  3. استعلام رصيد التبرعات المتاحة وموعد التجديد (1010/81).
  4. الاكتشاف التلقائي للتقنية الموصى بها من قائد التحالف (recommend=True).
  5. تنفيذ التبرعات المجانية بالمتاح حتى 20 مرة (1010/48 | donatetype: 2).
  6. التبرع بالذهب إذا حُدد عدد مرات مخصص من Firebase (donatetype: 1).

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
import copy
import json
import logging
import random
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from tasks.base_task import BaseTask, TaskResult
from game_client import GameConnection


# ════════════════════════════════════════════════════════════════════
#  ثوابت التبرع وحالة الذاكرة الدقيقة عبر الدورات
# ════════════════════════════════════════════════════════════════════

DONATE_TYPE_GOLD = 1             # التبرع بالذهب
DONATE_TYPE_FREE = 2             # التبرع المجاني بالموارد العادية
DONATE_RECHARGE_SEC = 720        # نقطة تبرع واحدة كل 12 دقيقة (720 ثانية)
MAX_FREE_DONATIONS = 20          # الحد الأقصى لتراكم التبرعات المجانية
MAX_GOLD_DONATIONS = 10          # الحد الأقصى اليومي للتبرع بالذهب
MIN_GOLD_PER_DONATION = 20       # الحد الأدنى المؤكد لتكلفة أول تبرع بالذهب
CLOCK_SAFETY_MARGIN_SEC = 3      # هامش أمان زمني على حدود الـ 720 ثانية
DONATE_DELAY_RANGE = (1.6, 2.9)  # فاصل بشري عشوائي بين طلبات التبرع لمنع رصد البوت

# أسقف المستويات القصوى المؤكدة من لقطات التحالفات المكتملة في السيرفر (ما عداها سقفه 20)
KNOWN_TECH_MAX_LEVELS: Dict[int, int] = {
    31001: 4,
    31002: 10,
    31003: 5,
    31005: 5,
    32009: 10,
    32011: 10,
    33001: 10,
    33002: 10,
    33003: 10,
    35001: 10,
    35002: 10,
    35003: 10,
    35005: 5,
}

_ALLIANCE_DONATE_LOCK = threading.Lock()
# حفظ آخر توقيت تبرع فعلي ورصيد متبقٍ لكل قلعة: account_key -> {"aid": int, "ref_ts": int, "left": int}
_LAST_DONATE_STATE: Dict[str, Dict[str, int]] = {}
# حفظ التقنيات التي رفضها السيرفر بامتلاء/قفل عند نفس (lv, star): (aid, sciid) -> (lv, star)
_REJECTED_SCI_STATE: Dict[Tuple[int, int], Tuple[int, int]] = {}
# حفظ حاجز نقص الذهب عند خطوة معينة: account_key -> (gold_done_step, failed_gold_balance)
_GOLD_FAIL_FLOOR: Dict[str, Tuple[int, int]] = {}
# حفظ بصمة الموارد عند رفض err=2: account_key -> (sciid, (r1002, r1003, r1004, r1005))
_RES_FAIL_SNAPSHOT: Dict[str, Tuple[int, Tuple[int, int, int, int]]] = {}


# ════════════════════════════════════════════════════════════════════
#  كلاس المهمة (AllianceTask)
# ════════════════════════════════════════════════════════════════════

class AllianceTask(BaseTask):
    """
    مهمة التبرع لعلوم التحالف مع الاعتماد الدقيق على توقيت آخر تبرع وحماية الذهب والموارد.
    """
    name = "alliance"

    def __init__(self, conn: GameConnection, config: dict = None):
        super().__init__(conn, config)

    def _account_key(self) -> str:
        uid = getattr(getattr(self.conn, "creds", None), "uid", None) or getattr(self.conn, "uid", None)
        if uid not in (None, "", 0, "0"):
            return f"uid:{str(uid).strip()}"
        init_data = getattr(self.conn, "init_data", {})
        if isinstance(init_data, dict):
            base = (init_data.get("lordInfoCtrl") or {}).get("base", {})
            if isinstance(base, dict) and base.get("uid") not in (None, "", 0, "0"):
                return f"uid:{str(base['uid']).strip()}"
        if getattr(self, "email", ""):
            return f"email:{self.email}"
        return f"conn:{id(self.conn)}"

    def _resolve_server_now(self, resp: Optional[Dict[str, Any]] = None) -> int:
        mem_eng = getattr(self.conn, "memory_engine", None)
        init_data = getattr(self.conn, "init_data", None)

        if isinstance(resp, dict):
            pkt_t = resp.get("time")
            if isinstance(pkt_t, (int, float)) and not isinstance(pkt_t, bool):
                ts = float(pkt_t)
                if ts > 1_000_000_000_000.0:
                    ts /= 1000.0
                if ts > 1_000_000_000.0:
                    if mem_eng is not None and hasattr(mem_eng, "_record_server_time"):
                        try:
                            mem_eng._record_server_time(ts)
                        except Exception:
                            pass
                    if isinstance(init_data, dict):
                        init_data["timeCtrl"] = ts
                    return int(ts)

        if mem_eng is not None and hasattr(mem_eng, "get_server_now"):
            try:
                srv_now = float(mem_eng.get_server_now())
                if srv_now > 1_000_000_000.0:
                    return int(srv_now)
            except Exception:
                pass

        if isinstance(init_data, dict):
            tc = init_data.get("timeCtrl")
            if isinstance(tc, (int, float)) and not isinstance(tc, bool):
                ts = float(tc)
                if ts > 1_000_000_000_000.0:
                    ts /= 1000.0
                if ts > 1_000_000_000_000.0 or ts > 1_000_000_000.0:
                    return int(ts)

        return int(time.time())

    def _extract_alliance_id_and_minfo(self) -> Tuple[int, Dict[str, Any]]:
        init_data = getattr(self.conn, "init_data", {})
        if not isinstance(init_data, dict):
            return 0, {}

        alliance_ctrl = init_data.get("allianceCtrl", {})
        alliance_id = 0
        minfo: Dict[str, Any] = {}

        if isinstance(alliance_ctrl, dict) and alliance_ctrl:
            member_obj = alliance_ctrl.get("memberinfo") or alliance_ctrl.get("ownermemberinfo") or {}
            if isinstance(member_obj, dict) and isinstance(member_obj.get("minfo"), dict):
                minfo = member_obj["minfo"]
                try:
                    alliance_id = int(minfo.get("aid", 0) or 0)
                except (TypeError, ValueError):
                    alliance_id = 0

            if alliance_id <= 0:
                ainfo = alliance_ctrl.get("allianceInfo", {})
                if isinstance(ainfo, dict):
                    prop = ainfo.get("property", {}) if isinstance(ainfo.get("property"), dict) else {}
                    raw_aid = ainfo.get("aid") or prop.get("aid") or 0
                    try:
                        alliance_id = int(raw_aid or 0)
                    except (TypeError, ValueError):
                        alliance_id = 0

        if alliance_id <= 0:
            lord_data = init_data.get("lord", {})
            if isinstance(lord_data, dict):
                try:
                    alliance_id = int(lord_data.get("alliance", 0) or 0)
                except (TypeError, ValueError):
                    alliance_id = 0

        return alliance_id, minfo

    def _get_gold_balance(self) -> int:
        init_data = getattr(self.conn, "init_data", {})
        if isinstance(init_data, dict):
            base = (init_data.get("lordInfoCtrl") or {}).get("base", {})
            if isinstance(base, dict) and base.get("gold") is not None:
                try:
                    return max(0, int(float(base.get("gold", 0) or 0)))
                except (TypeError, ValueError):
                    pass
        return 0

    def _get_primary_resources_tuple(self) -> Optional[Tuple[int, int, int, int]]:
        init_data = getattr(self.conn, "init_data", {})
        if not isinstance(init_data, dict):
            return None
        reslist = (init_data.get("cityCtrl") or {}).get("reslist")
        if not isinstance(reslist, dict) or not reslist:
            return None
        vals: List[int] = []
        for k in ("1002", "1003", "1004", "1005"):
            try:
                vals.append(max(0, int(float(reslist.get(k, 0) or 0))))
            except (TypeError, ValueError):
                vals.append(0)
        return (vals[0], vals[1], vals[2], vals[3])

    @staticmethod
    def _is_donate_cooldown_locked(minfo: Dict[str, Any], srv_now: int) -> bool:
        try:
            lock_flag = int(minfo.get("donateLock", 0) or 0)
        except (TypeError, ValueError):
            lock_flag = 1 if bool(minfo.get("donateLock")) else 0
        if lock_flag == 0:
            return False

        donate_cd = minfo.get("donateCD")
        if isinstance(donate_cd, dict) and donate_cd:
            for k in ("endtime", "endTime", "cdTime", "time"):
                if k in donate_cd:
                    try:
                        end_ts = int(float(donate_cd[k] or 0))
                        if end_ts > 1_000_000_000 and srv_now >= end_ts:
                            return False
                    except (TypeError, ValueError):
                        pass
        elif isinstance(donate_cd, (int, float)) and not isinstance(donate_cd, bool):
            end_ts = int(donate_cd)
            if end_ts > 1_000_000_000 and srv_now >= end_ts:
                return False
        return True

    def _extract_science_containers(self) -> Tuple[Optional[Dict[str, Any]], int, Dict[int, Tuple[int, int]]]:
        """استخراج (scilist, researching_sciid, map_id_to_lv_star) من الذاكرة الحية."""
        scilist = None
        researching_sciid = 0
        init_data = getattr(self.conn, "init_data", {})
        if isinstance(init_data, dict):
            for v in init_data.values():
                if isinstance(v, dict) and "sciencelist" in v and isinstance(v["sciencelist"], dict):
                    sl_wrap = v["sciencelist"]
                    scilist = sl_wrap.get("scilist")
                    q_wrap = sl_wrap.get("queue", {})
                    if isinstance(q_wrap, dict):
                        srq = q_wrap.get("SCIENCE_RESEARCH_QUEUE", {})
                        if isinstance(srq, dict):
                            q_data = srq.get("data", {})
                            if isinstance(q_data, dict) and q_data.get("sciid"):
                                try:
                                    researching_sciid = int(q_data["sciid"])
                                except (TypeError, ValueError):
                                    researching_sciid = 0
                    break

        meta_map: Dict[int, Tuple[int, int]] = {}
        if isinstance(scilist, dict):
            for items in scilist.values():
                if isinstance(items, list):
                    for it in items:
                        if isinstance(it, dict) and it.get("id"):
                            try:
                                sid = int(it["id"])
                                lv = int(it.get("lv", 0) or 0)
                                star = int(it.get("star", 0) or 0)
                                meta_map[sid] = (lv, star)
                            except (TypeError, ValueError):
                                pass
        return scilist if isinstance(scilist, dict) else None, researching_sciid, meta_map

    def _get_eligible_sciences(self, alliance_id: int = 0, custom_sciid: Any = None) -> List[Tuple[int, str, int]]:
        """
        بناء قائمة مرتبة بجميع التقنيات الصالحة فعلياً للتبرع: [(sci_id, reason_label, lv), ...]
        تستبعد قطعياً:
          1. التقنية الموجودة حالياً في طابور البحث SCIENCE_RESEARCH_QUEUE.
          2. أي تقنية بلغت سقف مستواها الأقصى (20 أو السقف الخاص المثبت في KNOWN_TECH_MAX_LEVELS).
          3. أي تقنية امتلأت نجومها (star >= 5 و point == 0) بانتظار بدء البحث من القائد.
          4. التقنيات المقفلة (lv == 0 و star == 0 و point == 0) عند عدم وجود توصية أو نقاط.
          5. أي تقنية رفضها السيرفر لنفس التحالف عند نفس حالة (lv, star).
        """
        scilist, researching_sciid, _ = self._extract_science_containers()
        if not scilist:
            self.log.warning("لم يتم العثور على بيانات علوم التحالف في الحساب.")
            return []

        all_items: List[Dict[str, Any]] = []
        by_id: Dict[int, Dict[str, Any]] = {}
        for cat in sorted(scilist.keys(), key=lambda x: int(x) if str(x).isdigit() else str(x)):
            items = scilist.get(cat)
            if isinstance(items, list):
                for it in items:
                    if isinstance(it, dict) and it.get("id"):
                        try:
                            sid = int(it["id"])
                        except (TypeError, ValueError):
                            continue
                        if sid > 0 and sid not in by_id:
                            by_id[sid] = it
                            all_items.append(it)

        def _is_item_donatable(it: Dict[str, Any], allow_zero_pt_unlocked: bool) -> bool:
            sid = int(it.get("id", 0) or 0)
            if sid <= 0 or sid == researching_sciid:
                return False
            lv = int(it.get("lv", 0) or 0)
            star = int(it.get("star", 0) or 0)
            pt = int(it.get("point", 0) or 0)
            max_lv = KNOWN_TECH_MAX_LEVELS.get(sid, 20)
            if lv >= max_lv:
                return False
            # ممتلئة النجوم الخمس وبانتظار ضغط القائد على بدء البحث
            if star >= 5 and pt <= 0:
                return False
            if alliance_id > 0:
                with _ALLIANCE_DONATE_LOCK:
                    rej_state = _REJECTED_SCI_STATE.get((alliance_id, sid))
                    if rej_state is not None:
                        if rej_state == (lv, star):
                            return False
                        _REJECTED_SCI_STATE.pop((alliance_id, sid), None)
            if not allow_zero_pt_unlocked and pt <= 0 and star <= 0 and not it.get("recommend"):
                return False
            return True

        candidates: List[Tuple[int, str, int]] = []
        seen: Set[int] = set()

        # 0. تقنية مخصصة من الإعدادات إن كانت صالحة ومفتوحة
        if custom_sciid is not None and str(custom_sciid).strip() not in ("", "0", "None"):
            try:
                c_id = int(custom_sciid)
                if c_id in by_id and _is_item_donatable(by_id[c_id], allow_zero_pt_unlocked=True):
                    lv_c = int(by_id[c_id].get("lv", 0) or 0)
                    candidates.append((c_id, "مخصصة", lv_c))
                    seen.add(c_id)
            except (TypeError, ValueError):
                pass

        # 1. جميع التقنيات الموصى بها (recommend=True) الصالحة — الأقل نجوماً أولاً لتفادي وشك الإغلاق
        rec_items = [
            it for it in all_items
            if it.get("recommend") and _is_item_donatable(it, allow_zero_pt_unlocked=True)
        ]
        rec_items.sort(key=lambda x: (1 if int(x.get("star", 0) or 0) >= 4 else 0, int(x.get("id", 0))))
        for it in rec_items:
            sid = int(it["id"])
            if sid not in seen:
                candidates.append((sid, "موصى بها", int(it.get("lv", 0) or 0)))
                seen.add(sid)

        # 2. التقنيات النشطة ذات point > 0 (مثبتة يقيناً بأنها مفتوحة ودون السقف ودون امتلاء النجوم)
        pt_items = [
            it for it in all_items
            if int(it.get("point", 0) or 0) > 0 and _is_item_donatable(it, allow_zero_pt_unlocked=False)
        ]
        for it in pt_items:
            sid = int(it["id"])
            if sid not in seen:
                candidates.append((sid, "قيد التطوير النشط", int(it.get("lv", 0) or 0)))
                seen.add(sid)

        # 3. التقنيات المفتوحة جزئياً (1 <= star < 5)
        star_items = [
            it for it in all_items
            if 1 <= int(it.get("star", 0) or 0) < 5 and _is_item_donatable(it, allow_zero_pt_unlocked=True)
        ]
        for it in star_items:
            sid = int(it["id"])
            if sid not in seen:
                candidates.append((sid, "مفتوحة بنجوم جزئية", int(it.get("lv", 0) or 0)))
                seen.add(sid)

        # 4. ملاذ أخير آمن فقط للتقنيات المفتوحة فعلياً (lv > 0 ودون سقفها الأقصى الحقيقي — يستبعد lv=0 و31001 المكتملة)
        unlocked_items = [
            it for it in all_items
            if int(it.get("lv", 0) or 0) > 0 and _is_item_donatable(it, allow_zero_pt_unlocked=True)
        ]
        for it in unlocked_items:
            sid = int(it["id"])
            if sid not in seen:
                candidates.append((sid, "مفتوحة بديلة", int(it.get("lv", 0) or 0)))
                seen.add(sid)

        return candidates

    def _find_recommended_science(self) -> Optional[int]:
        """يكتشف التقنية الأنسب والصالحة فعلياً للتبرع."""
        alliance_id, _ = self._extract_alliance_id_and_minfo()
        candidates = self._get_eligible_sciences(alliance_id=alliance_id)
        if not candidates:
            return None
        sci_id, reason_lbl, lv = candidates[0]
        self.log.info(f"🎯 تم اختيار التقنية ({reason_lbl}) للتبرع: ID={sci_id} (المستوى={lv})")
        return sci_id

    @staticmethod
    def _extract_retdata_dict(resp: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not isinstance(resp, dict):
            return {}
        data = resp.get("data")
        if isinstance(data, dict):
            if isinstance(data.get("retdata"), dict):
                return data["retdata"]
            return data
        if isinstance(resp.get("retdata"), dict):
            return resp["retdata"]
        return {}

    async def _ensure_sciencelist_loaded(self) -> None:
        """يجلب قائمة علوم التحالف عبر 1010/75 فقط إذا كانت غائبة من الذاكرة الحية."""
        scilist, _, _ = self._extract_science_containers()
        if scilist:
            return
        try:
            r_sci = await self.conn.query("1010", "75", {}, timeout=6)
            self._resolve_server_now(r_sci)
            if r_sci and str(r_sci.get("err", "-1")) == "0":
                ret = self._extract_retdata_dict(r_sci)
                if isinstance(ret, dict) and ("scilist" in ret or "queue" in ret):
                    ac = self.conn.init_data.setdefault("allianceCtrl", {})
                    if isinstance(ac, dict):
                        ac["sciencelist"] = copy.deepcopy(ret)
        except Exception as ex:
            self.log.debug(f"تعذر استعلام قائمة علوم التحالف 1010/75: {ex}")

    async def run(self) -> TaskResult:
        cfg = self.config or {}
        acc_key = self._account_key()

        # 1. التحقق الصارم من عضوية التحالف الحقيقية
        alliance_id, minfo = self._extract_alliance_id_and_minfo()
        if alliance_id <= 0:
            self.log.info("ℹ️ القلعة ليست عضواً في أي تحالف — تم تجاوز التبرع.")
            return TaskResult.ok(
                "القلعة ليست عضواً في تحالف",
                status="no_alliance",
                retry_after=7200
            )

        self.log.debug(f"🏛️ بدء مهمة التحالف (التحالف ID: {alliance_id})")
        srv_now = self._resolve_server_now()

        # 2. حساب رصيد التبرعات المجانية بالاعتماد الدقيق على توقيت آخر تبرع (donateResCountCheckTime + ذاكرة آخر تبرع فعلي)
        srv_donate_count = max(0, int(minfo.get("donateCount", 0) or 0))
        srv_check_time = max(0, int(minfo.get("donateResCountCheckTime", 0) or 0))

        with _ALLIANCE_DONATE_LOCK:
            prev_state = copy.deepcopy(_LAST_DONATE_STATE.get(acc_key))
            if prev_state and prev_state.get("aid") != alliance_id:
                prev_state = None

        cooldown_locked = self._is_donate_cooldown_locked(minfo, srv_now)

        if cooldown_locked:
            free_available = 0
            progressed_anchor = srv_check_time or srv_now
            self.log.info("⏳ التبرع المجاني في فترة قفل التبريد (donateLock) — بانتظار انتهاء التبريد.")
        elif srv_donate_count > 0:
            free_available = min(MAX_FREE_DONATIONS, srv_donate_count)
            if srv_check_time > 0 and (srv_now - srv_check_time) < DONATE_RECHARGE_SEC:
                progressed_anchor = srv_check_time
            else:
                progressed_anchor = srv_now
        else:
            # عندما يرجع السيرفر donateCount == 0 نعتمد على أحدث توقيت تبرع فعلي موثق لمنع ضياع التبرعات أو مضاعفتها
            if prev_state and int(prev_state.get("ref_ts", 0)) >= srv_check_time:
                base_ref = int(prev_state["ref_ts"])
                base_left = max(0, int(prev_state.get("left", 0)))
            else:
                base_ref = srv_check_time
                base_left = 0

            if base_ref > 0:
                elapsed = max(0, srv_now - base_ref - CLOCK_SAFETY_MARGIN_SEC)
                recharged = elapsed // DONATE_RECHARGE_SEC
                free_available = min(MAX_FREE_DONATIONS, base_left + recharged)
                if free_available >= MAX_FREE_DONATIONS:
                    progressed_anchor = srv_now
                else:
                    progressed_anchor = base_ref + (recharged * DONATE_RECHARGE_SEC)
                if free_available > 0:
                    self.log.info(
                        f"🔄 تم حساب {free_available} تبرع مجاني من توقيت آخر تبرع (مضى {max(0, srv_now - base_ref) // 60} دقيقة)"
                    )
            else:
                free_available = 0
                progressed_anchor = srv_now

        # 3. حساب المتبقي الفعلي لتبرعات الذهب اليوم (donateGlodRefreshTime يمثل بداية اليوم الحالي ومدته 86400 ثانية)
        configured_gold = min(MAX_GOLD_DONATIONS, max(0, int(cfg.get("gold_donations", 0) or 0)))
        gold_done = max(0, int(minfo.get("donateGlodCount", 0) or 0))
        gold_refresh_ts = max(0, int(minfo.get("donateGlodRefreshTime", 0) or 0))
        if gold_refresh_ts > 0 and (srv_now - gold_refresh_ts) >= 86400:
            gold_done = 0
        remaining_gold_donations = max(0, configured_gold - gold_done)

        if free_available <= 0 and remaining_gold_donations <= 0:
            self.log.info("ℹ️ لا توجد تبرعات مجانية أو ذهبية مستحقة للتنفيذ حالياً.")
            return TaskResult.ok(
                "تم إنجاز 0 تبرع مجاني + 0 تبرع ذهب (بانتظار التجديد)",
                status="waiting_recharge",
                free_donated=0,
                gold_donated=0,
                honor_earned=0,
                sci_points=0,
            )

        # 4. التأكد من وجود شجرة العلوم واختيار قائمة المرشحين الموثوقين
        await self._ensure_sciencelist_loaded()
        candidates = self._get_eligible_sciences(alliance_id=alliance_id, custom_sciid=cfg.get("sciid"))
        if not candidates:
            self.log.info("ℹ️ لا توجد تقنية تحالف مفتوحة وصالحة للتبرع حالياً — تخطي آمن.")
            return TaskResult.ok(
                "لا توجد تقنية تحالف متاحة للتبرع حالياً",
                status="no_eligible_science",
                free_donated=0,
                gold_donated=0,
                honor_earned=0,
                sci_points=0,
            )

        cand_idx = 0
        target_sciid, target_reason, target_lv = candidates[cand_idx]
        self.log.info(f"🎯 تم اختيار التقنية ({target_reason}) للتبرع: ID={target_sciid} (المستوى={target_lv})")

        _, _, sci_meta_map = self._extract_science_containers()

        total_donated_free = 0
        total_donated_gold = 0
        total_honor_earned = 0
        total_scipoints = 0

        # 5. تنفيذ التبرعات المجانية بالمتاح (donatetype: 2)
        res_snapshot = self._get_primary_resources_tuple()
        if free_available > 0 and res_snapshot is not None and sum(res_snapshot) <= 0:
            self.log.info("ℹ️ رصيد الموارد الأساسية صفر — تأجيل التبرع المجاني لحين توفر موارد.")
            free_available = 0

        if free_available > 0 and res_snapshot is not None:
            with _ALLIANCE_DONATE_LOCK:
                prev_res_fail = _RES_FAIL_SNAPSHOT.get(acc_key)
            if prev_res_fail is not None:
                failed_sci, failed_res = prev_res_fail
                if failed_sci == target_sciid and all(cur <= old for cur, old in zip(res_snapshot, failed_res)):
                    self.log.info(f"ℹ️ موارد القلعة لم تزد منذ توقف نقص الموارد للتقنية #{target_sciid} — تأجيل آمن.")
                    free_available = 0

        if free_available > 0:
            self.log.info(f"🚀 جاري تنفيذ {free_available} تبرع مجاني للتقنية #{target_sciid}...")
            was_at_cap_20 = (free_available >= MAX_FREE_DONATIONS)
            attempt_num = 0
            while total_donated_free < free_available:
                attempt_num += 1
                r_donate = await self.conn.query("1010", "48", {
                    "sciid": target_sciid,
                    "donatetype": DONATE_TYPE_FREE
                }, timeout=8)
                click_now = self._resolve_server_now(r_donate)

                if r_donate and str(r_donate.get("err", "-1")) == "0":
                    total_donated_free += 1
                    if was_at_cap_20 and total_donated_free == 1:
                        progressed_anchor = click_now

                    ret_d = self._extract_retdata_dict(r_donate)
                    get_info = ret_d.get("get", {}) if isinstance(ret_d.get("get"), dict) else {}
                    total_honor_earned += int(get_info.get("honor", 0) or 0)
                    total_scipoints += int(get_info.get("scipoint", 0) or 0)

                    # قراءة أي تحديث مباشر لحالة القفل أو العداد إن أرسله السيرفر في retdata
                    ret_minfo = ret_d.get("minfo") if isinstance(ret_d.get("minfo"), dict) else ret_d
                    if isinstance(ret_minfo, dict):
                        if "donateLock" in ret_minfo:
                            minfo["donateLock"] = ret_minfo["donateLock"]
                        if "donateCD" in ret_minfo:
                            minfo["donateCD"] = ret_minfo["donateCD"]
                        if "donateCount" in ret_minfo:
                            try:
                                srv_rem = int(ret_minfo["donateCount"])
                                if srv_rem <= 0:
                                    progressed_anchor = click_now
                                    break
                            except (TypeError, ValueError):
                                pass
                        if self._is_donate_cooldown_locked(minfo, click_now):
                            self.log.info("⏳ اكتمل حد التبريد بعد هذا التبرع — إيقاف فوري نظيف.")
                            break

                    if total_donated_free < free_available:
                        await asyncio.sleep(round(random.uniform(*DONATE_DELAY_RANGE), 2))
                else:
                    err_code = str(r_donate.get("err", "unknown")) if r_donate else "timeout"
                    # إذا امتلأت التقنية أو قُفلت (7031 / 7037) ننتقل فوراً للتقنية الصالحة التالية إن وُجدت
                    if err_code in ("7031", "7037"):
                        lv_s = sci_meta_map.get(target_sciid, (target_lv, 0))
                        with _ALLIANCE_DONATE_LOCK:
                            _REJECTED_SCI_STATE[(alliance_id, target_sciid)] = lv_s
                        if cand_idx + 1 < len(candidates):
                            cand_idx += 1
                            old_sci = target_sciid
                            target_sciid, target_reason, target_lv = candidates[cand_idx]
                            self.log.info(
                                f"🔄 التقنية #{old_sci} امتلأت/مقفلة ({err_code}) — الانتقال تلقائياً للتقنية #{target_sciid} ({target_reason})."
                            )
                            continue

                    if err_code == "2":
                        cur_res = self._get_primary_resources_tuple()
                        if cur_res is not None:
                            with _ALLIANCE_DONATE_LOCK:
                                _RES_FAIL_SNAPSHOT[acc_key] = (target_sciid, cur_res)
                    elif err_code == "7036":
                        # رصيد التبرع على السيرفر استُهلك عند هذه النقطة -> تثبيت توقيت آخر تبرع فعلي الآن
                        progressed_anchor = click_now
                        free_available = total_donated_free

                    self.log.warning(f"⚠️ توقف التبرع المجاني عند المحاولة {attempt_num} (كود: {err_code})")
                    break

            left_after_free = max(0, free_available - total_donated_free)
            minfo["donateCount"] = left_after_free
            minfo["donateResCountCheckTime"] = progressed_anchor
            with _ALLIANCE_DONATE_LOCK:
                _LAST_DONATE_STATE[acc_key] = {
                    "aid": alliance_id,
                    "ref_ts": progressed_anchor,
                    "left": left_after_free,
                }
            self.log.info(f"✅ اكتملت التبرعات المجانية ({total_donated_free} تبرع)")
        else:
            self.log.info("ℹ️ رصيد التبرعات المجانية مستهلك حالياً (0/20) — بانتظار التجديد.")

        # 6. التبرع بالذهب بالمتبقي اليومي الفعلي فقط مع التحقق الصارم من رصيد الذهب (donatetype: 1)
        if remaining_gold_donations > 0:
            cur_gold = self._get_gold_balance()
            with _ALLIANCE_DONATE_LOCK:
                fail_rec = _GOLD_FAIL_FLOOR.get(acc_key)

            blocked_by_gold = False
            if cur_gold < MIN_GOLD_PER_DONATION:
                blocked_by_gold = True
            elif fail_rec is not None:
                failed_step, failed_balance = fail_rec
                if gold_done >= failed_step and cur_gold <= failed_balance:
                    blocked_by_gold = True

            if blocked_by_gold:
                self.log.info(f"ℹ️ تخطي التبرع بالذهب لحماية الحساب (رصيد الذهب الحالي {cur_gold} غير كافٍ).")
            else:
                self.log.info(f"🪙 جاري تنفيذ {remaining_gold_donations} تبرع بالذهب للتقنية #{target_sciid}...")
                for i in range(remaining_gold_donations):
                    cur_gold_step = self._get_gold_balance()
                    if cur_gold_step < MIN_GOLD_PER_DONATION:
                        self.log.info(f"ℹ️ توقف التبرع بالذهب بأمان (الرصيد المتبقي {cur_gold_step} أقل من الحد الأدنى).")
                        break

                    r_gdonate = await self.conn.query("1010", "48", {
                        "sciid": target_sciid,
                        "donatetype": DONATE_TYPE_GOLD
                    }, timeout=8)
                    self._resolve_server_now(r_gdonate)

                    if r_gdonate and str(r_gdonate.get("err", "-1")) == "0":
                        total_donated_gold += 1
                        gold_done += 1
                        minfo["donateGlodCount"] = gold_done
                        ret_g = self._extract_retdata_dict(r_gdonate)
                        get_info = ret_g.get("get", {}) if isinstance(ret_g.get("get"), dict) else {}
                        total_honor_earned += int(get_info.get("honor", 0) or 0)
                        total_scipoints += int(get_info.get("scipoint", 0) or 0)
                        if i + 1 < remaining_gold_donations:
                            await asyncio.sleep(round(random.uniform(*DONATE_DELAY_RANGE), 2))
                    else:
                        err_code = str(r_gdonate.get("err", "unknown")) if r_gdonate else "timeout"
                        if err_code in ("7031", "7037") and cand_idx + 1 < len(candidates):
                            lv_s = sci_meta_map.get(target_sciid, (target_lv, 0))
                            with _ALLIANCE_DONATE_LOCK:
                                _REJECTED_SCI_STATE[(alliance_id, target_sciid)] = lv_s
                            cand_idx += 1
                            target_sciid, target_reason, target_lv = candidates[cand_idx]
                            continue
                        if err_code == "3":
                            with _ALLIANCE_DONATE_LOCK:
                                _GOLD_FAIL_FLOOR[acc_key] = (gold_done, cur_gold_step)
                        self.log.warning(f"⚠️ توقف التبرع بالذهب عند المحاولة {i+1} (كود: {err_code})")
                        break

                self.log.info(f"✅ اكتمل التبرع بالذهب: {total_donated_gold} تبرع")

        summary_msg = f"تم إنجاز {total_donated_free} تبرع مجاني + {total_donated_gold} تبرع ذهب (شرف +{total_honor_earned:,})"
        return TaskResult.ok(
            summary_msg,
            status="donated",
            free_donated=total_donated_free,
            gold_donated=total_donated_gold,
            honor_earned=total_honor_earned,
            sci_points=total_scipoints,
            sciid=target_sciid,
        )


# ════════════════════════════════════════════════════════════════════
#  التشغيل المباشر كملف مستقل
# ════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Empire Alliance Science Donation Task — مهمة التبرع لعلوم التحالف")
    parser.add_argument("--email", "-e", help="البريد الإلكتروني للحساب")
    parser.add_argument("--gold", "-g", type=int, default=0,
                        help="عدد مرات التبرع بالذهب [افتراضي: 0 = بدون تبرع بالذهب]")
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
