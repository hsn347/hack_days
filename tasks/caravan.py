# -*- coding: utf-8 -*-
"""
tasks/caravan.py — مهمة إرسال القافلة وحراسة الكنز (Carriage Escort / Caravan)
══════════════════════════════════════════════════════════════════════════════════════
python tasks/caravan.py --email "burcudemr@gmail.com"
دورة عمل المهمة:
  1. فحص واستلام جوائز القافلة السابقة تلقائياً (3139/8 و 3139/7).
  2. المعالجة السريعة لجميع أحداث الطريق وجمع مكافآت المسير (3139/14).
  3. فحص حالة القافلة الحالية (3139/6):
     - إذا كانت القافلة تسير حالياً ← حساب الوقت المتبقي وتجاوز الإرسال.
     - إذا لم تكن هناك قافلة نشطة ← اختيار بطل متاح وإرسال القافلة بالبهارات القصوى (3139/1).

الاستخدام كملف مستقل:
    python tasks/caravan.py --email "burcudemr@gmail.com"
    python tasks/caravan.py --email "sumo-1234@hotmil.com" --cargo 5000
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
import time
from typing import Any, Dict, List, Optional, Tuple

from tasks.base_task import BaseTask, TaskResult
from game_client import GameConnection


# ════════════════════════════════════════════════════════════════════
#  ثوابت القافلة (Caravan Constants)
# ════════════════════════════════════════════════════════════════════

DEFAULT_CARGO_TYPE         = "10001"   # نوع البهارات / البضائع القياسية
DEFAULT_CARGO_AMOUNT       = 5000      # الكمية القصوى الافتراضية للبضائع
DEFAULT_ARMY_ID            = 1051      # فيلق الحراسة الافتراضي
NEW_ESCORT_ACTIVITY_ID     = "9001304" # المعرف الرسمي لفعالية القافلة الجديدة (NEW_TREASURE_ESCORT)
MIN_ESCORT_CASTLE_LEVEL    = 12        # مستوى القلعة الأدنى لفتح القافلة (gOpenLv.eventEscort)
DEFAULT_DAILY_ESCORT_LIMIT = 3         # الحد اليومي الرسمي للقوافل (escort_ts_limite.lua)
SERVER_TZ_OFFSET_SECONDS   = 3 * 3600  # gCurrentServerTimeZone = 3 (gameDefines_dec.lua:4-5)
ESCORT_OPEN_HOUR           = 6         # escort_ts_constant.lua: ESCORT_TS_TIME = "06;24" (06:00–24:00 UTC+3)
ESCORT_CLOSE_HOUR          = 24        # escort_ts_constant.lua: ESCORT_TS_TIME = "06;24" (06:00–24:00 UTC+3)


# ════════════════════════════════════════════════════════════════════
#  كلاس المهمة (CaravanTask)
# ════════════════════════════════════════════════════════════════════

class CaravanTask(BaseTask):
    """
    مهمة إدارة وحراسة القافلة (Carriage Escort).
    """
    name = "caravan"

    def __init__(self, conn: GameConnection, config: dict = None):
        super().__init__(conn, config)

    # ════════════════════════════════════════════════════════════════
    #  دوال الاستعلام من الذاكرة الحية (Zero-Request Live Memory Helpers)
    # ════════════════════════════════════════════════════════════════

    def get_escort_ctrl(self) -> Dict[str, Any]:
        """جلب كائن وحدة تحكم القافلة (newEscortAgCtrl) من الذاكرة الحية."""
        init_data = getattr(self.conn, "init_data", None)
        if not isinstance(init_data, dict):
            return {}
        ctrl = init_data.get("newEscortAgCtrl")
        return ctrl if isinstance(ctrl, dict) else {}

    def has_escort_data(self) -> bool:
        """التحقق من توفر بيانات القافلة داخل الذاكرة الحية."""
        return len(self.get_escort_ctrl()) > 0

    def get_escort_activity_info(self) -> Dict[str, Any]:
        """جلب بيانات فعالية القافلة (9001304) من activityShowCtrl وتحديثات الإشعارات الحية."""
        init_data = getattr(self.conn, "init_data", None)
        act_show = init_data.get("activityShowCtrl") if isinstance(init_data, dict) else None
        raw = act_show.get(NEW_ESCORT_ACTIVITY_ID) if isinstance(act_show, dict) else None
        act_info = dict(raw) if isinstance(raw, dict) else {}

        cached_packets = getattr(self.conn, "cached_packets", None) or {}
        if isinstance(cached_packets, dict):
            for pkt in cached_packets.values():
                if not isinstance(pkt, dict):
                    continue
                d = pkt.get("data")
                if not isinstance(d, dict) or d.get("notifyID") != "NOTIFY_ACTIVITY_SHOW_CHANGE_TIME":
                    continue
                nd = d.get("notifyData") or d.get("data") or []
                items = nd if isinstance(nd, list) else [nd]
                for item in items:
                    if isinstance(item, dict) and isinstance(item.get(NEW_ESCORT_ACTIVITY_ID), dict):
                        act_info.update(item[NEW_ESCORT_ACTIVITY_ID])
        return act_info

    def is_escort_activity_open(self, now_ts: Optional[int] = None) -> Tuple[bool, str]:
        """التحقق من جاهزية القلعة وفتح فعالية القافلة (9001304) في الذاكرة الحية."""
        if self.get_castle_level() < MIN_ESCORT_CASTLE_LEVEL:
            return False, "مستوى القلعة أقل من 12 (الفعالية مقفلة)"
        if self.is_in_cross_kingdom_war():
            return False, "القلعة داخل حرب الممالك حالياً"

        now_val = int(now_ts) if now_ts is not None else self.get_server_now()
        init_data = getattr(self.conn, "init_data", None)
        act_show = init_data.get("activityShowCtrl") if isinstance(init_data, dict) else None
        act_info = self.get_escort_activity_info()

        if isinstance(act_show, dict) and act_show:
            if not act_info:
                return False, "فعالية القافلة غير مدرجة في جدول الفعاليات الحالية"
            state = self._safe_int(act_info.get("state"), 1)
            endtime = self._safe_int(act_info.get("endtime"), 0)
            if state != 3:
                return False, f"فعالية القافلة غير مفتوحة حالياً (state={state})"
            if endtime > 0 and now_val >= endtime:
                return False, "انتهى وقت فعالية القافلة"
            return True, "الفعالية مفتوحة"

        if self.has_escort_data():
            return True, "بيانات القافلة متوفرة"
        return False, "بيانات فعالية القافلة غير متوفرة في الذاكرة الحية"

    def get_escort_events(self) -> List[Dict[str, Any]]:
        """جلب قائمة أحداث الطريق الحالية من الذاكرة الحية."""
        events = self.get_escort_ctrl().get("events")
        if not isinstance(events, list):
            return []
        return [ev for ev in events if isinstance(ev, dict)]

    def get_unhandled_escort_events(self) -> List[Dict[str, Any]]:
        """استخراج أحداث الطريق غير المحسومة فقط (option == 0) من الذاكرة الحية."""
        return [ev for ev in self.get_escort_events() if self._safe_int(ev.get("option"), 0) == 0]

    def is_escort_waiting_reward(self) -> bool:
        """التحقق من وجود قافلة مكتملة بانتظار استلام الجائزة (isFinishEscort and not isClaimedReward)."""
        ctrl = self.get_escort_ctrl()
        return bool(ctrl.get("isFinishEscort")) and not bool(ctrl.get("isClaimedReward"))

    def get_escort_build_times(self) -> List[Dict[str, Any]]:
        """جلب نقاط مسير القافلة (buildTimes) من الذاكرة الحية."""
        build_times = self.get_escort_ctrl().get("buildTimes")
        if not isinstance(build_times, list):
            return []
        return [bp for bp in build_times if isinstance(bp, dict)]

    def get_escort_arrival_time(self) -> int:
        """جلب وقت الوصول المتوقع لآخر محطة من buildTimes في الذاكرة الحية."""
        build_times = self.get_escort_build_times()
        if not build_times:
            return 0
        last_bp = build_times[-1]
        return self._safe_int(last_bp.get("endtime") or last_bp.get("begintime"), 0)

    def get_escort_cargo(self) -> Dict[str, Any]:
        """جلب حمولة القافلة الحالية (curCargo) من الذاكرة الحية."""
        cargo = self.get_escort_ctrl().get("curCargo")
        return cargo if isinstance(cargo, dict) else {}

    def is_escort_marching(self, now_ts: Optional[int] = None) -> Tuple[bool, int]:
        """التحقق من وجود قافلة تسير في الطريق حالياً عبر الذاكرة الحية (دون طلب 3139/6)."""
        now_val = int(now_ts) if now_ts is not None else self.get_server_now()
        arrival = self.get_escort_arrival_time()
        return (arrival > now_val), arrival

    def get_escort_daily_count(self) -> int:
        """جلب عدد القوافل المرسلة اليوم (escortNum) من الذاكرة الحية."""
        return max(0, self._safe_int(self.get_escort_ctrl().get("escortNum"), 0))

    def get_escort_daily_remaining(self) -> int:
        """حساب المحاولات المتبقية من الحد اليومي الرسمي للقوافل."""
        return max(0, DEFAULT_DAILY_ESCORT_LIMIT - self.get_escort_daily_count())

    def is_in_escort_time(self, now_ts: Optional[int] = None) -> Tuple[bool, int]:
        """التحقق من نافذة إرسال القوافل الرسمية (18:00–23:00 بتوقيت السيرفر UTC+3)."""
        now_val = int(now_ts) if now_ts is not None else self.get_server_now()
        sec_of_day = (now_val + SERVER_TZ_OFFSET_SECONDS) % 86400
        srv_hour = sec_of_day // 3600
        if ESCORT_OPEN_HOUR <= srv_hour < ESCORT_CLOSE_HOUR:
            return True, 0
        open_sec = ESCORT_OPEN_HOUR * 3600
        wait_sec = (open_sec - sec_of_day) if sec_of_day < open_sec else (86400 - sec_of_day + open_sec)
        return False, max(60, wait_sec)

    def get_escort_max_cargo_weight(self) -> int:
        """حساب الحد الأقصى المسموح لحمولة القافلة من الذاكرة الحية."""
        buffs = self.get_escort_ctrl().get("buffs")
        bonus = max(0, self._safe_int(buffs.get("carriageWeight"), 0)) if isinstance(buffs, dict) else 0
        return DEFAULT_CARGO_AMOUNT + bonus

    def get_escort_heroes_pool(self) -> List[Dict[str, Any]]:
        """جلب قائمة الأبطال المتوفرة من البوابة أو heroCtrl في الذاكرة الحية."""
        heroes_pool: List[Dict[str, Any]] = []
        if getattr(self.conn, "_gate", None) and getattr(self.conn._gate, "heroes", None):
            heroes_pool = list(self.conn._gate.heroes)
        if not heroes_pool:
            init_data = getattr(self.conn, "init_data", None)
            hctrl = init_data.get("heroCtrl", {}) if isinstance(init_data, dict) else {}
            if isinstance(hctrl, list):
                heroes_pool = hctrl
            elif isinstance(hctrl, dict):
                hlist = hctrl.get("heroList", hctrl)
                heroes_pool = list(hlist.values()) if isinstance(hlist, dict) else list(hlist)
        return heroes_pool

    def get_best_escort_hero(self, custom_hero: Any = None) -> int:
        """اختيار أفضل بطل حراسة متفرغ وفق أولويات المهمة من الذاكرة الحية."""
        if custom_hero:
            return int(custom_hero)

        combat_heroes = []
        other_heroes = []
        for h in self.get_escort_heroes_pool():
            if not isinstance(h, dict):
                continue
            st = h.get("status", {})
            if isinstance(st, dict) and st.get("state", 0) != 0:
                continue
            hid = int(h.get("id", 0))
            if hid <= 0:
                continue
            lv = int(h.get("lv", 1))
            star = int(h.get("star", 1))
            score = star * 50 + lv * 10
            if str(hid).startswith("5501"):
                combat_heroes.append((hid, score))
            else:
                other_heroes.append((hid, score))

        if combat_heroes:
            combat_heroes.sort(key=lambda x: x[1], reverse=True)
            return combat_heroes[0][0]
        if other_heroes:
            other_heroes.sort(key=lambda x: x[1], reverse=True)
            return other_heroes[0][0]
        return 5501002

    def get_best_escort_pet(self) -> List[int]:
        """اختيار أفضل حيوان أليف متاح من petCtrl في الذاكرة الحية."""
        init_data = getattr(self.conn, "init_data", None)
        pet_ctrl = init_data.get("petCtrl", {}) if isinstance(init_data, dict) else {}
        if isinstance(pet_ctrl, dict):
            pets_dict = pet_ctrl.get("pets", {})
            if isinstance(pets_dict, dict) and pets_dict:
                sorted_pets = sorted(
                    pets_dict.values(),
                    key=lambda p: (int(p.get("step", 1)), int(p.get("lv", 1))),
                    reverse=True,
                )
                best_pet_id = int(sorted_pets[0].get("id", 0))
                if best_pet_id > 0:
                    self.log.info(f"🐾 تم تعيين أفضل حيوان أليف: ID={best_pet_id} (لفل={sorted_pets[0].get('lv')})")
                    return [best_pet_id]
        return []

    async def run(self) -> TaskResult:
        cfg = self.config
        cargo_amount = int(cfg.get('cargo', DEFAULT_CARGO_AMOUNT))
        custom_hero  = cfg.get('hero_id')
        now_ts       = self.get_server_now()

        self.log.debug(f"🐪 بدء مهمة القافلة وحراسة الكنز (البضائع: {cargo_amount:,})")

        # 0. التحقق من حالة الفعالية عبر الذاكرة الحية قبل إرسال أي طلب
        is_open, close_reason = self.is_escort_activity_open(now_ts)
        if not is_open:
            self.log.debug(f"ℹ️ فعالية القافلة وحراسة الكنز غير متاحة حالياً ({close_reason}).")
            return TaskResult.ok("فعالية القافلة غير مفتوحة حالياً", status="activity_closed", retry_after=7200)

        # 1. المعالجة السريعة لجميع أحداث الطريق فقط عند وجود أحداث غير محسومة بالذاكرة الحية (3139/14)
        unhandled_events = self.get_unhandled_escort_events()
        if unhandled_events:
            r_events = await self.conn.query('3139', '14', {}, timeout=8)
            if r_events and str(r_events.get('err', '0')) == '0':
                ev_data = r_events.get('data', {})
                ev_list = ev_data.get('events', [])
                rewards = ev_data.get('rewards', [])
                if ev_list or rewards:
                    self.log.info(f"⚡ تمت المعالجة السريعة لـ {len(ev_list)} حدث في طريق القافلة! (مكافآت: {rewards})")
            await asyncio.sleep(random.uniform(1.2, 2.2))

        # 2. استلام جوائز القافلة المكتملة فقط عندما تكون جاهزة بالذاكرة الحية (3139/7)
        if self.is_escort_waiting_reward():
            r_claim = await self.conn.query('3139', '7', {}, timeout=8)
            if r_claim and str(r_claim.get('err', '0')) == '0':
                claim_data = r_claim.get('data', {})
                if claim_data.get('isClaimedReward'):
                    self.log.info("🏆 تم استلام جوائز وصول القافلة السابقة بنجاح! ✅")
            await asyncio.sleep(random.uniform(1.1, 2.0))

        # 3. فحص حالة القافلة الحالية من الذاكرة الحية (بدون إرسال 3139/6)
        marching, final_end_time = self.is_escort_marching(now_ts)
        if marching:
            remaining_sec = final_end_time - now_ts
            rem_min = remaining_sec // 60
            rem_sec = remaining_sec % 60
            cargo_info = self.get_escort_cargo()
            self.log.info(f"🐪 القافلة تسير حالياً في الطريق | متبقي للوصول: {rem_min} دقيقة و {rem_sec} ثانية | حمولة: {cargo_info}")
            return TaskResult.ok(
                f"القافلة تسير في الطريق (متبقي {rem_min} دقيقة)",
                status="marching",
                remaining_seconds=remaining_sec,
                arrival_time=final_end_time,
                retry_after=remaining_sec + 30
            )

        # 3.5 التحقق من الحد اليومي المتبقي من الذاكرة الحية قبل إرسال 3139/1
        if self.has_escort_data() and self.get_escort_daily_remaining() <= 0:
            self.log.debug("ℹ️ تم استهلاك جميع محاولات إرسال القوافل المتاحة لهذا اليوم (الحد اليومي مكتمل) ✅")
            return TaskResult.ok(
                "تم استهلاك الحد اليومي لإرسال القوافل لهذا اليوم",
                status="daily_limit_reached",
                retry_after=14400
            )

        # 3.6 التحقق من نافذة إرسال القوافل اليومية (18:00–23:00 بتوقيت السيرفر UTC+3) قبل إرسال 3139/1
        in_time, wait_to_open = self.is_in_escort_time(now_ts)
        if not in_time:
            self.log.debug("ℹ️ خارج أوقات إرسال القوافل اليومية (18:00–23:00 بتوقيت السيرفر) — تخطي دون إرسال 3139/1 ⏳")
            return TaskResult.ok(
                "خارج أوقات إرسال القوافل اليومية (18:00–23:00 بتوقيت السيرفر)",
                status="not_escort_time",
                retry_after=min(wait_to_open, 3600)
            )

        # 4. إذا لم تكن هناك قافلة تسير ← اختيار أفضل بطل وحيوان أليف متاحين
        hero_id = self.get_best_escort_hero(custom_hero)
        pets_payload = self.get_best_escort_pet()
        max_weight = self.get_escort_max_cargo_weight()
        if cargo_amount > max_weight > 0:
            cargo_amount = max_weight

        guard_army = int(cfg.get('army_id', DEFAULT_ARMY_ID))
        self.log.info(f"🎯 تعيين بطل الحراسة: {hero_id} | الفيلق: {guard_army} | الحيوان: {pets_payload} | البضائع: {cargo_amount:,}")

        # 5. إرسال أمر بدء القافلة (3139/1)
        payload = {
            "runes": {},
            "heros": [hero_id],
            "armyid": guard_army,
            "pets": pets_payload,
            "cargo": {
                DEFAULT_CARGO_TYPE: cargo_amount
            }
        }

        await asyncio.sleep(random.uniform(1.4, 2.6))
        r_start = await self.conn.query('3139', '1', payload, timeout=10)
        if not r_start or str(r_start.get('err', '0')) != '0':
            err_code = str(r_start.get('err', 'unknown')) if r_start else 'timeout'
            if "TODAY_LIMIT_MAX" in err_code or "LIMIT_MAX" in err_code:
                self.log.debug("ℹ️ تم استهلاك جميع محاولات إرسال القوافل المتاحة لهذا اليوم (الحد اليومي مكتمل) ✅")
                return TaskResult.ok(
                    "تم استهلاك الحد اليومي لإرسال القوافل لهذا اليوم",
                    status="daily_limit_reached",
                    retry_after=14400
                )
            elif "NOT_ESCORT_TIME" in err_code:
                self.log.debug("ℹ️ خارج أوقات إرسال القوافل اليومية (مغلقة حالياً في السيرفر) ⏳")
                return TaskResult.ok(
                    "خارج أوقات إرسال القوافل اليومية (مغلقة حالياً بالسيرفر)",
                    status="not_escort_time",
                    retry_after=1800
                )
            elif "HAS_MARCHING" in err_code or "CARRIAGE_ESCORT_DOING" in err_code:
                self.log.debug("ℹ️ توجد قافلة تسير بالفعل في الطريق حالياً.")
                return TaskResult.ok("توجد قافلة تسير بالفعل", status="marching", retry_after=1800)
            elif "ATY_NOT_OPEN" in err_code:
                self.log.debug("ℹ️ فعالية القافلة وحراسة الكنز غير مفتوحة حالياً في السيرفر.")
                return TaskResult.ok("فعالية القافلة غير مفتوحة حالياً", status="activity_closed", retry_after=7200)
            else:
                self.log.error(f"❌ فشل إرسال القافلة (كود السيرفر: {err_code})")
                return TaskResult.fail(f"فشل إرسال القافلة (كود {err_code})", retry_after=600)

        # 6. التحقق من بيانات القافلة بعد الإرسال
        start_data = r_start.get('data', {})
        my_c = start_data.get('myCarriage', {})
        build_times = my_c.get('buildTimes', []) if isinstance(my_c, dict) else []

        duration_min = 0
        if build_times and isinstance(build_times[-1], dict):
            final_end = int(build_times[-1].get('endtime') or build_times[-1].get('begintime') or 0)
            duration_sec = max(0, final_end - now_ts)
            duration_min = duration_sec // 60
            self.log.info(f"🎉 تم إرسال القافلة بنجاح! 🚀 | مدة الرحلة المتوقعة: {duration_min} دقيقة (15 محطة)")
            return TaskResult.ok(
                f"✅ تم إرسال القافلة بنجاح (مدة الرحلة {duration_min} دقيقة)",
                status="started",
                hero_id=hero_id,
                cargo=cargo_amount,
                duration_minutes=duration_min,
                arrival_time=final_end,
                retry_after=duration_sec + 30
            )

        self.log.info("🎉 تم إرسال القافلة بنجاح! ✅")
        return TaskResult.ok("✅ تم إرسال القافلة بنجاح", status="started", hero_id=hero_id)


# ════════════════════════════════════════════════════════════════════
#  التشغيل المباشر كملف مستقل
# ════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Empire Caravan / Carriage Escort Task — مهمة إرسال القافلة وحراسة الكنز")
    parser.add_argument("--email", "-e", help="البريد الإلكتروني للحساب")
    parser.add_argument("--cargo", "-c", type=int, default=DEFAULT_CARGO_AMOUNT,
                        help=f"كمية البهارات/البضائع [افتراضي: {DEFAULT_CARGO_AMOUNT}]")
    parser.add_argument("--hero", type=int, default=None,
                        help="معرف البطل المخصص للحراسة [افتراضي: بطل متفرغ تلقائياً]")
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
            "cargo": args.cargo,
            "hero_id": args.hero,
        }

        task = CaravanTask(conn, task_cfg)
        await task.on_start()
        result = await task.run()

        print(f"\n📊 النتيجة النهائية: {result.message} | تفاصيل: {result.data}")
        await conn.close()

    asyncio.run(_main())
