# -*- coding: utf-8 -*-
"""
tasks/alliance_treasure.py — مهمة صندوق التحالف المجاني (Alliance Treasure)
═════════════════════════════════════════════════════════════════════════
البروتوكول:
  CMD: 2015 (CMD_ALLIANCE_TREASURE_MODULE)
  SUBCMD: 1 (REQ_ALLIANCE_TREASURE_INIT) -> استعلام بيانات وحالة الصناديق والمحاولات المجانية
  SUBCMD: 3 (REQ_ALLIANCE_TREASURE_DIG)  -> بدء حفر صندوق التحالف: {"index": 1}
  SUBCMD: 4 (REQ_ALLIANCE_TREASURE_REQUEST_HELP) -> طلب مساعدة أعضاء التحالف لتسريع الفتح
  SUBCMD: 6 (REQ_ALLIANCE_TREASURE_RECEIVE)      -> استلام جوائز الصندوق المكتمل

⚠️ تحذير أمان صارم (Gold Protection):
  نفس الطلب (2015/3) يستهلك 50 ذهباً (digCostGold) إذا لم يكن الحفر المجاني متاحاً!
  لذلك تفحص المهمة بيانات السيرفر قبل إرسال أي طلب:
    1. التأكد من انضمام الحساب إلى تحالف.
    2. استلام أي صناديق مكتملة جاهزة للاستلام فوراً (canReceive == True).
    3. التأكد من عدم وجود صندوق قيد الحفر حالياً (isDigging).
    4. التأكد من توفر محاولات حفر متبقية اليوم (digCount < maxDigCount حيث الحد اليومي 8).
    5. التأكد من انتهاء وقت الانتظار المجاني (nextFreeDigTime == 0 أو nextFreeDigTime <= now).
    6. إذا لم يكن الحفر مجانياً 100%، تنهي المهمة فوراً دون أي طلب لحماية الذهب نهائياً.

هذه المهمة تنتمي إلى MANDATORY_TASKS وتعمل تلقائياً في كل دورة وبشكل مستقل.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import random
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

from tasks.base_task import BaseTask, TaskResult
from game_client import GameConnection

log = logging.getLogger("AllianceTreasureTask")

# ── أقفال التنسيق المشتركة بين الخيوط وحالة الحماية التكيّفية ─────────────────
_TREASURE_SYNC_LOCK = threading.Lock()
# القفل التكيّفي لكود 620002 لكل قلعة: account_key -> (aid, castle_lv, embassy_lv)
# يمنع تكرار الطلبات المرفوضة ويفتح تلقائياً فور ترقية القلعة/السفارة أو تغيّر التحالف
_LOCKED_620002_STATE: Dict[str, Tuple[int, int, int]] = {}
# حجز متزامن لمنع ضرب نفس صندوق عضو التحالف من عدة قلاع في نفس اللحظة: (aid, helped_uid, helped_idx)
_INFLIGHT_HELP_TARGETS: Set[Tuple[int, int, int]] = set()
# سجل قصير المدى للصناديق التي تمت مساعدتها أو أُغلقت فعلياً: (aid, helped_uid, helped_idx) -> mono_expiry
_CLOSED_HELP_CHESTS: Dict[Tuple[int, int, int], float] = {}


def _is_truthy_flag(val: Any) -> bool:
    return val in (True, 1, "1", "true", "True")


def _is_falsy_flag(val: Any) -> bool:
    return val in (False, 0, "0", "false", "False")


class AllianceTreasureTask(BaseTask):
    """مهمة فحص واستلام وحفر صندوق التحالف المجاني مع التحقق الصارم لحماية الذهب."""

    name = "alliance_treasure"

    CMD_ALLIANCE_TREASURE = "2015"
    REQ_INIT = "1"
    REQ_MANUAL_REFRESH = "2"
    REQ_DIG = "3"
    REQ_CALL_HELP = "4"
    REQ_HELP_OTHER = "5"
    REQ_RECEIVE = "6"

    # هامش أمان زمني بالثواني فوق ساعة السيرفر لمنع استهلاك 50 ذهبة أو رفض 620001 المبكر
    CLOCK_SAFETY_BUFFER_SEC = 3
    CLOSED_HELP_TTL_SEC = 1800.0

    def __init__(self, conn: GameConnection, config: Optional[Dict[str, Any]] = None):
        super().__init__(conn, config or {})

    def is_open_treasure_enabled(self) -> bool:
        """
        فحص هل خيار استلام وحفر كنز التحالف الخاص مفعّل في الإعدادات.
        القيمة الافتراضية المعتمدة في النظام ولوحة التحكم هي True ما لم يُعطَّل صراحةً.
        """
        alliance_cfg = self.config.get("alliance")
        if isinstance(alliance_cfg, dict) and "open_treasure" in alliance_cfg:
            val = alliance_cfg.get("open_treasure")
            return not _is_falsy_flag(val) and bool(val)
        if "open_treasure" in self.config:
            val = self.config.get("open_treasure")
            return not _is_falsy_flag(val) and bool(val)
        return True

    def _resolve_my_uid(self) -> str:
        uid = getattr(getattr(self.conn, "creds", None), "uid", None) or getattr(self.conn, "uid", None)
        if uid not in (None, "", 0, "0"):
            return str(uid).strip()
        init_data = getattr(self.conn, "init_data", {})
        if isinstance(init_data, dict):
            base = (init_data.get("lordInfoCtrl") or {}).get("base", {})
            if isinstance(base, dict) and base.get("uid") not in (None, "", 0, "0"):
                return str(base["uid"]).strip()
        return ""

    def _account_lock_key(self) -> str:
        my_uid = self._resolve_my_uid()
        if my_uid:
            return f"uid:{my_uid}"
        if getattr(self, "email", ""):
            return f"email:{self.email}"
        return f"conn:{id(self.conn)}"

    def _resolve_server_now(self, resp: Optional[Dict[str, Any]] = None) -> int:
        """
        استخراج توقيت السيرفر المعتمد (msgCtrl_dec.lua:47-52) دون الاعتماد الأعمى على ساعة الجهاز.
        """
        mem_eng = getattr(self.conn, "memory_engine", None)
        init_data = getattr(self.conn, "init_data", None)

        if isinstance(resp, dict):
            pkt_time = resp.get("time")
            if isinstance(pkt_time, (int, float)) and not isinstance(pkt_time, bool):
                ts = float(pkt_time)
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
                if ts > 1_000_000_000.0:
                    return int(ts)

        return int(time.time())

    def _extract_alliance_and_buildings_context(self) -> Tuple[int, int, int, int]:
        """
        استخراج (aid, join_time, castle_lv, embassy_lv) من الذاكرة الحية بشكل شامل.
        يدعم الأعضاء العاديين (memberinfo) وقادة التحالف (ownermemberinfo) وبيانات التحالف العامة.
        """
        init_data = getattr(self.conn, "init_data", {})
        if not isinstance(init_data, dict):
            return 0, 0, 0, 0

        aid = 0
        join_time = 0
        alliance_ctrl = init_data.get("allianceCtrl", {})
        if isinstance(alliance_ctrl, dict) and alliance_ctrl:
            member_obj = alliance_ctrl.get("memberinfo") or alliance_ctrl.get("ownermemberinfo") or {}
            minfo = member_obj.get("minfo", {}) if isinstance(member_obj, dict) else {}
            if isinstance(minfo, dict):
                try:
                    aid = int(minfo.get("aid", 0) or 0)
                except (TypeError, ValueError):
                    aid = 0
                try:
                    join_time = int(minfo.get("joinTime", 0) or 0)
                except (TypeError, ValueError):
                    join_time = 0

            if aid <= 0:
                ainfo = alliance_ctrl.get("allianceInfo", {})
                if isinstance(ainfo, dict):
                    prop = ainfo.get("property", {}) if isinstance(ainfo.get("property"), dict) else {}
                    raw_aid = ainfo.get("aid") or prop.get("aid") or 0
                    try:
                        aid = int(raw_aid or 0)
                    except (TypeError, ValueError):
                        aid = 0

        if aid <= 0:
            lord_data = init_data.get("lord", {})
            if isinstance(lord_data, dict):
                try:
                    aid = int(lord_data.get("alliance", 0) or 0)
                except (TypeError, ValueError):
                    aid = 0

        castle_lv = 0
        embassy_lv = 0
        city_ctrl = init_data.get("cityCtrl", {})
        blist = city_ctrl.get("blist", []) if isinstance(city_ctrl, dict) else []
        if isinstance(blist, list):
            for b in blist:
                if not isinstance(b, dict):
                    continue
                binfo = b.get("binfo") if isinstance(b.get("binfo"), dict) else b
                bid_s = str(binfo.get("bid", "") or "")
                if bid_s == "101":
                    try:
                        castle_lv = max(castle_lv, int(binfo.get("lv", 0) or 0))
                    except (TypeError, ValueError):
                        pass
                elif bid_s == "111":
                    try:
                        embassy_lv = max(embassy_lv, int(binfo.get("lv", 0) or 0))
                    except (TypeError, ValueError):
                        pass

        return aid, join_time, castle_lv, embassy_lv

    def _is_620002_locked(self, aid: int, castle_lv: int, embassy_lv: int) -> bool:
        key = self._account_lock_key()
        with _TREASURE_SYNC_LOCK:
            locked_sig = _LOCKED_620002_STATE.get(key)
            if locked_sig is None:
                return False
            if locked_sig == (aid, castle_lv, embassy_lv):
                return True
            # تغيّر التحالف أو ارتفع مستوى القلعة/السفارة -> فتح القفل تلقائياً لإعادة الفحص
            _LOCKED_620002_STATE.pop(key, None)
            return False

    def _record_620002_lock(self, aid: int, castle_lv: int, embassy_lv: int) -> None:
        key = self._account_lock_key()
        with _TREASURE_SYNC_LOCK:
            _LOCKED_620002_STATE[key] = (aid, castle_lv, embassy_lv)

    @classmethod
    def _is_help_chest_closed(cls, aid: int, helped_uid: int, helped_idx: int) -> bool:
        now_m = time.monotonic()
        t_key = (aid, helped_uid, helped_idx)
        with _TREASURE_SYNC_LOCK:
            exp = _CLOSED_HELP_CHESTS.get(t_key)
            if exp is not None:
                if exp > now_m:
                    return True
                _CLOSED_HELP_CHESTS.pop(t_key, None)
            return t_key in _INFLIGHT_HELP_TARGETS

    @classmethod
    def _try_acquire_help_target(cls, aid: int, helped_uid: int, helped_idx: int) -> bool:
        now_m = time.monotonic()
        t_key = (aid, helped_uid, helped_idx)
        with _TREASURE_SYNC_LOCK:
            if len(_CLOSED_HELP_CHESTS) > 512:
                expired_keys = [k for k, v in _CLOSED_HELP_CHESTS.items() if v <= now_m]
                for ek in expired_keys:
                    _CLOSED_HELP_CHESTS.pop(ek, None)
            exp = _CLOSED_HELP_CHESTS.get(t_key)
            if exp is not None and exp > now_m:
                return False
            if t_key in _INFLIGHT_HELP_TARGETS:
                return False
            _INFLIGHT_HELP_TARGETS.add(t_key)
            return True

    @classmethod
    def _release_help_target(cls, aid: int, helped_uid: int, helped_idx: int, mark_closed: bool) -> None:
        t_key = (aid, helped_uid, helped_idx)
        with _TREASURE_SYNC_LOCK:
            _INFLIGHT_HELP_TARGETS.discard(t_key)
            if mark_closed:
                _CLOSED_HELP_CHESTS[t_key] = time.monotonic() + cls.CLOSED_HELP_TTL_SEC

    def _sync_root_controller_memory(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        مزامنة بيانات صندوق التحالف في المستوى الجذري لـ init_data["allianceTreasureCtrl"]
        مطابقةً لـ loginDataInitCtrl_dec.lua:80 دون تغليفها تحت مفتاح ['data'] دخيل.
        """
        init_data = getattr(self.conn, "init_data", None)
        if not isinstance(init_data, dict) or not isinstance(payload, dict):
            return payload if isinstance(payload, dict) else {}

        src = payload.get("allianceTreasureCtrl") if isinstance(payload.get("allianceTreasureCtrl"), dict) else payload
        atc = init_data.get("allianceTreasureCtrl")
        if not isinstance(atc, dict):
            atc = {}
            init_data["allianceTreasureCtrl"] = atc
        atc.pop("data", None)

        for k, v in src.items():
            if k == "data" and isinstance(v, dict):
                continue
            atc[k] = copy.deepcopy(v)
        return atc

    @staticmethod
    def _build_inactive_status(
        in_alliance: bool,
        message: str,
        locked_620002: bool = False,
    ) -> Dict[str, Any]:
        return {
            "ready": False,
            "in_alliance": in_alliance,
            "locked_620002": locked_620002,
            "free_dig_ready": False,
            "slot_occupied": False,
            "open_treasure_enabled": True,
            "dig_list": [],
            "can_receive_list": [],
            "can_receive_help_rewards": [],
            "can_help_list": [],
            "unhelped_members": [],
            "active_digs": [],
            "can_help_others": False,
            "can_request_help": False,
            "is_digging": False,
            "dig_remain": 0,
            "dig_count": 0,
            "max_dig_count": 8,
            "help_count": 0,
            "max_help_count": 10,
            "left_free_today": 0,
            "left_help_today": 0,
            "next_free_dig_time": 0,
            "available_indices": [],
            "treasure_info": [],
            "dig_state_reason": message,
            "message": message,
        }

    async def get_free_status(self, force_query: bool = True) -> Dict[str, Any]:
        """
        استعلام وفحص حالة صندوق التحالف والمحاولات المجانية بأمان تام وحماية للذهب.
        """
        init_data = getattr(self.conn, "init_data", {})
        if not isinstance(init_data, dict):
            init_data = {}

        # 1. بوابة عضوية التحالف الصارمة قبل إرسال أي طلب شبكي (صفر طلبات للقلاع الفردية)
        aid, join_time, castle_lv, embassy_lv = self._extract_alliance_and_buildings_context()
        if aid <= 0:
            return self._build_inactive_status(
                in_alliance=False,
                message="⚠️ الحساب غير منضم إلى أي تحالف حالياً",
            )

        # 2. بوابة القفل التكيّفي الذكي لكود 620002 (يمنع تكرار الطلبات حتى تتغير القلعة/السفارة/التحالف)
        if self._is_620002_locked(aid, castle_lv, embassy_lv):
            return self._build_inactive_status(
                in_alliance=True,
                locked_620002=True,
                message=f"🔒 ميزة صندوق التحالف غير متاحة حالياً للقلعة (Lv.{castle_lv or '?'}) — مؤجلة تلقائياً حتى الترقية",
            )

        now_ts = self._resolve_server_now()
        raw_cached = init_data.get("allianceTreasureCtrl", {})
        if isinstance(raw_cached, dict) and "otherInfo" not in raw_cached and isinstance(raw_cached.get("data"), dict):
            raw_cached = raw_cached.get("data", {})

        raw_data: Dict[str, Any] = raw_cached if isinstance(raw_cached, dict) else {}

        # 3. استعلام 2015/1 مع التحقق الصارم من كود الرد وهيكل البيانات
        if force_query or not raw_data:
            try:
                resp = await self.conn.query(self.CMD_ALLIANCE_TREASURE, self.REQ_INIT, {}, timeout=6)
            except Exception as ex:
                log.debug(f"خطأ أثناء استعلام صندوق التحالف 2015/1: {ex}")
                return self._build_inactive_status(
                    in_alliance=True,
                    message="⚠️ تعذر استعلام حالة صندوق التحالف (2015/1)",
                )

            now_ts = self._resolve_server_now(resp)
            if not resp or not isinstance(resp, dict):
                return self._build_inactive_status(
                    in_alliance=True,
                    message="⚠️ لم تصل استجابة استعلام صندوق التحالف (2015/1)",
                )

            err_init = str(resp.get("err", "-1"))
            if err_init in ("10002", "10003", "10004", "10005"):
                return self._build_inactive_status(
                    in_alliance=False,
                    message="⚠️ الحساب غير منضم إلى أي تحالف حالياً",
                )
            if err_init == "620002":
                self._record_620002_lock(aid, castle_lv, embassy_lv)
                return self._build_inactive_status(
                    in_alliance=True,
                    locked_620002=True,
                    message=f"🔒 صندوق التحالف غير مفعّل بعد لمستوى القلعة الحالي (Lv.{castle_lv or '?'})",
                )
            if err_init != "0":
                return self._build_inactive_status(
                    in_alliance=True,
                    message=f"⚠️ رفض السيرفر استعلام صندوق التحالف (2015/1): {err_init}",
                )

            fetched = resp.get("data") or resp.get("rspdata") or {}
            if isinstance(fetched, dict) and "otherInfo" not in fetched and isinstance(fetched.get("allianceTreasureCtrl"), dict):
                fetched = fetched["allianceTreasureCtrl"]

            expected_keys = ("otherInfo", "treasureInfo", "digListInfo", "canHelpList", "helpInfo")
            if not isinstance(fetched, dict) or not any(k in fetched for k in expected_keys):
                return self._build_inactive_status(
                    in_alliance=True,
                    message="ℹ️ بيانات صندوق التحالف فارغة أو غير مهيأة حالياً",
                )

            raw_data = self._sync_root_controller_memory(fetched)

        data = raw_data if isinstance(raw_data, dict) else {}
        other_info = data.get("otherInfo", {}) if isinstance(data.get("otherInfo"), dict) else {}
        treasure_info = data.get("treasureInfo", []) if isinstance(data.get("treasureInfo"), list) else []
        open_treasure_enabled = self.is_open_treasure_enabled()

        # 4. فحص شرط الحد الأدنى لمدة الانضمام للتحالف (minJoinAlliance = 3600s لمنع 620004)
        try:
            min_join_sec = int(other_info.get("minJoinAlliance", 3600) or 3600)
        except (TypeError, ValueError):
            min_join_sec = 3600
        join_cooldown_rem = 0
        if join_time > 0 and min_join_sec > 0 and (now_ts - join_time) < min_join_sec:
            join_cooldown_rem = min_join_sec - (now_ts - join_time)
        join_cooldown_active = join_cooldown_rem > 0

        # 5. تحليل قائمة الحفر الخاصة بي (digListInfo) وحماية خانة الحفر الوحيدة
        dig_list_raw = data.get("digListInfo", [])
        dig_list: List[Dict[str, Any]] = []
        if isinstance(dig_list_raw, list):
            dig_list = [x for x in dig_list_raw if isinstance(x, dict)]
        elif isinstance(dig_list_raw, dict):
            for v in dig_list_raw.values():
                if isinstance(v, dict):
                    dig_list.append(v)
                elif isinstance(v, list):
                    dig_list.extend([x for x in v if isinstance(x, dict)])

        can_receive_list: List[Dict[str, Any]] = []
        active_digs: List[Dict[str, Any]] = []

        for d in dig_list:
            if not isinstance(d, dict):
                continue
            can_receive = _is_truthy_flag(d.get("canReceive"))
            endtime = int(d.get("endtime", 0) or 0)
            if can_receive or (endtime > 0 and (endtime + self.CLOCK_SAFETY_BUFFER_SEC) <= now_ts):
                can_receive_list.append(d)
            else:
                active_digs.append(d)

        is_digging = len(active_digs) > 0
        # أي عنصر في digListInfo (سواء كان قيد الحفر أو مكتملاً لم يُستلم بعد) يشغل خانة الحفر في السيرفر!
        slot_occupied = len(dig_list) > 0
        dig_remain = max(0, int(active_digs[0].get("endtime", 0) or 0) - now_ts) if is_digging else 0

        # 6. تحليل وتنقية قائمة الأعضاء الذين يمكن مساعدتهم (canHelpList) لمنع 620015 و 620004
        can_help_raw = data.get("canHelpList", {})
        can_help_list: List[Dict[str, Any]] = []

        if isinstance(can_help_raw, dict):
            for v in can_help_raw.values():
                if isinstance(v, list):
                    for item in v:
                        if isinstance(item, dict):
                            can_help_list.append(item)
                elif isinstance(v, dict):
                    can_help_list.append(v)
        elif isinstance(can_help_raw, list):
            for item in can_help_raw:
                if isinstance(item, dict):
                    can_help_list.append(item)

        my_uid = self._resolve_my_uid()
        unhelped_members: List[Dict[str, Any]] = []
        seen_help_pairs: Set[Tuple[int, int]] = set()
        if not join_cooldown_active:
            for m in can_help_list:
                raw_uid = m.get("helpedUid") if m.get("helpedUid") is not None else (m.get("ownUid") if m.get("ownUid") is not None else m.get("uid"))
                raw_idx = m.get("helpedIndex") if m.get("helpedIndex") is not None else m.get("index")
                if raw_uid is None or raw_idx is None:
                    continue
                m_uid_s = str(raw_uid).strip()
                if my_uid and m_uid_s == my_uid:
                    continue
                try:
                    h_uid_i = int(raw_uid)
                    h_idx_i = int(raw_idx)
                except (TypeError, ValueError):
                    continue
                if h_uid_i <= 0 or (h_uid_i, h_idx_i) in seen_help_pairs:
                    continue
                # استبعاد الصناديق المستلمة أو المكتملة أو التي ساعدها عضو آخر أو انتهى وقتها
                if _is_truthy_flag(m.get("isHelped")) or _is_truthy_flag(m.get("canReceive")):
                    continue
                if _is_falsy_flag(m.get("canCallHelp")):
                    continue
                assist_nick = str(m.get("assistNickName") or "").strip()
                if assist_nick:
                    continue
                m_end = int(m.get("endtime", 0) or 0)
                if m_end > 0 and m_end <= (now_ts + 2):
                    continue
                if self._is_help_chest_closed(aid, h_uid_i, h_idx_i):
                    continue
                seen_help_pairs.add((h_uid_i, h_idx_i))
                unhelped_members.append(m)

        # 7. تحليل قائمة جوائز مساعدة أعضاء التحالف (helpInfo)
        help_info_raw = data.get("helpInfo", [])
        help_list: List[Dict[str, Any]] = []
        if isinstance(help_info_raw, list):
            help_list = [x for x in help_info_raw if isinstance(x, dict)]
        elif isinstance(help_info_raw, dict):
            for v in help_info_raw.values():
                if isinstance(v, dict):
                    help_list.append(v)
                elif isinstance(v, list):
                    help_list.extend([x for x in v if isinstance(x, dict)])

        can_receive_help_rewards: List[Dict[str, Any]] = []
        for h in help_list:
            if not isinstance(h, dict):
                continue
            can_recv = _is_truthy_flag(h.get("canReceive"))
            endtime_h = int(h.get("endtime", 0) or 0)
            if can_recv or (endtime_h > 0 and (endtime_h + self.CLOCK_SAFETY_BUFFER_SEC) <= now_ts):
                can_receive_help_rewards.append(h)

        # 8. فحص الصناديق المعروضة في النافذة الحالية وإمكانية الحفر المجاني الآمن 100%
        available_indices = [
            int(t.get("index", 0))
            for t in treasure_info
            if isinstance(t, dict) and int(t.get("index", 0) or 0) > 0
        ]

        dig_count = int(other_info.get("digCount", 0) or 0)
        max_dig_count = int(other_info.get("maxDigCount", 8) or 8)
        next_free_dig_time = int(other_info.get("nextFreeDigTime", 0) or 0)
        left_free_today = max(0, max_dig_count - dig_count)

        help_count = int(other_info.get("helpCount", 0) or 0)
        max_help_count = int(other_info.get("maxHelpCount", 10) or 10)
        left_help_today = max(0, max_help_count - help_count)

        cooldown_cleared = (
            next_free_dig_time <= 0
            or (next_free_dig_time + self.CLOCK_SAFETY_BUFFER_SEC) <= now_ts
        )

        # الحفر المجاني متاح حصراً إذا كانت جميع الشروط الستة متحققة معاً:
        # 1. خيار open_treasure مفعّل
        # 2. انقضت مهلة الانضمام للتحالف (minJoinAlliance)
        # 3. تبقت محاولات مجانية اليوم
        # 4. انقضى وقت التبريد المجاني بهامش أمان السيرفر
        # 5. خانة الحفر في digListInfo فارغة كلياً (لا صندوق قيد الحفر ولا صندوق معلّق غير مستلَم)
        # 6. توجد صناديق معروضة فعلياً في treasureInfo
        free_dig_ready = (
            open_treasure_enabled
            and not join_cooldown_active
            and left_free_today > 0
            and cooldown_cleared
            and not slot_occupied
            and len(available_indices) > 0
        )

        can_help_others = (
            not join_cooldown_active
            and left_help_today > 0
            and len(unhelped_members) > 0
        )
        claimable_personal = can_receive_list if open_treasure_enabled else []

        ready = bool(claimable_personal or can_receive_help_rewards or free_dig_ready or can_help_others)

        if join_cooldown_active:
            rem_m = max(1, (join_cooldown_rem + 59) // 60)
            dig_state_reason = f"⏳ بانتظار اكتمال ساعة الانضمام للتحالف قبل تفعيل الصندوق (متبقي {rem_m} دقيقة)"
        elif not open_treasure_enabled:
            dig_state_reason = "ℹ️ فتح وحفر كنز التحالف الخاص معطّل من الإعدادات"
        elif can_receive_list and slot_occupied:
            dig_state_reason = "⏳ يوجد صندوق تحالف مكتمل يشغل الخانة بانتظار الاستلام"
        elif is_digging:
            rem_m = max(1, dig_remain // 60)
            dig_state_reason = f"⏳ صندوق التحالف قيد الحفر حالياً (متبقي {rem_m} دقيقة | تم {dig_count}/{max_dig_count} اليوم)"
        elif left_free_today <= 0:
            dig_state_reason = f"✅ تم استهلاك كافة محاولات حفر صناديق التحالف اليوم ({max_dig_count}/{max_dig_count})"
        elif not cooldown_cleared:
            cd_m = max(1, max(0, next_free_dig_time - now_ts) // 60)
            dig_state_reason = f"⏳ صندوق التحالف في فترة تبريد فاصلة (متبقي {cd_m} دقيقة | تم {dig_count}/{max_dig_count} اليوم)"
        elif not available_indices:
            dig_state_reason = "⏳ تم حفر كافة الصناديق المعروضة في النافذة الحالية بانتظار التحديث التلقائي"
        else:
            dig_state_reason = "صندوق التحالف غير متاح للحفر المجاني حالياً"

        if claimable_personal or can_receive_help_rewards:
            total_pending_claims = len(claimable_personal) + len(can_receive_help_rewards)
            msg = f"🎁 يوجد {total_pending_claims} جوائز صناديق تحالف ومساعدة جاهزة للاستلام فوراً!"
        elif free_dig_ready:
            msg = f"🎁 حفر صندوق التحالف المجاني متاح وجاهز فوراً! (متبقي {left_free_today}/{max_dig_count} اليوم)"
        elif can_help_others:
            msg = f"🤝 يوجد {len(unhelped_members)} أعضاء تحالف بانتظار المساعدة (متبقي {left_help_today}/{max_help_count} مساعدة اليوم)"
        else:
            msg = dig_state_reason

        return {
            "ready": ready,
            "in_alliance": True,
            "locked_620002": False,
            "aid": aid,
            "join_time": join_time,
            "castle_lv": castle_lv,
            "embassy_lv": embassy_lv,
            "open_treasure_enabled": open_treasure_enabled,
            "slot_occupied": slot_occupied,
            "free_dig_ready": free_dig_ready,
            "dig_list": dig_list,
            "can_receive_list": can_receive_list,
            "can_receive_help_rewards": can_receive_help_rewards,
            "can_help_list": can_help_list,
            "unhelped_members": unhelped_members,
            "active_digs": active_digs,
            "can_help_others": can_help_others,
            "can_request_help": False,
            "is_digging": is_digging,
            "dig_remain": dig_remain,
            "dig_count": dig_count,
            "max_dig_count": max_dig_count,
            "help_count": help_count,
            "max_help_count": max_help_count,
            "left_free_today": left_free_today,
            "left_help_today": left_help_today,
            "next_free_dig_time": next_free_dig_time,
            "available_indices": available_indices,
            "treasure_info": treasure_info,
            "dig_state_reason": dig_state_reason,
            "message": msg,
        }

    async def run(self) -> TaskResult:
        """تنفيذ مهمة صندوق التحالف مع ضمان الأمان التام وحماية الذهب ومنع الطلبات المرفوضة."""
        self.log.info("📦 بدء فحص مهمة صندوق التحالف (Alliance Treasure)...")

        # ── الخطوة 1: استعلام الحالة الأولي ──────────────────────────────────
        st = await self.get_free_status(force_query=True)

        if not st.get("in_alliance") or st.get("locked_620002"):
            self.log.info(f"ℹ️ [صندوق التحالف] {st.get('message')}. تخطي المهمة بأمان.")
            return TaskResult(
                success=True,
                message=st.get("message", "غير متاح"),
                data=st,
            )

        aid = int(st.get("aid", 0) or 0)
        join_time = int(st.get("join_time", 0) or 0)
        castle_lv = int(st.get("castle_lv", 0) or 0)
        embassy_lv = int(st.get("embassy_lv", 0) or 0)

        total_received = 0
        total_help_rewards = 0
        total_helped = 0
        help_requested_count = 0
        received_indices: Set[int] = set()
        slot_cleared_in_step4 = False
        abort_personal_dig = False

        # ── الخطوة 2ب: استلام جوائز مساعدة أعضاء التحالف (2015/6 - receiveType: 2) ──
        can_receive_help_rewards = st.get("can_receive_help_rewards", [])
        if can_receive_help_rewards:
            for item in can_receive_help_rewards:
                own_uid = item.get("ownUid")
                idx = item.get("index")
                nick = item.get("nickName", f"uid:{own_uid}")
                if idx is not None and own_uid is not None:
                    self.log.info(f"🎁 استلام جائزة مساعدة العضو {nick} [UID: {own_uid}, Index: {idx}] (2015/6 Type 2)...")
                    await asyncio.sleep(round(random.uniform(0.9, 1.7), 2))
                    r_recv = await self.conn.query(
                        self.CMD_ALLIANCE_TREASURE,
                        self.REQ_RECEIVE,
                        {"receiveType": 2, "ownUid": int(own_uid), "index": int(idx)},
                        timeout=8
                    )
                    self._resolve_server_now(r_recv)
                    err_hr = str(r_recv.get("err", "-1")) if r_recv else "timeout"
                    if err_hr == "0":
                        total_help_rewards += 1
                        item["canReceive"] = False
                        self.log.info(f"✅ تم استلام جائزة مساعدة العضو {nick} لصندوق #{idx} بنجاح!")
                    elif err_hr == "620002":
                        self._record_620002_lock(aid, castle_lv, embassy_lv)
                        self.log.info("🔒 [صندوق التحالف] توقف التفاعل لظهور قفل المستوى/التحالف (620002).")
                        return TaskResult(success=True, message="ميزة صندوق التحالف غير متاحة حالياً للقلعة", data=st)
                    else:
                        self.log.warning(f"⚠️ تعذر استلام جائزة مساعدة العضو {nick} #{idx}: {err_hr}")

        # ── الخطوة 3: تقديم المساعدة لأعضاء التحالف (2015/5) [إلزامي وتلقائي] ──
        can_help_members = st.get("unhelped_members", [])
        current_help_count = int(st.get("help_count", 0))
        max_help_count = int(st.get("max_help_count", 10))
        left_help_slots = max(0, max_help_count - current_help_count)

        if can_help_members and left_help_slots > 0:
            self.log.info(f"🤝 فحص طلبات مساعدة أعضاء التحالف (المتاح تقديم {left_help_slots} مساعدة اليوم)...")
            for chest in can_help_members:
                if current_help_count >= max_help_count:
                    break
                h_uid = chest.get("helpedUid") if chest.get("helpedUid") is not None else (chest.get("ownUid") if chest.get("ownUid") is not None else chest.get("uid"))
                h_idx = chest.get("helpedIndex") if chest.get("helpedIndex") is not None else chest.get("index")
                nick = chest.get("nickName", f"uid:{h_uid}")
                if h_uid is None or h_idx is None:
                    continue

                h_uid_i = int(h_uid)
                h_idx_i = int(h_idx)

                # فحص توقيت السيرفر اللحظي وحجز الصندوق لمنع التزاحم بين قلاع نفس التحالف
                srv_now_loop = self._resolve_server_now()
                c_end = int(chest.get("endtime", 0) or 0)
                if c_end > 0 and c_end <= (srv_now_loop + 2):
                    continue
                if not self._try_acquire_help_target(aid, h_uid_i, h_idx_i):
                    continue

                mark_chest_closed = False
                try:
                    self.log.info(f"🤝 تقديم مساعدة صندوق التحالف للعضو {nick} [UID: {h_uid_i}, Index: {h_idx_i}] (2015/5)...")
                    await asyncio.sleep(round(random.uniform(0.9, 1.8), 2))
                    r_help = await self.conn.query(
                        self.CMD_ALLIANCE_TREASURE,
                        self.REQ_HELP_OTHER,
                        {"helpedUid": h_uid_i, "helpedIndex": h_idx_i},
                        timeout=6
                    )
                    self._resolve_server_now(r_help)
                    err_h = str(r_help.get("err", "-1")) if r_help else "timeout"
                    if err_h == "0":
                        total_helped += 1
                        current_help_count += 1
                        chest["isHelped"] = True
                        mark_chest_closed = True
                        self.log.info(f"✅ تم تقديم المساعدة للعضو {nick} بنجاح! ({current_help_count}/{max_help_count} اليوم)")
                    elif err_h == "620009":
                        chest["isHelped"] = True
                        mark_chest_closed = True
                        self.log.info(f"ℹ️ صندوق العضو {nick} [UID: {h_uid_i}, Index: {h_idx_i}] تمت مساعدته مسبقاً من عضو آخر.")
                    elif err_h == "620002":
                        self._record_620002_lock(aid, castle_lv, embassy_lv)
                        self.log.info("🔒 [صندوق التحالف] ميزة صندوق التحالف غير مفعّلة بعد للقلعة (620002) — إيقاف فوري آمن.")
                        return TaskResult(
                            success=True,
                            message=f"صندوق التحالف مقفل حالياً لمستوى القلعة (Lv.{castle_lv or '?'})",
                            data={**st, "locked_620002": True, "helped": total_helped},
                        )
                    elif err_h in ("620004", "620015"):
                        mark_chest_closed = True
                        if err_h == "620004" and total_helped == 0 and join_time <= 0:
                            abort_personal_dig = True
                            self.log.info(f"⏳ تعذر مساعدة العضو {nick} ({err_h}) — إيقاف محاولات الدورة احترازياً.")
                            break
                        self.log.info(f"ℹ️ تخطي صندوق العضو {nick} #{h_idx_i} (انتهى أو أُغلق على السيرفر: {err_h}).")
                    else:
                        self.log.warning(f"⚠️ نتيجة مساعدة العضو {nick}: {err_h}")
                        break
                except Exception as e_h:
                    self.log.debug(f"تنبيه أثناء مساعدة العضو {nick}: {e_h}")
                finally:
                    self._release_help_target(aid, h_uid_i, h_idx_i, mark_closed=mark_chest_closed)

        # ── الخطوة 4: استلام الصناديق الخاصة المكتملة فقط عند تفعيل open_treasure (2015/6) ──
        open_treasure_enabled = self.is_open_treasure_enabled()
        claimable_my_digs = st.get("can_receive_list", [])
        my_uid_str = self._resolve_my_uid()

        if claimable_my_digs:
            if not open_treasure_enabled:
                self.log.debug("تخطي استلام وحفر الكنز الخاص (open_treasure معطّل صراحةً في الإعدادات).")
            else:
                for d in claimable_my_digs:
                    d_idx = d.get("index") if d.get("index") is not None else d.get("digIndex")
                    if d_idx is None:
                        continue
                    d_idx_int = int(d_idx)
                    if d_idx_int in received_indices:
                        continue
                    d_own_uid = d.get("ownUid") or (int(my_uid_str) if my_uid_str.isdigit() else 0)

                    self.log.info(f"🎁 استلام جائزة صندوق التحالف المكتمل #{d_idx_int} [UID: {d_own_uid}] (2015/6 - receiveType: 1)...")
                    await asyncio.sleep(round(random.uniform(1.0, 1.8), 2))
                    try:
                        r_recv = await self.conn.query(
                            self.CMD_ALLIANCE_TREASURE,
                            self.REQ_RECEIVE,
                            {"receiveType": 1, "ownUid": int(d_own_uid), "index": d_idx_int},
                            timeout=8
                        )
                        self._resolve_server_now(r_recv)
                        err_r = str(r_recv.get("err", "-1")) if r_recv else "timeout"
                        if err_r == "0":
                            total_received += 1
                            slot_cleared_in_step4 = True
                            received_indices.add(d_idx_int)
                            d["canReceive"] = False
                            self.log.info(f"✅ تم استلام جائزة صندوق التحالف الخاص #{d_idx_int} بنجاح!")
                        elif err_r == "620002":
                            received_indices.add(d_idx_int)
                            slot_cleared_in_step4 = True
                            self.log.info(f"ℹ️ جائزة صندوق التحالف #{d_idx_int} مستلمة مسبقاً.")
                        else:
                            abort_personal_dig = True
                            self.log.warning(f"⚠️ تعذر استلام جائزة صندوق التحالف #{d_idx_int}: {err_r}")
                    except Exception as e_r:
                        abort_personal_dig = True
                        self.log.debug(f"تنبيه أثناء استلام جائزة صندوق التحالف #{d_idx_int}: {e_r}")

        # إذا أُفرغت خانة الحفر في الخطوة 4 نعيد الاستعلام للتأكد الفعلي من خلو digListInfo وتوفر حفر مجاني
        if slot_cleared_in_step4 and open_treasure_enabled and not abort_personal_dig:
            st = await self.get_free_status(force_query=True)

        # ── الخطوة 5: التحقق الصارم من توفر الحفر المجاني (وحماية خانة الحفر والذهب) ──
        if abort_personal_dig or not open_treasure_enabled or not st.get("free_dig_ready"):
            reason_msg = st.get("dig_state_reason") or st.get("message", "لا يوجد حفر مجاني جاهز الآن")
            summary_parts = []
            if total_received > 0:
                summary_parts.append(f"استلام {total_received} صندوق مكتمل")
            if total_help_rewards > 0:
                summary_parts.append(f"استلام {total_help_rewards} جائزة مساعدة أعضاء")
            if total_helped > 0:
                summary_parts.append(f"مساعدة {total_helped} من أعضاء التحالف")
            if help_requested_count > 0:
                summary_parts.append(f"طلب مساعدة لـ {help_requested_count} صندوق")

            final_msg = f"{', '.join(summary_parts)} ({reason_msg})" if summary_parts else reason_msg
            self.log.info(f"ℹ️ [صندوق التحالف] {final_msg}. إنهاء المهمة بأمان لحماية الذهب.")

            return TaskResult(
                success=True,
                message=final_msg,
                data={
                    **st,
                    "received": total_received,
                    "help_rewards": total_help_rewards,
                    "helped": total_helped,
                    "help_requested": help_requested_count,
                    "free_dig_ready": False,
                }
            )

        # ── الخطوة 6: تحديد رقم الصندوق الفعلي المعروض وبدء الحفر المجاني (2015/3) ──
        available_indices: List[int] = list(st.get("available_indices") or [])
        if not available_indices:
            msg_empty = "⏳ تم حفر كافة الصناديق المعروضة في النافذة الحالية بانتظار التحديث التلقائي"
            self.log.info(f"ℹ️ [صندوق التحالف] {msg_empty}.")
            return TaskResult(
                success=True,
                message=msg_empty,
                data={
                    **st,
                    "received": total_received,
                    "help_rewards": total_help_rewards,
                    "helped": total_helped,
                    "help_requested": help_requested_count,
                    "free_dig_ready": False,
                }
            )

        target_index = int(self.config.get("index", 1) or 1)
        if target_index not in available_indices:
            target_index = available_indices[0]

        self.log.info(f"📦 إرسال طلب حفر صندوق التحالف المجاني (2015/3) للصندوق رقم: {target_index}...")
        resp_dig = await self.conn.query(
            self.CMD_ALLIANCE_TREASURE,
            self.REQ_DIG,
            {"index": target_index},
            timeout=8
        )
        self._resolve_server_now(resp_dig)

        if not resp_dig or str(resp_dig.get("err", "-1")) != "0":
            err = str(resp_dig.get("err")) if resp_dig else "timeout"
            if err == "620002":
                self._record_620002_lock(aid, castle_lv, embassy_lv)
                self.log.info("🔒 [صندوق التحالف] ميزة حفر الصندوق غير متاحة لمستوى القلعة الحالي (620002).")
                return TaskResult(
                    success=True,
                    message=f"صندوق التحالف مقفل حالياً لمستوى القلعة (Lv.{castle_lv or '?'})",
                    data={**st, "locked_620002": True, "free_dig_ready": False},
                )
            self.log.error(f"❌ فشل بدء حفر صندوق التحالف: {err}")
            return TaskResult(success=False, message=f"فشل حفر صندوق التحالف: {err}")

        # استخراج بيانات الحفر الجديد وتحديث الذاكرة الحية تفاؤلياً
        dig_data = resp_dig.get("rspdata") or resp_dig.get("data") or {}
        new_dig_info = dig_data.get("newDigInfo", {}) if isinstance(dig_data, dict) else {}
        dig_real_index = new_dig_info.get("index") if isinstance(new_dig_info, dict) else None

        init_data = getattr(self.conn, "init_data", None)
        if isinstance(init_data, dict) and isinstance(init_data.get("allianceTreasureCtrl"), dict):
            atc_mem = init_data["allianceTreasureCtrl"]
            if isinstance(new_dig_info, dict) and new_dig_info:
                atc_mem["digListInfo"] = [copy.deepcopy(new_dig_info)]
            if isinstance(atc_mem.get("otherInfo"), dict):
                atc_mem["otherInfo"]["digCount"] = int(atc_mem["otherInfo"].get("digCount", 0) or 0) + 1
            if isinstance(atc_mem.get("treasureInfo"), list):
                atc_mem["treasureInfo"] = [
                    t for t in atc_mem["treasureInfo"]
                    if isinstance(t, dict) and int(t.get("index", 0) or 0) != target_index
                ]

        # ── الخطوة 7: طلب مساعدة التحالف للصندوق الجديد (2015/4) [إلزامي وتلقائي] ──
        can_call_help = new_dig_info.get("canCallHelp", True) if isinstance(new_dig_info, dict) else True
        already_helped = _is_truthy_flag(new_dig_info.get("isHelped")) if isinstance(new_dig_info, dict) else False
        if dig_real_index is not None and not _is_falsy_flag(can_call_help) and not already_helped:
            self.log.info(f"🤝 طلب مساعدة أعضاء التحالف لتسريع صندوق التحالف الجديد #{dig_real_index} (2015/4)...")
            await asyncio.sleep(0.5)
            try:
                r_call = await self.conn.query(
                    self.CMD_ALLIANCE_TREASURE,
                    self.REQ_CALL_HELP,
                    {"index": int(dig_real_index)},
                    timeout=6
                )
                self._resolve_server_now(r_call)
                if r_call and str(r_call.get("err", "-1")) == "0":
                    help_requested_count += 1
                    self.log.info(f"✅ تم إرسال طلب مساعدة التحالف للصندوق #{dig_real_index} بنجاح.")
                elif r_call and str(r_call.get("err")) == "620011":
                    self.log.info(f"ℹ️ تم طلب مساعدة التحالف للصندوق #{dig_real_index} مسبقاً.")
                else:
                    err_c = r_call.get("err") if r_call else "timeout"
                    self.log.warning(f"⚠️ نتيجة طلب مساعدة الصندوق #{dig_real_index}: {err_c}")
            except Exception as e_help:
                self.log.debug(f"تنبيه أثناء طلب مساعدة التحالف: {e_help}")

        left_times = max(0, int(st.get("left_free_today", 1)) - 1)
        res_msg = f"🎁 تم حفر صندوق التحالف المجاني #{target_index} بنجاح"
        if total_received > 0:
            res_msg += f" واستلام {total_received} صندوق"
        if total_help_rewards > 0:
            res_msg += f" واستلام {total_help_rewards} جائزة مساعدة"
        if help_requested_count > 0:
            res_msg += " وطلب المساعدة"
        if total_helped > 0:
            res_msg += f" ومساعدة {total_helped} أعضاء"
        res_msg += f" (متبقي {left_times} اليوم)"

        self.log.info(f"🎉 {res_msg}")

        return TaskResult(
            success=True,
            message=res_msg,
            data={
                **st,
                "index": target_index,
                "dig_index": dig_real_index,
                "is_digging": True,
                "slot_occupied": True,
                "free_dig_ready": False,
                "dig_count": int(st.get("dig_count", 0)) + 1,
                "left_free_today": left_times,
                "received": total_received,
                "help_rewards": total_help_rewards,
                "helped": total_helped,
                "help_requested": help_requested_count,
            }
        )
