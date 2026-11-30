# -*- coding: utf-8 -*-
"""
tasks/alliance_treasure.py — مهمة صندوق التحالف المجاني (Alliance Treasure)
═════════════════════════════════════════════════════════════════════════
البروتوكول (مطابق لسورس Lua: allianceTreasureCtrl_dec.lua & cmdDef_dec.lua):
  CMD: 2015 (CMD_ALLIANCE_TREASURE_MODULE)
  SUBCMD: 3 (REQ_ALLIANCE_TREASURE_DIG)          -> بدء حفر صندوق التحالف المجاني: {"index": int}
  SUBCMD: 4 (REQ_ALLIANCE_TREASURE_REQUEST_HELP) -> طلب مساعدة أعضاء التحالف لتسريع الفتح: {"index": int}
  SUBCMD: 5 (REQ_ALLIANCE_TREASURE_HELP_OTHER)   -> مساعدة عضو تحالف واحد: {"helpedUid": int, "helpedIndex": int}
  SUBCMD: 6 (REQ_ALLIANCE_TREASURE_RECEIVE)      -> استلام جوائز صندوق مكتمل: {"receiveType": 1|2, "ownUid": int, "index": int}

قواعد الالتزام بالدستور الرسمي:
  - المادة (1): صفر طلبات استعلام شبكية (إلغاء 2015/1 نهائياً — قراءة 100% من الذاكرة الحية allianceTreasureCtrl).
  - المادة (2): صفر تعديلات يدوية على conn.init_data (المزامنة حصراً في core/live_memory.py عبر ردود 2015 وإشعار 96).
  - المادة (3): دوال قراءة مشتركة في BaseTask (المباني، التحالف، الحرب، التوقيت) ودوال خاصة بهذا المتحكم هنا.
  - المادتان (5) و(6): فحص المستودع (DEPOT bid=105 >= 6)، التحالف، الحرب/الهجرة، ساعة الانضمام (مع استثناء أول انضمام)،
    حالة isHelping()، حماية الذهب المطلقة (nextFreeDigTime)، حد الحفر المتزامن (8)، واختيار أعلى جودة (quality).
"""

from __future__ import annotations

import asyncio
import copy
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

from core.live_memory import (
    AT_DEFAULT_CLOSED_TTL_SEC,
    _AT_CLOSED_HELP_CHESTS,
    _AT_INFLIGHT_HELP_TARGETS,
    is_alliance_treasure_help_closed,
    mark_alliance_treasure_help_closed,
    release_alliance_treasure_help,
    try_acquire_alliance_treasure_help,
)
from tasks.base_task import BaseTask, TaskResult
from game_client import GameConnection

log = logging.getLogger("AllianceTreasureTask")

# ── أقفال التنسيق المشتركة بين الخيوط وحالة الحماية المحلية (دون لمس init_data) ──
_TREASURE_SYNC_LOCK = threading.Lock()
# قفل احتياطي لكود 620002 (نقص مستوى المستودع): account_key -> (aid, depot_lv)
_LOCKED_620002_STATE: Dict[str, Tuple[int, int]] = {}
# مراجع مشتركة مع LiveMemoryEngine لحجز وإغلاق صناديق المساعدة عبر كافة قلاع التحالف
_INFLIGHT_HELP_TARGETS: Set[Tuple[int, int, int]] = _AT_INFLIGHT_HELP_TARGETS
_CLOSED_HELP_CHESTS: Dict[Tuple[int, int, int], float] = _AT_CLOSED_HELP_CHESTS
# سجل محلي للصناديق الخاصة التي تم إرسال 2015/4 لها (يطابق reqedHelpDigList في Lua لمنع 620012):
# (account_key, dig_index, endtime) -> mono_expiry
_CALLED_HELP_DIGS: Dict[Tuple[str, int, int], float] = {}


def _is_truthy_flag(val: Any) -> bool:
    return val in (True, 1, "1", "true", "True")


def _is_falsy_flag(val: Any) -> bool:
    return val in (False, 0, "0", "false", "False")


