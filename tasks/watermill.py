# -*- coding: utf-8 -*-
"""
tasks/watermill.py — مهمة الساقية وزيادة إنتاج موارد القلعة (City Resource Production Boost)
════════════════════════════════════════════════════════════════════════════════════════════
    python tasks/watermill.py --email "sumo-1234@hotmil.com" --type all --buy
تُفعّل الساقية ومضاعفة إنتاج المباني داخل القلعة (مزارع، مناشر، مناجم حديد، مناجم فضة):
  1. تفحص مباني الموارد من الذاكرة الحية (cityCtrl.blist - Zero-Request).
  2. تفحص التعزيزات النشطة (buffCtrl) وتتجاوز المباني المفعلة مسبقاً (صلاحية 24 ساعة).
  3. تفحص الحقيبة من الذاكرة الحية (backpackCtrl - Zero-Request) للتأكد من توفر أدوات التعزيز.
  4. تشتري تلقائياً من متجر التحالف (1010/40) بنقاط شرف التحالف إذا كانت الأدوات ناقصة والشراء مفعلاً.
  5. تُرسل أمر التفعيل الجماعي (1001/9) مع قاطع دارة ذكي.

الاستخدام كملف مستقل:
    python tasks/watermill.py --email "shook123@gmail.com" --type all --buy
    python tasks/watermill.py --email "sumo-1234@hotmil.com" --type wood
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
from typing import Any, Dict, List, Optional, Set, Tuple

from tasks.base_task import BaseTask, TaskResult
from game_client import GameConnection


# ════════════════════════════════════════════════════════════════════
#  خريطة مباني الموارد وأدوات التعزيز
# ════════════════════════════════════════════════════════════════════

BUILDING_CONFIG = {
    "food": {
        "bid": 201,
        "name": "🌾 مزارع القمح",
        "buff_id": 5020,
        "items": [501501],  # 501501 = تعزيز إنتاج القمح (24 ساعة)
    },
    "wood": {
        "bid": 202,
        "name": "🪵 مناشر الخشب",
        "buff_id": 5019,
        "items": [501401],  # 501401 = تعزيز إنتاج الخشب (24 ساعة)
    },
    "iron": {
        "bid": 203,
        "name": "⛏️ مناجم الحديد",
        "buff_id": 5021,
        "items": [501601],  # 501601 = تعزيز إنتاج الحديد (24 ساعة)
    },
    "silver": {
        "bid": 204,
        "name": "💎 مناجم الألماس",
        "buff_id": 5022,
        "items": [501701],  # 501701 = تعزيز إنتاج الألماس (24 ساعة)
    },
}

BOOST_DURATION_SEC = 86400    # مدة التعزيز 24 ساعة

# الأسعار الرسمية الثابتة لأدوات تعزيز الموارد في متجر التحالف (config_server/alliance_item_list.lua:168-203)
ALLIANCE_SHOP_UNIT_HONOR_COST: Dict[int, int] = {
    501401: 6000,   # تعزيز إنتاج الخشب (24 ساعة)
    501501: 6000,   # تعزيز إنتاج القمح (24 ساعة)
    501601: 10000,  # تعزيز إنتاج الحديد (24 ساعة)
    501701: 14000,  # تعزيز إنتاج الألماس (24 ساعة)
}
MIN_ALLIANCE_SHOP_BOOST_COST = min(ALLIANCE_SHOP_UNIT_HONOR_COST.values())


# ════════════════════════════════════════════════════════════════════
#  كلاس المهمة (WatermillTask)
# ════════════════════════════════════════════════════════════════════

class WatermillTask(BaseTask):
    """
    مهمة الساقية وزيادة إنتاج موارد القلعة (Watermill & Resource Production Boost).
    معمارية معيارية تعتمد بنسبة 100% على الذاكرة الحية (Zero-Request Architecture).
    """
    name = "watermill"

    # تكلفة أدوات التعزيز بنقاط الشرف الشخصي (playerHonor) مهيأة بالأسعار الرسمية من كود اللعبة مع دعم التحديث الديناميكي
    _LEARNED_UNIT_HONOR_COST: Dict[int, int] = dict(ALLIANCE_SHOP_UNIT_HONOR_COST)
    _MIN_UNAFFORDABLE_SINGLE_HONOR: Dict[int, int] = {}
    _HONOR_BLOCKED_STATE: Dict[str, Tuple[int, float]] = {}       # castle_key -> (insufficient_honor, expire_ts)
    _SESSION_BOOSTED_UNTIL: Dict[Tuple[str, int, int], int] = {}  # (castle_key, bid, iid) -> expire_server_ts
    _HONOR_BLOCK_TTL_SEC = 7200

    def __init__(self, conn: GameConnection, config: dict = None):
        super().__init__(conn, config)

    def _get_castle_key(self) -> str:
        uid = getattr(self.conn, "uid", None)
        if uid:
            return f"uid:{uid}"
        acc = getattr(self.conn, "account", None)
        email_val = getattr(acc, "email", None) if acc is not None else None
        if not email_val and isinstance(acc, dict):
            email_val = acc.get("email")
        if email_val:
            return f"email:{email_val}"
        return f"conn:{id(self.conn)}"

    def _get_server_now(self) -> float:
        mem = getattr(self.conn, "memory_engine", None)
        if mem is not None and hasattr(mem, "get_server_time"):
            try:
                srv = float(mem.get_server_time())
                if srv > 1_000_000_000:
                    return srv
            except (ValueError, TypeError):
                pass
        tc = (getattr(self.conn, "init_data", None) or {}).get("timeCtrl")
        try:
            if isinstance(tc, (int, float, str)):
                tc_val = float(tc)
                if tc_val > 1_000_000_000:
                    return tc_val
        except (ValueError, TypeError):
            pass
        return time.time()

    def _get_alliance_wallet(self) -> Tuple[int, Optional[int], Optional[Dict[str, Any]]]:
        """
        استخراج (alliance_id, player_honor, minfo_ref) من الذاكرة الحية allianceCtrl
        مطابقاً لبنية loginDataInitCtrl_dec.lua (allianceCtrl.memberinfo.minfo.playerHonor).
        ملاحظة: allianceInfo.property.bonus هو صندوق التحالف الجماعي لـ R4/R5 وليس محفظة العضو!
        """
        init_data = getattr(self.conn, "init_data", None) or {}
        alliance_ctrl = init_data.get("allianceCtrl", {})
        aid = 0
        player_honor: Optional[int] = None
        minfo_ref: Optional[Dict[str, Any]] = None

        if isinstance(alliance_ctrl, dict) and alliance_ctrl:
            member_obj = alliance_ctrl.get("memberinfo") or alliance_ctrl.get("ownermemberinfo") or {}
            minfo = member_obj.get("minfo") if isinstance(member_obj, dict) else None
            if isinstance(minfo, dict):
                minfo_ref = minfo
                try:
                    aid = int(minfo.get("aid", 0) or 0)
                except (ValueError, TypeError):
                    aid = 0
                if "playerHonor" in minfo and minfo.get("playerHonor") is not None:
                    try:
                        player_honor = int(float(minfo.get("playerHonor", 0)))
                    except (ValueError, TypeError):
                        player_honor = 0

            ainfo = alliance_ctrl.get("allianceInfo", {})
            if isinstance(ainfo, dict):
                if aid <= 0:
                    prop = ainfo.get("property", {})
                    base = ainfo.get("baseinfo", {})
                    raw_aid = (
                        (prop.get("aid") if isinstance(prop, dict) else None)
                        or (base.get("aid") if isinstance(base, dict) else None)
                        or ainfo.get("aid")
                        or 0
                    )
                    try:
                        aid = int(raw_aid or 0)
                    except (ValueError, TypeError):
                        aid = 0

        if aid <= 0:
            lord_data = init_data.get("lord", {})
            if isinstance(lord_data, dict):
                try:
                    aid = int(lord_data.get("alliance", 0) or 0)
                except (ValueError, TypeError):
                    aid = 0

        return aid, player_honor, minfo_ref

    def _can_attempt_alliance_shop(self, min_required_honor: Optional[int] = None) -> Tuple[bool, str]:
        """
        بوابة أمان صارمة قبل إرسال أي طلب لمتجر التحالف (1010/39 أو 1010/40):
          1. التحقق من عضوية التحالف (aid > 0).
          2. التحقق من كفاية رصيد الشرف الشخصي (playerHonor >= تكلفة أرخص أداة مطلوبة).
          3. احترام قاطع الدارة إذا رفض السيرفر سابقاً الشراء بنقص الشرف (err=4).
        """
        aid, player_honor, _ = self._get_alliance_wallet()
        if aid <= 0:
            return False, "القلعة ليست عضواً في أي تحالف"

        req_honor = (
            int(min_required_honor)
            if (min_required_honor is not None and int(min_required_honor) > 0)
            else MIN_ALLIANCE_SHOP_BOOST_COST
        )
        if player_honor is not None and player_honor < req_honor:
            return False, f"رصيد شرف التحالف الشخصي ({player_honor:,}) أقل من تكلفة الشراء المطلوبة ({req_honor:,})"

        ckey = self._get_castle_key()
        blocked = self._HONOR_BLOCKED_STATE.get(ckey)
        now_mono = time.time()
        if blocked is not None:
            blocked_honor, exp_ts = blocked
            if now_mono < exp_ts:
                if player_honor is None or player_honor <= blocked_honor:
                    return False, f"رصيد الشرف الشخصي ({player_honor or 0:,}) غير كافٍ للشراء (قاطع دارة نشط)"
                # ارتفع رصيد الشرف عبر التبرعات -> نرفع الحظر
                self._HONOR_BLOCKED_STATE.pop(ckey, None)
            else:
                self._HONOR_BLOCKED_STATE.pop(ckey, None)

        return True, ""

    def _record_activated_buffs(self, items: List[Dict[str, int]], buff_id: int, duration_sec: int = BOOST_DURATION_SEC) -> None:
        """
        مزامنة فورية محلية للمباني التي تم تفعيلها في الذاكرة الحية (buffCtrl) وفي ذاكرة الجلسة،
        لمنع إعادة إرسال 1001/9 (خطأ 1017) عند تشغيل مهام متتالية (مثل الخطوة 13 ثم الهيبة 22).
        """
        if not items:
            return
        now_ts = int(self._get_server_now())
        ckey = self._get_castle_key()

        init_data = getattr(self.conn, "init_data", None)
        target_list: Optional[List[Any]] = None
        if isinstance(init_data, dict):
            buff_ctrl = init_data.get("buffCtrl")
            if isinstance(buff_ctrl, list):
                target_list = buff_ctrl
            elif isinstance(buff_ctrl, dict):
                if isinstance(buff_ctrl.get("buffList"), list):
                    target_list = buff_ctrl["buffList"]
                else:
                    target_list = []
                    init_data["buffCtrl"] = target_list
            else:
                target_list = []
                init_data["buffCtrl"] = target_list

        for entry in items:
            try:
                bid = int(entry.get("bid", 0))
                iid = int(entry.get("iid", 0))
            except (ValueError, TypeError):
                continue
            if bid <= 0:
                continue

            self._SESSION_BOOSTED_UNTIL[(ckey, bid, iid)] = now_ts + duration_sec

            if target_list is not None and buff_id > 0:
                updated = False
                for existing in target_list:
                    if not isinstance(existing, dict):
                        continue
                    ex_extra = existing.get("extra")
                    if isinstance(ex_extra, dict):
                        try:
                            if int(ex_extra.get("bid", -1)) == bid and int(ex_extra.get("iid", -1)) == iid:
                                existing["id"] = buff_id
                                existing["beginTime"] = now_ts
                                updated = True
                                break
                        except (ValueError, TypeError):
                            pass
                if not updated:
                    target_list.append({
                        "id": buff_id,
                        "beginTime": now_ts,
                        "extra": {"bid": str(bid), "iid": str(iid)},
                    })

    def resolve_target_configs(self, raw_types: Any) -> Tuple[List[dict], str]:
        """
        استخراج إعدادات الموارد المستهدفة بناءً على مدخلات المستخدم.
        """
        TYPE_MAP = {
            "all": "all", "الكل": "all", "جميع": "all",
            "food": "food", "قمح": "food", "طعام": "food", "مزارع": "food",
            "wood": "wood", "خشب": "wood", "مناشر": "wood",
            "iron": "iron", "حديد": "iron", "مناجم حديد": "iron",
            "silver": "silver", "diamond": "silver", "فضة": "silver", "الماس": "silver", "ألماس": "silver",
            "مناجم فضة": "silver", "مناجم الماس": "silver", "مناجم ألماس": "silver"
        }

        resolved_types: Set[str] = set()
        if isinstance(raw_types, list):
            items = raw_types
        else:
            items = str(raw_types).replace("،", ",").split(",")

        for item in items:
            key = str(item).strip().lower()
            if key in TYPE_MAP:
                resolved_types.add(TYPE_MAP[key])

        if not resolved_types or "all" in resolved_types:
            target_bids = list(BUILDING_CONFIG.values())
            display_res = "الكل (جميع الموارد)"
        else:
            target_bids = [BUILDING_CONFIG[t] for t in BUILDING_CONFIG if t in resolved_types]
            display_res = "، ".join([BUILDING_CONFIG[t]['name'] for t in BUILDING_CONFIG if t in resolved_types])

        return target_bids, display_res

    def get_city_resource_buildings(self) -> Dict[int, List[int]]:
        """
        جلب وتصنيف مباني الموارد الجاهزة فقط (state == '0' و lv > 0) من الذاكرة الحية (RAM / Zero-Request).
        يدعم كلاً من البنية المتداخلة binfo والبنية المسطحة، مع منع تكرار نفس المبنى.
        """
        blist = self.conn.init_data.get('cityCtrl', {}).get('blist', [])
        if not blist or not isinstance(blist, list):
            self.log.warning("⚠️ لا توجد بيانات مباني بالذاكرة الحية (cityCtrl.blist)")
            return {}

        valid_bids = {cfg['bid'] for cfg in BUILDING_CONFIG.values()}
        city_buildings: Dict[int, List[int]] = {}
        seen_pairs: Set[Tuple[int, int]] = set()

        for b in blist:
            if not isinstance(b, dict):
                continue
            binfo = b.get('binfo') if isinstance(b.get('binfo'), dict) else b
            try:
                bid = int(binfo.get('bid', 0))
                iid = int(binfo.get('iid', 0))
                lv = int(binfo.get('lv', 1) or 0)
            except (ValueError, TypeError):
                continue

            state = str(binfo.get('state', '0'))
            # المبنى جاهز ومكتمل فقط بدون ترقية أو هدم (state == '0') ومستواه صالح
            if bid in valid_bids and state == '0' and lv > 0 and (bid, iid) not in seen_pairs:
                seen_pairs.add((bid, iid))
                if bid not in city_buildings:
                    city_buildings[bid] = []
                city_buildings[bid].append(iid)

        return city_buildings

    def get_active_resource_buffs(self) -> Set[Tuple[int, int]]:
        """
        فحص التعزيزات النشطة السارية (< 24 ساعة بتوقيت السيرفر) من الذاكرة الحية buffCtrl
        مع دعم البنيتين list و dict(buffList) وذاكرة الحماية اللحظية للجلسة.
        """
        now_ts = int(self._get_server_now())
        active_buffs: Set[Tuple[int, int]] = set()
        ckey = self._get_castle_key()

        # 1. فحص التعزيزات المسجلة لحظياً في هذه الجلسة
        expired_keys = []
        for (k_castle, k_bid, k_iid), exp_ts in self._SESSION_BOOSTED_UNTIL.items():
            if exp_ts <= now_ts:
                expired_keys.append((k_castle, k_bid, k_iid))
            elif k_castle == ckey:
                active_buffs.add((k_bid, k_iid))
        for ek in expired_keys:
            self._SESSION_BOOSTED_UNTIL.pop(ek, None)

        # 2. فحص buffCtrl سواء كانت قائمة مباشرة أو قاموساً يحتوي buffList / list
        buff_ctrl = self.conn.init_data.get('buffCtrl', [])
        buff_entries: List[Any] = []
        if isinstance(buff_ctrl, list):
            buff_entries = buff_ctrl
        elif isinstance(buff_ctrl, dict):
            if isinstance(buff_ctrl.get('buffList'), list):
                buff_entries = buff_ctrl['buffList']
            elif isinstance(buff_ctrl.get('list'), list):
                buff_entries = buff_ctrl['list']

        for b in buff_entries:
            if not isinstance(b, dict):
                continue
            extra = b.get('extra', {})
            if not isinstance(extra, dict):
                continue
            try:
                e_bid = int(extra.get('bid', 0))
                e_iid = int(extra.get('iid', -1))
            except (ValueError, TypeError):
                continue
            if e_bid <= 0 or e_iid < 0:
                continue

            try:
                b_end = int(b.get('endTime', 0) or 0)
            except (ValueError, TypeError):
                b_end = 0
            try:
                b_begin = int(b.get('beginTime', 0) or 0)
            except (ValueError, TypeError):
                b_begin = 0

            is_active = False
            if b_end > 0:
                is_active = now_ts < b_end
            elif b_begin > 0:
                is_active = (now_ts - b_begin) < BOOST_DURATION_SEC

            if is_active:
                active_buffs.add((e_bid, e_iid))

        return active_buffs

    def get_available_tools(self) -> Dict[int, int]:
        """
        استخراج رصيد أدوات تعزيز الموارد من الذاكرة الحية backpackCtrl حصراً (RAM / Zero-Request).
        يدعم تمثيل الحقيبة كقاموس (dict) أو قائمة (list).
        """
        bag_counts: Dict[int, int] = {}
        bp_ctrl = self.conn.init_data.get('backpackCtrl', {})
        if isinstance(bp_ctrl, dict):
            for k, v in bp_ctrl.items():
                try:
                    item_id = int(k)
                    if isinstance(v, dict) and 'count' in v:
                        bag_counts[item_id] = max(0, int(v.get('count', 0)))
                    elif str(v).isdigit():
                        bag_counts[item_id] = max(0, int(v))
                except (ValueError, TypeError):
                    continue
        elif isinstance(bp_ctrl, list):
            for entry in bp_ctrl:
                if not isinstance(entry, dict):
                    continue
                try:
                    item_id = int(entry.get('id', entry.get('itemId', 0)))
                    cnt = int(entry.get('count', 0))
                    if item_id > 0 and cnt > 0:
                        bag_counts[item_id] = cnt
                except (ValueError, TypeError):
                    continue
        return bag_counts

    def get_pending_activations(
        self,
        target_bids: List[dict],
        city_buildings: Dict[int, List[int]],
        active_buffs: Set[Tuple[int, int]]
    ) -> Dict[str, List[Dict[str, int]]]:
        """
        تحديد المباني التي تحتاج تفعيل لكل نوع مورد على حدة وتجاوز المعززة مسبقاً.
        """
        pending: Dict[str, List[Dict[str, int]]] = {}

        for bcfg in target_bids:
            bid = bcfg['bid']
            bname = bcfg['name']
            iids = city_buildings.get(bid, [])

            to_activate = [
                {"bid": bid, "iid": iid, "mode": 1}
                for iid in iids
                if (bid, iid) not in active_buffs
            ]

            if to_activate:
                pending[bname] = to_activate
                self.log.debug(f"📌 {bname}: {len(to_activate)} مبنى بحاجة للتفعيل (من أصل {len(iids)})")
            else:
                self.log.debug(f"✓ {bname}: جميع المباني الـ {len(iids)} مفعلة ونشطة مسبقاً ✅")

        return pending

    def _parse_store_item_list(self, item_list: Any) -> Dict[int, int]:
        shop_stock: Dict[int, int] = {}
        if not isinstance(item_list, dict):
            return shop_stock
        for k, v in item_list.items():
            try:
                iid = int(k)
                if isinstance(v, dict):
                    cnt = int(v.get("count", v.get("num", 0)) or 0)
                    for price_key in ("price", "cost", "honor", "score"):
                        if v.get(price_key):
                            p_val = int(v[price_key])
                            if p_val > 0:
                                self._LEARNED_UNIT_HONOR_COST[iid] = p_val
                            break
                else:
                    cnt = int(v)
                if cnt > 0:
                    shop_stock[iid] = cnt
            except (ValueError, TypeError):
                continue
        return shop_stock

    async def get_alliance_shop_stock(self, min_required_honor: Optional[int] = None) -> Dict[int, int]:
        """
        جلب مخزون أدوات الموارد في متجر التحالف فقط بعد اجتياز بوابة عضوية التحالف وكفاية الشرف الشخصي.
        """
        can_shop, skip_reason = self._can_attempt_alliance_shop(min_required_honor=min_required_honor)
        if not can_shop:
            self.log.debug(f"⏭️ تخطي استعلام متجر التحالف (1010/39): {skip_reason}")
            return {}

        init_data = getattr(self.conn, "init_data", None) or {}
        alliance_ctrl = init_data.get("allianceCtrl") if isinstance(init_data.get("allianceCtrl"), dict) else None

        # 1. فحص المخزون الحي في allianceCtrl.storeinfo المحدّث عبر NOTIFY_ALLIANCE_UPDATE (3) أو 1010/39
        if isinstance(alliance_ctrl, dict) and isinstance(alliance_ctrl.get("storeinfo"), dict):
            shop_stock = self._parse_store_item_list(alliance_ctrl["storeinfo"])
            self.log.debug(f"🏪 تم استخراج مخزون متجر التحالف من الذاكرة الحية ({len(shop_stock)} صنف)")
            return shop_stock

        # 2. فحص الحزمة المخزنة مسبقاً في cached_packets إن وجدت (Zero-Request)
        cached = self.conn.cached_packets.get(('1010', '39'))
        if cached and isinstance(cached, dict):
            c_data = cached.get('data', {})
            ret = c_data.get('retdata', {}) if isinstance(c_data, dict) else {}
            if isinstance(ret, dict) and isinstance(ret.get('itemlist'), dict):
                if isinstance(alliance_ctrl, dict):
                    alliance_ctrl["storeinfo"] = dict(ret['itemlist'])
                shop_stock = self._parse_store_item_list(ret['itemlist'])
                self.log.debug(f"🏪 تم استخراج مخزون متجر التحالف من الذاكرة المؤقتة ({len(shop_stock)} صنف)")
                return shop_stock

        # 3. استعلام السيرفر 1010/39 عند عدم التوفر بالذاكرة الحية أو المؤقتة
        r_store = await self.conn.query('1010', '39', {}, timeout=12)
        if r_store and str(r_store.get('err', '0')) == '0' and isinstance(r_store.get('data'), dict):
            ret = r_store['data'].get('retdata', {})
            raw_items = ret.get('itemlist', {}) if isinstance(ret, dict) else {}
            if isinstance(alliance_ctrl, dict) and isinstance(raw_items, dict):
                alliance_ctrl["storeinfo"] = dict(raw_items)
            shop_stock = self._parse_store_item_list(raw_items)
            if shop_stock:
                self.log.info(f"🏪 تم جلب متجر التحالف بنجاح ({len(shop_stock)} نوع أداة متاحة للشراء)")
            else:
                self.log.info("ℹ️ متجر التحالف فارغ حالياً من الأدوات.")
            return shop_stock

        return {}

    def _sync_cached_store_stock(self, item_id: int, new_stock: int) -> None:
        key_str = str(item_id)
        clamped = max(0, int(new_stock))
        init_data = getattr(self.conn, "init_data", None) or {}
        alliance_ctrl = init_data.get("allianceCtrl")
        if isinstance(alliance_ctrl, dict) and isinstance(alliance_ctrl.get("storeinfo"), dict):
            if key_str in alliance_ctrl["storeinfo"] and isinstance(alliance_ctrl["storeinfo"][key_str], dict):
                alliance_ctrl["storeinfo"][key_str]["count"] = clamped
            else:
                alliance_ctrl["storeinfo"][key_str] = clamped

        cached = self.conn.cached_packets.get(('1010', '39'))
        if isinstance(cached, dict):
            c_data = cached.get('data')
            if isinstance(c_data, dict):
                ret = c_data.get('retdata')
                if isinstance(ret, dict) and isinstance(ret.get('itemlist'), dict):
                    if key_str in ret['itemlist']:
                        if isinstance(ret['itemlist'][key_str], dict):
                            ret['itemlist'][key_str]['count'] = clamped
                        else:
                            ret['itemlist'][key_str] = clamped

    def _invalidate_cached_store_stock(self) -> None:
        init_data = getattr(self.conn, "init_data", None) or {}
        alliance_ctrl = init_data.get("allianceCtrl")
        if isinstance(alliance_ctrl, dict):
            alliance_ctrl.pop("storeinfo", None)
        self.conn.cached_packets.pop(('1010', '39'), None)

    async def buy_missing_tools(
        self,
        item_id: int,
        missing_count: int,
        bname: str,
        shop_stock: Dict[int, int],
        bag_counts: Dict[int, int]
    ) -> Tuple[int, bool]:
        """
        شراء أدوات التعزيز الناقصة من متجر التحالف بنقاط شرف التحالف الشخصي (1010/40).
        ترجع (عدد الأدوات المشتراة، هل_نفد_رصيد_الشرف_كلياً_أو_حُظر_المتجر).
        """
        in_store = shop_stock.get(item_id, 0)
        if in_store <= 0 or missing_count <= 0:
            return 0, False

        can_shop, skip_reason = self._can_attempt_alliance_shop()
        if not can_shop:
            self.log.info(f"⏭️ إيقاف الشراء من متجر التحالف: {skip_reason}")
            return 0, True

        _, pre_honor, minfo_ref = self._get_alliance_wallet()
        buy_qty = min(missing_count, in_store)

        # تقييد الكمية مسبقاً بما يغطيه رصيد الشرف الشخصي الفعلي وفق السعر الثابت للأداة
        unit_cost = self._LEARNED_UNIT_HONOR_COST.get(
            item_id, ALLIANCE_SHOP_UNIT_HONOR_COST.get(item_id, 0)
        )
        if unit_cost > 0 and pre_honor is not None:
            max_affordable = pre_honor // unit_cost
            if max_affordable <= 0:
                self.log.info(
                    f"⏭️ رصيد شرف التحالف الشخصي ({pre_honor:,}) لا يكفي لشراء أداة ({item_id}) "
                    f"لـ {bname} (سعر الوحدة: {unit_cost:,})."
                )
                return 0, (pre_honor < MIN_ALLIANCE_SHOP_BOOST_COST)
            if max_affordable < buy_qty:
                self.log.info(
                    f"⚖️ تقليص كمية الشراء لـ {bname} من {buy_qty} إلى {max_affordable} "
                    f"وفق رصيد الشرف الشخصي المتاح ({pre_honor:,} / سعر الوحدة {unit_cost:,})."
                )
                buy_qty = max_affordable

        self.log.info(f"🛒 جاري شراء {buy_qty} من أداة ({item_id}) لـ {bname} من متجر التحالف (المتوفر بالمتجر: {in_store})...")
        r_buy = await self.conn.query('1010', '40', {"itemid": item_id, "count": buy_qty}, timeout=11)

        if r_buy and str(r_buy.get('err', '0')) == '0':
            self.log.info(f"✅ تم شراء {buy_qty} أداة بنجاح من متجر التحالف!")
            bag_counts[item_id] = bag_counts.get(item_id, 0) + buy_qty
            shop_stock[item_id] = max(0, in_store - buy_qty)
            self._sync_cached_store_stock(item_id, shop_stock[item_id])

            # مزامنة محفظة playerHonor مع حماية كاملة من الخصم المزدوج إذا وصل NOTIFY_ALLIANCE_UPDATE (3) أثناء انتظار الرد
            _, post_honor, post_minfo_ref = self._get_alliance_wallet()
            target_minfo = post_minfo_ref if isinstance(post_minfo_ref, dict) else minfo_ref

            ret_buy = (r_buy.get('data') or {}).get('retdata', {}) if isinstance(r_buy.get('data'), dict) else {}
            new_honor: Optional[int] = None
            if isinstance(ret_buy, dict):
                for h_key in ('playerHonor', 'honor', 'leftHonor', 'score'):
                    if ret_buy.get(h_key) is not None:
                        try:
                            new_honor = int(float(ret_buy[h_key]))
                            break
                        except (ValueError, TypeError):
                            pass
                if new_honor is None and isinstance(ret_buy.get('minfo'), dict) and ret_buy['minfo'].get('playerHonor') is not None:
                    try:
                        new_honor = int(float(ret_buy['minfo']['playerHonor']))
                    except (ValueError, TypeError):
                        pass

            if new_honor is not None:
                if pre_honor is not None and pre_honor > new_honor and buy_qty > 0:
                    learned = (pre_honor - new_honor) // buy_qty
                    if learned > 0:
                        self._LEARNED_UNIT_HONOR_COST[item_id] = learned
                if isinstance(target_minfo, dict):
                    was_str = isinstance(target_minfo.get('playerHonor'), str)
                    target_minfo['playerHonor'] = str(new_honor) if was_str else new_honor
            elif pre_honor is not None and post_honor is not None and post_honor != pre_honor:
                # وصل إشعار NOTIFY_ALLIANCE_UPDATE (3) وحدّث playerHonor بالفعل من السيرفر -> لا نخصم مرة ثانية!
                if pre_honor > post_honor and buy_qty > 0:
                    learned = (pre_honor - post_honor) // buy_qty
                    if learned > 0:
                        self._LEARNED_UNIT_HONOR_COST[item_id] = learned
            elif unit_cost > 0 and pre_honor is not None and isinstance(target_minfo, dict):
                deducted_honor = max(0, pre_honor - (unit_cost * buy_qty))
                was_str = isinstance(target_minfo.get('playerHonor'), str)
                target_minfo['playerHonor'] = str(deducted_honor) if was_str else deducted_honor

            return buy_qty, False

        err_b = str(r_buy.get('err', 'unknown')) if r_buy else 'timeout'
        self.log.warning(f"⚠️ تعذر شراء الأداة {item_id} (كود {err_b})")

        # كود 4 = Err_BUY_GOOD_FAILED / نقص شرف التحالف الشخصي الفعلي على السيرفر
        if err_b == '4':
            _, cur_honor, _ = self._get_alliance_wallet()
            ckey = self._get_castle_key()
            cur_h = cur_honor if cur_honor is not None else (pre_honor if pre_honor is not None else 0)
            self._HONOR_BLOCKED_STATE[ckey] = (cur_h, time.time() + self._HONOR_BLOCK_TTL_SEC)
            if buy_qty == 1 and cur_h >= 0:
                prev_min = self._MIN_UNAFFORDABLE_SINGLE_HONOR.get(item_id, 0)
                if (cur_h + 1) > prev_min:
                    self._MIN_UNAFFORDABLE_SINGLE_HONOR[item_id] = cur_h + 1
            return 0, True

        # في حال تغير مخزون المتجر من عضو آخر بالتحالف، نصفر مخزون الأداة محلياً ونبطل الكاش
        if err_b not in ('timeout',):
            shop_stock[item_id] = 0
            self._invalidate_cached_store_stock()

        return 0, (err_b in ('timeout', '1'))

    async def activate_building_boost(
        self,
        can_activate: List[Dict[str, int]],
        bname: str,
        buff_id: int = 0
    ) -> Tuple[int, int]:
        """
        إرسال أمر التفعيل (1001/9) لمجموعة المباني المحددة مع حماية صارمة من تكرار الخطأ 1017:
          - إذا كان عدد المباني 1 وفشلت الدفعة، يُمنع قطعياً إعادة إرسال نفس الطلب الفردي المطابق.
          - عند نجاح التفعيل أو ثبوت أن المبنى معزز مسبقاً (1017)، يُسجَّل فوراً في buffCtrl والذاكرة الحية.
        """
        if not can_activate:
            return 0, 0

        can_len = len(can_activate)
        r_batch = await self.conn.query('1001', '9', {"allData": can_activate}, timeout=11)
        if r_batch and str(r_batch.get('err', '0')) == '0':
            self._record_activated_buffs(can_activate, buff_id)
            self.log.info(f"🎉 تم تفعيل {bname} بنجاح ({can_len} مبنى) دفعة واحدة! ✅")
            return can_len, 0

        err_b = str(r_batch.get('err', 'unknown')) if r_batch else 'timeout'

        # منع إرسال نفس الحزمة مرتين إذا كانت الدفعة أصلاً مكونة من مبنى واحد فقط، أو كان الخطأ انقطاعاً/معاملات
        if can_len == 1 or err_b in ('timeout', '1'):
            if can_len == 1 and err_b == '1017':
                # المبنى الوحيد مفعّل مسبقاً على السيرفر -> نسجله لمدة ساعة لمنع تكراره
                self._record_activated_buffs(can_activate, buff_id, duration_sec=3600)
                self.log.info(f"ℹ️ {bname}: المبنى مفعّل مسبقاً على السيرفر (كود 1017) — تمت مزامنة حالته.")
                return 0, 0
            self.log.warning(f"⚠️ تعذر تفعيل {bname} (كود {err_b}) — تم الإيقاف بدون إعادة محاولة مكررة.")
            return 0, can_len

        self.log.warning(f"⚠️ دفعة {bname} لم تقبل بالكامل (كود {err_b}) — محاولة التفعيل الفردي المحمي...")

        success_s = 0
        failed_s = 0
        consecutive_fails = 0
        activated_items: List[Dict[str, int]] = []

        for item in can_activate:
            r_s = await self.conn.query('1001', '9', {"allData": [item]}, timeout=11)
            if r_s and str(r_s.get('err', '0')) == '0':
                success_s += 1
                consecutive_fails = 0
                activated_items.append(item)
            else:
                err_s = str(r_s.get('err', 'unknown')) if r_s else 'timeout'
                if err_s == '1017':
                    # هذا المبنى تحديداً معزز مسبقاً على السيرفر -> نحدث حالته محلياً
                    self._record_activated_buffs([item], buff_id, duration_sec=3600)
                else:
                    failed_s += 1
                consecutive_fails += 1
                if err_s in ('1008', '1', 'timeout') or consecutive_fails >= 2:
                    self.log.warning(f"⚠️ توقف التفعيل الفردي لـ {bname} (كود {err_s}).")
                    break
            await asyncio.sleep(random.uniform(0.9, 1.8))

        if activated_items:
            self._record_activated_buffs(activated_items, buff_id)
        if success_s > 0:
            self.log.info(f"✅ تم تفعيل {success_s} من {bname} بنجاح عبر المحاولة الفردية.")

        return success_s, failed_s

    async def run(self) -> TaskResult:
        """
        تنفيذ مهمة الساقية بتناسق تام عبر الدوال المعيارية المستقلة وقواطع الدارة الذكية.
        """
        cfg = self.config
        raw_types = cfg.get('types') or cfg.get('res_type', 'all')
        auto_buy = bool(cfg.get('allow_shop_buy', cfg.get('auto_buy', cfg.get('allow_alliance_shop', False))))
        try:
            max_activations = int(cfg.get('max_activations', 0) or 0)
        except (ValueError, TypeError):
            max_activations = 0

        # 1. استخراج الموارد المستهدفة
        target_bids, display_res = self.resolve_target_configs(raw_types)
        if not target_bids:
            self.log.error(f"❌ لم يتم تحديد أي موارد صالحة للتعزيز: {raw_types}")
            return TaskResult.fail(f"نوع المورد غير معروف: {raw_types}")

        self.log.debug(f"💧 بدء مهمة الساقية لزيادة الإنتاج (الأنواع: {display_res} | شراء من متجر التحالف: {'مسموح' if auto_buy else 'معطل'})")

        # 2. مباني الموارد من الذاكرة الحية (cityCtrl.blist - Zero-Request)
        city_buildings = self.get_city_resource_buildings()
        if not city_buildings:
            self.log.info("ℹ️ لم يتم العثور على أي مباني موارد جاهزة بالذاكرة الحية.")
            return TaskResult.ok("لا توجد مباني موارد جاهزة بالذاكرة الحية", activated=0)

        # 3. التعزيزات النشطة (buffCtrl - Zero-Request)
        active_buffs = self.get_active_resource_buffs()

        # 4. تحديد المباني المطلوب تفعيلها وتجاوز النشطة
        pending_by_type = self.get_pending_activations(target_bids, city_buildings, active_buffs)
        if not pending_by_type:
            self.log.debug("🎉 جميع مباني الموارد المستهدفة مفعلة ونشطة حالياً — لا حاجة للتفعيل.")
            return TaskResult.ok("جميع مباني الموارد مفعلة ونشطة", activated=0)

        total_needed = sum(len(items) for items in pending_by_type.values())
        self.log.debug(f"⚡ إجمالي المباني المطلوب تفعيلها: {total_needed} مبنى")

        # 5. رصيد الأدوات من الذاكرة الحية (backpackCtrl - Zero-Request)
        bag_counts = self.get_available_tools()

        # 6. مخزون متجر التحالف (فقط إذا كان الشراء التلقائي مفعلاً وهناك نقص فعلي واجتازت القلعة بوابة الشرف)
        shop_stock: Dict[int, int] = {}
        shop_halted = not auto_buy
        if auto_buy:
            # لا نستعلم عن المتجر أصلاً إذا كانت أدوات الحقيبة تغطي كامل المطلوب أو كان رصيد الشرف أقل من أرخص أداة ناقصة!
            needs_any_purchase = False
            missing_costs: List[int] = []
            remaining_cap = max_activations if max_activations > 0 else total_needed
            for bcfg in target_bids:
                bname = bcfg['name']
                t_list = pending_by_type.get(bname, [])
                if not t_list or remaining_cap <= 0:
                    continue
                req_n = min(len(t_list), remaining_cap)
                avail_n = sum(bag_counts.get(it, 0) for it in bcfg['items'])
                if avail_n < req_n:
                    needs_any_purchase = True
                    for it in bcfg['items']:
                        c_val = self._LEARNED_UNIT_HONOR_COST.get(
                            it, ALLIANCE_SHOP_UNIT_HONOR_COST.get(it, MIN_ALLIANCE_SHOP_BOOST_COST)
                        )
                        if c_val > 0:
                            missing_costs.append(c_val)
                remaining_cap -= req_n

            if needs_any_purchase:
                min_needed_cost = min(missing_costs) if missing_costs else MIN_ALLIANCE_SHOP_BOOST_COST
                shop_stock = await self.get_alliance_shop_stock(min_required_honor=min_needed_cost)
                if not shop_stock:
                    shop_halted = True

        # 7. معالجة وتفعيل كل نوع مورد بشكل مستقل
        success_count = 0
        failed_count = 0
        activated_details: Dict[str, int] = {}

        for bcfg in target_bids:
            if max_activations > 0 and success_count >= max_activations:
                break

            bname = bcfg['name']
            buff_id = int(bcfg.get('buff_id', 0))
            type_needed = pending_by_type.get(bname, [])
            if not type_needed:
                continue

            if max_activations > 0:
                type_needed = type_needed[:max(0, max_activations - success_count)]
                if not type_needed:
                    break

            needed_len = len(type_needed)
            item_candidates = bcfg['items']
            avail_in_bag = sum(bag_counts.get(it, 0) for it in item_candidates)

            self.log.info(f"🔍 {bname}: مطلوب تفعيل {needed_len} | الأدوات المتوفرة بالحقيبة: {avail_in_bag:,}")

            # محاولة الشراء إذا لم تكفِ الأدوات وكان المتجر متاحاً ولم يتوقف قاطع الدارة
            if avail_in_bag < needed_len and auto_buy and not shop_halted:
                missing = needed_len - avail_in_bag
                for item_id in item_candidates:
                    if missing <= 0 or shop_halted:
                        break
                    bought, halt_now = await self.buy_missing_tools(item_id, missing, bname, shop_stock, bag_counts)
                    missing -= bought
                    if halt_now:
                        shop_halted = True
                        break

            # إعادة فحص المتوفر بعد الشراء
            avail_in_bag = sum(bag_counts.get(it, 0) for it in item_candidates)
            if avail_in_bag <= 0:
                self.log.info(f"⏭️ {bname}: تم تخطي التفعيل لعدم توفر أدوات تعزيز بالحقيبة أو متجر التحالف.")
                continue

            # تفعيل فقط المباني التي تكفيها الأدوات المتوفرة
            can_activate = type_needed[:avail_in_bag]
            can_len = len(can_activate)
            if can_len < needed_len:
                self.log.info(f"⚠️ {bname}: سيتم تفعيل {can_len} مبنى فقط بناءً على رصيد الأدوات المتوفر ({avail_in_bag}).")

            # إرسال أمر التفعيل
            s_ok, s_fail = await self.activate_building_boost(can_activate, bname, buff_id=buff_id)
            success_count += s_ok
            failed_count += s_fail

            if s_ok > 0:
                activated_details[bname] = s_ok
                # خصم الأدوات المستخدمة محلياً لمزامنة الرصيد
                used = s_ok
                for item_id in item_candidates:
                    c = bag_counts.get(item_id, 0)
                    sub = min(c, used)
                    bag_counts[item_id] = c - sub
                    used -= sub
                    if used <= 0:
                        break

            await asyncio.sleep(random.uniform(1.2, 2.4))

        self.log.info(f"🏁 النتيجة النهائية: تم تفعيل {success_count} مبنى | فشل/تجاوز: {failed_count}")

        if success_count > 0:
            return TaskResult.ok(
                f"✅ تم تفعيل الساقية لـ {success_count} مبنى بنجاح",
                activated=success_count,
                failed=failed_count,
                details=activated_details
            )
        else:
            return TaskResult.ok(
                "تم تخطي تفعيل الساقية (الأدوات غير متوفرة بالحقيبة أو متجر التحالف)",
                skipped=True,
                no_items=True,
                activated=0,
                retry_after=3600
            )

# ════════════════════════════════════════════════════════════════════
#  التشغيل المباشر كملف مستقل
# ════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Empire Watermill / Resource Boost Task — مهمة الساقية وزيادة الإنتاج")
    parser.add_argument("--email", "-e", help="البريد الإلكتروني للحساب")
    parser.add_argument("--type", "-t", default="all", choices=["all", "food", "wood", "iron", "silver"],
                        help="نوع المباني المراد تعزيزها: all, food, wood, iron, silver [افتراضي: all]")
    parser.add_argument("--buy", action="store_true", default=True,
                        help="شراء الأدوات الناقصة تلقائياً من متجر التحالف [افتراضي: True]")
    parser.add_argument("--no-buy", dest="buy", action="store_false",
                        help="تعطيل الشراء التلقائي من متجر التحالف")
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
            "res_type": args.type,
            "auto_buy": args.buy,
        }

        task = WatermillTask(conn, task_cfg)
        await task.on_start()
        result = await task.run()

        print(f"\n📊 النتيجة النهائية: {result.message} | تفاصيل: {result.data}")
        await conn.close()

    asyncio.run(_main())
