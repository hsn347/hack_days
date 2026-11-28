    # -*- coding: utf-8 -*-
"""
tasks/savings_bank.py — مهمة دار الادخار وبنك التوفير (Savings Bank Task)
══════════════════════════════════════════════════════════════════════════════════════

دورة عمل المهمة:
  1. فحص الوديعة الحالية في دار الادخار (savingsBankAgCtrl):
     - إذا كانت الوديعة مكتملة المدة ← سحب الوديعة مع الأرباح تلقائياً (6023/2).
     - إذا كانت قيد الاستثمار ← حساب المدة المتبقية وتعيين موعد المراجعة.
  2. إذا لم تكن هناك وديعة نشطة (أو بعد سحب الأرباح):
     - إيداع الذهب تلقائياً بأقصى حد متاح (6023/1) للمدة المختارة (1 أو 7 أو 15 أو 30 يوماً).

الاستخدام كملف مستقل:
    python tasks/savings_bank.py --email "johan2003@yopmail.com" --days 7
    python tasks/savings_bank.py --email "samartilleli@yopmail.com" --days 7
    python tasks/savings_bank.py --email "zzoro8290@gmail.com" --days 30
    python tasks/savings_bank.py --email "ossso5040@gmail.com" --days 15 --deposit 4000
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
import json
import logging
import random
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from tasks.base_task import BaseTask, TaskResult
from game_client import GameConnection


# ════════════════════════════════════════════════════════════════════
#  ثوابت وخطط دار الادخار
# ════════════════════════════════════════════════════════════════════

DAY1_PRIVILEGE_GIFT_ID = 71539

SAVINGS_PLANS: Dict[int, Dict[str, Any]] = {
    1:  {"name": "خطة يوم واحد (يومية)", "max_deposit": 2000, "days": 1, "gift_id": DAY1_PRIVILEGE_GIFT_ID},
    7:  {"name": "خطة 7 أيام (أسبوعية)",  "max_deposit": 2000, "days": 7},
    15: {"name": "خطة 15 يوماً (نصف شهرية)", "max_deposit": 2000, "days": 15},
    30: {"name": "خطة 30 يوماً (شهرية)",  "max_deposit": 2000, "days": 30},
}

DEFAULT_DAYS = 7
GOLD_ITEM_ID = 1001
WITHDRAW_MATURITY_BUFFER_SEC = 3
MIN_UNLOCK_CASTLE_LV = 20
MIN_SAVING_DEPOSIT = 100
MAX_SAVING_DEPOSIT_CAP = 6000


def get_castle_saving_limits(castle_lv: int) -> Tuple[int, int]:
    """
    استخراج الحد الأدنى والأقصى لإيداع دار الادخار حسب مستوى القلعة.
    مطابق لجدول city_unlock.lua (savingLimit) و savingBankCtrl.lua:165-171, 232-242:
      - لفل 1..19: (0, 0) — دار الادخار مغلقة كلياً.
      - لفل 20..29: (100, 1000 + (castle_lv - 20) * 500)
      - لفل 30+:    (100, 6000)
    """
    lv = int(castle_lv or 0)
    if lv < MIN_UNLOCK_CASTLE_LV:
        return (0, 0)
    if lv < 30:
        return (MIN_SAVING_DEPOSIT, 1000 + (lv - 20) * 500)
    return (MIN_SAVING_DEPOSIT, MAX_SAVING_DEPOSIT_CAP)


# ── سجلات حراسة عابرة للدورات (آمنة للخيوط دون المساس بـ init_data) ──
_SAVINGS_STATE_LOCK = threading.Lock()
_DAY1_PRIVILEGE_LOCK: Dict[str, Dict[str, Any]] = {}
_ERR7_FEATURE_LOCK: Dict[str, Dict[str, Any]] = {}
_KINGDOM_ERR7_LOCKED_LV: Dict[Tuple[int, int], int] = {}
_ACTIVE_SLIP_COOLDOWN: Dict[str, int] = {}
_CONFIRMED_SLIP_END: Dict[str, Dict[str, Any]] = {}
_WITHDRAWN_SLIP_START: Dict[str, int] = {}


# ════════════════════════════════════════════════════════════════════
#  كلاس المهمة (SavingsBankTask)
# ════════════════════════════════════════════════════════════════════

class SavingsBankTask(BaseTask):
    """
    مهمة إدارة دار الادخار وسحب الأرباح وإيداع الذهب.
    تعتمد كلياً على الذاكرة الحية في القراءة (Zero-Query) وإشعارات السيرفر في التحديث.
    """
    name = "savings_bank"

    def __init__(self, conn: GameConnection, config: dict = None):
        super().__init__(conn, config)

    # ── دوال الاستعلام الحصري عن دار الادخار من الذاكرة الحية (0ms) ──

    def _get_account_guard_key(self) -> str:
        """معرف ثابت للحساب لعزل سجلات الحراسة العابرة للدورات بأمان."""
        uid_str = str(getattr(self, "uid", "") or "").strip()
        if uid_str and uid_str != "0":
            return f"uid:{uid_str}"
        return f"email:{str(getattr(self, 'email', '') or '').strip().lower()}"

    def has_savings_bank_data(self) -> bool:
        """
        التحقق من وصول متحكم دار الادخار (savingsBankAgCtrl) ضمن حزمة التهيئة 1000/1
        في الذاكرة الحية دون إرسال أي طلب استعلام شبكي (Zero-Request / 0ms).
        """
        init_data = getattr(self.conn, "init_data", None) if hasattr(self, "conn") and self.conn else None
        if not isinstance(init_data, dict) or "savingsBankAgCtrl" not in init_data:
            return False
        return isinstance(init_data.get("savingsBankAgCtrl"), dict)

    def get_savings_bank_ctrl(self) -> Dict[str, Any]:
        """قراءة كائن savingsBankAgCtrl من الذاكرة الحية (Zero-Request / 0ms)."""
        if not self.has_savings_bank_data():
            return {}
        ctrl = self.conn.init_data.get("savingsBankAgCtrl")
        return ctrl if isinstance(ctrl, dict) else {}

    def get_active_savings_slip(self) -> Optional[Dict[str, Any]]:
        """
        استخراج الوديعة النشطة (slip) من الذاكرة الحية إن وُجدت وكانت صالحة (startTime > 0)
        ولم يسبق سحبها بالفعل في الجلسة الحالية.
        """
        acct_key = self._get_account_guard_key()
        sb_ctrl = self.get_savings_bank_ctrl()
        slip = sb_ctrl.get("slip")
        if isinstance(slip, dict):
            try:
                slip_start = int(slip.get("startTime", 0) or 0)
                if slip_start > 0:
                    with _SAVINGS_STATE_LOCK:
                        withdrawn_start = _WITHDRAWN_SLIP_START.get(acct_key, 0)
                        if withdrawn_start and slip_start == withdrawn_start:
                            return None
                        if withdrawn_start and slip_start != withdrawn_start:
                            _WITHDRAWN_SLIP_START.pop(acct_key, None)
                    return slip
            except (ValueError, TypeError):
                return None
        with _SAVINGS_STATE_LOCK:
            _WITHDRAWN_SLIP_START.pop(acct_key, None)
        return None

    def is_day1_privilege_unlocked(self) -> Optional[bool]:
        """
        فحص محلي في الذاكرة الحية عما إذا كانت باقة امتياز اليوم الواحد (#71539) مفعلة للقلعة.
        وفق سورس اللعبة (cmdDef_dec.lua:2052 + loginDataInitCtrl_dec.lua:519):
        لا يملك الأمر 6023 أي استعلام فرعي، وتُحمَّل حالة savingBankCtrl حصرياً من savingsBankAgCtrl.
        لذلك عند وصول savingsBankAgCtrl، فإن غياب الباقة #71539 من حقل gifts يعني يقيناً أنها غير مفعلة.
        يعود بـ None فقط إذا لم تصل بيانات savingsBankAgCtrl بعد إلى الذاكرة الحية.
        """
        if not self.has_savings_bank_data():
            return None
        sb_ctrl = self.get_savings_bank_ctrl()
        gifts = sb_ctrl.get("gifts")
        if isinstance(gifts, dict):
            raw_val = gifts.get(str(DAY1_PRIVILEGE_GIFT_ID), gifts.get(DAY1_PRIVILEGE_GIFT_ID, 0))
            try:
                return int(raw_val or 0) > 0
            except (ValueError, TypeError):
                return False
        if isinstance(gifts, (list, set, tuple)):
            return (str(DAY1_PRIVILEGE_GIFT_ID) in gifts or DAY1_PRIVILEGE_GIFT_ID in gifts)
        return False

    def _is_blocked_by_err7_guard(
        self,
        acct_key: str,
        kingdom_id: int,
        castle_lv: int,
        utc_day: int,
        target_days: int,
        desired_amount: int,
    ) -> Optional[str]:
        """
        فحص حارس القفل التكيفي لكود 7 (قفل مستوى القلعة أو عمر المملكة openDay):
        يرفع القفل تلقائياً فور ترقية مستوى القلعة أو دخول يوم سيرفر جديد.
        """
        with _SAVINGS_STATE_LOCK:
            rec = _ERR7_FEATURE_LOCK.get(acct_key)
            if rec is not None:
                if (
                    castle_lv <= int(rec.get("castle_lv", 0))
                    and utc_day <= int(rec.get("utc_day", 0))
                    and target_days == int(rec.get("days", target_days))
                    and desired_amount >= int(rec.get("desired_amount", desired_amount))
                ):
                    return (
                        f"دار الادخار غير متاحة حالياً لهذه القلعة (لفل {castle_lv}) أو عمر المملكة اليوم — "
                        f"تم التخطي الآمن حتى ترقية القلعة أو اليوم القادم"
                    )
                _ERR7_FEATURE_LOCK.pop(acct_key, None)

            if kingdom_id > 0 and target_days in (7, 15, 30) and desired_amount <= 2000:
                locked_lv = _KINGDOM_ERR7_LOCKED_LV.get((kingdom_id, utc_day))
                if locked_lv is not None and castle_lv <= locked_lv:
                    return (
                        f"دار الادخار غير مفتوحة بعد في المملكة #{kingdom_id} لمستوى القلعة {castle_lv} "
                        f"(مقفلة حتى لفل {locked_lv} لهذا اليوم) — تم التخطي الآمن"
                    )
        return None

    async def run(self) -> TaskResult:
        cfg = self.config
        try:
            target_days = int(cfg.get('days', DEFAULT_DAYS))
        except (ValueError, TypeError):
            target_days = DEFAULT_DAYS
        if target_days not in SAVINGS_PLANS:
            target_days = DEFAULT_DAYS

        plan_info = SAVINGS_PLANS[target_days]
        self.log.debug(f"🏦 بدء مهمة دار الادخار (الخطة المستهدفة: {plan_info['name']})")

        # بوابة أمان الذاكرة الحية: منع أي قرار أعمى إذا لم تصل حزمة التهيئة 1000/1 بعد (صفر طلبات استعلام)
        if not self.has_savings_bank_data():
            msg = "بيانات دار الادخار (savingsBankAgCtrl) غير متوفرة بعد في الذاكرة الحية — تم التخطي الآمن"
            self.log.info(f"⏭️ [دار الادخار] {msg}.")
            return TaskResult.ok(msg, status="sync_pending")

        acct_key = self._get_account_guard_key()
        now_ts = self.get_server_now()
        utc_day = int(now_ts // 86400)
        active_slip = self.get_active_savings_slip()

        claimed_profit = 0

        # 1. فحص وجود وديعة نشطة وموعد استحقاقها وفق توقيت السيرفر الحي
        if active_slip is not None:
            slip_days = int(active_slip.get('day', 7) or 7)
            slip_start = int(active_slip.get('startTime', 0) or 0)
            slip_deposit = int(active_slip.get('deposit', 0) or 0)
            slip_end = slip_start + (slip_days * 86400)

            with _SAVINGS_STATE_LOCK:
                _ACTIVE_SLIP_COOLDOWN.pop(acct_key, None)

            if now_ts >= slip_end + WITHDRAW_MATURITY_BUFFER_SEC:
                # الوديعة اكتملت يقيناً بتوقيت السيرفر (+ هامش 3 ثوانٍ)، نسحب الأرباح أولاً (6023/2)
                self.log.info(f"💰 الوديعة السابقة ({slip_deposit} ذهب لمدة {slip_days} يوم) مكتملة الاستحقاق! جاري سحب الأرباح...")
                r_withdraw = await self.conn.query('6023', '2', {}, timeout=8)
                if r_withdraw and str(r_withdraw.get('err', '')) == '0':
                    claimed_profit = int((r_withdraw.get('data') or {}).get('deposit', 0) or 0)
                    self.log.info(f"✅ تم سحب الوديعة والأرباح بنجاح: +{claimed_profit:,} ذهب 🎉")
                    with _SAVINGS_STATE_LOCK:
                        _CONFIRMED_SLIP_END.pop(acct_key, None)
                        if slip_start > 0:
                            _WITHDRAWN_SLIP_START[acct_key] = slip_start
                    # انتظار وصول إشعار السيرفر التلقائي (NOTIFY_LORD 1009/8) لتحديث رصيد الذهب في الذاكرة الحية
                    await asyncio.sleep(random.uniform(1.4, 2.8))
                else:
                    err_code = str(r_withdraw.get('err', 'unknown')) if r_withdraw else 'timeout'
                    msg = f"تعذر سحب الوديعة المكتملة حالياً (كود: {err_code}) — تم إيقاف الإيداع لمنع تعارض الوديعة"
                    self.log.warning(f"⚠️ {msg}")
                    return TaskResult.fail(msg, retry_after=1800)
            else:
                # الوديعة لا تزال جارية (أو داخل هامش الأمان الزمني 3 ثوانٍ)
                remaining_sec = max(1, (slip_end + WITHDRAW_MATURITY_BUFFER_SEC) - now_ts)
                rem_days = remaining_sec // 86400
                rem_hours = (remaining_sec % 86400) // 3600
                rem_mins = (remaining_sec % 3600) // 60
                msg = f"الوديعة قيد الاستثمار ({slip_deposit} ذهب - {slip_days} يوم) | متبقي: {rem_days} يوم و {rem_hours} ساعة و {rem_mins} دقيقة"
                self.log.debug(f"⏳ {msg}")
                return TaskResult.ok(
                    msg,
                    status="investing",
                    slip=active_slip,
                    remaining_seconds=remaining_sec,
                    retry_after=min(remaining_sec + 60, 86400)
                )
        else:
            # حماية للاتصالات المستمرة قبل تجدد 1000/1 دون تعديل init_data يدوياً
            with _SAVINGS_STATE_LOCK:
                confirmed = _CONFIRMED_SLIP_END.get(acct_key)
                if confirmed is not None:
                    conf_end = int(confirmed.get("end_ts", 0))
                    if now_ts < conf_end:
                        remaining_sec = conf_end - now_ts
                        rem_days = remaining_sec // 86400
                        rem_hours = (remaining_sec % 86400) // 3600
                        rem_mins = (remaining_sec % 3600) // 60
                        msg = (
                            f"الوديعة المؤكدة قيد الاستثمار ({confirmed.get('deposit', 0)} ذهب - "
                            f"{confirmed.get('days', target_days)} يوم) | متبقي: {rem_days} يوم و {rem_hours} ساعة و {rem_mins} دقيقة"
                        )
                        return TaskResult.ok(
                            msg,
                            status="investing",
                            remaining_seconds=remaining_sec,
                            retry_after=min(remaining_sec + 60, 86400)
                        )
                    _CONFIRMED_SLIP_END.pop(acct_key, None)

                cooldown_until = _ACTIVE_SLIP_COOLDOWN.get(acct_key, 0)
                if now_ts < cooldown_until:
                    msg = "توجد وديعة نشطة مؤكدة من السيرفر قيد الاستثمار حالياً — تم التخطي الآمن"
                    return TaskResult.ok(msg, status="investing", retry_after=cooldown_until - now_ts)
                if cooldown_until:
                    _ACTIVE_SLIP_COOLDOWN.pop(acct_key, None)

        # 2. التحقق الصارم من فتح النظام وسقف الإيداع حسب مستوى القلعة (city_unlock.lua)
        castle_lv = self.get_building_level(101)
        if castle_lv <= 0:
            msg = "بيانات مستوى القلعة (cityCtrl) غير متوفرة بعد في الذاكرة الحية — تم التخطي الآمن"
            self.log.info(f"⏭️ [دار الادخار] {msg}.")
            return TaskResult.ok(msg, status="sync_pending")

        min_limit, max_limit = get_castle_saving_limits(castle_lv)
        if castle_lv < MIN_UNLOCK_CASTLE_LV or max_limit <= 0:
            msg = (
                f"دار الادخار تفتح عند مستوى القلعة {MIN_UNLOCK_CASTLE_LV} "
                f"(المستوى الحالي: {castle_lv}) — تم التخطي دون إرسال طلب"
            )
            self.log.info(f"⏭️ [دار الادخار] {msg}.")
            return TaskResult.ok(
                msg,
                status="feature_locked",
                castle_level=castle_lv,
                retry_after=43200,
            )

        # ── التحقق الصارم لخطة اليوم الواحد من الذاكرة الحية (باقة الامتياز #71539) ──
        if target_days == 1:
            priv_status = self.is_day1_privilege_unlocked()
            current_vip_pts = self.get_vip_points()
            if priv_status is not True:
                msg = "خطة إيداع اليوم الواحد مقفلة لهذه القلعة (تتطلب باقة امتياز دار الادخار #71539) — تم التخطي دون إرسال طلب"
                self.log.info(f"⏭️ [دار الادخار] {msg}.")
                return TaskResult.ok(msg, status="day1_locked", retry_after=86400)

            with _SAVINGS_STATE_LOCK:
                d1_lock = _DAY1_PRIVILEGE_LOCK.get(acct_key)
                if d1_lock is not None:
                    if current_vip_pts <= int(d1_lock.get("vip_points", 0)) and now_ts < int(d1_lock.get("until_ts", 0)):
                        msg = "خطة إيداع اليوم الواحد مقفلة من السيرفر (#71539) — تم التخطي الآمن"
                        self.log.info(f"⏭️ [دار الادخار] {msg}.")
                        return TaskResult.ok(msg, status="day1_locked", retry_after=int(d1_lock["until_ts"]) - now_ts)
                    _DAY1_PRIVILEGE_LOCK.pop(acct_key, None)

        # 3. تحديد مبلغ الإيداع المرغوب مقيداً بسقف مستوى القلعة وفحص حارس كود 7
        custom_deposit = cfg.get('max_amount') if cfg.get('max_amount') is not None else cfg.get('deposit')
        if custom_deposit is None:
            custom_deposit = cfg.get('max_deposit')
        desired_amount = int(custom_deposit) if custom_deposit else plan_info.get("max_deposit", 2000)
        capped_desired = min(desired_amount, max_limit)

        kingdom_id = self.get_live_kingdom_id()
        err7_reason = self._is_blocked_by_err7_guard(
            acct_key=acct_key,
            kingdom_id=kingdom_id,
            castle_lv=castle_lv,
            utc_day=utc_day,
            target_days=target_days,
            desired_amount=capped_desired,
        )
        if err7_reason:
            self.log.info(f"⏭️ [دار الادخار] {err7_reason}.")
            return TaskResult.ok(err7_reason, status="feature_locked", castle_level=castle_lv, retry_after=43200)

        # ── قراءة الذهب الحي من الذاكرة الحية حصراً عبر دالة BaseTask (صفر طلبات استعلام) ──
        if not self.has_lord_gold_data():
            msg = "بيانات رصيد الذهب (lordInfoCtrl.base.gold) غير متوفرة بعد في الذاكرة الحية — تم التخطي الآمن"
            self.log.info(f"⏭️ [دار الادخار] {msg}.")
            return TaskResult.ok(msg, status="sync_pending")

        current_gold = self.get_lord_gold()
        self.log.info(
            f"🪙 الذهب الحالي في القلعة (من الذاكرة الحية): {current_gold:,} "
            f"| سقف لفل {castle_lv}: {max_limit:,}"
        )

        if current_gold < min_limit:
            msg = f"رصيد الذهب الحالي ({current_gold:,} ذهب) أقل من الحد الأدنى للإيداع ({min_limit} ذهب) — تم تخطي المهمة"
            self.log.info(f"⏭️ [دار الادخار] {msg}.")
            return TaskResult.ok(
                msg,
                status="insufficient_gold",
                current_gold=current_gold,
                claimed_profit=claimed_profit,
                retry_after=7200
            )

        # تعديل مبلغ الإيداع ليكون بحد أقصى ما تملكه القلعة وسقف مستواها الفعلي في city_unlock.lua
        deposit_amount = min(capped_desired, current_gold)
        if deposit_amount < min_limit:
            msg = f"مبلغ الإيداع المتاح ({deposit_amount:,} ذهب) أقل من الحد الأدنى ({min_limit} ذهب) — تم تخطي المهمة"
            self.log.info(f"⏭️ [دار الادخار] {msg}.")
            return TaskResult.ok(
                msg,
                status="insufficient_gold",
                current_gold=current_gold,
                claimed_profit=claimed_profit,
                retry_after=7200
            )
        if deposit_amount < desired_amount:
            self.log.info(
                f"💡 تم ضبط مبلغ الإيداع من {desired_amount:,} إلى {deposit_amount:,} ذهب "
                f"(المتاح في القلعة: {current_gold:,} | سقف لفل {castle_lv}: {max_limit:,})"
            )

        # 3. تنفيذ الإيداع الجديد (6023/1) دون أي تعديل يدوي على الذاكرة الحية
        self.log.info(f"🚀 جاري إيداع {deposit_amount:,} ذهب في دار الادخار لمدة {target_days} يوماً...")
        payload = {
            "itemId": GOLD_ITEM_ID,
            "day": target_days,
            "deposit": deposit_amount
        }

        await asyncio.sleep(random.uniform(1.2, 2.4))
        r_deposit = await self.conn.query('6023', '1', payload, timeout=8)
        if r_deposit and str(r_deposit.get('err', '')) == '0':
            resp_slip = (r_deposit.get('data') or {}).get('slip')
            slip_start_srv = int(resp_slip.get('startTime', now_ts) or now_ts) if isinstance(resp_slip, dict) else now_ts
            slip_days_srv = int(resp_slip.get('day', target_days) or target_days) if isinstance(resp_slip, dict) else target_days
            with _SAVINGS_STATE_LOCK:
                _CONFIRMED_SLIP_END[acct_key] = {
                    "end_ts": slip_start_srv + (slip_days_srv * 86400),
                    "deposit": deposit_amount,
                    "days": slip_days_srv,
                }
                _ERR7_FEATURE_LOCK.pop(acct_key, None)
                _ACTIVE_SLIP_COOLDOWN.pop(acct_key, None)

            retry_delay = target_days * 86400
            success_msg = f"تم إيداع {deposit_amount:,} ذهب بنجاح لمدة {target_days} يوماً في دار الادخار"
            if claimed_profit > 0:
                success_msg += f" (وسحب أرباح سابقة: +{claimed_profit:,} ذهب)"
            self.log.info(f"✅ {success_msg} 🎉")

            return TaskResult.ok(
                success_msg,
                status="deposited",
                deposit=deposit_amount,
                days=target_days,
                claimed_profit=claimed_profit,
                retry_after=retry_delay
            )
        else:
            err_code = str(r_deposit.get('err', 'unknown')) if r_deposit else 'timeout'
            if target_days == 1 and err_code == "6":
                with _SAVINGS_STATE_LOCK:
                    _DAY1_PRIVILEGE_LOCK[acct_key] = {
                        "vip_points": self.get_vip_points(),
                        "until_ts": now_ts + 86400,
                    }
                msg = "⚠️ خطة إيداع اليوم الواحد مقفلة وغير مصرح بها لهذه القلعة من السيرفر (كود: 6 - تتطلب باقة امتياز #71539)."
                self.log.warning(msg)
                return TaskResult.fail(msg, retry_after=86400)
            elif err_code == "6":
                with _SAVINGS_STATE_LOCK:
                    _ACTIVE_SLIP_COOLDOWN[acct_key] = now_ts + 21600
                self.log.info("ℹ️ توجد وديعة نشطة بالفعل في دار الادخار.")
                return TaskResult.ok("توجد وديعة نشطة بالفعل", status="investing", retry_after=21600)
            elif err_code == "7":
                with _SAVINGS_STATE_LOCK:
                    _ERR7_FEATURE_LOCK[acct_key] = {
                        "castle_lv": castle_lv,
                        "utc_day": utc_day,
                        "days": target_days,
                        "desired_amount": deposit_amount,
                    }
                    if kingdom_id > 0 and target_days in (7, 15, 30) and deposit_amount <= 2000:
                        prev_lv = _KINGDOM_ERR7_LOCKED_LV.get((kingdom_id, utc_day), 0)
                        if castle_lv > prev_lv:
                            _KINGDOM_ERR7_LOCKED_LV[(kingdom_id, utc_day)] = castle_lv
                msg = f"دار الادخار مقفلة حالياً لهذه القلعة (لفل {castle_lv}) أو عمر المملكة (كود: 7) — تم قفل المحاولة حتى الترقية أو اليوم القادم"
                self.log.info(f"⏭️ [دار الادخار] {msg}.")
                return TaskResult.ok(msg, status="feature_locked", castle_level=castle_lv, retry_after=43200)
            elif err_code == "3":
                msg = f"رصيد الذهب في القلعة غير كافٍ لإيداع {deposit_amount:,} ذهب (Err_GOLD_NOT_REACH)"
                self.log.warning(f"⚠️ [دار الادخار] {msg}.")
                return TaskResult.ok(
                    msg,
                    status="insufficient_gold",
                    retry_after=7200
                )
            else:
                self.log.error(f"❌ فشل إيداع الذهب في دار الادخار (كود السيرفر: {err_code})")
                return TaskResult.fail(f"فشل الإيداع (كود: {err_code})", retry_after=3600)


# ════════════════════════════════════════════════════════════════════
#  التشغيل المباشر كملف مستقل
# ════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Empire Savings Bank Task — مهمة دار الادخار وبنك التوفير")
    parser.add_argument("--email", "-e", help="البريد الإلكتروني للحساب")
    parser.add_argument("--days", "-d", type=int, default=7, choices=[1, 7, 15, 30],
                        help="مدة الإيداع بالأيام: 1 أو 7 أو 15 أو 30 [افتراضي: 7]")
    parser.add_argument("--deposit", "-m", type=int, default=None,
                        help="مبلغ الذهب المراد إيداعه [افتراضي: أقصى حد متاح للخطة]")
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
            "days": args.days,
            "deposit": args.deposit,
        }

        task = SavingsBankTask(conn, task_cfg)
        await task.on_start()
        result = await task.run()

        print(f"\n📊 النتيجة النهائية: {result.message} | تفاصيل: {result.data}")
        await conn.close()

    asyncio.run(_main())