class AllianceTreasureTask(BaseTask):
    """مهمة فحص واستلام ومساعدة وحفر صندوق التحالف المجاني من الذاكرة الحية فقط."""

    name = "alliance_treasure"

    CMD_ALLIANCE_TREASURE = "2015"
    REQ_MANUAL_REFRESH = "2"
    REQ_DIG = "3"
    REQ_CALL_HELP = "4"
    REQ_HELP_OTHER = "5"
    REQ_RECEIVE = "6"

    # ثوابت سورس اللعبة (buildDef.lua:180, gameConstantVarDef.lua:148, local_en.lua:21855)
    DEPOT_BUILDING_ID = "105"
    EMBASSY_BUILDING_ID = "111"
    MIN_DEPOT_LEVEL = 6
    MAX_CONCURRENT_DIGS = 8

    # أكواد أخطاء السيرفر الرسمية (errDef.lua:886-901)
    ERR_NOT_FOUND_ALLIANCE = "620001"
    ERR_STORE_HOUSE_LV_NOT_ENOUGH = "620002"
    ERR_NOT_IN_SELF_KINGDOM = "620003"
    ERR_JOIN_LESS_1_HOUR = "620004"
    ERR_NOT_ENOUGH_GOLD = "620005"
    ERR_COUNT_NOT_ENOUGH = "620007"
    ERR_IN_CD_TIME = "620009"
    ERR_ALREADY_HELPED = "620011"
    ERR_ALREADY_CALL_HELP = "620012"
    ERR_NO_TREASURE = "620015"

    # هامش أمان زمني بالثواني فوق ساعة السيرفر لمنع استهلاك 50 ذهبة أو الاستلام المبكر
    CLOCK_SAFETY_BUFFER_SEC = 3
    CLOSED_HELP_TTL_SEC = AT_DEFAULT_CLOSED_TTL_SEC
    CALLED_HELP_FALLBACK_TTL_SEC = 7200.0
    MAX_CAN_HELP_SNAPSHOT_AGE_SEC = 45.0

    _EXPECTED_CTRL_KEYS = ("otherInfo", "treasureInfo", "digListInfo", "canHelpList", "helpInfo")

    def __init__(self, conn: GameConnection, config: Optional[Dict[str, Any]] = None):
        super().__init__(conn, config or {})

    # ════════════════════════════════════════════════════════════════
    #  إعدادات المهمة وهوية القلعة
    # ════════════════════════════════════════════════════════════════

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
        lord_ctrl = self.get_ctrl("lordInfoCtrl")
        if isinstance(lord_ctrl, dict):
            base = lord_ctrl.get("base")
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

    # ════════════════════════════════════════════════════════════════
    #  دوال قراءة الذاكرة الحية الخاصة بمتحكم allianceTreasureCtrl (0ms Read-Only)
    # ════════════════════════════════════════════════════════════════

    def _get_live_treasure_ctrl(self) -> Optional[Dict[str, Any]]:
        """
        قراءة متحكم allianceTreasureCtrl من الذاكرة الحية (0ms / Read-Only).
        يعيد None إذا لم تصل بيانات المتحكم إلى الذاكرة الحية بعد (تطبيقاً للمادة 1).
        """
        raw = self.init_data.get("allianceTreasureCtrl")
        if not isinstance(raw, dict) or not raw:
            return None
        if "otherInfo" not in raw and isinstance(raw.get("data"), dict):
            raw = raw["data"]
        if not isinstance(raw, dict) or not any(k in raw for k in self._EXPECTED_CTRL_KEYS):
            return None
        return raw

    @staticmethod
    def _read_other_info(ctrl: Dict[str, Any]) -> Dict[str, Any]:
        """قراءة نسخة آمنة للقراءة فقط من قاموس otherInfo."""
        oi = ctrl.get("otherInfo")
        return copy.deepcopy(oi) if isinstance(oi, dict) else {}

    @staticmethod
    def _read_dict_list_field(ctrl: Dict[str, Any], field_name: str) -> List[Dict[str, Any]]:
        """تطبيع حقل جدول Lua (قائمة أو قاموس فارغ/مفهرس) إلى نسخة قائمة قواميس للقراءة فقط."""
        raw = ctrl.get(field_name)
        items: List[Dict[str, Any]] = []
        if isinstance(raw, list):
            items = [copy.deepcopy(x) for x in raw if isinstance(x, dict)]
        elif isinstance(raw, dict):
            for v in raw.values():
                if isinstance(v, dict):
                    items.append(copy.deepcopy(v))
                elif isinstance(v, list):
                    items.extend(copy.deepcopy(x) for x in v if isinstance(x, dict))
        return items

    def _read_dig_list(self, ctrl: Dict[str, Any]) -> List[Dict[str, Any]]:
        """قراءة قائمة الصناديق الخاصة المحفورة حالياً (digListInfo) بنسخة معزولة."""
        return self._read_dict_list_field(ctrl, "digListInfo")

    def _read_help_list(self, ctrl: Dict[str, Any]) -> List[Dict[str, Any]]:
        """قراءة قائمة صناديق الأعضاء التي تساعدها القلعة حالياً أو جاهزة للاستلام (helpInfo)."""
        return self._read_dict_list_field(ctrl, "helpInfo")

    def _read_can_help_list(self, ctrl: Dict[str, Any]) -> List[Dict[str, Any]]:
        """قراءة قائمة صناديق أعضاء التحالف المتاحة للمساعدة (canHelpList)."""
        return self._read_dict_list_field(ctrl, "canHelpList")

    def _read_sorted_treasures(self, ctrl: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        قراءة الصناديق المعروضة في treasureInfo مرتّبة بالأعلى جودة تنازلياً
        مطابقةً لـ allianceTreasureCtrl:getTreasureList() (allianceTreasureCtrl_dec.lua:501-508).
        """
        raw = ctrl.get("treasureInfo")
        if not isinstance(raw, list):
            return []
        treasures = [
            copy.deepcopy(t) for t in raw
            if isinstance(t, dict) and self._safe_int(t.get("index"), 0) > 0
        ]
        treasures.sort(
            key=lambda t: (-self._safe_int(t.get("quality"), 0), self._safe_int(t.get("index"), 0))
        )
        return treasures

    def _is_helping_now(self, help_list: List[Dict[str, Any]], now_ts: int) -> bool:
        """
        التحقق من وجود مساعدة نشطة غير مكتملة حالياً — يطابق allianceTreasureCtrl:isHelping()
        (allianceTreasureCtrl_dec.lua:555-566, 617-622).
        """
        for h in help_list:
            if not _is_truthy_flag(h.get("isHelped")):
                continue
            if _is_truthy_flag(h.get("canReceive")):
                continue
            endtime_h = self._safe_int(h.get("endtime"), 0)
            if endtime_h > 0 and (endtime_h + self.CLOCK_SAFETY_BUFFER_SEC) <= now_ts:
                continue
            return True
        return False

    @staticmethod
    def _get_join_cooldown_remaining(
        join_time: int,
        first_join_time: int,
        min_join_sec: int,
        now_ts: int,
    ) -> int:
        """
        حساب المتبقي من ساعة الانضمام للتحالف مطابقةً لـ allianceTreasureCtrl:getJoin1hourTime()
        و memberMgr:checkIsFirstJoinAlliance() (allianceTreasureCtrl_dec.lua:490-499, memberMgr.lua:171-182).
        """
        if join_time <= 0 or min_join_sec <= 0:
            return 0
        if first_join_time > 0 and first_join_time == join_time:
            return 0
        elapsed = now_ts - join_time
        return max(0, min_join_sec - elapsed) if elapsed < min_join_sec else 0

    def _get_max_help_snapshot_age_sec(self) -> float:
        """قراءة نافذة الصلاحية القصوى للقطة canHelpList بالثواني من الإعدادات أو الافتراضي (45ث)."""
        raw = self.config.get("max_help_snapshot_age_sec", self.MAX_CAN_HELP_SNAPSHOT_AGE_SEC)
        try:
            val = float(raw)
            return val if val > 0.0 else self.MAX_CAN_HELP_SNAPSHOT_AGE_SEC
        except (TypeError, ValueError):
            return self.MAX_CAN_HELP_SNAPSHOT_AGE_SEC

    def _get_can_help_snapshot_age_sec(self) -> Optional[float]:
        """قراءة عمر آخر مزامنة طازجة لقائمة canHelpList من LiveMemoryEngine (0ms / Read-Only)."""
        eng = getattr(self.conn, "memory_engine", None)
        if eng is None:
            return 0.0
        age_fn = getattr(eng, "get_alliance_treasure_help_list_age", None)
        if not callable(age_fn):
            return None
        return age_fn()

    def _is_can_help_snapshot_fresh(self) -> Tuple[bool, Optional[float]]:
        """التحقق من طزاجة لقطة canHelpList (≤ 45ث) قبل السماح بإرسال 2015/5."""
        age = self._get_can_help_snapshot_age_sec()
        if age is None:
            return False, None
        return age <= self._get_max_help_snapshot_age_sec(), age

    # ════════════════════════════════════════════════════════════════
    #  أقفال التنسيق المحلية ومنع التكرار المرفوض
    # ════════════════════════════════════════════════════════════════

    def _is_620002_locked(self, aid: int, depot_lv: int) -> bool:
        key = self._account_lock_key()
        with _TREASURE_SYNC_LOCK:
            locked_sig = _LOCKED_620002_STATE.get(key)
            if locked_sig is None:
                return False
            if locked_sig == (aid, depot_lv):
                return True
            _LOCKED_620002_STATE.pop(key, None)
            return False

    def _record_620002_lock(self, aid: int, depot_lv: int) -> None:
        key = self._account_lock_key()
        with _TREASURE_SYNC_LOCK:
            _LOCKED_620002_STATE[key] = (aid, depot_lv)

    @classmethod
    def _mark_help_chest_closed(
        cls,
        aid: int,
        helped_uid: int,
        helped_idx: int,
        endtime: int = 0,
        now_ts: int = 0,
    ) -> None:
        mark_alliance_treasure_help_closed(
            aid,
            helped_uid,
            helped_idx,
            endtime=endtime,
            now_ts=now_ts,
            min_ttl=cls.CLOSED_HELP_TTL_SEC,
        )

    @classmethod
    def _is_help_chest_closed(cls, aid: int, helped_uid: int, helped_idx: int) -> bool:
        return is_alliance_treasure_help_closed(aid, helped_uid, helped_idx)

    @classmethod
    def _try_acquire_help_target(cls, aid: int, helped_uid: int, helped_idx: int) -> bool:
        return try_acquire_alliance_treasure_help(aid, helped_uid, helped_idx)

    @classmethod
    def _release_help_target(
        cls,
        aid: int,
        helped_uid: int,
        helped_idx: int,
        mark_closed: bool,
        endtime: int = 0,
        now_ts: int = 0,
    ) -> None:
        release_alliance_treasure_help(
            aid,
            helped_uid,
            helped_idx,
            mark_closed=mark_closed,
            endtime=endtime,
            now_ts=now_ts,
            min_ttl=cls.CLOSED_HELP_TTL_SEC,
        )

    def _is_dig_help_already_called(self, dig_idx: int, endtime: int) -> bool:
        now_m = time.monotonic()
        c_key = (self._account_lock_key(), dig_idx, endtime)
        with _TREASURE_SYNC_LOCK:
            exp = _CALLED_HELP_DIGS.get(c_key)
            if exp is not None:
                if exp > now_m:
                    return True
                _CALLED_HELP_DIGS.pop(c_key, None)
            return False

    def _record_dig_help_called(self, dig_idx: int, endtime: int, now_ts: int) -> None:
        now_m = time.monotonic()
        if endtime > now_ts:
            ttl = float(min(86400, max(300, (endtime - now_ts) + 300)))
        else:
            ttl = self.CALLED_HELP_FALLBACK_TTL_SEC
        c_key = (self._account_lock_key(), dig_idx, endtime)
        with _TREASURE_SYNC_LOCK:
            if len(_CALLED_HELP_DIGS) > 512:
                expired_keys = [k for k, v in _CALLED_HELP_DIGS.items() if v <= now_m]
                for ek in expired_keys:
                    _CALLED_HELP_DIGS.pop(ek, None)
            _CALLED_HELP_DIGS[c_key] = now_m + ttl

    # ════════════════════════════════════════════════════════════════
    #  تقييم الحالة الكامل من الذاكرة الحية فقط (0-Network)
    # ════════════════════════════════════════════════════════════════

    @staticmethod
    def _build_inactive_status(
        in_alliance: bool,
        message: str,
        locked_620002: bool = False,
        in_war: bool = False,
        missing_ctrl: bool = False,
        join_cooldown_active: bool = False,
        depot_lv: int = 0,
        castle_lv: int = 0,
        embassy_lv: int = 0,
        aid: int = 0,
    ) -> Dict[str, Any]:
        return {
            "ready": False,
            "in_alliance": in_alliance,
            "locked_620002": locked_620002,
            "in_war": in_war,
            "missing_ctrl": missing_ctrl,
            "join_cooldown_active": join_cooldown_active,
            "aid": aid,
            "depot_lv": depot_lv,
            "castle_lv": castle_lv,
            "embassy_lv": embassy_lv,
            "free_dig_ready": False,
            "slot_occupied": False,
            "open_treasure_enabled": True,
            "dig_list": [],
            "can_receive_list": [],
            "can_receive_help_rewards": [],
            "call_help_candidates": [],
            "can_help_list": [],
            "unhelped_members": [],
            "active_digs": [],
            "is_helping": False,
            "can_help_others": False,
            "can_help_snapshot_fresh": False,
            "can_help_snapshot_age_sec": None,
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
            "best_treasure_index": None,
            "treasure_info": [],
            "dig_state_reason": message,
            "message": message,
        }

    async def get_free_status(self, force_query: bool = False) -> Dict[str, Any]:
        """
        فحص حالة صندوق التحالف والمحاولات المجانية من الذاكرة الحية فقط (Zero-Query / 0ms).
        معامل `force_query` مُبقى فقط للتوافق الخلفي ولا يُرسل أي طلب شبكي (التزاماً بالمادة 1).
        """
        _ = force_query  # حظر مطلق لإرسال 2015/1 وفق المادة (1)

        # 1. بوابة عضوية التحالف (منع 620001)
        alliance_info = self.get_alliance_info()
        aid = alliance_info["aid"]
        join_time = alliance_info["join_time"]
        first_join_time = alliance_info["first_join_time"]
        castle_lv = self.get_castle_level()
        depot_lv = self.get_building_level(self.DEPOT_BUILDING_ID)
        embassy_lv = self.get_building_level(self.EMBASSY_BUILDING_ID)

        if aid <= 0:
            return self._build_inactive_status(
                in_alliance=False,
                message="⚠️ الحساب غير منضم إلى أي تحالف حالياً",
                depot_lv=depot_lv,
                castle_lv=castle_lv,
                embassy_lv=embassy_lv,
            )

        # 2. بوابة شرط الفتح الحقيقي في اللعبة: المستودع (DEPOT bid=105) >= Lv.6 (منع 620002)
        if depot_lv < self.MIN_DEPOT_LEVEL or self._is_620002_locked(aid, depot_lv):
            return self._build_inactive_status(
                in_alliance=True,
                locked_620002=True,
                aid=aid,
                depot_lv=depot_lv,
                castle_lv=castle_lv,
                embassy_lv=embassy_lv,
                message=f"🔒 صندوق التحالف يتطلب المستودع Lv.{self.MIN_DEPOT_LEVEL} (الحالي: Lv.{depot_lv})",
            )

        # 3. بوابة الحرب / هجرة الممالك (منع 620003)
        if self.is_in_cross_kingdom_war():
            return self._build_inactive_status(
                in_alliance=True,
                in_war=True,
                aid=aid,
                depot_lv=depot_lv,
                castle_lv=castle_lv,
                embassy_lv=embassy_lv,
                message="⚔️ القلعة في حرب ممالك/هجرة حالياً — تخطي صندوق التحالف بأمان",
            )

        # 4. بوابة توفر بيانات allianceTreasureCtrl في الذاكرة الحية (المادة 1: تخطٍ آمن بلا استعلام)
        ctrl = self._get_live_treasure_ctrl()
        if ctrl is None:
            return self._build_inactive_status(
                in_alliance=True,
                missing_ctrl=True,
                aid=aid,
                depot_lv=depot_lv,
                castle_lv=castle_lv,
                embassy_lv=embassy_lv,
                message="⏳ بيانات صندوق التحالف غير متوفرة في الذاكرة الحية بعد — تخطي آمن",
            )

        now_ts = self.get_server_now()
        other_info = self._read_other_info(ctrl)
        sorted_treasures = self._read_sorted_treasures(ctrl)
        dig_list = self._read_dig_list(ctrl)
        help_list = self._read_help_list(ctrl)
        can_help_list = self._read_can_help_list(ctrl)
        open_treasure_enabled = self.is_open_treasure_enabled()

        # 5. بوابة ساعة الانضمام للتحالف (minJoinAlliance = 3600s مع استثناء أول انضمام — منع 620004)
        min_join_sec = self._safe_int(other_info.get("minJoinAlliance"), 3600)
        join_cooldown_rem = self._get_join_cooldown_remaining(join_time, first_join_time, min_join_sec, now_ts)
        if join_cooldown_rem > 0:
            rem_m = max(1, (join_cooldown_rem + 59) // 60)
            return self._build_inactive_status(
                in_alliance=True,
                join_cooldown_active=True,
                aid=aid,
                depot_lv=depot_lv,
                castle_lv=castle_lv,
                embassy_lv=embassy_lv,
                message=f"⏳ بانتظار اكتمال ساعة الانضمام للتحالف قبل تفعيل الصندوق (متبقي {rem_m} دقيقة)",
            )

        # 6. تحليل الصناديق الخاصة المحفورة (digListInfo)
        my_uid = self._resolve_my_uid()
        can_receive_list: List[Dict[str, Any]] = []
        active_digs: List[Dict[str, Any]] = []
        call_help_candidates: List[Dict[str, Any]] = []

        for d in dig_list:
            can_receive = _is_truthy_flag(d.get("canReceive"))
            endtime = self._safe_int(d.get("endtime"), 0)
            d_idx = self._safe_int(d.get("index"), 0)
            is_helped = _is_truthy_flag(d.get("isHelped"))
            assist_nick = str(d.get("assistNickName") or "").strip()
            if can_receive or is_helped or assist_nick:
                d_owner_i = self._safe_int(d.get("ownUid"), self._safe_int(my_uid, 0))
                self._mark_help_chest_closed(aid, d_owner_i, d_idx, endtime=endtime, now_ts=now_ts)
            if can_receive or (endtime > 0 and (endtime + self.CLOCK_SAFETY_BUFFER_SEC) <= now_ts):
                can_receive_list.append(d)
            else:
                active_digs.append(d)
                can_call_help = not _is_falsy_flag(d.get("canCallHelp", True))
                if (
                    open_treasure_enabled
                    and d_idx > 0
                    and can_call_help
                    and not is_helped
                    and not assist_nick
                    and not self._is_dig_help_already_called(d_idx, endtime)
                ):
                    call_help_candidates.append(d)

        is_digging = len(active_digs) > 0
        slot_occupied = len(dig_list) >= self.MAX_CONCURRENT_DIGS
        dig_remain = (
            min(max(0, self._safe_int(a.get("endtime"), 0) - now_ts) for a in active_digs)
            if is_digging else 0
        )

        # 7. تحليل قائمة جوائز وحالة مساعدة أعضاء التحالف (helpInfo)
        can_receive_help_rewards: List[Dict[str, Any]] = []
        for h in help_list:
            can_recv = _is_truthy_flag(h.get("canReceive"))
            endtime_h = self._safe_int(h.get("endtime"), 0)
            if _is_truthy_flag(h.get("isHelped")) or can_recv:
                self._mark_help_chest_closed(
                    aid,
                    self._safe_int(h.get("ownUid") if h.get("ownUid") is not None else h.get("uid"), 0),
                    self._safe_int(h.get("index") if h.get("index") is not None else h.get("helpedIndex"), 0),
                    endtime=endtime_h,
                    now_ts=now_ts,
                )
            if can_recv or (endtime_h > 0 and (endtime_h + self.CLOCK_SAFETY_BUFFER_SEC) <= now_ts):
                can_receive_help_rewards.append(h)

        is_helping = self._is_helping_now(help_list, now_ts)

        # 8. تنقية وترتيب قائمة الأعضاء المؤهلين للمساعدة (canHelpList) بالأعلى جودة
        # مع التحقق الصارم من طزاجة اللقطة (≤ 45ث) وإزالة شرط canCallHelp الخاطئ (Lua: 94, 602-629)
        can_help_snapshot_fresh, can_help_snapshot_age = self._is_can_help_snapshot_fresh()
        unhelped_members: List[Dict[str, Any]] = []
        seen_help_pairs: Set[Tuple[int, int]] = set()
        for m in can_help_list:
            raw_uid = (
                m.get("helpedUid") if m.get("helpedUid") is not None
                else (m.get("ownUid") if m.get("ownUid") is not None else m.get("uid"))
            )
            raw_idx = m.get("helpedIndex") if m.get("helpedIndex") is not None else m.get("index")
            if raw_uid is None or raw_idx is None:
                continue
            m_uid_s = str(raw_uid).strip()
            if my_uid and m_uid_s == my_uid:
                continue
            h_uid_i = self._safe_int(raw_uid, 0)
            h_idx_i = self._safe_int(raw_idx, 0)
            if h_uid_i <= 0 or h_idx_i <= 0 or (h_uid_i, h_idx_i) in seen_help_pairs:
                continue
            m_end = self._safe_int(m.get("endtime"), 0)
            assist_nick_m = str(m.get("assistNickName") or "").strip()
            if _is_truthy_flag(m.get("isHelped")) or _is_truthy_flag(m.get("canReceive")) or assist_nick_m:
                self._mark_help_chest_closed(aid, h_uid_i, h_idx_i, endtime=m_end, now_ts=now_ts)
                continue
            if m_end > 0 and m_end <= (now_ts + 2):
                continue
            if self._is_help_chest_closed(aid, h_uid_i, h_idx_i):
                continue
            seen_help_pairs.add((h_uid_i, h_idx_i))
            unhelped_members.append(m)

        unhelped_members.sort(
            key=lambda m: (-self._safe_int(m.get("quality"), 0), self._safe_int(m.get("endtime"), 0))
        )
        if not can_help_snapshot_fresh:
            unhelped_members = []

        # 9. حساب العدادات وشروط الحفر المجاني الآمن 100% (مطابق لـ getDigBtnStatus في Lua)
        available_indices = [self._safe_int(t.get("index"), 0) for t in sorted_treasures]
        best_treasure_index = available_indices[0] if available_indices else None

        dig_count = self._safe_int(other_info.get("digCount"), 0)
        max_dig_count = self._safe_int(other_info.get("maxDigCount"), 8) or 8
        next_free_dig_time = self._safe_int(other_info.get("nextFreeDigTime"), 0)
        left_free_today = max(0, max_dig_count - dig_count)

        help_count = self._safe_int(other_info.get("helpCount"), 0)
        max_help_count = self._safe_int(other_info.get("maxHelpCount"), 10) or 10
        left_help_today = max(0, max_help_count - help_count)

        cooldown_cleared = (
            next_free_dig_time <= 0
            or (next_free_dig_time + self.CLOCK_SAFETY_BUFFER_SEC) <= now_ts
        )

        # الحفر المجاني متاح حصراً عند تحقق الشروط الخمسة معاً (حماية مطلقة للذهب + حد 8 متزامنة):
        free_dig_ready = (
            open_treasure_enabled
            and left_free_today > 0
            and cooldown_cleared
            and not slot_occupied
            and len(available_indices) > 0
        )

        can_help_others = (
            not is_helping
            and left_help_today > 0
            and len(unhelped_members) > 0
        )
        can_request_help = len(call_help_candidates) > 0
        claimable_personal = can_receive_list if open_treasure_enabled else []

        ready = bool(
            claimable_personal
            or can_receive_help_rewards
            or can_request_help
            or free_dig_ready
            or can_help_others
        )

        if not open_treasure_enabled:
            dig_state_reason = "ℹ️ فتح وحفر كنز التحالف الخاص معطّل من الإعدادات"
        elif slot_occupied:
            dig_state_reason = f"⏳ بلغت الصناديق المحفورة الحد الأقصى المتزامن ({len(dig_list)}/{self.MAX_CONCURRENT_DIGS})"
        elif left_free_today <= 0:
            dig_state_reason = f"✅ تم استهلاك كافة محاولات حفر صناديق التحالف اليوم ({max_dig_count}/{max_dig_count})"
        elif not cooldown_cleared:
            cd_m = max(1, max(0, next_free_dig_time - now_ts) // 60)
            dig_state_reason = f"⏳ صندوق التحالف في فترة تبريد مجانية (متبقي {cd_m} دقيقة | تم {dig_count}/{max_dig_count} اليوم)"
        elif not available_indices:
            dig_state_reason = "⏳ تم حفر كافة الصناديق المعروضة في النافذة الحالية بانتظار التحديث التلقائي"
        elif is_digging and not free_dig_ready:
            rem_m = max(1, dig_remain // 60)
            dig_state_reason = f"⏳ صندوق التحالف قيد الحفر حالياً (متبقي {rem_m} دقيقة | تم {dig_count}/{max_dig_count} اليوم)"
        else:
            dig_state_reason = "صندوق التحالف غير متاح للحفر المجاني حالياً"

        if claimable_personal or can_receive_help_rewards:
            total_pending_claims = len(claimable_personal) + len(can_receive_help_rewards)
            msg = f"🎁 يوجد {total_pending_claims} جوائز صناديق تحالف ومساعدة جاهزة للاستلام فوراً!"
        elif free_dig_ready:
            msg = f"🎁 حفر صندوق التحالف المجاني متاح وجاهز فوراً! (متبقي {left_free_today}/{max_dig_count} اليوم)"
        elif can_request_help:
            msg = f"🤝 يوجد {len(call_help_candidates)} صندوق خاص قيد الحفر بانتظار طلب المساعدة"
        elif can_help_others:
            msg = f"🤝 يوجد {len(unhelped_members)} أعضاء تحالف بانتظار المساعدة (متبقي {left_help_today}/{max_help_count} اليوم)"
        else:
            msg = dig_state_reason

        return {
            "ready": ready,
            "in_alliance": True,
            "locked_620002": False,
            "in_war": False,
            "missing_ctrl": False,
            "join_cooldown_active": False,
            "aid": aid,
            "join_time": join_time,
            "first_join_time": first_join_time,
            "depot_lv": depot_lv,
            "castle_lv": castle_lv,
            "embassy_lv": embassy_lv,
            "open_treasure_enabled": open_treasure_enabled,
            "slot_occupied": slot_occupied,
            "free_dig_ready": free_dig_ready,
            "dig_list": dig_list,
            "can_receive_list": can_receive_list,
            "can_receive_help_rewards": can_receive_help_rewards,
            "call_help_candidates": call_help_candidates,
            "can_help_list": can_help_list,
            "unhelped_members": unhelped_members,
            "active_digs": active_digs,
            "is_helping": is_helping,
            "can_help_others": can_help_others,
            "can_help_snapshot_fresh": can_help_snapshot_fresh,
            "can_help_snapshot_age_sec": (
                round(can_help_snapshot_age, 2) if can_help_snapshot_age is not None else None
            ),
            "can_request_help": can_request_help,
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
            "best_treasure_index": best_treasure_index,
            "treasure_info": sorted_treasures,
            "dig_state_reason": dig_state_reason,
            "message": msg,
        }

    # ════════════════════════════════════════════════════════════════
    #  التنفيذ الرئيسي (صفر استعلامات 2015/1 — صفر تعديل يدوي على init_data)
    # ════════════════════════════════════════════════════════════════

    def _handle_fatal_gate_error(self, err_code: str, aid: int, depot_lv: int) -> Optional[str]:
        """التعامل مع أخطاء البوابات القاطعة (620001..620004) وإرجاع رسالة التوقف الآمن."""
        if err_code == self.ERR_STORE_HOUSE_LV_NOT_ENOUGH:
            self._record_620002_lock(aid, depot_lv)
            return f"🔒 صندوق التحالف يتطلب المستودع Lv.{self.MIN_DEPOT_LEVEL} (كود 620002)"
        if err_code == self.ERR_NOT_FOUND_ALLIANCE:
            return "⚠️ الحساب غير منضم إلى تحالف حالياً (كود 620001)"
        if err_code == self.ERR_NOT_IN_SELF_KINGDOM:
            return "⚔️ القلعة خارج المملكة الأم/في حرب حالياً (كود 620003)"
        if err_code == self.ERR_JOIN_LESS_1_HOUR:
            return "⏳ لم تكتمل ساعة الانضمام للتحالف بعد (كود 620004)"
        return None

    async def run(self) -> TaskResult:
        """تنفيذ مهمة صندوق التحالف بالاعتماد الحصري على الذاكرة الحية وضمان صفر طلبات مرفوضة."""
        self.log.info("📦 بدء فحص مهمة صندوق التحالف (Alliance Treasure) من الذاكرة الحية...")

        # ── الخطوة 0: الفحص المسبق الكامل من الذاكرة الحية (0ms / 0-Network) ──
        st = await self.get_free_status()
        if (
            not st.get("in_alliance")
            or st.get("locked_620002")
            or st.get("in_war")
            or st.get("missing_ctrl")
            or st.get("join_cooldown_active")
        ):
            self.log.info(f"ℹ️ [صندوق التحالف] {st.get('message')}. تخطي المهمة بأمان.")
            return TaskResult(success=True, message=st.get("message", "غير متاح"), data=st)

        if not st.get("ready"):
            self.log.info(f"ℹ️ [صندوق التحالف] {st.get('message')}. لا توجد إجراءات جاهزة (0 طلبات).")
            return TaskResult(success=True, message=st.get("message", "لا توجد إجراءات جاهزة"), data=st)

        aid = self._safe_int(st.get("aid"), 0)
        depot_lv = self._safe_int(st.get("depot_lv"), 0)
        open_treasure_enabled = bool(st.get("open_treasure_enabled", True))
        my_uid_str = self._resolve_my_uid()

        total_received = 0
        total_help_rewards = 0
        total_helped = 0
        help_requested_count = 0
        abort_personal_dig = False

        # ── الخطوة 1: استلام جوائز مساعدة أعضاء التحالف المكتملة (2015/6 - receiveType: 2) ──
        seen_help_claims: Set[Tuple[int, int]] = set()
        for item in st.get("can_receive_help_rewards", []):
            own_uid = self._safe_int(item.get("ownUid"), 0)
            idx = self._safe_int(item.get("index"), 0)
            nick = item.get("nickName", f"uid:{own_uid}")
            if own_uid <= 0 or idx <= 0 or (own_uid, idx) in seen_help_claims:
                continue
            seen_help_claims.add((own_uid, idx))

            self.log.info(f"🎁 استلام جائزة مساعدة العضو {nick} [UID: {own_uid}, Index: {idx}] (2015/6 Type 2)...")
            await asyncio.sleep(round(random.uniform(0.9, 1.7), 2))
            r_recv = await self.conn.query(
                self.CMD_ALLIANCE_TREASURE,
                self.REQ_RECEIVE,
                {"receiveType": 2, "ownUid": own_uid, "index": idx},
                timeout=12,
            )
            err_hr = str(r_recv.get("err", "-1")) if isinstance(r_recv, dict) else "timeout"
            if err_hr == "0":
                total_help_rewards += 1
                self._mark_help_chest_closed(
                    aid,
                    own_uid,
                    idx,
                    endtime=self._safe_int(item.get("endtime"), 0),
                    now_ts=self.get_server_now(),
                )
                self.log.info(f"✅ تم استلام جائزة مساعدة العضو {nick} لصندوق #{idx} بنجاح!")
            elif err_hr == self.ERR_NO_TREASURE:
                self._mark_help_chest_closed(
                    aid,
                    own_uid,
                    idx,
                    endtime=self._safe_int(item.get("endtime"), 0),
                    now_ts=self.get_server_now(),
                )
                self.log.info(f"ℹ️ جائزة مساعدة العضو {nick} #{idx} مستلمة أو غير موجودة ({err_hr}).")
            else:
                fatal_msg = self._handle_fatal_gate_error(err_hr, aid, depot_lv)
                if fatal_msg:
                    self.log.info(f"🛑 [صندوق التحالف] {fatal_msg}")
                    return TaskResult(success=True, message=fatal_msg, data=await self.get_free_status())
                self.log.warning(f"⚠️ تعذر استلام جائزة مساعدة العضو {nick} #{idx}: {err_hr}")

        # ── الخطوة 2: مساعدة عضو تحالف واحد فقط (2015/5) مع بوابة isHelping() وطزاجة اللقطة ──
        # إعادة قراءة الذاكرة الحية (0ms) لتعكس أي جائزة مساعدة استُلمت في الخطوة 1
        st = await self.get_free_status()
        if st.get("can_help_others") and not st.get("is_helping"):
            left_help_slots = self._safe_int(st.get("left_help_today"), 0)
            initial_candidates = st.get("unhelped_members", [])
            self.log.info(f"🤝 فحص طلبات مساعدة أعضاء التحالف (المتاح {left_help_slots} اليوم | مرشحون: {len(initial_candidates)})...")
            attempted_help_targets: Set[Tuple[int, int]] = set()

            while True:
                # إعادة قراءة الذاكرة الحية في كل دورة لضمان التوافق مع rspdata.canHelpList وحد الطزاجة (≤ 45ث)
                st = await self.get_free_status()
                if not st.get("can_help_others") or st.get("is_helping"):
                    break

                selected_chest: Optional[Dict[str, Any]] = None
                h_uid_i = 0
                h_idx_i = 0
                c_end = 0
                now_loop = self.get_server_now()

                for chest in st.get("unhelped_members", []):
                    h_uid = (
                        chest.get("helpedUid") if chest.get("helpedUid") is not None
                        else (chest.get("ownUid") if chest.get("ownUid") is not None else chest.get("uid"))
                    )
                    h_idx = chest.get("helpedIndex") if chest.get("helpedIndex") is not None else chest.get("index")
                    cand_uid = self._safe_int(h_uid, 0)
                    cand_idx = self._safe_int(h_idx, 0)
                    if cand_uid <= 0 or cand_idx <= 0 or (cand_uid, cand_idx) in attempted_help_targets:
                        continue
                    cand_end = self._safe_int(chest.get("endtime"), 0)
                    if cand_end > 0 and cand_end <= (now_loop + 2):
                        continue
                    if not self._try_acquire_help_target(aid, cand_uid, cand_idx):
                        continue
                    selected_chest = chest
                    h_uid_i = cand_uid
                    h_idx_i = cand_idx
                    c_end = cand_end
                    break

                if selected_chest is None:
                    break

                attempted_help_targets.add((h_uid_i, h_idx_i))
                nick = selected_chest.get("nickName", f"uid:{h_uid_i}")
                mark_chest_closed = False
                should_stop_help = False
                fatal_abort_msg: Optional[str] = None
                try:
                    self.log.info(f"🤝 تقديم مساعدة صندوق التحالف للعضو {nick} [UID: {h_uid_i}, Index: {h_idx_i}] (2015/5)...")
                    await asyncio.sleep(round(random.uniform(0.9, 1.8), 2))
                    r_help = await self.conn.query(
                        self.CMD_ALLIANCE_TREASURE,
                        self.REQ_HELP_OTHER,
                        {"helpedUid": h_uid_i, "helpedIndex": h_idx_i},
                        timeout=6,
                    )
                    err_h = str(r_help.get("err", "-1")) if isinstance(r_help, dict) else "timeout"
                    if err_h == "0":
                        total_helped += 1
                        mark_chest_closed = True
                        # بعد نجاح أول مساعدة يصبح isHelping() = True ولا يُسمح بمساعدة عضو ثانٍ
                        should_stop_help = True
                        self.log.info(f"✅ تم تقديم المساعدة للعضو {nick} بنجاح!")
                    elif err_h in (self.ERR_NO_TREASURE, self.ERR_ALREADY_HELPED):
                        mark_chest_closed = True
                        raw_rsp = (
                            r_help.get("rspdata")
                            if isinstance(r_help, dict) and isinstance(r_help.get("rspdata"), dict)
                            else (
                                r_help.get("data")
                                if isinstance(r_help, dict) and isinstance(r_help.get("data"), dict)
                                else {}
                            )
                        )
                        has_refreshed_list = "canHelpList" in raw_rsp and raw_rsp.get("canHelpList") is not None
                        if not has_refreshed_list:
                            should_stop_help = True
                        self.log.info(f"ℹ️ تخطي صندوق العضو {nick} #{h_idx_i} (تمت مساعدته مسبقاً أو اختفى: {err_h}).")
                    else:
                        fatal_abort_msg = self._handle_fatal_gate_error(err_h, aid, depot_lv)
                        if fatal_abort_msg:
                            self.log.info(f"🛑 [صندوق التحالف] {fatal_abort_msg}")
                        else:
                            self.log.warning(f"⚠️ توقف مساعدة الأعضاء عند العضو {nick}: {err_h}")
                        should_stop_help = True
                except Exception as e_h:
                    self.log.debug(f"تنبيه أثناء مساعدة العضو {nick}: {e_h}")
                    should_stop_help = True
                finally:
                    self._release_help_target(
                        aid,
                        h_uid_i,
                        h_idx_i,
                        mark_closed=mark_chest_closed,
                        endtime=c_end,
                        now_ts=self.get_server_now(),
                    )

                if fatal_abort_msg:
                    return TaskResult(
                        success=True,
                        message=fatal_abort_msg,
                        data={**(await self.get_free_status()), "helped": total_helped, "help_rewards": total_help_rewards},
                    )
                if should_stop_help:
                    break

        # ── الخطوة 3: استلام الصناديق الخاصة المكتملة فقط عند تفعيل open_treasure (2015/6 Type 1) ──
        if open_treasure_enabled:
            st = await self.get_free_status()
            seen_personal_claims: Set[int] = set()
            for d in st.get("can_receive_list", []):
                d_idx = self._safe_int(d.get("index") if d.get("index") is not None else d.get("digIndex"), 0)
                if d_idx <= 0 or d_idx in seen_personal_claims:
                    continue
                seen_personal_claims.add(d_idx)
                d_own_uid = self._safe_int(d.get("ownUid"), self._safe_int(my_uid_str, 0))

                self.log.info(f"🎁 استلام جائزة صندوق التحالف المكتمل #{d_idx} [UID: {d_own_uid}] (2015/6 Type 1)...")
                await asyncio.sleep(round(random.uniform(1.0, 1.8), 2))
                try:
                    r_recv = await self.conn.query(
                        self.CMD_ALLIANCE_TREASURE,
                        self.REQ_RECEIVE,
                        {"receiveType": 1, "ownUid": d_own_uid, "index": d_idx},
                        timeout=12,
                    )
                    err_r = str(r_recv.get("err", "-1")) if isinstance(r_recv, dict) else "timeout"
                    if err_r == "0":
                        total_received += 1
                        self._mark_help_chest_closed(
                            aid,
                            d_own_uid,
                            d_idx,
                            endtime=self._safe_int(d.get("endtime"), 0),
                            now_ts=self.get_server_now(),
                        )
                        self.log.info(f"✅ تم استلام جائزة صندوق التحالف الخاص #{d_idx} بنجاح!")
                    elif err_r == self.ERR_NO_TREASURE:
                        self._mark_help_chest_closed(
                            aid,
                            d_own_uid,
                            d_idx,
                            endtime=self._safe_int(d.get("endtime"), 0),
                            now_ts=self.get_server_now(),
                        )
                        self.log.info(f"ℹ️ جائزة صندوق التحالف #{d_idx} مستلمة أو غير موجودة ({err_r}).")
                    else:
                        fatal_msg = self._handle_fatal_gate_error(err_r, aid, depot_lv)
                        if fatal_msg:
                            self.log.info(f"🛑 [صندوق التحالف] {fatal_msg}")
                            return TaskResult(success=True, message=fatal_msg, data=await self.get_free_status())
                        abort_personal_dig = True
                        self.log.warning(f"⚠️ تعذر استلام جائزة صندوق التحالف #{d_idx}: {err_r}")
                except Exception as e_r:
                    abort_personal_dig = True
                    self.log.debug(f"تنبيه أثناء استلام جائزة صندوق التحالف #{d_idx}: {e_r}")

        # ── الخطوة 4: طلب مساعدة التحالف (2015/4) لأي صندوق خاص قيد الحفر لم يُطلب له مساعدة بعد ──
        if open_treasure_enabled and not abort_personal_dig:
            st = await self.get_free_status()
            for d in st.get("call_help_candidates", []):
                d_idx = self._safe_int(d.get("index"), 0)
                d_end = self._safe_int(d.get("endtime"), 0)
                if d_idx <= 0 or self._is_dig_help_already_called(d_idx, d_end):
                    continue
                self.log.info(f"🤝 طلب مساعدة أعضاء التحالف للصندوق قيد الحفر #{d_idx} (2015/4)...")
                await asyncio.sleep(round(random.uniform(0.7, 1.3), 2))
                try:
                    r_call = await self.conn.query(
                        self.CMD_ALLIANCE_TREASURE,
                        self.REQ_CALL_HELP,
                        {"index": d_idx},
                        timeout=6,
                    )
                    err_c = str(r_call.get("err", "-1")) if isinstance(r_call, dict) else "timeout"
                    now_c = self.get_server_now()
                    if err_c == "0":
                        help_requested_count += 1
                        self._record_dig_help_called(d_idx, d_end, now_c)
                        self.log.info(f"✅ تم إرسال طلب مساعدة التحالف للصندوق #{d_idx} بنجاح.")
                    elif err_c in (self.ERR_ALREADY_CALL_HELP, self.ERR_ALREADY_HELPED):
                        self._record_dig_help_called(d_idx, d_end, now_c)
                        self.log.info(f"ℹ️ الصندوق #{d_idx} سبق طلب مساعدته أو تمت مساعدته ({err_c}).")
                    else:
                        fatal_msg = self._handle_fatal_gate_error(err_c, aid, depot_lv)
                        if fatal_msg:
                            self.log.info(f"🛑 [صندوق التحالف] {fatal_msg}")
                            return TaskResult(success=True, message=fatal_msg, data=await self.get_free_status())
                        self.log.warning(f"⚠️ نتيجة طلب مساعدة الصندوق #{d_idx}: {err_c}")
                except Exception as e_call:
                    self.log.debug(f"تنبيه أثناء طلب مساعدة الصندوق #{d_idx}: {e_call}")

        # ── الخطوة 5: التحقق الصارم من توفر الحفر المجاني من الذاكرة الحية (حماية الذهب 100%) ──
        st = await self.get_free_status()
        if abort_personal_dig or not open_treasure_enabled or not st.get("free_dig_ready"):
            reason_msg = st.get("dig_state_reason") or st.get("message", "لا يوجد حفر مجاني جاهز الآن")
            summary_parts = []
            if total_received > 0:
                summary_parts.append(f"استلام {total_received} صندوق مكتمل")
            if total_help_rewards > 0:
                summary_parts.append(f"استلام {total_help_rewards} جائزة مساعدة أعضاء")
            if total_helped > 0:
                summary_parts.append(f"مساعدة {total_helped} عضو تحالف")
            if help_requested_count > 0:
                summary_parts.append(f"طلب مساعدة لـ {help_requested_count} صندوق")

            final_msg = f"{', '.join(summary_parts)} ({reason_msg})" if summary_parts else reason_msg
            self.log.info(f"ℹ️ [صندوق التحالف] {final_msg}.")
            return TaskResult(
                success=True,
                message=final_msg,
                data={
                    **st,
                    "received": total_received,
                    "help_rewards": total_help_rewards,
                    "helped": total_helped,
                    "help_requested": help_requested_count,
                },
            )

        # ── الخطوة 6: اختيار الصندوق الأعلى جودة (quality تنازلياً) وبدء الحفر المجاني (2015/3) ──
        target_index = st.get("best_treasure_index")
        if target_index is None:
            final_msg = "⏳ لا توجد صناديق متاحة للحفر في الذاكرة الحية حالياً"
            return TaskResult(
                success=True,
                message=final_msg,
                data={
                    **st,
                    "received": total_received,
                    "help_rewards": total_help_rewards,
                    "helped": total_helped,
                    "help_requested": help_requested_count,
                },
            )

        best_chest = (st.get("treasure_info") or [{}])[0]
        best_quality = self._safe_int(best_chest.get("quality"), 0)
        self.log.info(
            f"📦 إرسال طلب حفر صندوق التحالف المجاني (2015/3) للصندوق #{target_index} (جودة {best_quality})..."
        )
        await asyncio.sleep(round(random.uniform(0.8, 1.5), 2))
        resp_dig = await self.conn.query(
            self.CMD_ALLIANCE_TREASURE,
            self.REQ_DIG,
            {"index": int(target_index)},
            timeout=8,
        )

        err_dig = str(resp_dig.get("err", "-1")) if isinstance(resp_dig, dict) else "timeout"
        if err_dig != "0":
            fatal_msg = self._handle_fatal_gate_error(err_dig, aid, depot_lv)
            if fatal_msg:
                self.log.info(f"🛑 [صندوق التحالف] {fatal_msg}")
                return TaskResult(success=True, message=fatal_msg, data=await self.get_free_status())
            if err_dig in (self.ERR_IN_CD_TIME, self.ERR_COUNT_NOT_ENOUGH, self.ERR_NOT_ENOUGH_GOLD):
                info_msg = f"ℹ️ توقف حفر صندوق التحالف بأمان (كود {err_dig})"
                self.log.info(info_msg)
                return TaskResult(success=True, message=info_msg, data=await self.get_free_status())
            self.log.error(f"❌ فشل بدء حفر صندوق التحالف: {err_dig}")
            return TaskResult(success=False, message=f"فشل حفر صندوق التحالف: {err_dig}", data=await self.get_free_status())

        # قراءة بيانات الحفر الجديد فقط (دون أي تعديل يدوي — LiveMemoryEngine يزامن رد 2015/3 تلقائياً)
        dig_data = resp_dig.get("rspdata") if isinstance(resp_dig.get("rspdata"), dict) else (resp_dig.get("data") or {})
        new_dig_info = dig_data.get("newDigInfo", {}) if isinstance(dig_data, dict) else {}
        dig_real_index = self._safe_int(new_dig_info.get("index"), 0) if isinstance(new_dig_info, dict) else 0
        dig_real_end = self._safe_int(new_dig_info.get("endtime"), 0) if isinstance(new_dig_info, dict) else 0

        # ── الخطوة 7: طلب مساعدة التحالف للصندوق الجديد (2015/4) ──
        can_call_help = not _is_falsy_flag(new_dig_info.get("canCallHelp", True)) if isinstance(new_dig_info, dict) else True
        already_helped = _is_truthy_flag(new_dig_info.get("isHelped")) if isinstance(new_dig_info, dict) else False
        assist_nick = str(new_dig_info.get("assistNickName") or "").strip() if isinstance(new_dig_info, dict) else ""

        if (
            dig_real_index > 0
            and can_call_help
            and not already_helped
            and not assist_nick
            and not self._is_dig_help_already_called(dig_real_index, dig_real_end)
        ):
            self.log.info(f"🤝 طلب مساعدة أعضاء التحالف لتسريع صندوق التحالف الجديد #{dig_real_index} (2015/4)...")
            await asyncio.sleep(round(random.uniform(0.6, 1.2), 2))
            try:
                r_call = await self.conn.query(
                    self.CMD_ALLIANCE_TREASURE,
                    self.REQ_CALL_HELP,
                    {"index": dig_real_index},
                    timeout=6,
                )
                err_c = str(r_call.get("err", "-1")) if isinstance(r_call, dict) else "timeout"
                now_c = self.get_server_now()
                if err_c == "0":
                    help_requested_count += 1
                    self._record_dig_help_called(dig_real_index, dig_real_end, now_c)
                    self.log.info(f"✅ تم إرسال طلب مساعدة التحالف للصندوق #{dig_real_index} بنجاح.")
                elif err_c in (self.ERR_ALREADY_CALL_HELP, self.ERR_ALREADY_HELPED):
                    self._record_dig_help_called(dig_real_index, dig_real_end, now_c)
                    self.log.info(f"ℹ️ الصندوق #{dig_real_index} سبق طلب مساعدته ({err_c}).")
                else:
                    self.log.warning(f"⚠️ نتيجة طلب مساعدة الصندوق #{dig_real_index}: {err_c}")
            except Exception as e_help:
                self.log.debug(f"تنبيه أثناء طلب مساعدة التحالف: {e_help}")

        # لقطة نهائية من الذاكرة الحية (0ms) لتحديث AccountContext في bot_manager بدقة
        final_st = await self.get_free_status()
        left_times = self._safe_int(final_st.get("left_free_today"), max(0, self._safe_int(st.get("left_free_today"), 1) - 1))

        res_msg = f"🎁 تم حفر صندوق التحالف المجاني #{target_index} (جودة {best_quality}) بنجاح"
        if total_received > 0:
            res_msg += f" واستلام {total_received} صندوق"
        if total_help_rewards > 0:
            res_msg += f" واستلام {total_help_rewards} جائزة مساعدة"
        if help_requested_count > 0:
            res_msg += " وطلب المساعدة"
        if total_helped > 0:
            res_msg += f" ومساعدة {total_helped} عضو"
        res_msg += f" (متبقي {left_times} اليوم)"

        self.log.info(f"🎉 {res_msg}")

        return TaskResult(
            success=True,
            message=res_msg,
            data={
                **final_st,
                "index": target_index,
                "dig_index": dig_real_index or None,
                "received": total_received,
                "help_rewards": total_help_rewards,
                "helped": total_helped,
                "help_requested": help_requested_count,
            },
        )
