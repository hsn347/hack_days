# -*- coding: utf-8 -*-
r"""
core/live_memory.py — Production-Grade Live State Memory Engine for Empire Game Bot
══════════════════════════════════════════════════════════════════════════════════
Author: Core Live Memory Engineer (Agent 8 Implementation)
Workspace: e:\osmanli

Key Responsibilities:
  1. Ingress Controller Whitelisting: Strips any non-whitelisted controller from
     incoming server packets (retdata / data / notifyData) to eliminate memory leaks.
  2. Smart Deep Merge Engine: Recursively merges nested dictionaries and applies
     Copy-on-Write (CoW) entity-keyed updates to lists without wipes or duplicates.
  3. Real-Time Notification Synchronizers: Handles push notifications (NOTIFY_CITY,
     NOTIFY_QUEUE, NOTIFY_BACKPACK, NOTIFY_ARMY, NOTIFY_HERO, NOTIFY_LORD, NOTIFY_BUFF,
     NOTIFY_LOCAL_QUEUE_SYNC) reflecting state transitions directly into memory.
  4. Strict Memory Readiness Gate: Validates structural integrity of critical
     startup controllers before allowing bot execution.
  5. Concurrency & Thread-Safety: Dual-lock protection via threading.RLock and asyncio.Lock.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import threading
import time
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Mapping,
    MutableMapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

logger = logging.getLogger("LiveMemory")

# ══════════════════════════════════════════════════════════════════════════════
# 1. Controller Whitelists & Startup Readiness Definitions
# ══════════════════════════════════════════════════════════════════════════════

# Authoritative frozenset of whitelisted controllers required by bot tasks & systems
ALLOWED_CONTROLLERS: FrozenSet[str] = frozenset({
    # --- Critical Startup Core (6) ---
    "cityCtrl",
    "lordInfoCtrl",
    "queueCtrl",
    "armyCtrl",
    "heroCtrl",
    "backpackCtrl",

    # --- Core Subsystems & Progression (12) ---
    "allianceCtrl",
    "technologyCtrl",
    "vipCtrl",
    "meritoriousTaskCtrl",
    "timeRewardCtrl",
    "timeCtrl",
    "lordSkillCtrl",
    "boeAttributeCtrl",
    "buffCtrl",
    "petCtrl",
    "kingdomMapCtrl",
    "buyStaminaCtrl",

    # --- Feature & Activity Tasks (25) ---
    "salesRoomAgCtrl",
    "pyramidCtrl",
    "heroVoyageAgCtrl",
    "heroEnlistCtrl",
    "heroTacticalHallAgCtrl",
    "heroTacticalHallCtrl",
    "heroEquipAgCtrl",
    "runeForgeAgCtrl",
    "allianceTreasureCtrl",
    "cumulateRewardData",
    "fieldShopCtrl",
    "PveBattleCtrl",
    "badgeExchangeCtrl",
    "savingsBankAgCtrl",
    "troyTreasureAgCtrl",
    "exchangeStoreAgCtrl",
    "generalAtyMgr",
    "activityShowCtrl",
    "newEscortAgCtrl",
    "godBeastCtrl",
    "equipmentCtrl",
    "playerCtrl",
    "itemShop",
    "shopItemBuyTimesMgr",
    "storesCtrl",
    "boeBagCtrl",
    "treviFountainCtrl",

    # --- Aliases & Internal State Keys (4) ---
    "lord",
    "loginDataInitCtrl",
    "item_sign",
    "local_queues",
})

# The exact 6 controllers required before allowing any bot task to execute
CRITICAL_STARTUP_CONTROLLERS: FrozenSet[str] = frozenset({
    "cityCtrl",
    "lordInfoCtrl",
    "queueCtrl",
    "armyCtrl",
    "heroCtrl",
    "backpackCtrl",
})

# Fallback queries mapping critical controller -> (cmd, subcmd, payload)
FALLBACK_QUERIES: Dict[str, Tuple[int, int, Dict[str, Any]]] = {
    "cityCtrl": (1001, 1, {}),
    "lordInfoCtrl": (1002, 7, {"uid": 0}),
    "queueCtrl": (1003, 1, {}),
    "armyCtrl": (1005, 1, {}),
    "backpackCtrl": (1004, 1, {}),
    "local_queues": (1007, 1000, {}),
}


def get_fallback_query(controller: str, uid: Any = 0) -> Optional[Tuple[int, int, Dict[str, Any]]]:
    """
    Returns the (cmd, subcmd, payload) tuple for querying missing controller data.
    Populates uid dynamically if provided.
    """
    if controller not in FALLBACK_QUERIES:
        return None
    cmd, subcmd, payload = FALLBACK_QUERIES[controller]
    payload_copy = copy.deepcopy(payload)
    if controller == "lordInfoCtrl" and uid:
        payload_copy["uid"] = uid
    return cmd, subcmd, payload_copy


# ══════════════════════════════════════════════════════════════════════════════
# 2. Domain Constants & Building Lifecycle Definitions
# ══════════════════════════════════════════════════════════════════════════════

class BUILD_STATE:
    NORMAL = "0"
    BUILDING = "1"
    UPGRADING = "2"
    DEMOLISHING = "3"
    LOCK = "8"


class BUILD_OPERATE_TYPE:
    BUILD = 0
    DEMOLISH = 1
    UPGRADE = 2
    CANCEL = 11


# ══════════════════════════════════════════════════════════════════════════════
# 3. Smart Deep-Merge Engine (CoW & Keyed Lists)
# ══════════════════════════════════════════════════════════════════════════════

KeySpec = Union[
    str,
    Sequence[Union[str, Tuple[str, ...]]],
    Callable[[Dict[str, Any]], Optional[str]],
]

def _extract_buff_entity_key(item: Dict[str, Any]) -> Optional[str]:
    """
    Extracts unique buff identity matching Lua buffCtrl:
      - City resource building buffs (5019..5022) share the same `id` across
        multiple building instances and are uniquely distinguished by `(id, extra.bid, extra.iid)`.
      - Standard lord/city buffs without `(extra.bid, extra.iid)` match by `id` or `buffId`.
    """
    if not isinstance(item, dict):
        return None
    raw_id = item.get("id") if item.get("id") is not None else item.get("buffId")
    if raw_id is None:
        return None
    base_key = f"id:{str(raw_id).strip()}"
    extra = item.get("extra")
    if isinstance(extra, dict):
        bid = extra.get("bid")
        iid = extra.get("iid")
        if bid is not None and iid is not None:
            return f"{base_key}|bid:{str(bid).strip()}|iid:{str(iid).strip()}"
    return base_key


DEFAULT_KEY_MAPS: Dict[str, KeySpec] = {
    # City buildings: match by 'index' (including binfo.index); fallback to (bid, iid)
    "cityCtrl.blist": ("index", ("bid", "iid")),
    "blist": ("index", ("bid", "iid")),

    # Heroes: match by id or heroId or cId
    "heroCtrl.heroes": ("id", "heroId", "cId"),
    "heroCtrl": ("id", "heroId", "cId"),
    "heroes": ("id", "heroId", "cId"),

    # Buffs: composite key (id, extra.bid, extra.iid) for building boosts; fallback to id/buffId
    "buffCtrl": _extract_buff_entity_key,
    "buffCtrl.list": _extract_buff_entity_key,
    "buffCtrl.buffList": _extract_buff_entity_key,

    # Queues: match by qtype, queuetype, queueId, or id
    "queueCtrl": ("qtype", "queuetype", "queueId", "id"),
    "local_queues": ("id",),

    # Backpack items if represented as list
    "backpackCtrl.items": ("id", "itemId"),
    "backpackCtrl": ("id", "itemId"),

    # Meritorious tasks
    "meritoriousTaskCtrl.tasks": ("id", "taskId", "dynamicId"),
    "meritoriousTaskCtrl.taskData": ("id", "taskId", "dynamicId"),

    # Alliance help list
    "allianceCtrl.helplist": ("id", "helpId"),

    # Equipment items: match by eid (equipment ID)
    "equipmentCtrl.equipment_array": ("eid", "id"),
    "equipment_array": ("eid", "id"),

    # Dynamic bags (boeBagCtrl: 100=RUNE, 101=NORMAL, 102=HERO_EQUIP, 103=HERO_TACTICS, 104=BATTLE_SHIP_EQUIP, 105=HERO_JUN_QI)
    # Multiple Regalia/Rune entries share the same template `id`, so identity MUST be `nDynamicId`.
    "boeBagCtrl.100": ("nDynamicId", "dynamicId"),
    "boeBagCtrl.101": ("nDynamicId", "dynamicId"),
    "boeBagCtrl.102": ("nDynamicId", "dynamicId"),
    "boeBagCtrl.103": ("nDynamicId", "dynamicId"),
    "boeBagCtrl.104": ("nDynamicId", "dynamicId"),
    "boeBagCtrl.105": ("nDynamicId", "dynamicId"),
}

GENERIC_CANDIDATE_KEYS = (
    "index", "id", "eid", "bid", "qtype", "queuetype", "queueId",
    "heroId", "buffId", "taskId", "helpId", "itemId", "uid", "key"
)

# Positional 1-based Lua slot arrays (must never be merged by repeatable template 'id')
POSITIONAL_SLOT_PATHS: FrozenSet[str] = frozenset({
    "consignTasks",
    "heroVoyageAgCtrl.consignTasks",
})


def _extract_field_value(item: Any, field_name: str) -> Optional[Any]:
    """Extracts a field from item directly or from item['binfo']."""
    if not isinstance(item, dict):
        return None
    if field_name in item and item[field_name] is not None:
        return item[field_name]
    binfo = item.get("binfo")
    if isinstance(binfo, dict) and field_name in binfo and binfo[field_name] is not None:
        return binfo[field_name]
    return None


def extract_entity_key(item: Any, key_spec: Optional[KeySpec] = None) -> Optional[str]:
    """
    Extracts a normalized, hashable string identity from a dictionary entity.
    Supports single keys, composite keys (e.g. ('bid', 'iid')), custom extractors,
    and automatic fallback to generic identifiers.
    """
    if not isinstance(item, dict):
        return None

    # 1. Custom callable extractor
    if callable(key_spec):
        res = key_spec(item)
        return str(res).strip() if res is not None else None

    # 2. Explicit key_spec supplied
    if key_spec is not None:
        candidates = [key_spec] if isinstance(key_spec, str) else list(key_spec)

        for candidate in candidates:
            # Composite key: e.g. ("bid", "iid")
            if isinstance(candidate, (tuple, list)):
                parts = []
                all_found = True
                for sub_field in candidate:
                    val = _extract_field_value(item, str(sub_field))
                    if val is None:
                        all_found = False
                        break
                    parts.append(f"{sub_field}:{str(val).strip()}")
                if all_found:
                    return "|".join(parts)
            else:
                # Single candidate field
                val = _extract_field_value(item, str(candidate))
                if val is not None:
                    return f"{candidate}:{str(val).strip()}"

    # 3. Generic heuristic candidate search
    for candidate in GENERIC_CANDIDATE_KEYS:
        val = _extract_field_value(item, candidate)
        if val is not None:
            return f"{candidate}:{str(val).strip()}"

    # 4. Composite fallback for buildings: bid + iid
    bid = _extract_field_value(item, "bid")
    iid = _extract_field_value(item, "iid")
    if bid is not None and iid is not None:
        return f"bid:{str(bid).strip()}|iid:{str(iid).strip()}"

    return None


def _merge_keyed_lists(
    target_list: List[Any],
    update_list: List[Any],
    key_spec: Optional[KeySpec],
    sub_path: Tuple[str, ...],
    key_maps: Mapping[str, KeySpec],
    delete_marker: str = "_delete"
) -> List[Any]:
    """
    Merges update_list into target_list using Copy-on-Write (CoW).
    Replaces the list container reference to preserve iterator integrity
    in concurrent reader coroutines.
    """
    # 1. Build index map of existing target items: key -> (index, dict)
    existing_map: Dict[str, Tuple[int, Dict[str, Any]]] = {}
    for idx, item in enumerate(target_list):
        if isinstance(item, dict):
            k = extract_entity_key(item, key_spec)
            if k:
                existing_map[k] = (idx, item)

    # Work on a shallow copy of target_list to guarantee Copy-on-Write
    result_list: List[Any] = list(target_list)
    keys_to_delete: Set[str] = set()

    # 2. Iterate through update_list
    for update_item in update_list:
        if not isinstance(update_item, dict):
            # Non-dict in update list: append if not already present
            if update_item not in result_list:
                result_list.append(copy.deepcopy(update_item))
            continue

        # Check for deletion marker
        is_delete = (
            update_item.get(delete_marker) is True
            or str(update_item.get("notifyType", "")).lower() in ("del", "remove", "cancel", "finish")
            or str(update_item.get("state", "")).lower() in ("del", "demolish_done")
        )

        item_key = extract_entity_key(update_item, key_spec)

        if item_key and item_key in existing_map:
            orig_idx, existing_item = existing_map[item_key]
            if is_delete:
                keys_to_delete.add(item_key)
            else:
                # Merge update_item into existing_item
                smart_deep_merge(
                    target=existing_item,
                    update=update_item,
                    key_maps=key_maps,
                    path=sub_path + (item_key,),
                    in_place=True,
                    delete_marker=delete_marker
                )
        else:
            if not is_delete:
                new_copy = copy.deepcopy(update_item)
                new_copy.pop(delete_marker, None)
                result_list.append(new_copy)
                if item_key:
                    existing_map[item_key] = (len(result_list) - 1, new_copy)

    # 3. Apply deletions cleanly if any
    if keys_to_delete:
        result_list = [
            item for item in result_list
            if not (isinstance(item, dict) and extract_entity_key(item, key_spec) in keys_to_delete)
        ]

    return result_list


def smart_deep_merge(
    target: MutableMapping[str, Any],
    update: Mapping[str, Any],
    key_maps: Optional[Mapping[str, KeySpec]] = None,
    path: Tuple[str, ...] = (),
    in_place: bool = True,
    delete_marker: str = "_delete"
) -> MutableMapping[str, Any]:
    """
    Recursively and atomically merges `update` into `target`.

    Guarantees:
      1. Keyed lists of dictionaries merge elements by identity (no wipes, no duplicates).
      2. Missing entities in keyed lists are appended.
      3. Entities marked for deletion are safely pruned.
      4. Primitive lists are replaced with deep copies of the update list.
      5. Nested dictionaries are deeply traversed and merged.
      6. Untouched target fields are strictly preserved.
      7. Modifying lists swaps the list container reference (Copy-on-Write)
         preventing iterator invalidation in concurrent reader coroutines.
    """
    if not isinstance(target, MutableMapping) or not isinstance(update, Mapping):
        raise TypeError(f"smart_deep_merge requires mappings, got target={type(target)}, update={type(update)}")

    effective_key_maps = DEFAULT_KEY_MAPS if key_maps is None else {**DEFAULT_KEY_MAPS, **key_maps}
    dest = target if in_place else copy.deepcopy(target)

    for key, update_val in update.items():
        current_path = path + (str(key),)
        path_str = ".".join(current_path)

        # Explicit deletion marker at mapping level
        if isinstance(update_val, Mapping) and update_val.get(delete_marker) is True:
            dest.pop(key, None)
            continue

        # 1. Key not in target: insert deep copy
        if key not in dest:
            dest[key] = copy.deepcopy(update_val)
            continue

        target_val = dest[key]

        # 2. Both values are Mappings: recursive deep merge
        if isinstance(target_val, MutableMapping) and isinstance(update_val, Mapping):
            smart_deep_merge(
                target=target_val,
                update=update_val,
                key_maps=effective_key_maps,
                path=current_path,
                in_place=True,
                delete_marker=delete_marker
            )

        # 3. Positional 1-based Lua slot arrays (e.g. heroVoyageAgCtrl.consignTasks)
        elif (path_str in POSITIONAL_SLOT_PATHS or str(key) in POSITIONAL_SLOT_PATHS) and isinstance(target_val, list):
            if isinstance(update_val, list):
                dest[key] = copy.deepcopy(update_val)
            elif isinstance(update_val, Mapping):
                if len(update_val) == 0:
                    dest[key] = copy.deepcopy(target_val)
                elif all(str(k).isdigit() and int(str(k)) >= 1 for k in update_val.keys()):
                    new_slots = copy.deepcopy(target_val)
                    for slot_k, slot_v in update_val.items():
                        slot_idx = int(str(slot_k)) - 1
                        if 0 <= slot_idx < len(new_slots):
                            if isinstance(slot_v, Mapping) and ("id" in slot_v or "condition" in slot_v):
                                # Full slot replacement prevents stale startTime/heros when a slot resets to status=1
                                new_slots[slot_idx] = copy.deepcopy(slot_v)
                            elif isinstance(new_slots[slot_idx], MutableMapping) and isinstance(slot_v, Mapping):
                                smart_deep_merge(
                                    target=new_slots[slot_idx],
                                    update=slot_v,
                                    key_maps=effective_key_maps,
                                    path=current_path + (str(slot_k),),
                                    in_place=True,
                                    delete_marker=delete_marker,
                                )
                                try:
                                    if int(slot_v.get("status", 0) or 0) == 1:
                                        new_slots[slot_idx].pop("startTime", None)
                                        new_slots[slot_idx].pop("endTime", None)
                                except (TypeError, ValueError):
                                    pass
                            else:
                                new_slots[slot_idx] = copy.deepcopy(slot_v)
                    dest[key] = new_slots
                else:
                    dest[key] = copy.deepcopy(update_val)
            else:
                dest[key] = copy.deepcopy(update_val)

        # 4. Both values are Lists: smart keyed or primitive list merge
        elif isinstance(target_val, list) and isinstance(update_val, list):
            has_dicts = any(isinstance(x, dict) for x in update_val) or any(isinstance(x, dict) for x in target_val)

            if has_dicts:
                # Resolve key_spec for path
                key_spec = None
                for candidate_path in (path_str, str(key)):
                    if candidate_path in effective_key_maps:
                        key_spec = effective_key_maps[candidate_path]
                        break

                # Apply Copy-on-Write container replacement
                dest[key] = _merge_keyed_lists(
                    target_list=target_val,
                    update_list=update_val,
                    key_spec=key_spec,
                    sub_path=current_path,
                    key_maps=effective_key_maps,
                    delete_marker=delete_marker
                )
            else:
                # Primitive list: replace with deep copy
                dest[key] = copy.deepcopy(update_val)

        # 5. Scalar value, primitive, or mismatched types: replace
        else:
            dest[key] = copy.deepcopy(update_val)

    return dest


# ══════════════════════════════════════════════════════════════════════════════
# 4. Live Memory Engine Class
# ══════════════════════════════════════════════════════════════════════════════

def resolve_queue_owner_uid(queue_item: Any) -> Optional[str]:
    """
    Extracts owner UID from a local queue entry matching Lua kingdomQueueObjCell:getUid()
    (checks uid, playerID, from.uid, and explicit '<digits>-<seq>' id prefix).
    """
    if not isinstance(queue_item, dict):
        return None
    for key in ("uid", "playerID"):
        val = queue_item.get(key)
        if val not in (None, "", 0, "0"):
            return str(val).strip()
    from_obj = queue_item.get("from")
    if isinstance(from_obj, dict):
        val = from_obj.get("uid")
        if val not in (None, "", 0, "0"):
            return str(val).strip()
    qid = queue_item.get("id") if queue_item.get("id") not in (None, "") else queue_item.get("queueId")
    if qid is not None:
        parts = str(qid).strip().split("-", 1)
        if len(parts) == 2 and parts[0].isdigit() and parts[0] != "0":
            return parts[0]
    return None


def is_own_march_queue(queue_item: Any, my_uid: Any) -> bool:
    """
    Returns True if queue_item belongs to `my_uid` (or has no owner metadata, e.g. in unit-test mocks).
    Excludes other alliance/world players' marches when owner UID differs from `my_uid`.
    """
    if not isinstance(queue_item, dict):
        return False
    my_uid_s = str(my_uid).strip() if my_uid not in (None, "", 0, "0") else ""
    if not my_uid_s:
        return True
    owner_uid = resolve_queue_owner_uid(queue_item)
    if not owner_uid:
        return True
    return owner_uid == my_uid_s


# ══════════════════════════════════════════════════════════════════════════════
# Shared Alliance Treasure Help Closure Registry (Cross-Castle Synchronization)
# ══════════════════════════════════════════════════════════════════════════════

_AT_CLOSED_LOCK = threading.Lock()
_AT_CLOSED_HELP_CHESTS: Dict[Tuple[int, int, int], float] = {}
_AT_INFLIGHT_HELP_TARGETS: Set[Tuple[int, int, int]] = set()
AT_DEFAULT_CLOSED_TTL_SEC = 14400.0  # 4 hours minimum; dynamically extended to endtime + 600s (capped at 24h)


def _safe_pos_int(val: Any) -> int:
    try:
        iv = int(float(val))
        return iv if iv > 0 else 0
    except (TypeError, ValueError):
        return 0


def mark_alliance_treasure_help_closed(
    aid: Any,
    own_uid: Any,
    index: Any,
    endtime: Any = 0,
    now_ts: Any = 0,
    min_ttl: float = AT_DEFAULT_CLOSED_TTL_SEC,
) -> None:
    """Marks (aid, own_uid, index) as helped/claimed across all bot castles in the same alliance."""
    aid_i = _safe_pos_int(aid)
    uid_i = _safe_pos_int(own_uid)
    idx_i = _safe_pos_int(index)
    if aid_i <= 0 or uid_i <= 0 or idx_i <= 0:
        return
    end_i = _safe_pos_int(endtime)
    now_i = _safe_pos_int(now_ts)
    rem = max(0, end_i - now_i) if (end_i > 0 and now_i > 0) else 0
    ttl = min(86400.0, max(float(min_ttl), float(rem + 600)))
    now_m = time.monotonic()
    t_key = (aid_i, uid_i, idx_i)
    with _AT_CLOSED_LOCK:
        if len(_AT_CLOSED_HELP_CHESTS) > 512:
            expired = [k for k, v in _AT_CLOSED_HELP_CHESTS.items() if v <= now_m]
            for ek in expired:
                _AT_CLOSED_HELP_CHESTS.pop(ek, None)
        exp = now_m + ttl
        prev_exp = _AT_CLOSED_HELP_CHESTS.get(t_key, 0.0)
        if exp > prev_exp:
            _AT_CLOSED_HELP_CHESTS[t_key] = exp


def is_alliance_treasure_help_closed(aid: Any, own_uid: Any, index: Any) -> bool:
    """Checks whether (aid, own_uid, index) is closed or currently being helped in-flight."""
    aid_i = _safe_pos_int(aid)
    uid_i = _safe_pos_int(own_uid)
    idx_i = _safe_pos_int(index)
    if aid_i <= 0 or uid_i <= 0 or idx_i <= 0:
        return False
    now_m = time.monotonic()
    t_key = (aid_i, uid_i, idx_i)
    with _AT_CLOSED_LOCK:
        exp = _AT_CLOSED_HELP_CHESTS.get(t_key)
        if exp is not None:
            if exp > now_m:
                return True
            _AT_CLOSED_HELP_CHESTS.pop(t_key, None)
        return t_key in _AT_INFLIGHT_HELP_TARGETS


def try_acquire_alliance_treasure_help(aid: Any, own_uid: Any, index: Any) -> bool:
    """Atomically claims an in-flight help lock for (aid, own_uid, index) if not already closed."""
    aid_i = _safe_pos_int(aid)
    uid_i = _safe_pos_int(own_uid)
    idx_i = _safe_pos_int(index)
    if aid_i <= 0 or uid_i <= 0 or idx_i <= 0:
        return False
    now_m = time.monotonic()
    t_key = (aid_i, uid_i, idx_i)
    with _AT_CLOSED_LOCK:
        if len(_AT_CLOSED_HELP_CHESTS) > 512:
            expired = [k for k, v in _AT_CLOSED_HELP_CHESTS.items() if v <= now_m]
            for ek in expired:
                _AT_CLOSED_HELP_CHESTS.pop(ek, None)
        exp = _AT_CLOSED_HELP_CHESTS.get(t_key)
        if exp is not None and exp > now_m:
            return False
        if t_key in _AT_INFLIGHT_HELP_TARGETS:
            return False
        _AT_INFLIGHT_HELP_TARGETS.add(t_key)
        return True


def release_alliance_treasure_help(
    aid: Any,
    own_uid: Any,
    index: Any,
    mark_closed: bool = False,
    endtime: Any = 0,
    now_ts: Any = 0,
    min_ttl: float = AT_DEFAULT_CLOSED_TTL_SEC,
) -> None:
    """Releases the in-flight help lock and optionally marks (aid, own_uid, index) closed."""
    aid_i = _safe_pos_int(aid)
    uid_i = _safe_pos_int(own_uid)
    idx_i = _safe_pos_int(index)
    t_key = (aid_i, uid_i, idx_i)
    with _AT_CLOSED_LOCK:
        _AT_INFLIGHT_HELP_TARGETS.discard(t_key)
    if mark_closed:
        mark_alliance_treasure_help_closed(aid_i, uid_i, idx_i, endtime=endtime, now_ts=now_ts, min_ttl=min_ttl)


class LiveMemoryEngine:
    """
    Central in-memory state engine for the Empire game bot.

    Maintains `init_data`, enforces ingress whitelisting, routes push
    notifications, tracks local march queues, and provides thread-safe access.
    """

    def __init__(self, init_data: Optional[Dict[str, Any]] = None, owner_uid: Any = None):
        self.init_data: Dict[str, Any] = init_data if init_data is not None else {}
        self.local_queues_map: Dict[str, Any] = {}
        self.local_queues_synced: bool = False
        self.owner_uid: str = str(owner_uid).strip() if owner_uid not in (None, "", 0, "0") else ""
        self._thread_lock = threading.RLock()
        self._async_lock: Optional[asyncio.Lock] = None
        self.last_ingest_report: Optional[Dict[str, Any]] = None
        self._server_time_anchor: Optional[Tuple[float, float]] = None
        raw_tc = self.init_data.get("timeCtrl") if isinstance(self.init_data, dict) else None
        if raw_tc is not None:
            self._record_server_time(raw_tc)
        self._at_can_help_synced_mono: Optional[float] = None
        if isinstance(self.init_data, dict):
            raw_atc = self.init_data.get("allianceTreasureCtrl")
            if isinstance(raw_atc, dict):
                eff_atc = (
                    raw_atc.get("data")
                    if ("otherInfo" not in raw_atc and isinstance(raw_atc.get("data"), dict))
                    else raw_atc
                )
                if isinstance(eff_atc, dict):
                    if "canHelpList" in eff_atc and eff_atc.get("canHelpList") is not None:
                        self._at_can_help_synced_mono = time.monotonic()
                    self._sync_closed_treasure_helps_from_atc(eff_atc)

    def get_server_time(self) -> float:
        """Returns authoritative server Unix timestamp matching Lua timeCtrl:getServerTime()."""
        return self.get_server_now()

    def get_dynamic_bag_count(self, bag_type: Union[int, str]) -> Optional[int]:
        """
        Returns live item count for boeBagCtrl[str(bag_type)] (e.g. 105=HERO_JUN_QI, 100=RUNE).
        Returns None if boeBagCtrl has not been loaded into init_data yet.
        """
        with self._thread_lock:
            boe_bag = self.init_data.get("boeBagCtrl")
            if not isinstance(boe_bag, dict):
                return None
            bag_key = str(bag_type).strip()
            entries = boe_bag.get(bag_key)
            if entries is None and bag_key.isdigit():
                entries = boe_bag.get(int(bag_key))
            if isinstance(entries, list):
                return sum(1 for item in entries if isinstance(item, dict))
            if isinstance(entries, dict):
                return sum(1 for item in entries.values() if isinstance(item, dict))
            return 0

    def _resolve_owner_uid(self) -> str:
        if self.owner_uid:
            return self.owner_uid
        for ctrl_name in ("lordInfoCtrl", "loginDataInitCtrl"):
            ctrl = self.init_data.get(ctrl_name)
            if isinstance(ctrl, dict):
                base = ctrl.get("base")
                if isinstance(base, dict) and base.get("uid") not in (None, "", 0, "0"):
                    self.owner_uid = str(base["uid"]).strip()
                    return self.owner_uid
        return ""

    def get_local_queues_breakdown(self) -> Tuple[List[Any], List[Any]]:
        """Returns (own_queues, other_players_queues) from local_queues_map under lock."""
        with self._thread_lock:
            my_uid = self._resolve_owner_uid()
            own: List[Any] = []
            other: List[Any] = []
            for q in self.local_queues_map.values():
                if is_own_march_queue(q, my_uid):
                    own.append(q)
                else:
                    other.append(q)
            return own, other

    def get_own_local_queues(self) -> List[Any]:
        """Returns shallow list copy of active marches belonging strictly to this castle."""
        return self.get_local_queues_breakdown()[0]

    @property
    def async_lock(self) -> asyncio.Lock:
        """Lazily initialize asyncio.Lock inside running event loop."""
        if self._async_lock is None:
            self._async_lock = asyncio.Lock()
        return self._async_lock

    # ──────────────────────────────────────────────────────────────────────────
    # Whitelist & Ingress Filtering
    # ──────────────────────────────────────────────────────────────────────────

    def filter_whitelisted(self, packet_data: Any) -> Dict[str, Any]:
        """
        Filters any controller dictionary to retain ONLY keys present in ALLOWED_CONTROLLERS.
        Strips all high-frequency chat, red points, and unused activity garbage.
        """
        if not isinstance(packet_data, dict):
            return {}
        return {k: v for k, v in packet_data.items() if k in ALLOWED_CONTROLLERS}

    def extract_controllers(self, packet: Any) -> Dict[str, Any]:
        """
        Inspects an incoming network packet or data envelope, discovers controller
        payloads (in retdata, data, or packet root), and returns a whitelisted dict.
        """
        if not isinstance(packet, dict):
            return {}

        candidates: List[Dict[str, Any]] = []

        data = packet.get("data")
        if isinstance(data, dict):
            if "retdata" in data and isinstance(data["retdata"], dict):
                candidates.append(data["retdata"])
            if "retData" in data and isinstance(data["retData"], dict):
                candidates.append(data["retData"])
            candidates.append(data)

        retdata = packet.get("retdata")
        if isinstance(retdata, dict):
            candidates.append(retdata)
        ret_data_camel = packet.get("retData")
        if isinstance(ret_data_camel, dict):
            candidates.append(ret_data_camel)

        candidates.append(packet)

        for candidate in candidates:
            filtered = self.filter_whitelisted(candidate)
            if filtered:
                return filtered

        return {}

    def _sync_local_queues_from_list(self, queues: List[Any]) -> None:
        """Synchronizes local_queues_map from a controller-extracted queue list."""
        new_map: Dict[str, Any] = {}
        for m in queues:
            if not isinstance(m, dict):
                continue
            raw_id = m.get("id") if m.get("id") not in (None, "") else m.get("queueId")
            if raw_id:
                new_map[str(raw_id)] = copy.deepcopy(m)
        if new_map or len(queues) == 0:
            self.local_queues_map.clear()
            self.local_queues_map.update(new_map)
        self.local_queues_synced = True
        self.init_data["local_queues"] = self.get_own_local_queues()

    @staticmethod
    def _extract_notification_envelope(packet: Dict[str, Any]) -> Tuple[Any, Any, bool]:
        """Extracts (notify_id, notify_data, is_1009_cmd) from a server packet."""
        is_1009 = str(packet.get("cmd", "")) == "1009"
        if "notifyID" in packet:
            return packet.get("notifyID"), packet.get("notifyData"), is_1009
        data = packet.get("data")
        if isinstance(data, dict) and "notifyID" in data:
            return data.get("notifyID"), data.get("notifyData"), is_1009
        if is_1009 and isinstance(data, dict):
            return data.get("notifyID"), data.get("notifyData"), True
        return None, None, is_1009

    # Mapping of normalized notifyID values -> (handler_method_name, base_targets, requires_data)
    _NOTIFY_ROUTE_TABLE: Dict[str, Tuple[str, Tuple[str, ...], bool]] = {
        "9": ("_handle_notify_city", ("cityCtrl",), True),
        "CITY": ("_handle_notify_city", ("cityCtrl",), True),
        "NOTIFY_CITY": ("_handle_notify_city", ("cityCtrl",), True),
        "NOTIFY_CITY_UPDATE": ("_handle_notify_city", ("cityCtrl",), True),
        "14": ("_handle_notify_queue", ("queueCtrl",), True),
        "QUEUE": ("_handle_notify_queue", ("queueCtrl",), True),
        "NOTIFY_QUEUE": ("_handle_notify_queue", ("queueCtrl",), True),
        "NOTIFY_QUEUE_UPDATE": ("_handle_notify_queue", ("queueCtrl",), True),
        "1051": ("_handle_notify_queue", ("queueCtrl",), True),
        "PLAYER_QUEUE_CHANGE": ("_handle_notify_queue", ("queueCtrl",), True),
        "NOTIFY_PLAYER_QUEUE_CHANGE": ("_handle_notify_queue", ("queueCtrl",), True),
        "1": ("_handle_notify_backpack", ("backpackCtrl",), True),
        "BACKPACK": ("_handle_notify_backpack", ("backpackCtrl",), True),
        "NOTIFY_BACKPACK": ("_handle_notify_backpack", ("backpackCtrl",), True),
        "NOTIFY_BACKPACK_UPDATE": ("_handle_notify_backpack", ("backpackCtrl",), True),
        "15": ("_handle_notify_army", ("armyCtrl",), True),
        "ARMY": ("_handle_notify_army", ("armyCtrl",), True),
        "NOTIFY_ARMY": ("_handle_notify_army", ("armyCtrl",), True),
        "NOTIFY_ARMY_UPDATE": ("_handle_notify_army", ("armyCtrl",), True),
        "104": ("_handle_notify_hero", ("heroCtrl",), True),
        "HERO": ("_handle_notify_hero", ("heroCtrl",), True),
        "NOTIFY_HERO": ("_handle_notify_hero", ("heroCtrl",), True),
        "8": ("_handle_notify_lord", ("lordInfoCtrl",), True),
        "LORD": ("_handle_notify_lord", ("lordInfoCtrl",), True),
        "NOTIFY_LORD": ("_handle_notify_lord", ("lordInfoCtrl",), True),
        "NOTIFY_LORD_UPDATE": ("_handle_notify_lord", ("lordInfoCtrl",), True),
        "7": ("_handle_notify_buff", ("buffCtrl",), True),
        "BUFF": ("_handle_notify_buff", ("buffCtrl",), True),
        "NOTIFY_BUFF": ("_handle_notify_buff", ("buffCtrl",), True),
        "NOTIFY_BUFF_UPDATE": ("_handle_notify_buff", ("buffCtrl",), True),
        "202": ("_handle_notify_local_queue", ("local_queues",), True),
        "LOCAL_QUEUE_SYNC": ("_handle_notify_local_queue", ("local_queues",), True),
        "NOTIFY_LOCAL_QUEUE_SYNC": ("_handle_notify_local_queue", ("local_queues",), True),
        "16": ("_handle_notify_time_reward", ("timeRewardCtrl",), False),
        "20": ("_handle_notify_time_reward", ("timeRewardCtrl",), False),
        "TIME_REWARD": ("_handle_notify_time_reward", ("timeRewardCtrl",), False),
        "NOTIFY_TIME_REWARD": ("_handle_notify_time_reward", ("timeRewardCtrl",), False),
        "NOTIFY_RESET_TIME_REWARD": ("_handle_notify_time_reward", ("timeRewardCtrl",), False),
        "19": ("_handle_notify_server_time", ("timeCtrl",), False),
        "TIME": ("_handle_notify_server_time", ("timeCtrl",), False),
        "NOTIFY_SERVER_TIME": ("_handle_notify_server_time", ("timeCtrl",), False),
        "96": ("_handle_notify_alliance_treasure", ("allianceTreasureCtrl",), True),
        "ALLIANCE_TREASURE": ("_handle_notify_alliance_treasure", ("allianceTreasureCtrl",), True),
        "NOTIFY_ALLIANCE_TREASURE": ("_handle_notify_alliance_treasure", ("allianceTreasureCtrl",), True),
        "1070": ("_handle_notify_meritorious", ("meritoriousTaskCtrl",), True),
        "MERITORIOUS_TASK": ("_handle_notify_meritorious", ("meritoriousTaskCtrl",), True),
        "NOTIFY_MERITORIOUS_TASK": ("_handle_notify_meritorious", ("meritoriousTaskCtrl",), True),
        "1000209": ("_handle_notify_hero_voyage", ("heroVoyageAgCtrl",), True),
        "HERO_VOYAGE": ("_handle_notify_hero_voyage", ("heroVoyageAgCtrl",), True),
        "NOTIFY_HERO_VOYAGE": ("_handle_notify_hero_voyage", ("heroVoyageAgCtrl",), True),
        "1028": ("_handle_notify_rune", ("runeForgeAgCtrl",), True),
        "RUNE": ("_handle_notify_rune", ("runeForgeAgCtrl",), True),
        "NOTIFY_RUNE": ("_handle_notify_rune", ("runeForgeAgCtrl",), True),
        "1029": ("_handle_notify_boe_dynamic_bag", ("boeBagCtrl",), True),
        "BOE_DYNAMIC_BAG": ("_handle_notify_boe_dynamic_bag", ("boeBagCtrl",), True),
        "NOTIFY_BOE_DYNAMIC_BAG": ("_handle_notify_boe_dynamic_bag", ("boeBagCtrl",), True),
        "1025": ("_handle_notify_universal_task", ("meritoriousTaskCtrl",), True),
        "UNIVERSAL_TASK": ("_handle_notify_universal_task", ("meritoriousTaskCtrl",), True),
        "NOTIFY_UNIVERSAL_TASK": ("_handle_notify_universal_task", ("meritoriousTaskCtrl",), True),
        "23": ("_handle_notify_shop", ("storesCtrl",), True),
        "SHOP": ("_handle_notify_shop", ("storesCtrl",), True),
        "NOTIFY_SHOP": ("_handle_notify_shop", ("storesCtrl",), True),
        "103": ("_handle_notify_god_beast", ("godBeastCtrl",), True),
        "GOD_BEAST": ("_handle_notify_god_beast", ("godBeastCtrl",), True),
        "NOTIFY_GOD_BEAST": ("_handle_notify_god_beast", ("godBeastCtrl",), True),
        "1032": ("_handle_notify_lord_skill", ("lordSkillCtrl",), True),
        "LORD_SKILL": ("_handle_notify_lord_skill", ("lordSkillCtrl",), True),
        "NOTIFY_LORD_SKILL": ("_handle_notify_lord_skill", ("lordSkillCtrl",), True),
        "1023": ("_handle_notify_lord_skill_upgrade", ("lordSkillCtrl",), True),
        "LORD_SKILL_UPGRADE": ("_handle_notify_lord_skill_upgrade", ("lordSkillCtrl",), True),
        "NOTIFY_LORD_SKILL_UPGRADE": ("_handle_notify_lord_skill_upgrade", ("lordSkillCtrl",), True),
        "95": ("_handle_notify_vip", ("vipCtrl",), True),
        "VIP": ("_handle_notify_vip", ("vipCtrl",), True),
        "NOTIFY_VIP": ("_handle_notify_vip", ("vipCtrl",), True),
        "3": ("_handle_notify_alliance", ("allianceCtrl",), True),
        "ALLIANCE": ("_handle_notify_alliance", ("allianceCtrl",), True),
        "NOTIFY_ALLIANCE": ("_handle_notify_alliance", ("allianceCtrl",), True),
        "NOTIFY_ALLIANCE_UPDATE": ("_handle_notify_alliance", ("allianceCtrl",), True),
        "1111": ("_handle_notify_new_escort", ("newEscortAgCtrl",), True),
        "NEW_ESCORT": ("_handle_notify_new_escort", ("newEscortAgCtrl",), True),
        "NOTIFY_NEW_ESCORT": ("_handle_notify_new_escort", ("newEscortAgCtrl",), True),
        "1038": ("_handle_notify_king_group_aty", ("newEscortAgCtrl",), True),
        "KING_GROUP_ATY": ("_handle_notify_king_group_aty", ("newEscortAgCtrl",), True),
        "NOTIFY_KING_GROUP_ATY": ("_handle_notify_king_group_aty", ("newEscortAgCtrl",), True),
        "13": ("_handle_notify_trevi_fountain", ("treviFountainCtrl",), True),
        "TREVIFOUNTAIN": ("_handle_notify_trevi_fountain", ("treviFountainCtrl",), True),
        "NOTIFY_TREVIFOUNTAIN": ("_handle_notify_trevi_fountain", ("treviFountainCtrl",), True),
        "NOTIFY_TREVIFOUNTAIN_UPDATE": ("_handle_notify_trevi_fountain", ("treviFountainCtrl",), True),
    }

    def ingest_packet_with_report(self, packet: Any, req_data: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """
        Ingests an incoming server packet and returns (init_data, report) where `report`
        describes notification arrival, merge outcome (merged/unhandled/failed/skipped),
        affected init_data controllers, and current live march queue snapshot.
        """
        if not isinstance(packet, dict):
            own_q, other_q = self.get_local_queues_breakdown()
            report = {
                "cmd": "",
                "subcmd": "",
                "is_notification": False,
                "notify_id": None,
                "notify_status": None,
                "notify_detail": None,
                "controller_status": None,
                "merged_controllers": [],
                "updated_keys": [],
                "updated_state": {},
                "local_queues_snapshot": copy.deepcopy(own_q),
                "local_queues_count": len(own_q),
                "all_local_queues_count": len(self.local_queues_map),
                "other_queues_count": len(other_q),
                "local_queues_synced": self.local_queues_synced,
                "overall_status": "ignored",
                "error": None,
                "should_log": False,
            }
            return self.init_data, report

        with self._thread_lock:
            cmd = str(packet.get("cmd", ""))
            subcmd = str(packet.get("subcmd", ""))
            pkt_time = packet.get("time")
            has_pkt_time = (
                isinstance(pkt_time, (int, float))
                and not isinstance(pkt_time, bool)
                and self._record_server_time(pkt_time) is not None
            )
            notify_id, notify_data, is_1009 = self._extract_notification_envelope(packet)
            is_notification = bool(notify_id is not None or is_1009)

            notify_status: Optional[str] = None
            notify_detail: Any = None
            notify_targets: List[str] = []
            notify_summary: str = ""
            errors: List[str] = []

            # 1. Check and dispatch push notification payload
            if notify_id is not None:
                str_id = str(notify_id).strip().upper()
                spec = self._NOTIFY_ROUTE_TABLE.get(str_id)
                if spec is None:
                    notify_status = "unhandled_notify"
                    notify_detail = f"لا يوجد معالج للإشعار notifyID={notify_id}"
                elif notify_data is None and spec[2]:
                    notify_status = "empty_notify_data"
                    notify_targets = list(spec[1])
                    notify_detail = f"الإشعار notifyID={notify_id} وصل بدون notifyData"
                else:
                    n_res = self._dispatch_notify(notify_id, notify_data)
                    notify_status = n_res["status"]
                    notify_detail = n_res.get("detail")
                    notify_targets = n_res.get("targets", [])
                    notify_summary = n_res.get("summary", "") or ""
                    if n_res.get("error"):
                        errors.append(n_res["error"])
            elif is_1009:
                notify_status = "missing_notify_id"
                notify_detail = "وصلت حزمة cmd=1009 بدون حقل notifyID"

            # 2. Extract and merge whitelisted controller state
            controller_status: Optional[str] = None
            merged_controllers: List[str] = []
            try:
                controllers = self.extract_controllers(packet)
                if controllers:
                    merged_controllers = list(controllers.keys())
                    smart_deep_merge(self.init_data, controllers, in_place=True)
                    if "timeCtrl" in controllers:
                        if has_pkt_time:
                            self._record_server_time(pkt_time)
                        else:
                            self._record_server_time(self.init_data.get("timeCtrl"))
                    if "local_queues" in controllers and isinstance(self.init_data.get("local_queues"), list):
                        self._sync_local_queues_from_list(self.init_data["local_queues"])
                    elif (
                        ("lordInfoCtrl" in controllers or "loginDataInitCtrl" in controllers)
                        and "local_queues" in self.init_data
                    ):
                        self.init_data["local_queues"] = self.get_own_local_queues()
                    if "allianceTreasureCtrl" in controllers:
                        inc_atc = controllers.get("allianceTreasureCtrl")
                        if isinstance(inc_atc, dict):
                            inc_eff = (
                                inc_atc.get("data")
                                if ("canHelpList" not in inc_atc and isinstance(inc_atc.get("data"), dict))
                                else inc_atc
                            )
                            if (
                                isinstance(inc_eff, dict)
                                and "canHelpList" in inc_eff
                                and inc_eff.get("canHelpList") is not None
                            ):
                                self._at_can_help_synced_mono = time.monotonic()
                        live_atc = self.init_data.get("allianceTreasureCtrl")
                        if isinstance(live_atc, dict):
                            eff_live_atc = (
                                live_atc.get("data")
                                if ("otherInfo" not in live_atc and isinstance(live_atc.get("data"), dict))
                                else live_atc
                            )
                            if isinstance(eff_live_atc, dict):
                                self._sync_closed_treasure_helps_from_atc(eff_live_atc)
                    controller_status = "merged"

                # 2.1 Sync storesCtrl (Smuggler Store) from CMD 1024 responses (1024/1, 1024/2, 1024/3)
                if cmd == "1024" and str(packet.get("err", "0")) == "0":
                    p_data = packet.get("data")
                    if isinstance(p_data, dict) and self._sync_stores_from_response(subcmd, p_data):
                        if "storesCtrl" not in merged_controllers:
                            merged_controllers.append("storesCtrl")
                        controller_status = "merged"

                # 2.2 Sync lordSkillCtrl from CMD 1002 skill/talent responses (1002/20..24)
                if cmd == "1002" and str(packet.get("err", "0")) == "0":
                    p_data = packet.get("data")
                    if isinstance(p_data, dict) and self._sync_lord_skill_from_response(subcmd, p_data):
                        if "lordSkillCtrl" not in merged_controllers:
                            merged_controllers.append("lordSkillCtrl")
                        controller_status = "merged"

                # 2.3 Sync armyCtrl & queueCtrl (Hospital 1202 + Training/Traps 1203..1208, 1252) from CMD 1005 responses
                # Matches Lua armyCtrl (1005/1 init, 1005/2 trainArmyRsp, 1005/3 fireArmyRsp, 1005/4 cureWoundedArmyRsp, 1005/5 getTrainArmyRsp)
                if cmd == "1005" and str(packet.get("err", "-1")) == "0":
                    p_data = packet.get("data")
                    if subcmd == "4":
                        if isinstance(p_data, dict) and self._sync_hospital_queue_from_response(p_data, req_data=req_data):
                            for sc in ("queueCtrl", "armyCtrl"):
                                if sc not in merged_controllers:
                                    merged_controllers.append(sc)
                            controller_status = "merged"
                    elif subcmd in ("1", "2", "3", "5"):
                        synced_army_ctrls = self._sync_army_from_response(subcmd, packet, req_data=req_data)
                        for sc in synced_army_ctrls:
                            if sc not in merged_controllers:
                                merged_controllers.append(sc)
                            controller_status = "merged"

                # 2.4 Sync allianceTreasureCtrl from CMD 2015 responses (2015/1..7)
                # Matches Lua allianceTreasureCtrl_dec.lua:121-265 (reads ret.rspdata / ret.data)
                if cmd == "2015":
                    if self._sync_alliance_treasure_from_response(subcmd, packet, req_data=req_data):
                        if "allianceTreasureCtrl" not in merged_controllers:
                            merged_controllers.append("allianceTreasureCtrl")
                        controller_status = "merged"

                # 2.5 Sync allianceCtrl from CMD 1010 responses (1010/1, 39, 48, 50, 75, 81)
                if cmd == "1010" and str(packet.get("err", "-1")) == "0":
                    if self._sync_alliance_from_response(subcmd, packet):
                        if "allianceCtrl" not in merged_controllers:
                            merged_controllers.append("allianceCtrl")
                        controller_status = "merged"

                # 2.6 Sync savingsBankAgCtrl from CMD 6023 responses (6023/1 deposit, 6023/2 withdraw)
                # Matches Lua savingBankCtrl.lua:76-79 (slip = rsp.data.slip) & 102-106 (slip = nil)
                if cmd == "6023" and str(packet.get("err", "-1")) == "0":
                    if self._sync_savings_bank_from_response(subcmd, packet):
                        if "savingsBankAgCtrl" not in merged_controllers:
                            merged_controllers.append("savingsBankAgCtrl")
                        controller_status = "merged"

                # 2.7 Sync newEscortAgCtrl from CMD 3139 responses (3139/1, 4, 5, 6, 7, 14)
                if cmd == "3139":
                    if self._sync_new_escort_from_response(subcmd, packet):
                        if "newEscortAgCtrl" not in merged_controllers:
                            merged_controllers.append("newEscortAgCtrl")
                        controller_status = "merged"

                # 2.8 Sync treviFountainCtrl from CMD 1018 responses (1018/1 init, 1018/2 wish)
                if cmd == "1018" and str(packet.get("err", "-1")) == "0":
                    p_data = packet.get("data")
                    if isinstance(p_data, dict) and self._sync_trevi_fountain_from_response(subcmd, p_data):
                        if "treviFountainCtrl" not in merged_controllers:
                            merged_controllers.append("treviFountainCtrl")
                        controller_status = "merged"

                # 2.9 Sync technologyCtrl & queueCtrl (1212/1250) from CMD 1017 responses (1017/1..4)
                if cmd == "1017" and str(packet.get("err", "-1")) == "0":
                    synced_tech_ctrls = self._sync_technology_from_response(subcmd, packet)
                    for sc in synced_tech_ctrls:
                        if sc not in merged_controllers:
                            merged_controllers.append(sc)
                        controller_status = "merged"

                # 2.10 Sync cityCtrl.blist[].curres = 0 after CMD 1001/8 (REQ_COLLECT_RES)
                # Official cityCtrl.lua:936-943 resets bcell.info.curres client-side (server does not send NOTIFY_CITY for zeroing).
                if cmd == "1001" and subcmd == "8" and str(packet.get("err", "-1")) == "0":
                    if self._sync_city_collect_res_from_response(packet, req_data=req_data):
                        if "cityCtrl" not in merged_controllers:
                            merged_controllers.append("cityCtrl")
                        controller_status = "merged"

                # 2.11 Sync runeForgeAgCtrl from CMD 2065/2 (SUBCMD_RUNE_FORGE) matching forgingCtrl.lua:99-112
                if cmd == "2065" and subcmd == "2" and str(packet.get("err", "-1")) == "0":
                    p_data = packet.get("data")
                    if isinstance(p_data, dict) and self._sync_rune_forge_from_response(p_data):
                        if "runeForgeAgCtrl" not in merged_controllers:
                            merged_controllers.append("runeForgeAgCtrl")
                        controller_status = "merged"
            except Exception as exc:
                controller_status = "failed"
                errors.append(f"controller_merge: {type(exc).__name__}: {exc}")

            # 3. Collect updated keys and resulting init_data state slice
            updated_keys: List[str] = []
            for k in list(notify_targets) + merged_controllers:
                if k not in updated_keys and k in self.init_data:
                    updated_keys.append(k)
            updated_state = {k: copy.deepcopy(self.init_data.get(k)) for k in updated_keys}

            if errors:
                overall_status = "failed"
            elif notify_status == "merged" or controller_status == "merged":
                overall_status = "merged"
            elif notify_status in ("unhandled_notify", "missing_notify_id", "empty_notify_data", "skipped_empty"):
                overall_status = notify_status
            else:
                overall_status = "ignored"

            is_march_sync_cmd = (cmd == "1007" and subcmd in ("1000", "16"))
            should_log = bool(is_notification or merged_controllers or errors or is_march_sync_cmd)

            own_q, other_q = self.get_local_queues_breakdown()
            queues_snapshot = copy.deepcopy(own_q)
            report = {
                "cmd": cmd,
                "subcmd": subcmd,
                "is_notification": is_notification,
                "notify_id": str(notify_id) if notify_id is not None else None,
                "notify_status": notify_status,
                "notify_detail": notify_detail,
                "notify_controllers": list(notify_targets),
                "new_value_summary": notify_summary,
                "controller_status": controller_status,
                "merged_controllers": merged_controllers,
                "updated_keys": updated_keys,
                "updated_state": updated_state,
                "local_queues_snapshot": queues_snapshot,
                "local_queues_count": len(own_q),
                "all_local_queues_count": len(self.local_queues_map),
                "other_queues_count": len(other_q),
                "local_queues_synced": self.local_queues_synced,
                "overall_status": overall_status,
                "error": " | ".join(errors) if errors else None,
                "should_log": should_log,
            }
            self.last_ingest_report = report

        return self.init_data, report

    def ingest_packet(self, packet: Any, req_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Ingests an incoming server packet:
          1. Detects push notification payloads (notifyID/notifyData) and routes them.
          2. Extracts controller state updates, filters by whitelist, and applies smart_deep_merge.
        Returns the updated init_data mapping.
        """
        return self.ingest_packet_with_report(packet, req_data=req_data)[0]

    # ──────────────────────────────────────────────────────────────────────────
    # Notification Handlers (Lua Model Synchronization)
    # ──────────────────────────────────────────────────────────────────────────

    def _infer_notify_targets(self, str_id: str, base_targets: Tuple[str, ...], notify_data: Any) -> List[str]:
        """Determines which top-level init_data controllers were touched by this notification."""
        targets = list(base_targets)
        items = notify_data if isinstance(notify_data, list) else ([notify_data] if isinstance(notify_data, dict) else [])
        if str_id in ("9", "CITY", "NOTIFY_CITY", "NOTIFY_CITY_UPDATE"):
            if any(isinstance(x, dict) and "openChargeQueue" in x for x in items):
                targets.append("queueCtrl")
        elif str_id in ("14", "QUEUE", "NOTIFY_QUEUE", "NOTIFY_QUEUE_UPDATE",
                        "1051", "PLAYER_QUEUE_CHANGE", "NOTIFY_PLAYER_QUEUE_CHANGE"):
            for item in items:
                if not isinstance(item, dict):
                    continue
                ev = item.get("dispatchQueueEvent") if isinstance(item.get("dispatchQueueEvent"), dict) else item
                qt = str(ev.get("queuetype") or ev.get("qtype") or item.get("queuetype") or item.get("qtype") or "")
                if qt in ("1200", "1201") or ev.get("bid") is not None or ev.get("index") is not None or item.get("bid") is not None:
                    targets.append("cityCtrl")
                    break
        return targets

    _RES_SHORT_NAMES: Dict[str, str] = {
        "1002": "قمح",
        "1003": "خشب",
        "1004": "حديد",
        "1005": "ألماس",
        "1006": "ذهب",
    }

    @staticmethod
    def _fmt_num(val: Any) -> str:
        try:
            f = float(val)
            return f"{int(f):,}" if f.is_integer() else f"{f:.1f}"
        except Exception:
            return str(val)

    def _summarize_notify_value(
        self, handler_name: str, notify_data: Any, detail: Any
    ) -> str:
        """Builds a short, human-readable summary of the updated live-memory value."""
        try:
            items = (
                notify_data
                if isinstance(notify_data, list)
                else ([notify_data] if isinstance(notify_data, dict) else [])
            )
            parts: List[str] = []

            if handler_name == "_handle_notify_local_queue" and isinstance(detail, dict):
                ops = detail.get("ops") or []
                q_cnt = detail.get("queues_count", 0)
                if ops:
                    shown = ", ".join(str(x) for x in ops[:3])
                    extra = f" (+{len(ops) - 3})" if len(ops) > 3 else ""
                    return f"{shown}{extra} | مسيراتي={q_cnt}"
                return f"مسيراتي={q_cnt}"

            if handler_name == "_handle_notify_city":
                city_ctrl = self.init_data.get("cityCtrl", {}) or {}
                reslist = city_ctrl.get("reslist", {}) or {}
                for d in items:
                    if not isinstance(d, dict):
                        continue
                    for rkey in ("res", "reslist"):
                        rmap = d.get(rkey)
                        if isinstance(rmap, dict):
                            for rid in list(rmap.keys())[:4]:
                                k = str(rid)
                                label = self._RES_SHORT_NAMES.get(k, k)
                                parts.append(f"{label}={self._fmt_num(reslist.get(k, rmap[rid]))}")
                    if isinstance(d.get("saferes"), dict):
                        smap = city_ctrl.get("saferes", {}) or {}
                        for rid in list(d["saferes"].keys())[:3]:
                            k = str(rid)
                            parts.append(f"آمن_{self._RES_SHORT_NAMES.get(k, k)}={self._fmt_num(smap.get(k, 0))}")
                    if isinstance(d.get("updateUnCollectRes"), dict):
                        u_map = d["updateUnCollectRes"]
                        blist = city_ctrl.get("blist", []) or []
                        for idx_k in list(u_map.keys())[:3]:
                            cur_v = None
                            for b in blist:
                                if isinstance(b, dict) and str(_extract_field_value(b, "index") or "") == str(idx_k):
                                    binfo = b.get("binfo") if isinstance(b.get("binfo"), dict) else b
                                    cur_v = binfo.get("curres")
                                    break
                            parts.append(f"مبنى#{idx_k}={self._fmt_num(cur_v if cur_v is not None else u_map[idx_k])}")
                        if len(u_map) > 3:
                            parts.append(f"(+{len(u_map) - 3})")
                    if isinstance(d.get("openChargeQueue"), dict):
                        parts.append("طابور_ثاني=مفتوح")

            elif handler_name == "_handle_notify_queue":
                queue_ctrl = self.init_data.get("queueCtrl", {}) or {}
                for it in items[:3]:
                    if not isinstance(it, dict):
                        continue
                    ev = it.get("dispatchQueueEvent") if isinstance(it.get("dispatchQueueEvent"), dict) else it
                    qt = str(ev.get("queuetype") or ev.get("qtype") or it.get("queuetype") or it.get("qtype") or "?")
                    nt = str(ev.get("notifyType") or it.get("notifyType") or "")
                    bid = ev.get("bid") or it.get("bid")
                    if nt.lower() in ("finish", "del", "remove", "cancel") or str(ev.get("optype", "")) == "11":
                        tag = "ملغى" if nt.lower() == "cancel" or str(ev.get("optype", "")) == "11" else "مكتمل"
                        parts.append(f"طابور {qt} ({tag}{f' مبنى#{bid}' if bid else ''})")
                    else:
                        q_obj = queue_ctrl.get(qt, ev) if isinstance(queue_ctrl, dict) else ev
                        tot = q_obj.get("totaltime") if isinstance(q_obj, dict) else None
                        parts.append(f"طابور {qt} (نشط{f' {tot}ث' if tot else ''})")

            elif handler_name == "_handle_notify_backpack":
                bp = self.init_data.get("backpackCtrl", {})
                blk = items[0] if items else {}
                if isinstance(blk, dict):
                    for mode in ("add", "use"):
                        mmap = blk.get(mode)
                        if isinstance(mmap, dict):
                            for item_id in list(mmap.keys())[:4]:
                                k = str(item_id)
                                new_cnt = None
                                if isinstance(bp, dict):
                                    entry = bp.get(k)
                                    new_cnt = entry.get("count") if isinstance(entry, dict) else entry
                                elif isinstance(bp, list):
                                    for entry in bp:
                                        if isinstance(entry, dict) and str(entry.get("id")) == k:
                                            new_cnt = entry.get("count")
                                            break
                                parts.append(f"#{k}={new_cnt if new_cnt is not None else mmap[item_id]}")

            elif handler_name == "_handle_notify_army":
                army_ctrl = self.init_data.get("armyCtrl", {}) or {}
                for it in items[:2]:
                    if not isinstance(it, dict):
                        continue
                    src = it.get("armyInfo") if isinstance(it.get("armyInfo"), dict) else it
                    for sec in ("freeArmy", "totalArmy", "woundedArmy", "trainArmy"):
                        if isinstance(src.get(sec), dict):
                            cur_sec = army_ctrl.get(sec, src[sec])
                            sample = [f"{k}:{self._fmt_num(cur_sec.get(k, v))}" for k, v in list(src[sec].items())[:3]]
                            parts.append(f"{sec}({','.join(sample)})")

            elif handler_name == "_handle_notify_hero":
                h_ctrl = self.init_data.get("heroCtrl")
                h_list = h_ctrl if isinstance(h_ctrl, list) else (h_ctrl.get("heroes", []) if isinstance(h_ctrl, dict) else [])
                h_by_id = {str(h.get("id") or h.get("heroId") or h.get("cId")): h for h in h_list if isinstance(h, dict)}
                seen: List[str] = []
                for it in items:
                    raw = it.get("data") if isinstance(it, dict) and isinstance(it.get("data"), list) else [it]
                    for entry in raw:
                        sub_entries = entry if isinstance(entry, list) else [entry]
                        for h in sub_entries:
                            if not isinstance(h, dict):
                                continue
                            hid = str(h.get("id") or h.get("heroId") or h.get("cId") or "")
                            if hid and hid not in seen:
                                seen.append(hid)
                for hid in seen[:3]:
                    cur = h_by_id.get(hid, {})
                    lv = cur.get("lv", "?")
                    st = (cur.get("status") or {}).get("state", "?") if isinstance(cur.get("status"), dict) else "?"
                    parts.append(f"بطل#{hid}(lv={lv},st={st})")

            elif handler_name == "_handle_notify_god_beast":
                gb_person = (self.init_data.get("godBeastCtrl") or {}).get("godbeastperson", {})
                gb_data = (self.init_data.get("godBeastCtrl") or {}).get("godbeastdata", {})
                if isinstance(gb_person, dict) and "attackNum" in gb_person:
                    parts.append(f"attackNum={gb_person.get('attackNum')}")
                if isinstance(gb_data, dict) and "status" in gb_data:
                    parts.append(f"status={gb_data.get('status')}")

            elif handler_name == "_handle_notify_lord":
                lord = self.init_data.get("lordInfoCtrl", {}) or {}
                for it in items[:3]:
                    if not isinstance(it, dict):
                        continue
                    key = it.get("key")
                    if key and isinstance(key, str):
                        cur_sub = lord.get(key, {})
                        for fk in [k for k in it.keys() if k != "key"][:3]:
                            val = cur_sub.get(fk, it[fk]) if isinstance(cur_sub, dict) else it[fk]
                            parts.append(f"{key}.{fk}={self._fmt_num(val) if isinstance(val, (int, float)) else val}")
                    else:
                        for fk in list(it.keys())[:3]:
                            val = lord.get(fk, it[fk])
                            if not isinstance(val, (dict, list)):
                                parts.append(f"{fk}={val}")
                            else:
                                parts.append(f"{fk}=محدّث")

            elif handler_name == "_handle_notify_buff":
                for it in items[:3]:
                    if not isinstance(it, dict):
                        continue
                    st = it.get("syncType") or "update"
                    ids = it.get("list") if isinstance(it.get("list"), list) else ([it.get("id")] if it.get("id") else [])
                    id_strs = [str(x.get("id") if isinstance(x, dict) else x) for x in ids[:3] if x is not None]
                    parts.append(f"{st}({','.join(id_strs)})" if id_strs else str(st))

            elif handler_name == "_handle_notify_time_reward":
                tr = self.init_data.get("timeRewardCtrl", {}) or {}
                parts.append(f"isReceive={tr.get('isReceive')}, isAllReceive={tr.get('isAllReceive', 0)}")

            elif handler_name == "_handle_notify_server_time":
                tc = self.init_data.get("timeCtrl")
                if isinstance(tc, (int, float)):
                    parts.append(f"timeCtrl={int(tc)}")

            elif handler_name == "_handle_notify_alliance_treasure":
                atc = self.init_data.get("allianceTreasureCtrl", {}) or {}
                if isinstance(atc, dict):
                    oi = atc.get("otherInfo", {}) if isinstance(atc.get("otherInfo"), dict) else {}
                    parts.append(f"dig={oi.get('digCount', 0)}/{oi.get('maxDigCount', 8)}, help={oi.get('helpCount', 0)}/{oi.get('maxHelpCount', 10)}")

            elif handler_name == "_handle_notify_meritorious":
                merit = self.init_data.get("meritoriousTaskCtrl", {}) or {}
                blk = items[0] if items else {}
                if isinstance(blk, dict):
                    flag = blk.get("flag")
                    payload = blk.get("data", {})
                    if flag == "base" and isinstance(payload, dict):
                        for k in list(payload.keys())[:3]:
                            parts.append(f"{k}={merit.get(k, payload[k])}")
                    elif flag == "task" and isinstance(payload, dict):
                        adds = payload.get("add", {})
                        if isinstance(adds, dict):
                            for cat, tmap in list(adds.items())[:2]:
                                if isinstance(tmap, dict):
                                    for tid in list(tmap.keys())[:2]:
                                        cur_t = (merit.get(cat) or {}).get(str(tid), tmap[tid])
                                        if isinstance(cur_t, dict) and ("cNum" in cur_t or "lNum" in cur_t):
                                            parts.append(f"#{tid}={cur_t.get('cNum', 0)}/{cur_t.get('lNum', 0)}")
                                        else:
                                            parts.append(f"{cat}.{tid}")

            elif handler_name == "_handle_notify_universal_task":
                for it in items[:4]:
                    if not isinstance(it, dict):
                        continue
                    td = it.get("data") if isinstance(it.get("data"), dict) else it
                    if not isinstance(td, dict):
                        continue
                    tid = td.get("id") or td.get("dynamicId") or "?"
                    c_n = td.get("cNum")
                    l_n = td.get("lNum")
                    st = td.get("status")
                    if c_n is not None or l_n is not None:
                        parts.append(f"#{tid}={c_n}/{l_n}(st={st})")
                    else:
                        parts.append(f"#{tid}(st={st})")

            elif handler_name == "_handle_notify_lord_skill":
                ls = self.init_data.get("lordSkillCtrl", {}) or {}
                for it in items[:3]:
                    if isinstance(it, dict):
                        n_type = it.get("notifyType", "?")
                        payload = it.get("data")
                        ids = list(payload.keys())[:3] if isinstance(payload, dict) else []
                        parts.append(f"{n_type}({','.join(str(i) for i in ids)})" if ids else str(n_type))
                if isinstance(ls, dict) and ls.get("activeSetID") is not None:
                    parts.append(f"activeSet={ls.get('activeSetID')}")

            elif handler_name == "_handle_notify_lord_skill_upgrade":
                ids = [str(it.get("setID")) for it in items[:4] if isinstance(it, dict) and it.get("setID") is not None]
                if ids:
                    parts.append(f"sets={','.join(ids)}")

            elif handler_name == "_handle_notify_vip":
                vip = self.init_data.get("vipCtrl", {}) or {}
                if isinstance(vip, dict):
                    parts.append(f"vipLv={vip.get('vipLv')}, vipPoint={vip.get('vipPoint')}")

            elif handler_name == "_handle_notify_shop":
                st = self.init_data.get("storesCtrl", {}) or {}
                types = [str(it.get("notifyType", "")) for it in items[:3] if isinstance(it, dict) and it.get("notifyType")]
                tag = ",".join(types) if types else "update"
                parts.append(f"{tag} | open={bool(st.get('isOpen'))}, items={len(st.get('shopItemArray') or [])}")

            elif handler_name == "_handle_notify_hero_voyage":
                hv = self.init_data.get("heroVoyageAgCtrl", {}) or {}
                if isinstance(hv, dict):
                    vc = hv.get("voyageCount")
                    used_v = vc.get("1", vc.get(1, 0)) if isinstance(vc, dict) else 0
                    parts.append(f"voyage={used_v}, consign={hv.get('consignCount', 0)}, num={hv.get('consignNum', 0)}")

            elif handler_name == "_handle_notify_boe_dynamic_bag":
                for it in self._normalize_notify_items(notify_data, "notifyType")[:3]:
                    nt = str(it.get("notifyType", "update"))
                    bt = it.get("bagType")
                    if bt is not None:
                        cnt = self.get_dynamic_bag_count(bt)
                        parts.append(f"bag#{bt}={cnt}({nt})")
                    else:
                        parts.append(nt)

            elif handler_name == "_handle_notify_alliance":
                ac = self.init_data.get("allianceCtrl", {}) or {}
                m_obj = (ac.get("memberinfo") or ac.get("ownermemberinfo") or {}) if isinstance(ac, dict) else {}
                minfo = m_obj.get("minfo", {}) if isinstance(m_obj, dict) else {}
                evs = [
                    str(it.get("eventName", "")).replace("event_alliance_", "")
                    for it in items[:2]
                    if isinstance(it, dict) and it.get("eventName")
                ]
                if evs:
                    parts.append(",".join(evs))
                if isinstance(minfo, dict) and minfo.get("playerHonor") is not None:
                    parts.append(f"honor={self._fmt_num(minfo.get('playerHonor'))}")

            elif handler_name == "_handle_notify_new_escort":
                ne = self.init_data.get("newEscortAgCtrl", {}) or {}
                subs = [str(it.get("subType", "")) for it in items[:3] if isinstance(it, dict) and it.get("subType")]
                if subs:
                    parts.append(",".join(subs))
                if isinstance(ne, dict):
                    parts.append(f"escortNum={ne.get('escortNum', 0)}, finish={bool(ne.get('isFinishEscort'))}")

            elif handler_name == "_handle_notify_king_group_aty":
                ids = [f"{it.get('id')}:{it.get('state')}" for it in items[:3] if isinstance(it, dict) and it.get("id") is not None]
                if ids:
                    parts.append(",".join(ids))

            summary = ", ".join(parts)
            if len(summary) > 120:
                summary = summary[:117] + "..."
            return summary
        except Exception:
            return ""

    def _dispatch_notify(self, notify_id: Union[int, str], notify_data: Any) -> Dict[str, Any]:
        """Routes a notification to its synchronizer and returns execution telemetry."""
        with self._thread_lock:
            str_id = str(notify_id).strip().upper()
            spec = self._NOTIFY_ROUTE_TABLE.get(str_id)
            if spec is None:
                return {
                    "matched": False,
                    "status": "unhandled_notify",
                    "targets": [],
                    "detail": f"لا يوجد معالج للإشعار notifyID={notify_id}",
                    "summary": "",
                    "error": None,
                }

            handler_name, base_targets, _requires_data = spec
            handler = getattr(self, handler_name)
            try:
                if handler_name == "_handle_notify_time_reward":
                    res = handler(notify_data, str_id)
                else:
                    res = handler(notify_data)
            except Exception as exc:
                logger.debug(f"[LiveMemory] handle_notify({notify_id}) failed: {exc}")
                return {
                    "matched": True,
                    "status": "failed",
                    "targets": list(base_targets),
                    "detail": f"فشل معالج {handler_name}",
                    "summary": "",
                    "error": f"{handler_name}: {type(exc).__name__}: {exc}",
                }

            targets = self._infer_notify_targets(str_id, base_targets, notify_data)
            summary = self._summarize_notify_value(handler_name, notify_data, res)
            if isinstance(res, dict) and handler_name == "_handle_notify_local_queue":
                if res.get("applied", 0) == 0:
                    return {
                        "matched": True,
                        "status": "skipped_empty",
                        "targets": targets,
                        "detail": res,
                        "summary": summary,
                        "error": None,
                    }
            return {
                "matched": True,
                "status": "merged",
                "targets": targets,
                "detail": res if res is not None else handler_name,
                "summary": summary,
                "error": None,
            }

    def handle_notify(self, notify_id: Union[int, str], notify_data: Any) -> None:
        """
        Dispatches server push notifications to their respective controller synchronizers.
        """
        self._dispatch_notify(notify_id, notify_data)

    def _handle_notify_city(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_CITY (Subcmd 9):
          - res: Relative delta addition (clamped to 0).
          - reslist: Full resource map replacement.
          - saferes: Safe resource map replacement/merge.
          - dayMaxRes: Daily gathering cap replacement.
          - updateUnCollectRes: Increments curres on corresponding building by index.
          - openChargeQueue: Activates charge builder queue (1201).
        """
        items = notify_data if isinstance(notify_data, list) else [notify_data]
        city_ctrl = self.init_data.setdefault("cityCtrl", {})

        for delta in items:
            if not isinstance(delta, dict):
                continue

            # 1. Delta resource consumption or additions
            if "res" in delta and isinstance(delta["res"], dict):
                reslist = city_ctrl.setdefault("reslist", {})
                for resid, count in delta["res"].items():
                    k = str(resid)
                    old_val = int(float(reslist.get(k, 0) or 0))
                    new_val = max(0, old_val + int(float(count)))
                    # Preserve original string or int type
                    reslist[k] = str(new_val) if isinstance(reslist.get(k), str) else new_val

            # 2. Full resource list replacement
            if "reslist" in delta and isinstance(delta["reslist"], dict):
                city_ctrl["reslist"] = copy.deepcopy(delta["reslist"])

            # 3. Safe resource replacement / update
            if "saferes" in delta and isinstance(delta["saferes"], dict):
                city_ctrl["saferes"] = copy.deepcopy(delta["saferes"])

            # 4. Daily maximum resources
            if "dayMaxRes" in delta and isinstance(delta["dayMaxRes"], dict):
                city_ctrl["dayMaxRes"] = copy.deepcopy(delta["dayMaxRes"])

            # 5. Uncollected production accumulated in resource buildings
            if "updateUnCollectRes" in delta and isinstance(delta["updateUnCollectRes"], dict):
                blist = city_ctrl.get("blist", [])
                if isinstance(blist, list):
                    for idx_key, count in delta["updateUnCollectRes"].items():
                        target_idx = str(idx_key)
                        for b_item in blist:
                            if not isinstance(b_item, dict):
                                continue
                            b_idx = str(_extract_field_value(b_item, "index") or "")
                            if b_idx == target_idx:
                                target_dict = b_item.get("binfo") if isinstance(b_item.get("binfo"), dict) else b_item
                                old_cur = int(float(target_dict.get("curres", 0) or 0))
                                new_cur = max(0, old_cur + int(float(count)))
                                target_dict["curres"] = str(new_cur) if isinstance(target_dict.get("curres"), str) else new_cur
                                break

            # 6. Second (charge) build queue
            if "openChargeQueue" in delta and isinstance(delta["openChargeQueue"], dict):
                raw_charge = delta["openChargeQueue"]
                charge_info = copy.deepcopy(raw_charge)
                if "starttime" in raw_charge and raw_charge["starttime"] is not None:
                    try:
                        charge_info["starttime"] = int(float(raw_charge["starttime"]))
                    except (ValueError, TypeError):
                        pass
                elif "starttime" in charge_info:
                    del charge_info["starttime"]

                city_ctrl.setdefault("queue", {})["1201"] = charge_info
                charge_info_q = copy.deepcopy(charge_info)
                charge_info_q["qtype"] = "1201"
                queue_ctrl = self.init_data.setdefault("queueCtrl", {})
                if isinstance(queue_ctrl, dict):
                    queue_ctrl["1201"] = charge_info_q

    def _handle_notify_queue(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_QUEUE (14) and NOTIFY_PLAYER_QUEUE_CHANGE (1051):
          - Updates active queue tracking in queueCtrl.
          - On completion or cancellation, matches cityCtrl.blist and updates building state:
            * Regular upgrade: increments lv, sets state = "0" (BUILD_STATE.NORMAL).
            * Honor upgrade: increments honorLv and hlv, sets state = "0".
            * Cancel: sets state = "0" without level change.
        """
        items = notify_data if isinstance(notify_data, list) else [notify_data]
        city_ctrl = self.init_data.setdefault("cityCtrl", {})
        queue_ctrl = self.init_data.setdefault("queueCtrl", {})

        for item in items:
            if not isinstance(item, dict):
                continue

            has_dispatch_event = isinstance(item.get("dispatchQueueEvent"), dict)
            event = item["dispatchQueueEvent"] if has_dispatch_event else item
            data_ctx = event.get("data") if isinstance(event.get("data"), dict) else {}

            qtype = str(event.get("queuetype") or event.get("qtype") or item.get("queuetype") or item.get("qtype") or "")
            notify_type = str(event.get("notifyType") or item.get("notifyType") or "").lower()
            optype = event.get("optype") or data_ctx.get("optype") or item.get("optype")
            optype_str = str(optype) if optype is not None else ""

            # Check if this is a completion, deletion, or cancellation event
            # Matches Lua queueCtrl:updatequeue (queueCtrl.lua:295-303): dispatchQueueEvent removes all non-build queues (e.g. 1202, 1212, 1250)
            is_finish = (
                notify_type in ("finish", "del", "remove", "cancel")
                or optype_str == "11"
                or (has_dispatch_event and qtype not in ("", "1200", "1201"))
            )
            is_cancel = notify_type == "cancel" or optype_str == "11"

            # 1. Remove or update in queueCtrl
            if qtype:
                if is_finish:
                    prev_q_entry = None
                    if isinstance(queue_ctrl, dict):
                        prev_q_entry = queue_ctrl.pop(qtype, None)
                    elif isinstance(queue_ctrl, list):
                        for q in queue_ctrl:
                            if isinstance(q, dict) and str(q.get("qtype") or q.get("queuetype") or "") == qtype:
                                prev_q_entry = q
                                break
                        queue_ctrl = [
                            q for q in queue_ctrl
                            if isinstance(q, dict) and str(q.get("qtype") or q.get("queuetype") or "") != qtype
                        ]
                        self.init_data["queueCtrl"] = queue_ctrl

                    # Sync completed training troops/traps into armyCtrl.trainArmy (matches armyCtrl:armyQueueCallback, armyCtrl_dec.lua:133-141)
                    if not is_cancel and qtype in self._ARMY_TRAINING_QUEUE_TYPES:
                        prev_q_data = prev_q_entry.get("data") if isinstance(prev_q_entry, dict) and isinstance(prev_q_entry.get("data"), dict) else {}
                        t_bid = data_ctx.get("bid") or event.get("bid") or prev_q_data.get("bid") or self._ARMY_QUEUE_TYPE_TO_BID.get(qtype)
                        t_aid = data_ctx.get("armyid") or event.get("armyid") or prev_q_data.get("armyid")
                        t_cnt = data_ctx.get("armycount") or event.get("armycount") or prev_q_data.get("armycount")
                        speed_up = str(data_ctx.get("speedUpComplete") or event.get("speedUpComplete") or prev_q_data.get("speedUpComplete") or "")
                        if speed_up not in ("1", "2") and t_bid is not None and t_aid is not None and t_cnt is not None:
                            try:
                                cnt_int = int(float(t_cnt))
                            except (TypeError, ValueError):
                                cnt_int = 0
                            if cnt_int > 0:
                                self._add_ready_train_army(str(t_bid), str(t_aid), cnt_int)

                    # Sync completed research level into technologyCtrl (matches technologyCtrl:technologyQueueCallback)
                    if not is_cancel and qtype in ("1212", "1250") and isinstance(data_ctx, dict):
                        tech_ctrl = self.init_data.setdefault("technologyCtrl", {})
                        if not isinstance(tech_ctrl, dict):
                            tech_ctrl = {}
                            self.init_data["technologyCtrl"] = tech_ctrl
                        for k_tid, v_entry in data_ctx.items():
                            if str(k_tid).isdigit() and isinstance(v_entry, list) and len(v_entry) >= 2:
                                try:
                                    t_id_val = v_entry[0] if v_entry[0] is not None else k_tid
                                    t_lv_val = int(v_entry[1])
                                    tech_ctrl[str(k_tid)] = [t_id_val, t_lv_val]
                                except (TypeError, ValueError):
                                    pass
                else:
                    if isinstance(queue_ctrl, dict):
                        queue_ctrl[qtype] = copy.deepcopy(event)

            # 2. Reflect on building in cityCtrl if related to building queues (1200 / 1201) or contains building keys
            bid = event.get("bid") or data_ctx.get("bid") or item.get("bid")
            iid = event.get("iid") or data_ctx.get("iid") or item.get("iid")
            b_index = event.get("index") or data_ctx.get("index") or item.get("index")

            if (
                is_finish
                and qtype not in ("1202", "1212", "1250")
                and qtype not in self._ARMY_TRAINING_QUEUE_TYPES
                and (qtype in ("1200", "1201") or bid is not None or b_index is not None)
            ):
                blist = city_ctrl.get("blist", [])
                if isinstance(blist, list):
                    target_b = None
                    for b in blist:
                        if not isinstance(b, dict):
                            continue
                        if b_index is not None and str(_extract_field_value(b, "index")) == str(b_index):
                            target_b = b
                            break
                        if bid is not None and iid is not None:
                            b_bid = str(_extract_field_value(b, "bid"))
                            b_iid = str(_extract_field_value(b, "iid"))
                            if b_bid == str(bid) and b_iid == str(iid):
                                target_b = b
                                break

                    if target_b is not None:
                        binfo = target_b.get("binfo") if isinstance(target_b.get("binfo"), dict) else target_b

                        if is_cancel:
                            # Canceled upgrade: revert state to NORMAL without level increment
                            binfo["state"] = BUILD_STATE.NORMAL
                        else:
                            # Determine if this was an honor upgrade or normal upgrade
                            is_honor = bool(
                                event.get("honorUpgradeWaitRsp")
                                or data_ctx.get("honorUpgradeWaitRsp")
                                or event.get("isHonor")
                                or data_ctx.get("isHonor")
                                or event.get("honor")
                                or str(optype_str).lower() == "honor"
                            )

                            if is_honor:
                                current_hlv = int(binfo.get("honorLv") or binfo.get("hlv") or 0)
                                new_hlv = current_hlv + 1
                                binfo["honorLv"] = str(new_hlv) if isinstance(binfo.get("honorLv"), str) else new_hlv
                                binfo["hlv"] = str(new_hlv) if isinstance(binfo.get("hlv"), str) else new_hlv
                                binfo["state"] = BUILD_STATE.NORMAL
                            elif optype_str in ("2", ""):
                                # Normal building upgrade
                                current_lv = int(binfo.get("lv", 0) or 0)
                                new_lv = current_lv + 1
                                binfo["lv"] = str(new_lv) if isinstance(binfo.get("lv"), str) else new_lv
                                binfo["state"] = BUILD_STATE.NORMAL
                            elif optype_str == "0":
                                # New building construction completed
                                binfo["state"] = BUILD_STATE.NORMAL
                                if int(binfo.get("lv", 0) or 0) == 0:
                                    binfo["lv"] = "1"
                            elif optype_str == "1":
                                # Demolish: prune building from blist
                                self.init_data["cityCtrl"]["blist"] = [
                                    b for b in blist if b is not target_b
                                ]

    def _handle_notify_backpack(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_BACKPACK (Subcmd 1):
          - add: Increments item counts in backpackCtrl.
          - use: Decrements item counts (minimum 0).
        """
        data_block = notify_data[0] if (isinstance(notify_data, list) and notify_data) else notify_data
        if not isinstance(data_block, dict):
            return

        backpack = self.init_data.setdefault("backpackCtrl", {})

        # Handle additions
        add_items = data_block.get("add", {})
        if isinstance(add_items, dict):
            for item_id, count in add_items.items():
                k = str(item_id)
                delta = int(count)
                if isinstance(backpack, dict):
                    if k in backpack:
                        if isinstance(backpack[k], dict):
                            old = int(backpack[k].get("count", 0))
                            backpack[k]["count"] = str(old + delta)
                        else:
                            backpack[k] = max(0, int(backpack[k]) + delta)
                    else:
                        backpack[k] = {"id": k, "count": str(delta)}
                elif isinstance(backpack, list):
                    found = False
                    for entry in backpack:
                        if isinstance(entry, dict) and str(entry.get("id")) == k:
                            entry["count"] = str(int(entry.get("count", 0)) + delta)
                            found = True
                            break
                    if not found:
                        backpack.append({"id": k, "count": str(delta)})

        # Handle consumptions / usage
        use_items = data_block.get("use", {})
        if isinstance(use_items, dict):
            for item_id, count in use_items.items():
                k = str(item_id)
                delta = int(count)
                if isinstance(backpack, dict):
                    if k in backpack:
                        if isinstance(backpack[k], dict):
                            old = int(backpack[k].get("count", 0))
                            backpack[k]["count"] = str(max(0, old - delta))
                        else:
                            backpack[k] = max(0, int(backpack[k]) - delta)
                elif isinstance(backpack, list):
                    for entry in backpack:
                        if isinstance(entry, dict) and str(entry.get("id")) == k:
                            old = int(entry.get("count", 0))
                            entry["count"] = str(max(0, old - delta))
                            break

    def _handle_notify_army(self, notify_data: Any) -> None:
        """Synchronizes NOTIFY_ARMY (15)."""
        items = notify_data if isinstance(notify_data, list) else [notify_data]
        army_ctrl = self.init_data.setdefault("armyCtrl", {})
        for item in items:
            if not isinstance(item, dict):
                continue
            army_info = item.get("armyInfo")
            if isinstance(army_info, dict):
                if "totalArmy" in army_info:
                    army_ctrl["totalArmy"] = copy.deepcopy(army_info["totalArmy"])
                if "woundedArmy" in army_info:
                    army_ctrl["woundedArmy"] = copy.deepcopy(army_info["woundedArmy"])
                if "trainArmy" in army_info:
                    army_ctrl["trainArmy"] = copy.deepcopy(army_info["trainArmy"])
                smart_deep_merge(army_ctrl, army_info, in_place=True)
            else:
                if "totalArmy" in item:
                    army_ctrl["totalArmy"] = copy.deepcopy(item["totalArmy"])
                if "woundedArmy" in item:
                    army_ctrl["woundedArmy"] = copy.deepcopy(item["woundedArmy"])
                if "trainArmy" in item:
                    army_ctrl["trainArmy"] = copy.deepcopy(item["trainArmy"])
                smart_deep_merge(army_ctrl, item, in_place=True)

    def _handle_notify_hero(self, notify_data: Any) -> None:
        """Synchronizes NOTIFY_HERO (104) supporting nested lists [[{id:...}]] and Lua dict payloads."""
        heroes_to_merge: List[Dict[str, Any]] = []

        def _collect_hero_dicts(node: Any) -> None:
            if isinstance(node, list):
                for item in node:
                    _collect_hero_dicts(item)
            elif isinstance(node, dict):
                if any(k in node for k in ("id", "heroId", "cId")):
                    heroes_to_merge.append(node)
                elif "hero" in node:
                    _collect_hero_dicts(node["hero"])
                elif "data" in node:
                    _collect_hero_dicts(node["data"])
                else:
                    for val in node.values():
                        if isinstance(val, (dict, list)):
                            _collect_hero_dicts(val)

        _collect_hero_dicts(notify_data)

        if heroes_to_merge:
            hero_ctrl = self.init_data.get("heroCtrl")
            if isinstance(hero_ctrl, list):
                clean_target = [h for h in hero_ctrl if isinstance(h, dict)]
                self.init_data["heroCtrl"] = _merge_keyed_lists(
                    target_list=clean_target,
                    update_list=heroes_to_merge,
                    key_spec=("id", "heroId", "cId"),
                    sub_path=("heroCtrl",),
                    key_maps=DEFAULT_KEY_MAPS
                )
            elif isinstance(hero_ctrl, dict) and "heroes" in hero_ctrl and isinstance(hero_ctrl["heroes"], list):
                clean_target = [h for h in hero_ctrl["heroes"] if isinstance(h, dict)]
                hero_ctrl["heroes"] = _merge_keyed_lists(
                    target_list=clean_target,
                    update_list=heroes_to_merge,
                    key_spec=("id", "heroId", "cId"),
                    sub_path=("heroCtrl", "heroes"),
                    key_maps=DEFAULT_KEY_MAPS
                )
            else:
                self.init_data["heroCtrl"] = copy.deepcopy(heroes_to_merge)

    def _handle_notify_lord(self, notify_data: Any) -> None:
        """Synchronizes NOTIFY_LORD (8)."""
        items = notify_data if isinstance(notify_data, list) else [notify_data]
        lord_info = self.init_data.setdefault("lordInfoCtrl", {})

        for item in items:
            if not isinstance(item, dict):
                continue
            key = item.get("key")
            if key and isinstance(key, str):
                sub_dict = {k: v for k, v in item.items() if k != "key"}
                target_sub = lord_info.setdefault(key, {})
                if isinstance(target_sub, dict):
                    smart_deep_merge(target_sub, sub_dict, in_place=True)
                else:
                    lord_info[key] = copy.deepcopy(sub_dict)
            else:
                smart_deep_merge(lord_info, item, in_place=True)

    def _handle_notify_buff(self, notify_data: Any) -> None:
        """Synchronizes NOTIFY_BUFF (7)."""
        items = notify_data if isinstance(notify_data, list) else [notify_data]
        buff_ctrl = self.init_data.setdefault("buffCtrl", [])

        # Normalize buff_ctrl as list container
        target_list: List[Any]
        if isinstance(buff_ctrl, list):
            target_list = buff_ctrl
        elif isinstance(buff_ctrl, dict) and "buffList" in buff_ctrl and isinstance(buff_ctrl["buffList"], list):
            target_list = buff_ctrl["buffList"]
        else:
            target_list = []
            self.init_data["buffCtrl"] = target_list

        for item in items:
            if not isinstance(item, dict):
                continue
            sync_type = str(item.get("syncType", ""))

            if sync_type == "openBuff":
                buffs = item.get("list", [])
                if isinstance(buffs, list):
                    target_list = _merge_keyed_lists(
                        target_list=target_list,
                        update_list=buffs,
                        key_spec=_extract_buff_entity_key,
                        sub_path=("buffCtrl",),
                        key_maps=DEFAULT_KEY_MAPS
                    )
            elif sync_type == "closeSingleBuff":
                single_key = _extract_buff_entity_key(item)
                src = str(item.get("source", "")) if item.get("source") is not None else ""
                if single_key and "|bid:" in single_key:
                    target_list = [
                        b for b in target_list
                        if not (isinstance(b, dict) and _extract_buff_entity_key(b) == single_key)
                    ]
                else:
                    raw_id = item.get("id") if item.get("id") is not None else item.get("buffId")
                    if raw_id is not None:
                        rid_s = str(raw_id).strip()
                        target_list = [
                            b for b in target_list
                            if not (
                                isinstance(b, dict)
                                and str(b.get("id", b.get("buffId", ""))).strip() == rid_s
                                and (not src or str(b.get("source", "")) == src)
                            )
                        ]
            elif sync_type in ("closeBuff", "buffFinish"):
                single_key = _extract_buff_entity_key(item) if sync_type == "buffFinish" else None
                if single_key and "|bid:" in single_key:
                    target_list = [
                        b for b in target_list
                        if not (isinstance(b, dict) and _extract_buff_entity_key(b) == single_key)
                    ]
                else:
                    effect_ids = item.get("list") if sync_type == "closeBuff" else [item.get("id")]
                    if isinstance(effect_ids, (list, tuple)):
                        to_remove = {str(x) for x in effect_ids if x is not None}
                        target_list = [
                            b for b in target_list
                            if not (isinstance(b, dict) and (str(b.get("id")) in to_remove or str(b.get("effectType")) in to_remove))
                        ]
            elif sync_type == "closeSource":
                src = str(item.get("source", ""))
                if src:
                    target_list = [
                        b for b in target_list
                        if not (isinstance(b, dict) and str(b.get("source")) == src)
                    ]
            else:
                # Direct merge only when valid buff identifier exists
                if isinstance(item, dict) and (item.get("id") is not None or item.get("buffId") is not None):
                    target_list = _merge_keyed_lists(
                        target_list=target_list,
                        update_list=[item],
                        key_spec=_extract_buff_entity_key,
                        sub_path=("buffCtrl",),
                        key_maps=DEFAULT_KEY_MAPS
                    )
        if isinstance(self.init_data.get("buffCtrl"), dict) and "buffList" in self.init_data["buffCtrl"]:
            self.init_data["buffCtrl"]["buffList"] = target_list
        else:
            self.init_data["buffCtrl"] = target_list

    @staticmethod
    def _extract_queue_id(data: Dict[str, Any]) -> str:
        """Extracts string march/queue ID from 'id' or fallback 'queueId'."""
        raw_id = data.get("id") if data.get("id") is not None else data.get("queueId")
        if raw_id is None:
            return ""
        s_id = str(raw_id)
        return s_id if s_id != "" else ""

    _QUEUE_MSG_TYPE_ALIASES: Dict[str, int] = {
        "ADD": 1,
        "REMOVE": 2,
        "UPDATE": 3,
        "ADD_ALL": 4,
        "REMOVE_ALL": 5,
        "DEL_WATCH_POS": 11,
        "QUEUE_TARGET_STATUS": 21,
    }

    @classmethod
    def _normalize_queue_msg_type(cls, raw_type: Any) -> Optional[int]:
        if isinstance(raw_type, bool) or raw_type is None:
            return None
        if isinstance(raw_type, int):
            return raw_type
        s = str(raw_type).strip()
        if not s:
            return None
        if s.isdigit():
            return int(s)
        return cls._QUEUE_MSG_TYPE_ALIASES.get(s.upper())

    def _handle_notify_local_queue(self, notify_data: Any) -> Dict[str, Any]:
        """
        Synchronizes NOTIFY_LOCAL_QUEUE_SYNC (202):
          - msgType 1 (ADD): Inserts new march line.
          - msgType 2 (REMOVE): Deletes completed/recalled march line.
          - msgType 3 (UPDATE): Updates active march line.
          - msgType 4 (ADD_ALL): Full replacement (list or keyed dict).
          - msgType 5 (REMOVE_ALL): Clears all marches.
          - msgType 11/21: Watch/target status acks defined in gQueueSyncMsgType.
        Returns summary dict of applied/skipped operations.
        """
        if isinstance(notify_data, list):
            items = notify_data
        elif isinstance(notify_data, dict):
            if "msgType" not in notify_data and any(
                isinstance(v, dict) and "msgType" in v for v in notify_data.values()
            ):
                items = list(notify_data.values())
            else:
                items = [notify_data]
        else:
            items = [] if notify_data is None else [notify_data]

        ops: List[str] = []
        applied = 0
        skipped = 0

        for msg in items:
            if not isinstance(msg, dict):
                skipped += 1
                ops.append("SKIP(non-dict)")
                continue

            raw_type = msg.get("msgType")
            msg_type = self._normalize_queue_msg_type(raw_type)
            data = msg.get("data")

            if msg_type == 1 and isinstance(data, dict):  # ADD
                qid = self._extract_queue_id(data)
                if qid:
                    # حذف المسيرة الأصلية فور وصول مسيرة العودة البديلة (orgQueueId) طبقاً لـ marchingTroops:updateQueueAdd
                    raw_org = data.get("orgQueueId") or data.get("orgId")
                    org_id = str(raw_org).strip() if raw_org not in (None, "", 0, "0") else ""
                    if org_id and org_id != qid:
                        self.local_queues_map.pop(org_id, None)
                    self.local_queues_map[qid] = copy.deepcopy(data)
                    applied += 1
                    ops.append(f"ADD({qid})")
                else:
                    skipped += 1
                    ops.append("SKIP(ADD no-id)")
            elif msg_type == 2 and isinstance(data, dict):  # REMOVE
                qid = self._extract_queue_id(data)
                if qid:
                    existed = qid in self.local_queues_map
                    self.local_queues_map.pop(qid, None)
                    applied += 1
                    ops.append(f"REMOVE({qid}{' hit' if existed else ' miss'})")
                else:
                    skipped += 1
                    ops.append("SKIP(REMOVE no-id)")
            elif msg_type == 3 and isinstance(data, dict):  # UPDATE
                qid = self._extract_queue_id(data)
                if qid:
                    if qid in self.local_queues_map:
                        smart_deep_merge(self.local_queues_map[qid], data, in_place=True)
                    else:
                        self.local_queues_map[qid] = copy.deepcopy(data)
                    applied += 1
                    ops.append(f"UPDATE({qid})")
                else:
                    skipped += 1
                    ops.append("SKIP(UPDATE no-id)")
            elif msg_type == 4 and isinstance(data, (list, dict)):  # ADD_ALL
                new_map: Dict[str, Any] = {}
                replaced_org_ids: Set[str] = set()
                entries = enumerate(data) if isinstance(data, list) else data.items()
                for k, m in entries:
                    if isinstance(m, dict):
                        qid = self._extract_queue_id(m)
                        if not qid and isinstance(data, dict) and str(k) not in ("", "0"):
                            qid = str(k)
                        if qid and qid != "0":
                            new_map[qid] = copy.deepcopy(m)
                            raw_org = m.get("orgQueueId") or m.get("orgId")
                            org_id = str(raw_org).strip() if raw_org not in (None, "", 0, "0") else ""
                            if org_id and org_id != qid:
                                replaced_org_ids.add(org_id)
                for org_id in replaced_org_ids:
                    new_map.pop(org_id, None)
                    self.local_queues_map.pop(org_id, None)
                self.local_queues_map.update(new_map)
                self.local_queues_synced = True
                applied += 1
                ops.append(f"ADD_ALL({len(new_map)})")
            elif msg_type == 5:  # REMOVE_ALL
                self.local_queues_map.clear()
                self.local_queues_synced = True
                applied += 1
                ops.append("REMOVE_ALL")
            elif msg_type in (11, 21):  # DEL_WATCH_POS / QUEUE_TARGET_STATUS
                applied += 1
                ops.append(f"ACK({msg_type})")
            else:
                skipped += 1
                ops.append(f"SKIP(msgType={raw_type})")

        own_q, other_q = self.get_local_queues_breakdown()
        # Mirror strictly own-castle marches in init_data["local_queues"]
        self.init_data["local_queues"] = own_q
        return {
            "ops": ops,
            "applied": applied,
            "skipped": skipped,
            "queues_count": len(own_q),
            "all_queues_count": len(self.local_queues_map),
            "other_queues_count": len(other_q),
        }

    def _handle_notify_time_reward(self, notify_data: Any, notify_id: str) -> None:
        """Synchronizes NOTIFY_TIME_REWARD (16) and NOTIFY_RESET_TIME_REWARD (20)."""
        time_reward = self.init_data.setdefault("timeRewardCtrl", {})
        if notify_id in ("16", "TIME_REWARD", "NOTIFY_TIME_REWARD"):
            time_reward["isReceive"] = 2
        elif notify_id in ("20", "NOTIFY_RESET_TIME_REWARD"):
            time_reward["isReceive"] = 1
            time_reward["sequence"] = 1
            time_reward["isAllReceive"] = 0

    def _record_server_time(self, raw_ts: Any) -> Optional[float]:
        """Records authoritative server epoch timestamp and monotonic anchor (msgCtrl_dec.lua:47-52)."""
        try:
            if isinstance(raw_ts, bool) or raw_ts is None:
                return None
            ts = float(raw_ts)
            if ts > 1_000_000_000_000.0:
                ts /= 1000.0
            if ts <= 1_000_000_000.0:
                return None
            self.init_data["timeCtrl"] = ts
            self._server_time_anchor = (ts, time.monotonic())
            return ts
        except (TypeError, ValueError):
            return None

    def get_server_now(self) -> float:
        """Returns live server epoch time interpolated via monotonic clock without local clock skew."""
        with self._thread_lock:
            anchor = getattr(self, "_server_time_anchor", None)
            if isinstance(anchor, tuple) and len(anchor) == 2:
                srv_ts, mono_ts = anchor
                return srv_ts + max(0.0, time.monotonic() - mono_ts)
            tc = self.init_data.get("timeCtrl")
            recorded = self._record_server_time(tc)
            if recorded is not None:
                return recorded
            return time.time()

    def _handle_notify_server_time(self, notify_data: Any) -> None:
        """Synchronizes NOTIFY_SERVER_TIME (19)."""
        candidate = notify_data[0] if (isinstance(notify_data, list) and notify_data) else notify_data
        if isinstance(candidate, dict):
            for k in ("time", "serverTime", "timeCtrl", "now"):
                if k in candidate:
                    candidate = candidate[k]
                    break
        self._record_server_time(candidate)

    def get_alliance_treasure_help_list_age(self) -> Optional[float]:
        """Returns age in seconds since canHelpList was last freshly received from the server, or None if never synced."""
        with self._thread_lock:
            if self._at_can_help_synced_mono is None:
                return None
            return max(0.0, time.monotonic() - self._at_can_help_synced_mono)

    def _resolve_live_aid(self) -> int:
        """Resolves current alliance ID from init_data without network calls."""
        ac = self.init_data.get("allianceCtrl")
        if isinstance(ac, dict):
            for m_key in ("memberinfo", "ownermemberinfo"):
                m_obj = ac.get(m_key)
                if isinstance(m_obj, dict) and isinstance(m_obj.get("minfo"), dict):
                    aid_i = _safe_pos_int(m_obj["minfo"].get("aid"))
                    if aid_i > 0:
                        return aid_i
            ainfo = ac.get("allianceInfo")
            if isinstance(ainfo, dict) and isinstance(ainfo.get("property"), dict):
                aid_i = _safe_pos_int(ainfo["property"].get("aid"))
                if aid_i > 0:
                    return aid_i
        lord = self.init_data.get("lord")
        if isinstance(lord, dict):
            aid_i = _safe_pos_int(lord.get("alliance"))
            if aid_i > 0:
                return aid_i
        return 0

    @staticmethod
    def _atc_is_truthy(val: Any) -> bool:
        return val in (True, 1, "1", "true", "True")

    def _sync_closed_treasure_helps_from_atc(self, atc: Dict[str, Any]) -> None:
        """Propagates helped/claimable chests from live atc state to the cross-castle closed registry."""
        aid = self._resolve_live_aid()
        if aid <= 0 or not isinstance(atc, dict):
            return
        now_ts = int(self.get_server_now())
        owner_uid = self._resolve_owner_uid()

        for d in self._atc_list_from_container(atc.get("digListInfo")):
            assist_nick = str(d.get("assistNickName") or "").strip()
            if self._atc_is_truthy(d.get("isHelped")) or self._atc_is_truthy(d.get("canReceive")) or assist_nick:
                mark_alliance_treasure_help_closed(
                    aid,
                    d.get("ownUid") or owner_uid,
                    d.get("index"),
                    endtime=d.get("endtime"),
                    now_ts=now_ts,
                )

        for h in self._atc_list_from_container(atc.get("helpInfo")):
            if self._atc_is_truthy(h.get("isHelped")) or self._atc_is_truthy(h.get("canReceive")):
                mark_alliance_treasure_help_closed(
                    aid,
                    h.get("ownUid") or h.get("uid"),
                    h.get("index") or h.get("helpedIndex"),
                    endtime=h.get("endtime"),
                    now_ts=now_ts,
                )

        for m in self._atc_list_from_container(atc.get("canHelpList")):
            assist_m = str(m.get("assistNickName") or "").strip()
            if self._atc_is_truthy(m.get("isHelped")) or self._atc_is_truthy(m.get("canReceive")) or assist_m:
                mark_alliance_treasure_help_closed(
                    aid,
                    m.get("helpedUid") if m.get("helpedUid") is not None else (m.get("ownUid") if m.get("ownUid") is not None else m.get("uid")),
                    m.get("helpedIndex") if m.get("helpedIndex") is not None else m.get("index"),
                    endtime=m.get("endtime"),
                    now_ts=now_ts,
                )

    def _handle_notify_alliance_treasure(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_ALLIANCE_TREASURE (96) into root keys of allianceTreasureCtrl
        matching Lua allianceTreasureCtrl:notifyHandler -> initAllData (allianceTreasureCtrl_dec.lua:52-57, 267-287).
        Preserves existing treasureInfo when partial notifications send an empty treasureInfo container.
        """
        blocks = notify_data if isinstance(notify_data, list) else [notify_data]
        atc = self.init_data.get("allianceTreasureCtrl")
        if not isinstance(atc, dict):
            atc = {}
            self.init_data["allianceTreasureCtrl"] = atc
        atc.pop("data", None)

        for blk in blocks:
            if not isinstance(blk, dict):
                continue
            src = blk.get("allianceTreasureCtrl") if isinstance(blk.get("allianceTreasureCtrl"), dict) else blk
            for k, v in src.items():
                if k == "data" and isinstance(v, dict):
                    continue
                if k == "treasureInfo" and not v:
                    continue
                if k == "otherInfo" and isinstance(v, dict) and isinstance(atc.get("otherInfo"), dict):
                    atc["otherInfo"].update(copy.deepcopy(v))
                else:
                    if k == "canHelpList" and v is not None:
                        self._at_can_help_synced_mono = time.monotonic()
                    atc[k] = copy.deepcopy(v)

        self._sync_closed_treasure_helps_from_atc(atc)

    @staticmethod
    def _atc_list_from_container(raw: Any) -> List[Dict[str, Any]]:
        """Normalizes a Lua table (list or empty/keyed dict) into a shallow-copied list of dict items."""
        if isinstance(raw, list):
            return [copy.deepcopy(x) for x in raw if isinstance(x, dict)]
        if isinstance(raw, dict):
            items: List[Dict[str, Any]] = []
            for v in raw.values():
                if isinstance(v, dict):
                    items.append(copy.deepcopy(v))
                elif isinstance(v, list):
                    items.extend(copy.deepcopy(x) for x in v if isinstance(x, dict))
            return items
        return []

    @classmethod
    def _atc_del_by_index(cls, raw: Any, remove_index: Any) -> List[Dict[str, Any]]:
        """Removes item matching `index` (Lua allianceTreasureCtrl:delTreasureData)."""
        target_idx = str(remove_index).strip()
        return [
            item for item in cls._atc_list_from_container(raw)
            if str(item.get("index", "")).strip() != target_idx
        ]

    @classmethod
    def _atc_upsert_by_index(cls, raw: Any, new_item: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Appends or updates item by `index` (Lua allianceTreasureCtrl:addTreasureData, duplicate-safe)."""
        items = cls._atc_list_from_container(raw)
        new_copy = copy.deepcopy(new_item)
        target_idx = str(new_copy.get("index", "")).strip()
        if target_idx:
            for i, it in enumerate(items):
                if str(it.get("index", "")).strip() == target_idx:
                    items[i] = new_copy
                    return items
        items.append(new_copy)
        return items

    @staticmethod
    def _atc_match_help_item(item: Any, own_uid: str, idx: str) -> bool:
        if not isinstance(item, dict):
            return False
        raw_u = item.get("ownUid") if item.get("ownUid") is not None else item.get("uid")
        raw_i = item.get("index") if item.get("index") is not None else item.get("helpedIndex")
        return str(raw_u).strip() == own_uid and str(raw_i).strip() == idx

    @classmethod
    def _atc_del_help_container(cls, raw: Any, own_uid: Any, idx: Any) -> Any:
        """Removes matching (ownUid, index) from helpInfo or canHelpList (supports list or uid->list dict)."""
        u_str = str(own_uid).strip()
        i_str = str(idx).strip()
        if isinstance(raw, list):
            return [
                copy.deepcopy(it) for it in raw
                if isinstance(it, dict) and not cls._atc_match_help_item(it, u_str, i_str)
            ]
        if isinstance(raw, dict):
            new_dict: Dict[str, Any] = {}
            for k, v in raw.items():
                if isinstance(v, list):
                    kept = [
                        copy.deepcopy(it) for it in v
                        if isinstance(it, dict) and not cls._atc_match_help_item(it, u_str, i_str)
                    ]
                    if kept:
                        new_dict[k] = kept
                elif isinstance(v, dict):
                    if not cls._atc_match_help_item(v, u_str, i_str):
                        new_dict[k] = copy.deepcopy(v)
            return new_dict
        return []

    @classmethod
    def _atc_upsert_help_container(
        cls,
        raw: Any,
        new_item: Dict[str, Any],
        update_only: bool = False,
    ) -> Any:
        """Updates or inserts (ownUid, index) into helpInfo or canHelpList using Copy-on-Write."""
        u_str = str(new_item.get("ownUid") if new_item.get("ownUid") is not None else new_item.get("uid", "")).strip()
        i_str = str(new_item.get("index") if new_item.get("index") is not None else new_item.get("helpedIndex", "")).strip()
        new_copy = copy.deepcopy(new_item)

        if isinstance(raw, dict) and raw:
            new_dict: Dict[str, Any] = {}
            replaced = False
            for k, v in raw.items():
                if isinstance(v, list):
                    sub_list = []
                    for it in v:
                        if isinstance(it, dict) and u_str and i_str and cls._atc_match_help_item(it, u_str, i_str):
                            sub_list.append(copy.deepcopy(new_copy))
                            replaced = True
                        elif isinstance(it, dict):
                            sub_list.append(copy.deepcopy(it))
                    new_dict[k] = sub_list
                elif isinstance(v, dict):
                    if u_str and i_str and cls._atc_match_help_item(v, u_str, i_str):
                        new_dict[k] = copy.deepcopy(new_copy)
                        replaced = True
                    else:
                        new_dict[k] = copy.deepcopy(v)
            if not replaced and not update_only and u_str:
                new_dict.setdefault(u_str, []).append(new_copy)
            return new_dict

        items = cls._atc_list_from_container(raw)
        if u_str and i_str:
            for i, it in enumerate(items):
                if cls._atc_match_help_item(it, u_str, i_str):
                    items[i] = new_copy
                    return items
        if not update_only:
            items.append(new_copy)
        return items

    def _sync_alliance_treasure_from_response(
        self,
        subcmd: str,
        packet: Dict[str, Any],
        req_data: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Synchronizes allianceTreasureCtrl directly from CMD 2015 server responses matching Lua
        allianceTreasureCtrl_dec.lua:90-265:
          - 2015/1 (initData): full snapshot merge.
          - 2015/2 (reqReFreshRsp): updates otherInfo and treasureInfo.
          - 2015/3 (reqDigRsp): removes removeIndex from treasureInfo, adds newDigInfo to digListInfo, updates otherInfo.
          - 2015/4 (reqCallHelp): sets canCallHelp=False on matching digListInfo item on 0/620012/620011.
          - 2015/5 (reqHelpOtherRsp): updates canHelpList & helpInfo & otherInfo on err==0; refreshes or prunes canHelpList & closes shared chest on 620015/620011.
          - 2015/6 (reqReceiveRsp): removes claimed chest from digListInfo (type 1) or helpInfo & canHelpList (type 2) on 0 or 620015 (using req_data fallback) & closes shared chest.
          - 2015/7 (reqSpeedRsp): updates updateHelpInfo in canHelpList & helpInfo.
        """
        if subcmd not in ("1", "2", "3", "4", "5", "6", "7"):
            return False

        err_str = str(packet.get("err", "-1"))
        raw_rsp = packet.get("rspdata")
        if not isinstance(raw_rsp, dict):
            raw_rsp = packet.get("data")
        payload: Dict[str, Any] = raw_rsp if isinstance(raw_rsp, dict) else {}
        if "otherInfo" not in payload and isinstance(payload.get("allianceTreasureCtrl"), dict):
            payload = payload["allianceTreasureCtrl"]

        req = req_data if isinstance(req_data, dict) else {}
        if not payload and not req:
            return False

        atc = self.init_data.get("allianceTreasureCtrl")
        if not isinstance(atc, dict):
            atc = {}
            self.init_data["allianceTreasureCtrl"] = atc
        atc.pop("data", None)

        changed = False

        if subcmd == "1" and err_str == "0":
            for k in ("helpInfo", "canHelpList", "digListInfo", "otherInfo"):
                if k in payload and payload[k] is not None:
                    atc[k] = copy.deepcopy(payload[k])
                    if k == "canHelpList":
                        self._at_can_help_synced_mono = time.monotonic()
                    changed = True
            if payload.get("treasureInfo"):
                atc["treasureInfo"] = copy.deepcopy(payload["treasureInfo"])
                changed = True
            if changed:
                self._sync_closed_treasure_helps_from_atc(atc)
            return changed

        if subcmd == "2" and err_str == "0":
            if isinstance(payload.get("otherInfo"), dict):
                atc["otherInfo"] = copy.deepcopy(payload["otherInfo"])
                changed = True
            if "treasureInfo" in payload and payload["treasureInfo"] is not None:
                atc["treasureInfo"] = copy.deepcopy(payload["treasureInfo"])
                changed = True
            return changed

        if subcmd == "3" and err_str == "0":
            if payload.get("removeIndex") is not None:
                atc["treasureInfo"] = self._atc_del_by_index(atc.get("treasureInfo"), payload["removeIndex"])
                changed = True
            new_dig = payload.get("newDigInfo")
            if isinstance(new_dig, dict) and new_dig:
                atc["digListInfo"] = self._atc_upsert_by_index(atc.get("digListInfo"), new_dig)
                changed = True
            if isinstance(payload.get("otherInfo"), dict) and payload["otherInfo"]:
                atc["otherInfo"] = copy.deepcopy(payload["otherInfo"])
                changed = True
            if changed:
                self._sync_closed_treasure_helps_from_atc(atc)
            return changed

        if subcmd == "4" and err_str in ("0", "620012", "620011"):
            c_idx = payload.get("index") if payload.get("index") is not None else req.get("index")
            if c_idx is not None and "digListInfo" in atc:
                c_idx_s = str(c_idx).strip()
                dig_items = self._atc_list_from_container(atc.get("digListInfo"))
                updated = False
                for d_item in dig_items:
                    if str(d_item.get("index", "")).strip() == c_idx_s:
                        d_item["canCallHelp"] = False
                        updated = True
                        break
                if updated:
                    atc["digListInfo"] = dig_items
                    return True
            return False

        if subcmd == "5":
            if err_str == "0":
                new_help = payload.get("newHelpInfo")
                if isinstance(new_help, dict) and new_help:
                    if "canHelpList" in atc:
                        atc["canHelpList"] = self._atc_upsert_help_container(
                            atc.get("canHelpList"), new_help, update_only=True
                        )
                    atc["helpInfo"] = self._atc_upsert_help_container(
                        atc.get("helpInfo"), new_help, update_only=False
                    )
                    changed = True
                if isinstance(payload.get("otherInfo"), dict) and payload["otherInfo"]:
                    atc["otherInfo"] = copy.deepcopy(payload["otherInfo"])
                    changed = True
                if changed:
                    self._sync_closed_treasure_helps_from_atc(atc)
                return changed
            if err_str in ("620015", "620011"):
                h_uid = payload.get("helpedUid") if payload.get("helpedUid") is not None else (
                    payload.get("ownUid") if payload.get("ownUid") is not None else req.get("helpedUid")
                )
                h_idx = payload.get("helpedIndex") if payload.get("helpedIndex") is not None else (
                    payload.get("index") if payload.get("index") is not None else req.get("helpedIndex")
                )
                aid = self._resolve_live_aid()
                if aid > 0 and h_uid is not None and h_idx is not None:
                    mark_alliance_treasure_help_closed(
                        aid, h_uid, h_idx, now_ts=int(self.get_server_now())
                    )
                if "canHelpList" in payload and payload["canHelpList"] is not None:
                    atc["canHelpList"] = copy.deepcopy(payload["canHelpList"])
                    self._at_can_help_synced_mono = time.monotonic()
                    self._sync_closed_treasure_helps_from_atc(atc)
                    return True
                if h_uid is not None and h_idx is not None and "canHelpList" in atc:
                    atc["canHelpList"] = self._atc_del_help_container(atc.get("canHelpList"), h_uid, h_idx)
                    return True
            return False

        if subcmd == "6" and err_str in ("0", "620015"):
            raw_rtype = payload.get("removeReceiveType") if payload.get("removeReceiveType") is not None else req.get("receiveType", "")
            r_type = str(raw_rtype).strip()
            r_idx = payload.get("removeIndex") if payload.get("removeIndex") is not None else req.get("index")
            r_uid = payload.get("removeOwnUid") if payload.get("removeOwnUid") is not None else req.get("ownUid")
            aid = self._resolve_live_aid()
            eff_uid = r_uid if r_uid not in (None, "", 0, "0") else self._resolve_owner_uid()
            if aid > 0 and eff_uid and r_idx is not None:
                mark_alliance_treasure_help_closed(
                    aid, eff_uid, r_idx, now_ts=int(self.get_server_now())
                )
            if r_type == "1" and r_idx is not None:
                atc["digListInfo"] = self._atc_del_by_index(atc.get("digListInfo"), r_idx)
                return True
            if r_type == "2" and r_uid is not None and r_idx is not None:
                atc["helpInfo"] = self._atc_del_help_container(atc.get("helpInfo"), r_uid, r_idx)
                atc["canHelpList"] = self._atc_del_help_container(atc.get("canHelpList"), r_uid, r_idx)
                return True
            return False

        if subcmd == "7" and err_str == "0":
            upd_help = payload.get("updateHelpInfo")
            if isinstance(upd_help, dict) and upd_help:
                if "canHelpList" in atc:
                    atc["canHelpList"] = self._atc_upsert_help_container(
                        atc.get("canHelpList"), upd_help, update_only=True
                    )
                atc["helpInfo"] = self._atc_upsert_help_container(
                    atc.get("helpInfo"), upd_help, update_only=True
                )
                return True

        return False

    def _resolve_alliance_own_uid(self, ac: Dict[str, Any]) -> str:
        own_uid = self._resolve_owner_uid()
        if own_uid:
            return own_uid
        for m_key in ("memberinfo", "ownermemberinfo"):
            m_obj = ac.get(m_key)
            if isinstance(m_obj, dict):
                minfo = m_obj.get("minfo")
                if isinstance(minfo, dict) and minfo.get("uid") not in (None, "", 0, "0"):
                    return str(minfo["uid"]).strip()
        return ""

    def _reset_own_alliance_state(self, ac: Dict[str, Any]) -> None:
        """Clears own alliance state when quitting or being expelled (allianceNotifyHandle.lua:547-700)."""
        for drop_key in (
            "allianceInfo",
            "helplist",
            "sciencelist",
            "storeinfo",
            "itemshopinfo",
            "officerData",
            "largeRes",
            "flag",
            "buildData",
            "territoryData",
            "permissionData",
        ):
            ac.pop(drop_key, None)
        for m_key in ("memberinfo", "ownermemberinfo"):
            m_obj = ac.get(m_key)
            if isinstance(m_obj, dict) and isinstance(m_obj.get("minfo"), dict):
                m_obj["minfo"]["aid"] = 0
        lord_root = self.init_data.get("lord")
        if isinstance(lord_root, dict) and "alliance" in lord_root:
            lord_root["alliance"] = 0
        lord_ctrl = self.init_data.get("lordInfoCtrl")
        if isinstance(lord_ctrl, dict):
            for sub_k in ("base", "lordInfo"):
                sub_d = lord_ctrl.get(sub_k)
                if isinstance(sub_d, dict) and "abbr" in sub_d:
                    sub_d["abbr"] = ""

    def _apply_own_alliance_member(self, ac: Dict[str, Any], m_entry: Any, eff_uid: str, require_uid_match: bool) -> bool:
        """Updates allianceCtrl.memberinfo strictly when m_entry belongs to this castle's UID."""
        if not isinstance(m_entry, dict):
            return False
        minfo = m_entry.get("minfo") if isinstance(m_entry.get("minfo"), dict) else (m_entry if "playerHonor" in m_entry or "aid" in m_entry else None)
        uinfo = m_entry.get("uinfo") if isinstance(m_entry.get("uinfo"), dict) else None
        if not isinstance(minfo, dict) and not isinstance(uinfo, dict):
            return False

        entry_uid = ""
        if isinstance(minfo, dict) and minfo.get("uid") not in (None, "", 0, "0"):
            entry_uid = str(minfo["uid"]).strip()
        elif isinstance(uinfo, dict) and uinfo.get("uid") not in (None, "", 0, "0"):
            entry_uid = str(uinfo["uid"]).strip()

        if eff_uid:
            if entry_uid and entry_uid != eff_uid:
                return False
            if require_uid_match and not entry_uid:
                return False
        elif require_uid_match:
            return False

        member_slot = ac.get("memberinfo")
        if not isinstance(member_slot, dict):
            member_slot = {}
            ac["memberinfo"] = member_slot

        if isinstance(minfo, dict):
            cur_minfo = member_slot.get("minfo")
            if isinstance(cur_minfo, dict):
                cur_minfo.update(copy.deepcopy(minfo))
            else:
                member_slot["minfo"] = copy.deepcopy(minfo)
            owner_slot = ac.get("ownermemberinfo")
            if isinstance(owner_slot, dict) and isinstance(owner_slot.get("minfo"), dict):
                owner_uid = str(owner_slot["minfo"].get("uid") or "").strip()
                if not owner_uid or not entry_uid or owner_uid == entry_uid:
                    owner_slot["minfo"].update(copy.deepcopy(minfo))

        if isinstance(uinfo, dict):
            cur_uinfo = member_slot.get("uinfo")
            if isinstance(cur_uinfo, dict):
                cur_uinfo.update(copy.deepcopy(uinfo))
            else:
                member_slot["uinfo"] = copy.deepcopy(uinfo)

        return True

    def _handle_notify_alliance(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_ALLIANCE_UPDATE (3) matching Lua allianceNotifyHandle:notifyHandle
        (allianceNotifyHandle.lua:21-700):
          - Updates own member wallet (`minfo.playerHonor`, `aid`, `donateCD`) from `somemember` / `member`
            strictly filtered by own castle UID.
          - Updates `storeinfo` / `itemshopinfo` (`event_alliance_store_success`).
          - Updates `sciencelist` (`scienceinfo` and `event_alliance_science_change`).
          - Updates `helplist` (`add` / `help_one` / `help_all` / `del`).
          - Resets alliance membership on own `quit_alliance` (`cid == own_uid`) or `expel_member` (`uid == own_uid`).
        """
        items = (
            notify_data
            if isinstance(notify_data, list)
            else ([notify_data] if isinstance(notify_data, dict) else [])
        )
        ac = self.init_data.get("allianceCtrl")
        if not isinstance(ac, dict):
            ac = {}
            self.init_data["allianceCtrl"] = ac

        eff_uid = self._resolve_alliance_own_uid(ac)

        for ev in items:
            if not isinstance(ev, dict):
                continue
            ev_name = str(ev.get("eventName") or "").strip()

            # 1. Own quit or expulsion
            if ev_name == "event_alliance_quit_alliance_success":
                cid_s = str(ev.get("cid") or "").strip()
                if eff_uid and cid_s == eff_uid:
                    self._reset_own_alliance_state(ac)
                    continue
            elif ev_name == "event_alliance_expel_member_success":
                kicked_s = str(ev.get("uid") or "").strip()
                if eff_uid and kicked_s == eff_uid:
                    self._reset_own_alliance_state(ac)
                    continue

            # 2. Help list incremental events
            if ev_name == "event_alliance_add_helpinfo_success":
                h_data = ev.get("helpData")
                if isinstance(h_data, dict):
                    h_list = ac.get("helplist")
                    if not isinstance(h_list, list):
                        h_list = []
                        ac["helplist"] = h_list
                    h_id = str(h_data.get("id") or h_data.get("helpId") or "")
                    replaced = False
                    if h_id:
                        for idx, cur_h in enumerate(h_list):
                            if isinstance(cur_h, dict) and str(cur_h.get("id") or cur_h.get("helpId") or "") == h_id:
                                h_list[idx] = copy.deepcopy(h_data)
                                replaced = True
                                break
                    if not replaced:
                        h_list.append(copy.deepcopy(h_data))
                continue

            if ev_name in ("event_alliance_help_member_success", "event_alliance_help_all_success"):
                upd_items = (
                    [ev.get("helpData")]
                    if ev_name == "event_alliance_help_member_success" and isinstance(ev.get("helpData"), dict)
                    else (ev.get("helplist") if isinstance(ev.get("helplist"), list) else [])
                )
                h_list = ac.get("helplist")
                if isinstance(h_list, list) and upd_items:
                    for h_data in upd_items:
                        if not isinstance(h_data, dict):
                            continue
                        h_id = str(h_data.get("id") or h_data.get("helpId") or "")
                        if not h_id:
                            continue
                        for idx, cur_h in enumerate(h_list):
                            if isinstance(cur_h, dict) and str(cur_h.get("id") or cur_h.get("helpId") or "") == h_id:
                                cur_h.update(copy.deepcopy(h_data))
                                break
                continue

            if ev_name == "event_alliance_del_help_data_success":
                del_uid = str(ev.get("uid") or "").strip()
                del_qtp = ev.get("queueTp")
                h_list = ac.get("helplist")
                if del_uid and isinstance(h_list, list):
                    if del_qtp is not None:
                        qtp_s = str(del_qtp).strip()
                        ac["helplist"] = [
                            h for h in h_list
                            if not (
                                isinstance(h, dict)
                                and str(h.get("uid") or "").strip() == del_uid
                                and str(h.get("queueTp") or "").strip() == qtp_s
                            )
                        ]
                    else:
                        ac["helplist"] = [
                            h for h in h_list
                            if not (isinstance(h, dict) and str(h.get("uid") or "").strip() == del_uid)
                        ]
                continue

            # 3. Member updates (somemember / member) — strictly isolated to own UID
            for m_field in ("somemember", "member"):
                raw_members = ev.get(m_field)
                if isinstance(raw_members, list):
                    m_iter = raw_members
                elif isinstance(raw_members, dict):
                    m_iter = list(raw_members.values())
                else:
                    continue
                for one_m in m_iter:
                    if self._apply_own_alliance_member(ac, one_m, eff_uid, require_uid_match=True):
                        if not eff_uid:
                            eff_uid = self._resolve_alliance_own_uid(ac)

            # 4. Alliance property / metadata
            alliance_data = ev.get("alliance") if isinstance(ev.get("alliance"), dict) else ev.get("property")
            if isinstance(alliance_data, dict):
                ainfo = ac.get("allianceInfo")
                if not isinstance(ainfo, dict):
                    ainfo = {}
                    ac["allianceInfo"] = ainfo
                if "property" in alliance_data and isinstance(alliance_data["property"], dict):
                    smart_deep_merge(ainfo, alliance_data, in_place=True)
                else:
                    prop = ainfo.get("property")
                    if isinstance(prop, dict):
                        prop.update(copy.deepcopy(alliance_data))
                    else:
                        ainfo["property"] = copy.deepcopy(alliance_data)

            if ev.get("leadername") is not None:
                ac["leaderName"] = ev["leadername"]
            if ev.get("totalpower") is not None:
                ac["totalBattle"] = ev["totalpower"]
            if isinstance(ev.get("leaderPos"), dict):
                ac["leaderPos"] = copy.deepcopy(ev["leaderPos"])

            # 5. Alliance store stock & science list
            if isinstance(ev.get("storeinfo"), dict):
                ac["storeinfo"] = copy.deepcopy(ev["storeinfo"])
            if isinstance(ev.get("itemshopinfo"), dict):
                ac["itemshopinfo"] = copy.deepcopy(ev["itemshopinfo"])
            if isinstance(ev.get("scienceinfo"), dict):
                ac["sciencelist"] = copy.deepcopy(ev["scienceinfo"])
            if isinstance(ev.get("helplist"), list):
                ac["helplist"] = copy.deepcopy(ev["helplist"])

            if ev_name == "event_alliance_science_change":
                ret_sci = ev.get("retdata")
                sci_entries = (
                    list(ret_sci.values())
                    if isinstance(ret_sci, dict)
                    else (ret_sci if isinstance(ret_sci, list) else [])
                )
                scilist_map = (ac.get("sciencelist") or {}).get("scilist") if isinstance(ac.get("sciencelist"), dict) else None
                if isinstance(scilist_map, dict) and sci_entries:
                    for s_upd in sci_entries:
                        if not isinstance(s_upd, dict) or s_upd.get("id") is None:
                            continue
                        sid_s = str(s_upd["id"])
                        for cat_list in scilist_map.values():
                            if not isinstance(cat_list, list):
                                continue
                            for s_item in cat_list:
                                if isinstance(s_item, dict) and str(s_item.get("id")) == sid_s:
                                    s_item.update(copy.deepcopy(s_upd))
                                    break

    def _sync_alliance_from_response(self, subcmd: str, packet: Dict[str, Any]) -> bool:
        """
        Synchronizes allianceCtrl passively from CMD 1010 responses:
          - 1010/1  (initDataRsp -> allianceInfo, memberinfo, helplist, sciencelist)
          - 1010/39 (AllianceStoreDataRsp -> storeinfo = retdata.itemlist)
          - 1010/48 & 1010/50 (DonateSciRsp / CleanDonateSciCDRsp -> memberinfo.minfo = retdata.memberinfo)
          - 1010/75 (getAllianceScienceRsp -> sciencelist = retdata)
          - 1010/81 (donateInfo -> merges donateCount, donateGlodCount, donateResCountCheckTime into minfo)
        """
        if subcmd not in ("1", "39", "48", "50", "75", "81"):
            return False
        p_data = packet.get("data")
        if not isinstance(p_data, dict):
            return False
        retdata = p_data.get("retdata") if isinstance(p_data.get("retdata"), dict) else p_data
        if not isinstance(retdata, dict):
            return False

        ac = self.init_data.get("allianceCtrl")
        if not isinstance(ac, dict):
            ac = {}
            self.init_data["allianceCtrl"] = ac

        if subcmd == "1":
            smart_deep_merge(ac, retdata, in_place=True)
            return True

        if subcmd == "39":
            if isinstance(retdata.get("itemlist"), dict):
                ac["storeinfo"] = copy.deepcopy(retdata["itemlist"])
                if isinstance(retdata.get("inselllist"), dict):
                    ac["itemshopinfo"] = copy.deepcopy(retdata["inselllist"])
                return True
            return False

        if subcmd in ("48", "50"):
            m_info = retdata.get("memberinfo")
            if isinstance(m_info, dict) and m_info:
                eff_uid = self._resolve_alliance_own_uid(ac)
                wrapped = m_info if "minfo" in m_info else {"minfo": m_info}
                return self._apply_own_alliance_member(ac, wrapped, eff_uid, require_uid_match=False)

        if subcmd == "75":
            if isinstance(retdata.get("scilist"), dict):
                ac["sciencelist"] = copy.deepcopy(retdata)
                return True
            return False

        if subcmd == "81":
            donate_fields = {
                k: retdata[k]
                for k in ("donateCount", "donateGlodCount", "donateResCountCheckTime")
                if k in retdata and retdata[k] is not None
            }
            if donate_fields:
                eff_uid = self._resolve_alliance_own_uid(ac)
                return self._apply_own_alliance_member(ac, {"minfo": donate_fields}, eff_uid, require_uid_match=False)

        return False

    def _sync_savings_bank_from_response(self, subcmd: str, packet: Dict[str, Any]) -> bool:
        """
        Synchronizes savingsBankAgCtrl from CMD 6023 responses when err == '0'.
        Matches Lua savingBankCtrl.lua:
          - 6023/1 (saveRsp, L76-79): sets self.data.slip = rsp.data.slip
          - 6023/2 (drawRsp, L102-106): clears self.data.slip = nil
        """
        if subcmd not in ("1", "2"):
            return False

        sb = self.init_data.get("savingsBankAgCtrl")
        if not isinstance(sb, dict):
            sb = {}
            self.init_data["savingsBankAgCtrl"] = sb

        if subcmd == "2":
            sb.pop("slip", None)
            return True

        p_data = packet.get("data")
        if not isinstance(p_data, dict):
            return False
        retdata = p_data.get("retdata") if isinstance(p_data.get("retdata"), dict) else p_data
        if not isinstance(retdata, dict):
            return False

        slip = retdata.get("slip")
        if isinstance(slip, dict):
            sb["slip"] = copy.deepcopy(slip)
            return True
        return False

    def _sync_new_escort_from_response(self, subcmd: str, packet: Dict[str, Any]) -> bool:
        """
        Synchronizes newEscortAgCtrl from CMD 3139 responses matching Lua activity_9001304_Ctrl.lua:
          - 3139/1 (startEscort): updates buildTimes/curCargo/escortNum; also records daily limit if LIMIT_MAX.
          - 3139/4, 3139/14 (handle events): marks pending option==0 events handled and merges buffs.
          - 3139/5 (plunder): updates plunderNum.
          - 3139/6 (lookMyCarriage): updates buildTimes/curCargo from myCarriage.
          - 3139/7 (claimReward): clears isFinishEscort/escortReward, sets isClaimedReward=True.
        """
        if subcmd not in ("1", "4", "5", "6", "7", "14"):
            return False

        err_str = str(packet.get("err", "-1"))
        ne = self.init_data.get("newEscortAgCtrl")
        if not isinstance(ne, dict):
            ne = {}
            self.init_data["newEscortAgCtrl"] = ne

        if err_str != "0":
            if subcmd == "1" and "LIMIT_MAX" in err_str:
                try:
                    cur_num = int(ne.get("escortNum", 0) or 0)
                except (TypeError, ValueError):
                    cur_num = 0
                ne["escortNum"] = max(cur_num, 3)
                return True
            return False

        p_data = packet.get("data")
        if not isinstance(p_data, dict):
            return False
        retdata = p_data.get("retdata") if isinstance(p_data.get("retdata"), dict) else p_data
        if not isinstance(retdata, dict):
            return False

        if subcmd == "1":
            my_c = retdata.get("myCarriage")
            if isinstance(my_c, dict):
                for k in ("buildTimes", "curCargo", "armyid", "heros", "pets"):
                    if k in my_c and my_c[k] is not None:
                        ne[k] = copy.deepcopy(my_c[k])
            if "escortNum" in retdata and retdata["escortNum"] is not None:
                ne["escortNum"] = retdata["escortNum"]
            else:
                try:
                    ne["escortNum"] = int(ne.get("escortNum", 0) or 0) + 1
                except (TypeError, ValueError):
                    ne["escortNum"] = 1
            ne["isFinishEscort"] = False
            ne["isClaimedReward"] = False
            if isinstance(retdata.get("buffs"), dict):
                buffs = ne.setdefault("buffs", {})
                if isinstance(buffs, dict):
                    smart_deep_merge(buffs, retdata["buffs"], in_place=True)
            return True

        if subcmd == "6":
            my_c = retdata.get("myCarriage")
            changed = False
            if isinstance(my_c, dict):
                for k in ("buildTimes", "curCargo", "armyid", "heros", "pets"):
                    if k in my_c and my_c[k] is not None:
                        ne[k] = copy.deepcopy(my_c[k])
                        changed = True
            for k in ("escortNum", "isFinishEscort", "isClaimedReward"):
                if k in retdata:
                    ne[k] = copy.deepcopy(retdata[k])
                    changed = True
            return changed

        if subcmd == "7":
            ne["isFinishEscort"] = False
            ne["escortReward"] = {}
            ne["isClaimedReward"] = bool(retdata.get("isClaimedReward", True))
            for k in ("reinforceNum", "reinfoceNum", "plunderNum"):
                if k in retdata and retdata[k] is not None:
                    ne[k] = retdata[k]
            if isinstance(retdata.get("buffs"), dict):
                buffs = ne.setdefault("buffs", {})
                if isinstance(buffs, dict):
                    smart_deep_merge(buffs, retdata["buffs"], in_place=True)
            return True

        if subcmd in ("4", "14"):
            existing_events = ne.get("events")
            if isinstance(existing_events, list):
                for ev in existing_events:
                    if isinstance(ev, dict):
                        try:
                            opt = int(ev.get("option", 0) or 0)
                        except (TypeError, ValueError):
                            opt = 0
                        if opt == 0:
                            ev["option"] = 1
            if isinstance(retdata.get("buffs"), dict):
                buffs = ne.setdefault("buffs", {})
                if isinstance(buffs, dict):
                    smart_deep_merge(buffs, retdata["buffs"], in_place=True)
            return True

        if subcmd == "5":
            if "plunderNum" in retdata and retdata["plunderNum"] is not None:
                ne["plunderNum"] = retdata["plunderNum"]
                return True
            return False

        return False

    def _handle_notify_new_escort(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_NEW_ESCORT (1111) matching Lua activity_9001304_Ctrl.lua.
        """
        ne = self.init_data.setdefault("newEscortAgCtrl", {})
        if not isinstance(ne, dict):
            ne = {}
            self.init_data["newEscortAgCtrl"] = ne

        for item in self._normalize_notify_items(notify_data, "subType"):
            sub_type = str(item.get("subType", "") or "")
            if sub_type == "events":
                ev = item.get("event")
                if isinstance(ev, dict):
                    ev_list = ne.setdefault("events", [])
                    if not isinstance(ev_list, list):
                        ev_list = []
                        ne["events"] = ev_list
                    ev_id = ev.get("id")
                    replaced = False
                    if ev_id is not None:
                        for idx, cur in enumerate(ev_list):
                            if isinstance(cur, dict) and cur.get("id") == ev_id:
                                ev_list[idx] = copy.deepcopy(ev)
                                replaced = True
                                break
                    if not replaced:
                        ev_list.append(copy.deepcopy(ev))
                elif isinstance(item.get("events"), list):
                    ne["events"] = copy.deepcopy(item["events"])
            elif sub_type == "finish":
                ne["isFinishEscort"] = True
                ne["isClaimedReward"] = bool(item.get("isClaimedReward", False))
                if "escortReward" in item:
                    ne["escortReward"] = copy.deepcopy(item["escortReward"])
                if "buildTimes" in item:
                    ne["buildTimes"] = copy.deepcopy(item["buildTimes"])
            elif sub_type == "newday":
                ne["escortNum"] = item.get("escortNum", 0)
                ne["plunderNum"] = item.get("plunderNum", 0)
                ne["reinforceNum"] = item.get("reinforceNum", 0)
                ne["reinfoceNum"] = item.get("reinfoceNum", 0)
                if "freeRefreshNum" in item:
                    ne["freeRefreshNum"] = item["freeRefreshNum"]
            elif sub_type == "newActivity":
                ne.clear()
                ne.update({
                    "escortNum": 0,
                    "isFinishEscort": False,
                    "isClaimedReward": False,
                    "events": [],
                    "buildTimes": [],
                    "buffs": {},
                })
                for k, v in item.items():
                    if k != "subType":
                        ne[k] = copy.deepcopy(v)
            elif sub_type == "buffs":
                buffs = ne.setdefault("buffs", {})
                if not isinstance(buffs, dict):
                    buffs = {}
                    ne["buffs"] = buffs
                payload = item.get("buffs") if isinstance(item.get("buffs"), dict) else {
                    k: v for k, v in item.items() if k != "subType"
                }
                if isinstance(payload, dict) and payload:
                    smart_deep_merge(buffs, payload, in_place=True)
            else:
                payload = {k: v for k, v in item.items() if k != "subType"}
                if payload:
                    smart_deep_merge(ne, payload, in_place=True)

    def _handle_notify_king_group_aty(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_KING_GROUP_ATY (1038) for activity 9001304 (NEW_TREASURE_ESCORT).
        State 2 (ACTIVE) or 4 (FINISH) resets newEscortAgCtrl cleanly.
        """
        for item in self._normalize_notify_items(notify_data, "id"):
            if str(item.get("id", "")) == "9001304" and str(item.get("state", "")) in ("2", "4"):
                ne = self.init_data.setdefault("newEscortAgCtrl", {})
                if not isinstance(ne, dict):
                    ne = {}
                    self.init_data["newEscortAgCtrl"] = ne
                ne.clear()
                ne.update({
                    "escortNum": 0,
                    "isFinishEscort": False,
                    "isClaimedReward": False,
                    "events": [],
                    "buildTimes": [],
                    "buffs": {},
                })

    def _handle_notify_meritorious(self, notify_data: Any) -> None:
        """Synchronizes NOTIFY_MERITORIOUS_TASK (1070)."""
        data_block = notify_data[0] if (isinstance(notify_data, list) and notify_data) else notify_data
        if not isinstance(data_block, dict):
            return

        merit = self.init_data.setdefault("meritoriousTaskCtrl", {})
        flag = data_block.get("flag")
        payload = data_block.get("data", {})

        if flag == "base" and isinstance(payload, dict):
            smart_deep_merge(merit, payload, in_place=True)
        elif flag == "task" and isinstance(payload, dict):
            add_tasks = payload.get("add", {})
            if isinstance(add_tasks, dict):
                smart_deep_merge(merit, add_tasks, in_place=True)
            remove_tasks = payload.get("remove", {})
            if isinstance(remove_tasks, dict):
                for category, task_map in remove_tasks.items():
                    target_cat = merit.get(category)
                    if isinstance(target_cat, dict) and isinstance(task_map, dict):
                        for tid in task_map.keys():
                            target_cat.pop(str(tid), None)

    def _handle_notify_hero_voyage(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_HERO_VOYAGE (1000209) matching Lua heroDelegateTravelCtrl:notifyNotifyAntiqueRoad
        (heroDelegateTravelCtrl_dec.lua:220-234): full snapshot replacement (`self.data = event.data[1]`)
        so daily resets carrying `voyageCount: {}` clear stale counts cleanly.
        """
        items = notify_data if isinstance(notify_data, list) else [notify_data]
        for item in items:
            if not isinstance(item, dict):
                continue
            payload = item.get("heroVoyageAgCtrl") if isinstance(item.get("heroVoyageAgCtrl"), dict) else item
            if isinstance(payload, dict) and payload:
                self.init_data["heroVoyageAgCtrl"] = copy.deepcopy(payload)

    def _handle_notify_boe_dynamic_bag(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_BOE_DYNAMIC_BAG (1029) matching Lua boeBagCtrl:onNotify
        (boeBagCtrl_dec.lua:88-183):
          - addItems: inserts/replaces items by nDynamicId in boeBagCtrl[str(bagType)].
          - delItem: prunes items whose nDynamicId is in arrayDynamicId.
          - updateItem: updates/replaces items from arrBagCell by nDynamicId.
          - replaceItemId: replaces stBagCell by nDynamicId.
        """
        boe_bag = self.init_data.get("boeBagCtrl")
        if not isinstance(boe_bag, dict):
            boe_bag = {}
            self.init_data["boeBagCtrl"] = boe_bag

        def _extract_dy_id(obj: Any) -> str:
            if not isinstance(obj, dict):
                return ""
            raw = obj.get("nDynamicId")
            if raw is None:
                raw = obj.get("dynamicId")
            return str(raw).strip() if raw not in (None, "") else ""

        def _to_item_list(raw_entries: Any) -> List[Dict[str, Any]]:
            if isinstance(raw_entries, list):
                return [copy.deepcopy(x) for x in raw_entries if isinstance(x, dict)]
            if isinstance(raw_entries, dict):
                return [copy.deepcopy(v) for v in raw_entries.values() if isinstance(v, dict)]
            return []

        for content in self._normalize_notify_items(notify_data, "notifyType"):
            notify_type = str(content.get("notifyType", "")).strip()
            raw_bag_type = content.get("bagType")
            if raw_bag_type is None or str(raw_bag_type).strip() == "":
                continue
            bag_key = str(raw_bag_type).strip()

            cur_raw = boe_bag.get(bag_key)
            if cur_raw is None and bag_key.isdigit() and int(bag_key) in boe_bag:
                cur_raw = boe_bag.pop(int(bag_key))
            cur_list = _to_item_list(cur_raw)

            if notify_type == "addItems":
                added = _to_item_list(content.get("arrayItems"))
                index_by_dy = {_extract_dy_id(it): i for i, it in enumerate(cur_list) if _extract_dy_id(it)}
                for entry in added:
                    dy = _extract_dy_id(entry)
                    if dy and dy in index_by_dy:
                        cur_list[index_by_dy[dy]] = entry
                    else:
                        cur_list.append(entry)
                        if dy:
                            index_by_dy[dy] = len(cur_list) - 1
                boe_bag[bag_key] = cur_list

            elif notify_type == "delItem":
                raw_del = content.get("arrayDynamicId")
                if isinstance(raw_del, list):
                    del_vals = raw_del
                elif isinstance(raw_del, dict):
                    del_vals = list(raw_del.values())
                elif raw_del is not None:
                    del_vals = [raw_del]
                else:
                    del_vals = []
                del_ids = {str(x).strip() for x in del_vals if x is not None and str(x).strip() != ""}
                if del_ids:
                    boe_bag[bag_key] = [it for it in cur_list if _extract_dy_id(it) not in del_ids]

            elif notify_type == "updateItem":
                updated = _to_item_list(content.get("arrBagCell"))
                index_by_dy = {_extract_dy_id(it): i for i, it in enumerate(cur_list) if _extract_dy_id(it)}
                for cell in updated:
                    dy = _extract_dy_id(cell)
                    if dy and dy in index_by_dy:
                        cur_list[index_by_dy[dy]] = cell
                    else:
                        cur_list.append(cell)
                        if dy:
                            index_by_dy[dy] = len(cur_list) - 1
                boe_bag[bag_key] = cur_list

            elif notify_type == "replaceItemId":
                cell = content.get("stBagCell")
                if isinstance(cell, dict):
                    cell_copy = copy.deepcopy(cell)
                    dy = _extract_dy_id(cell_copy)
                    replaced = False
                    if dy:
                        for i, it in enumerate(cur_list):
                            if _extract_dy_id(it) == dy:
                                cur_list[i] = cell_copy
                                replaced = True
                                break
                    if not replaced:
                        cur_list.append(cell_copy)
                    boe_bag[bag_key] = cur_list

    # ──────────────────────────────────────────────────────────────────────────
    # Memory Readiness Gate

    def _handle_notify_universal_task(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_UNIVERSAL_TASK (1025) matching Lua taskCtrl:updateTaskData
        and meritCtrl:updateTaskData:
          - Matches each entry's dynamicId (or fallback task id) against
            meritoriousTaskCtrl.taskData (and tasks list if present).
          - Updates status, cNum, lNum, startTime in place.
        """
        items = (
            notify_data
            if isinstance(notify_data, list)
            else ([notify_data] if isinstance(notify_data, dict) else [])
        )
        merit = self.init_data.get("meritoriousTaskCtrl")
        if not isinstance(merit, dict):
            return

        task_data = merit.get("taskData")
        tasks_list = merit.get("tasks")

        for entry in items:
            if not isinstance(entry, dict):
                continue
            td = entry.get("data") if isinstance(entry.get("data"), dict) else entry
            if not isinstance(td, dict):
                continue

            raw_dyn = td.get("dynamicId")
            dyn_str = str(raw_dyn).strip() if raw_dyn not in (None, "") else ""
            raw_id = td.get("id") or td.get("taskId")
            id_str = str(raw_id).strip() if raw_id not in (None, "") else ""

            def _apply_task_fields(target_obj: Dict[str, Any]) -> None:
                for field in ("status", "cNum", "lNum", "startTime", "id", "dynamicId"):
                    if field in td and td[field] is not None:
                        target_obj[field] = td[field]

            # 1. Update meritoriousTaskCtrl.taskData (primary dict keyed by quest id)
            if isinstance(task_data, dict):
                matched = False
                if dyn_str:
                    for q_obj in task_data.values():
                        if isinstance(q_obj, dict) and str(q_obj.get("dynamicId", "")).strip() == dyn_str:
                            _apply_task_fields(q_obj)
                            matched = True
                            break
                if not matched and id_str and id_str in task_data and isinstance(task_data[id_str], dict):
                    q_obj = task_data[id_str]
                    existing_dyn = str(q_obj.get("dynamicId", "")).strip()
                    if not dyn_str or not existing_dyn or existing_dyn == dyn_str:
                        _apply_task_fields(q_obj)

            # 2. Update legacy meritoriousTaskCtrl.tasks if present
            if isinstance(tasks_list, list):
                for q_obj in tasks_list:
                    if not isinstance(q_obj, dict):
                        continue
                    q_dyn = str(q_obj.get("dynamicId", "")).strip()
                    q_id = str(q_obj.get("id") or q_obj.get("taskId") or "").strip()
                    if (dyn_str and q_dyn == dyn_str) or (id_str and q_id == id_str and (not dyn_str or not q_dyn)):
                        _apply_task_fields(q_obj)
                        break

    def _handle_notify_shop(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_SHOP (23) matching Lua storesCtrl:updateDataRsp:
          - 'reset' / 'open': marks isOpen=True and updates shopItemArray, refreshGold,
            refreshTimes, bestShopItem, nextRefreshTime, hasBuyBest (and actStatus on 'open').
          - 'close': resets storesCtrl state.
          - 'actBegin' / 'actEnd': toggles actStatus.
        """
        items = (
            notify_data
            if isinstance(notify_data, list)
            else ([notify_data] if isinstance(notify_data, dict) else [])
        )
        stores = self.init_data.setdefault("storesCtrl", {})
        if not isinstance(stores, dict):
            stores = {}
            self.init_data["storesCtrl"] = stores

        for item in items:
            if not isinstance(item, dict):
                continue
            notify_type = str(item.get("notifyType", ""))
            if notify_type in ("reset", "open"):
                stores["isOpen"] = True
                for k in ("refreshGold", "refreshTimes", "shopItemArray", "bestShopItem", "nextRefreshTime", "hasBuyBest"):
                    if k in item:
                        stores[k] = copy.deepcopy(item[k])
                if notify_type == "open" and "actStatus" in item:
                    stores["actStatus"] = bool(item["actStatus"])
            elif notify_type == "close":
                stores.clear()
                stores.update({
                    "isOpen": False,
                    "refreshTimes": 0,
                    "refreshGold": 0,
                    "shopItemArray": [],
                    "bestShopItem": None,
                    "nextRefreshTime": None,
                    "actStatus": False,
                })
            elif notify_type == "actBegin":
                stores["actStatus"] = True
            elif notify_type == "actEnd":
                stores["actStatus"] = False

    def _handle_notify_god_beast(self, notify_data: Any) -> None:
        """Synchronizes NOTIFY_GOD_BEAST (103) matching Lua godBeastCtrl:notifyUpdate."""
        retdata = notify_data[0] if (isinstance(notify_data, list) and notify_data) else notify_data
        if not isinstance(retdata, dict):
            return

        gb_ctrl = self.init_data.get("godBeastCtrl")
        if not isinstance(gb_ctrl, dict):
            gb_ctrl = {}
            self.init_data["godBeastCtrl"] = gb_ctrl

        gb_data = gb_ctrl.get("godbeastdata")
        if not isinstance(gb_data, dict):
            gb_data = {}
            gb_ctrl["godbeastdata"] = gb_data

        gb_person = gb_ctrl.get("godbeastperson")
        if not isinstance(gb_person, dict):
            gb_person = {}
            gb_ctrl["godbeastperson"] = gb_person

        for k in ("restrainArmy", "queue", "index", "curStage"):
            if k in retdata and retdata[k] is not None:
                gb_data[k] = copy.deepcopy(retdata[k])

        for k in ("score", "attackNum", "buyAtkCount", "redPoint"):
            if k in retdata and retdata[k] is not None:
                gb_person[k] = copy.deepcopy(retdata[k])

        if "status" in retdata and retdata["status"] is not None:
            gb_data["status"] = retdata["status"]
            gb_person["score"] = 0
            gb_person["rewardStatus"] = {}
            gb_person["attackNum"] = 0
            gb_person["buyAtkCount"] = 0

    @staticmethod
    def _normalize_notify_items(notify_data: Any, marker_key: str) -> List[Dict[str, Any]]:
        """Normalizes notifyData into a list of dict items (list, single dict containing marker_key, or keyed dict)."""
        if isinstance(notify_data, list):
            return [x for x in notify_data if isinstance(x, dict)]
        if isinstance(notify_data, dict):
            if marker_key in notify_data:
                return [notify_data]
            return [x for x in notify_data.values() if isinstance(x, dict)]
        return []

    def _get_lord_skill_ctrl(self) -> Dict[str, Any]:
        ls = self.init_data.setdefault("lordSkillCtrl", {})
        if not isinstance(ls, dict):
            ls = {}
            self.init_data["lordSkillCtrl"] = ls
        return ls

    def _handle_notify_lord_skill(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_LORD_SKILL (1032) matching Lua lordSkillCtrl:notifySpecialUpdate:
          - notifyType 'cd': refreshSkillCD -> CDData[skillID] = {beginTime, CD, isWaitCB}
          - notifyType 'newAttrSkill': replaces newAttrSkill
          - notifyType 'skillExtInfo': merges skillinfo
        """
        ls = self._get_lord_skill_ctrl()
        for v in self._normalize_notify_items(notify_data, "notifyType"):
            n_type = v.get("notifyType")
            payload = v.get("data")
            if not isinstance(payload, dict):
                continue
            if n_type == "cd":
                cd_data = ls.setdefault("CDData", {})
                if not isinstance(cd_data, dict):
                    cd_data = {}
                    ls["CDData"] = cd_data
                for k, _v in payload.items():
                    if isinstance(_v, dict):
                        cd_data[str(k)] = {
                            "beginTime": _v.get("beginTime", 0),
                            "CD": _v.get("CD", 0),
                            "isWaitCB": bool(_v.get("isWaitCB", False)),
                        }
            elif n_type == "newAttrSkill":
                ls["newAttrSkill"] = copy.deepcopy(payload)
            elif n_type == "skillExtInfo":
                info = ls.setdefault("skillinfo", {})
                if not isinstance(info, dict):
                    info = {}
                    ls["skillinfo"] = info
                info.update(copy.deepcopy(payload))

    def _handle_notify_lord_skill_upgrade(self, notify_data: Any) -> None:
        """Synchronizes NOTIFY_LORD_SKILL_UPGRADE (1023) matching Lua lordSkillCtrl:notifyUpdate (set:initialize(data))."""
        ls = self._get_lord_skill_ctrl()
        sets = ls.setdefault("setListData", {})
        if not isinstance(sets, dict):
            sets = {}
            ls["setListData"] = sets
        for data in self._normalize_notify_items(notify_data, "setID"):
            if data.get("setID") is not None:
                sets[str(data["setID"])] = copy.deepcopy(data)

    def _handle_notify_vip(self, notify_data: Any) -> None:
        """Synchronizes NOTIFY_VIP (95) matching Lua vipCtrl:onNotifyVipDataUpdate."""
        vip = self.init_data.setdefault("vipCtrl", {})
        if not isinstance(vip, dict):
            vip = {}
            self.init_data["vipCtrl"] = vip
        for entry in self._normalize_notify_items(notify_data, "key"):
            key = entry.get("key")
            if key == "vipLvData":
                if entry.get("level") is not None:
                    vip["vipLv"] = entry["level"]
                if entry.get("vipPoint") is not None:
                    vip["vipPoint"] = entry["vipPoint"]
            elif key == "vipDailyGift":
                vip["dailyGiftFlag"] = False
            elif key == "vipShopCount":
                vip["shopLimit"] = {}
            elif key is None:
                smart_deep_merge(vip, entry, in_place=True)

    def _sync_lord_skill_from_response(self, subcmd: str, data: Dict[str, Any]) -> bool:
        """
        Synchronizes lordSkillCtrl directly from CMD 1002 responses matching Lua lordSkillCtrl RSP handlers:
          - 1002/20 upgradeSkillRsp, 1002/21 resetSkillSetRsp, 1002/22 useSkillRsp,
            1002/23 switchSkillSetRsp, 1002/24 setSkillSetTitleRsp.
        """
        if subcmd not in ("20", "21", "22", "23", "24"):
            return False
        ls = self._get_lord_skill_ctrl()

        if subcmd == "22":
            if data.get("skillID") is None:
                return False
            if "beginTime" in data or "CD" in data:
                cd_data = ls.setdefault("CDData", {})
                if not isinstance(cd_data, dict):
                    cd_data = {}
                    ls["CDData"] = cd_data
                cd_data[str(data["skillID"])] = {
                    "beginTime": data.get("beginTime", 0),
                    "CD": data.get("CD", 0),
                    "isWaitCB": bool(data.get("isWaitCB", False)),
                }
            new_attr = data.get("newAttrSkill")
            if isinstance(new_attr, dict) and new_attr:
                target = ls.setdefault("newAttrSkill", {})
                if not isinstance(target, dict):
                    target = {}
                    ls["newAttrSkill"] = target
                target.update(copy.deepcopy(new_attr))
            return True

        if data.get("setID") is None:
            return False
        set_id = str(data["setID"])

        if subcmd == "23":
            ls["activeSetID"] = set_id
            return True

        sets = ls.get("setListData")
        set_obj = sets.get(set_id) if isinstance(sets, dict) else None
        if not isinstance(set_obj, dict):
            return False

        if subcmd == "20":
            skill_id = data.get("skillID")
            try:
                add_lv = int(data.get("upgradeLevel", 1) or 0)
            except (TypeError, ValueError):
                add_lv = 0
            if skill_id is None or add_lv <= 0:
                return False
            lst = set_obj.setdefault("list", {})
            if not isinstance(lst, dict):
                lst = {}
                set_obj["list"] = lst
            lst[str(skill_id)] = int(lst.get(str(skill_id), 0) or 0) + add_lv
            set_obj["usedPoint"] = int(set_obj.get("usedPoint", 0) or 0) + add_lv
            return True
        if subcmd == "21":
            set_obj["usedPoint"] = 0
            set_obj["power"] = 0
            set_obj["list"] = {}
            return True
        if subcmd == "24" and "title" in data:
            set_obj["title"] = str(data["title"])
            return True
        return False

    def _sync_stores_from_response(self, subcmd: str, data: Dict[str, Any]) -> bool:
        """
        Synchronizes storesCtrl directly from CMD 1024 responses matching Lua storesCtrl:
          - 1024/1 (initStoresDataRsp)
          - 1024/2 (getRefreshStoresDataRsp)
          - 1024/3 (buyInDiscountRsp: replaces bought shopItemID with newShopItem)
        """
        if subcmd not in ("1", "2", "3"):
            return False

        stores = self.init_data.setdefault("storesCtrl", {})
        if not isinstance(stores, dict):
            stores = {}
            self.init_data["storesCtrl"] = stores

        if subcmd == "1":
            is_open = bool(data.get("isOpen", False))
            stores["isOpen"] = is_open
            if is_open:
                for k in ("refreshTimes", "refreshGold", "shopItemArray", "bestShopItem", "nextRefreshTime", "hasBuyBest"):
                    if k in data:
                        stores[k] = copy.deepcopy(data[k])
            return True

        if subcmd == "2":
            for k in ("refreshTimes", "refreshGold", "shopItemArray"):
                if k in data:
                    stores[k] = copy.deepcopy(data[k])
            return True

        if subcmd == "3":
            if "hasBuyBest" in data:
                stores["hasBuyBest"] = data["hasBuyBest"]
            bought_id = data.get("shopItemID")
            new_item = data.get("newShopItem")
            arr = stores.get("shopItemArray")
            if bought_id is not None and isinstance(arr, list):
                new_arr = list(arr)
                replaced = False
                for i, itm in enumerate(new_arr):
                    if isinstance(itm, dict) and str(itm.get("shopItemID")) == str(bought_id):
                        new_arr[i] = copy.deepcopy(new_item) if isinstance(new_item, dict) else {}
                        replaced = True
                        break
                if replaced:
                    stores["shopItemArray"] = new_arr
            return True

        return False

    # Official building <-> queueType mapping from armyLogic.lua:158-178 & queueTypeDef.lua:11-56
    _ARMY_BID_TO_QUEUE_TYPE: Dict[str, str] = {
        "206": "1202",  # Hospital
        "118": "1203",  # Infantry Barracks (Bubingying)
        "116": "1204",  # Cavalry Stables (Qibingying)
        "117": "1205",  # Archer Range (Gongbingying)
        "119": "1206",  # Chariot Workshop (Zhanchegongfang)
        "120": "1207",  # War Fortress (Zhanzhengbaolei)
        "302": "1208",  # Elite Palace
        "121": "1252",  # Drill Grounds
    }
    _ARMY_QUEUE_TYPE_TO_BID: Dict[str, str] = {
        "1203": "118",
        "1204": "116",
        "1205": "117",
        "1206": "119",
        "1207": "120",
        "1208": "302",
        "1252": "121",
    }
    _ARMY_TRAINING_QUEUE_TYPES: FrozenSet[str] = frozenset({
        "1203", "1204", "1205", "1206", "1207", "1208", "1252"
    })

    def _merge_army_info_dict(self, army_info: Dict[str, Any]) -> None:
        """Merges an official armyInfo dict into self.init_data['armyCtrl'] safely in-place."""
        army_ctrl = self.init_data.setdefault("armyCtrl", {})
        if not isinstance(army_ctrl, dict):
            army_ctrl = {}
            self.init_data["armyCtrl"] = army_ctrl
        for exact_key in ("totalArmy", "woundedArmy", "trainArmy", "singleTrainAddInfo"):
            if exact_key in army_info and army_info[exact_key] is not None:
                army_ctrl[exact_key] = copy.deepcopy(army_info[exact_key])
        smart_deep_merge(army_ctrl, army_info, in_place=True)

    def _add_ready_train_army(self, bid_str: str, armyid_str: str, add_count: int) -> None:
        """Matches Lua armyCtrl:addTrainArmy (armyCtrl_dec.lua:355-377)."""
        if add_count <= 0 or not bid_str or not armyid_str:
            return
        army_ctrl = self.init_data.setdefault("armyCtrl", {})
        if not isinstance(army_ctrl, dict):
            army_ctrl = {}
            self.init_data["armyCtrl"] = army_ctrl
        train_map = army_ctrl.setdefault("trainArmy", {})
        if not isinstance(train_map, dict):
            train_map = {}
            army_ctrl["trainArmy"] = train_map
        b_map = train_map.get(bid_str)
        if not isinstance(b_map, dict):
            b_map = {}
            train_map[bid_str] = b_map
        try:
            prev_cnt = int(float(b_map.get(armyid_str, 0) or 0))
        except (TypeError, ValueError):
            prev_cnt = 0
        b_map[armyid_str] = str(prev_cnt + add_count)

    def _update_army_table_delta(self, section_key: str, armyid_str: str, delta: int) -> None:
        """Matches Lua armyCtrl:updateArmyCount / updateWoundedArmy (armyCtrl_dec.lua:309-353)."""
        if delta == 0 or not armyid_str:
            return
        army_ctrl = self.init_data.setdefault("armyCtrl", {})
        if not isinstance(army_ctrl, dict):
            army_ctrl = {}
            self.init_data["armyCtrl"] = army_ctrl
        sec = army_ctrl.setdefault(section_key, {})
        if not isinstance(sec, dict):
            sec = {}
            army_ctrl[section_key] = sec
        try:
            cur_val = int(float(sec.get(armyid_str, 0) or 0))
        except (TypeError, ValueError):
            cur_val = 0
        new_val = cur_val + delta
        if new_val <= 0:
            sec.pop(armyid_str, None)
        else:
            sec[armyid_str] = str(new_val)

    def _sync_army_from_response(
        self,
        subcmd: str,
        packet: Dict[str, Any],
        req_data: Optional[Dict[str, Any]] = None,
    ) -> List[str]:
        """
        Synchronizes armyCtrl and queueCtrl (1203..1208, 1252) directly from CMD 1005 responses,
        matching Lua armyCtrl (armyCtrl_dec.lua:518-633, 691-738):
          - 1005/1 (initArmyDataRsp)
          - 1005/2 (trainArmyRsp: updates armyInfo + adds queue 1203..1208/1252 into queueCtrl)
          - 1005/3 (fireArmyRsp: deducts dismissed troops or applies armyInfo)
          - 1005/5 (getTrainArmyRsp: moves harvested trainArmy[bid] into totalArmy & clears finished queue)
        """
        touched: List[str] = []
        p_data = packet.get("data")
        if not isinstance(p_data, dict):
            return touched

        if subcmd == "1":
            if "armyCtrl" not in p_data and not (
                isinstance(p_data.get("retdata"), dict) and "armyCtrl" in p_data["retdata"]
            ):
                if any(k in p_data for k in ("totalArmy", "woundedArmy", "trainArmy")):
                    self._merge_army_info_dict(p_data)
                    touched.append("armyCtrl")
            return touched

        if subcmd == "2":
            army_info = p_data.get("armyInfo")
            if isinstance(army_info, dict):
                self._merge_army_info_dict(army_info)
                touched.append("armyCtrl")

            if p_data.get("bFirstTrain") is True and not isinstance(p_data.get("retdata"), dict):
                return touched

            retdata = (
                p_data.get("retdata")
                if isinstance(p_data.get("retdata"), dict)
                else (p_data if any(k in p_data for k in ("queuetype", "totaltime", "lefttime")) else None)
            )
            if not isinstance(retdata, dict):
                return touched

            req_d = req_data if isinstance(req_data, dict) else {}
            bid_str = str(p_data.get("bid") or retdata.get("bid") or req_d.get("bid") or "").strip()
            armyid_str = str(p_data.get("armyid") or retdata.get("armyid") or req_d.get("armyid") or "").strip()
            armycount_str = str(p_data.get("armycount") or retdata.get("armycount") or req_d.get("armycount") or "").strip()
            qt_str = str(retdata.get("queuetype") or self._ARMY_BID_TO_QUEUE_TYPE.get(bid_str, "")).strip()
            if not qt_str:
                return touched

            try:
                totaltime = float(retdata.get("totaltime", 0) or 0)
            except (TypeError, ValueError):
                totaltime = 0.0
            raw_left = retdata.get("lefttime")
            try:
                lefttime = float(raw_left) if raw_left is not None else totaltime
            except (TypeError, ValueError):
                lefttime = totaltime

            queue_ctrl = self.init_data.get("queueCtrl")
            if not isinstance(queue_ctrl, (dict, list)):
                queue_ctrl = {}
                self.init_data["queueCtrl"] = queue_ctrl

            if lefttime <= 0:
                if isinstance(queue_ctrl, dict):
                    if queue_ctrl.pop(qt_str, None) is not None:
                        touched.append("queueCtrl")
                else:
                    new_list = [
                        q for q in queue_ctrl
                        if isinstance(q, dict) and str(q.get("qtype") or q.get("queuetype") or "") != qt_str
                    ]
                    if len(new_list) != len(queue_ctrl):
                        self.init_data["queueCtrl"] = new_list
                        touched.append("queueCtrl")
                return touched

            now_server = self.get_server_time()
            effective_start = now_server - max(0.0, totaltime - lefttime)
            endtime = now_server + lefttime
            raw_costres = retdata.get("costres")
            entry: Dict[str, Any] = {
                "qtype": qt_str,
                "queuetype": qt_str,
                "starttime": effective_start,
                "totaltime": totaltime,
                "lefttime": lefttime,
                "endtime": endtime,
                "data": {
                    "bid": bid_str,
                    "armyid": armyid_str,
                    "armycount": armycount_str,
                    "costres": copy.deepcopy(raw_costres) if isinstance(raw_costres, (dict, list)) else {},
                },
            }

            if isinstance(queue_ctrl, dict):
                queue_ctrl[qt_str] = entry
            else:
                replaced = False
                for idx, q in enumerate(queue_ctrl):
                    if isinstance(q, dict) and str(q.get("qtype") or q.get("queuetype") or "") == qt_str:
                        queue_ctrl[idx] = entry
                        replaced = True
                        break
                if not replaced:
                    queue_ctrl.append(entry)

            touched.append("queueCtrl")
            return touched

        if subcmd == "3":
            army_info = p_data.get("armyInfo")
            if isinstance(army_info, dict):
                self._merge_army_info_dict(army_info)
                touched.append("armyCtrl")
                return touched
            req_d = req_data if isinstance(req_data, dict) else {}
            aid_str = str(p_data.get("armyid") or req_d.get("armyid") or "").strip()
            raw_cnt = p_data.get("armycount") if p_data.get("armycount") is not None else req_d.get("armycount")
            raw_otype = p_data.get("otype") if p_data.get("otype") is not None else req_d.get("otype", "0")
            try:
                cnt_int = int(float(raw_cnt or 0))
            except (TypeError, ValueError):
                cnt_int = 0
            if aid_str and cnt_int > 0:
                sec_name = "woundedArmy" if str(raw_otype) == "1" else "totalArmy"
                self._update_army_table_delta(sec_name, aid_str, -cnt_int)
                touched.append("armyCtrl")
            return touched

        if subcmd == "5":
            req_d = req_data if isinstance(req_data, dict) else {}
            bid_str = str(p_data.get("bid") or req_d.get("bid") or "").strip()
            army_info = p_data.get("armyInfo")
            if isinstance(army_info, dict):
                self._merge_army_info_dict(army_info)
                touched.append("armyCtrl")
            elif bid_str:
                army_ctrl = self.init_data.setdefault("armyCtrl", {})
                if not isinstance(army_ctrl, dict):
                    army_ctrl = {}
                    self.init_data["armyCtrl"] = army_ctrl
                train_map = army_ctrl.get("trainArmy")
                if isinstance(train_map, dict):
                    matched_keys = [k for k in list(train_map.keys()) if str(k).strip() == bid_str]
                    for mk in matched_keys:
                        harvested_map = train_map.pop(mk, None)
                        if isinstance(harvested_map, dict):
                            for k_aid, v_cnt in harvested_map.items():
                                try:
                                    c_int = int(float(v_cnt or 0))
                                except (TypeError, ValueError):
                                    c_int = 0
                                if c_int > 0:
                                    self._update_army_table_delta("totalArmy", str(k_aid), c_int)
                        if "armyCtrl" not in touched:
                            touched.append("armyCtrl")

            if bid_str:
                qt_for_bid = self._ARMY_BID_TO_QUEUE_TYPE.get(bid_str, "")
                queue_ctrl = self.init_data.get("queueCtrl")
                if isinstance(queue_ctrl, dict):
                    stale_qids = [
                        qk for qk, qv in list(queue_ctrl.items())
                        if (qt_for_bid and str(qk) == qt_for_bid)
                        or (isinstance(qv, dict) and str((qv.get("data") or {}).get("bid", "")) == bid_str)
                    ]
                    for qk in stale_qids:
                        queue_ctrl.pop(qk, None)
                    if stale_qids and "queueCtrl" not in touched:
                        touched.append("queueCtrl")
                elif isinstance(queue_ctrl, list):
                    new_q = [
                        qv for qv in queue_ctrl
                        if not (
                            isinstance(qv, dict)
                            and (
                                (qt_for_bid and str(qv.get("qtype") or qv.get("queuetype") or "") == qt_for_bid)
                                or str((qv.get("data") or {}).get("bid", "")) == bid_str
                            )
                        )
                    ]
                    if len(new_q) != len(queue_ctrl):
                        self.init_data["queueCtrl"] = new_q
                        if "queueCtrl" not in touched:
                            touched.append("queueCtrl")
            return touched

        return touched

    def _sync_hospital_queue_from_response(
        self,
        data: Dict[str, Any],
        req_data: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Synchronizes queueCtrl['1202'] (Hospital Cure Queue) and armyCtrl.woundedArmy directly
        from CMD 1005/4 response, matching Lua armyCtrl:cureWoundedArmyRsp (armyCtrl_dec.lua:635-661).
        """
        retdata = data.get("retdata")
        if not isinstance(retdata, dict):
            return False

        req_d = req_data if isinstance(req_data, dict) else {}
        cured_map = (
            data.get("armyinfo")
            if isinstance(data.get("armyinfo"), dict)
            else (req_d.get("armyinfo") if isinstance(req_d.get("armyinfo"), dict) else {})
        )

        # Sync woundedArmy (authoritative armyInfo if returned, else deduct cured batch safely)
        army_info = data.get("armyInfo")
        if isinstance(army_info, dict):
            self._merge_army_info_dict(army_info)
        elif cured_map:
            for k_aid, v_cnt in cured_map.items():
                try:
                    c_int = int(float(v_cnt or 0))
                except (TypeError, ValueError):
                    c_int = 0
                if c_int > 0:
                    self._update_army_table_delta("woundedArmy", str(k_aid), -c_int)

        qt_str = str(retdata.get("queuetype") or "1202").strip() or "1202"
        try:
            totaltime = float(retdata.get("totaltime", 0) or 0)
        except (TypeError, ValueError):
            totaltime = 0.0
        raw_left = retdata.get("lefttime")
        try:
            lefttime = float(raw_left) if raw_left is not None else totaltime
        except (TypeError, ValueError):
            lefttime = totaltime

        queue_ctrl = self.init_data.get("queueCtrl")
        if not isinstance(queue_ctrl, (dict, list)):
            queue_ctrl = {}
            self.init_data["queueCtrl"] = queue_ctrl

        if lefttime <= 0:
            if isinstance(queue_ctrl, dict):
                queue_ctrl.pop(qt_str, None)
            else:
                self.init_data["queueCtrl"] = [
                    q for q in queue_ctrl
                    if isinstance(q, dict) and str(q.get("qtype") or q.get("queuetype") or "") != qt_str
                ]
            return True

        now_server = self.get_server_time()
        effective_start = now_server - max(0.0, totaltime - lefttime)
        endtime = now_server + lefttime
        raw_costres = retdata.get("costres")

        entry: Dict[str, Any] = {
            "qtype": qt_str,
            "queuetype": qt_str,
            "starttime": effective_start,
            "totaltime": totaltime,
            "lefttime": lefttime,
            "endtime": endtime,
            "data": {
                "bid": "206",
                "armyinfo": copy.deepcopy(cured_map) if isinstance(cured_map, dict) else {},
                "costres": copy.deepcopy(raw_costres) if isinstance(raw_costres, (dict, list)) else {},
                "ishelp": 0,
            },
        }

        if isinstance(queue_ctrl, dict):
            queue_ctrl[qt_str] = entry
        else:
            replaced = False
            for idx, q in enumerate(queue_ctrl):
                if isinstance(q, dict) and str(q.get("qtype") or q.get("queuetype") or "") == qt_str:
                    queue_ctrl[idx] = entry
                    replaced = True
                    break
            if not replaced:
                queue_ctrl.append(entry)

        return True

    def _handle_notify_trevi_fountain(self, notify_data: Any) -> None:
        """
        Synchronizes NOTIFY_TREVIFOUNTAIN (subcmd 13) matching Lua treviFountainCtrl:notifyTreviFountainData:
          - If entry.data is present: replaces originData with entry.data.
          - If entry.multipleTimes is present: updates total free wishes (setting pornMultipleTimes=0 when data is absent).
        """
        tf = self.init_data.get("treviFountainCtrl")
        if not isinstance(tf, dict):
            tf = {}
            self.init_data["treviFountainCtrl"] = tf

        entries = notify_data if isinstance(notify_data, list) else ([notify_data] if isinstance(notify_data, dict) else [])
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            has_full_data = False
            if isinstance(entry.get("data"), dict) and entry["data"]:
                tf = copy.deepcopy(entry["data"])
                self.init_data["treviFountainCtrl"] = tf
                has_full_data = True
            if entry.get("multipleTimes") is not None:
                tf["multipleTimes"] = entry["multipleTimes"]
                if not has_full_data and "pornMultipleTimes" not in entry:
                    tf["pornMultipleTimes"] = 0
                elif "pornMultipleTimes" in entry:
                    tf["pornMultipleTimes"] = entry["pornMultipleTimes"]

    def _sync_trevi_fountain_from_response(self, subcmd: str, data: Dict[str, Any]) -> bool:
        """
        Synchronizes treviFountainCtrl directly from CMD 1018 responses matching Lua treviFountainCtrl:
          - 1018/1 (getInitTreviFountainRsp)
          - 1018/2 (getMultipleRsp)
        """
        if subcmd not in ("1", "2") or not isinstance(data, dict) or not data:
            return False
        if "multipleTimes" not in data and "foodMultipleTimes" not in data:
            return False
        tf = self.init_data.get("treviFountainCtrl")
        if isinstance(tf, dict):
            tf.update(copy.deepcopy(data))
        else:
            self.init_data["treviFountainCtrl"] = copy.deepcopy(data)
        return True

    def _sync_technology_from_response(self, subcmd: str, packet: Dict[str, Any]) -> List[str]:
        """
        Synchronizes technologyCtrl and queueCtrl (1212/1250) from CMD 1017 responses
        matching Lua technologyCtrl (1017/1 initTech, 1017/2 research, 1017/3 initQueue, 1017/4 cancel).
        """
        touched: List[str] = []
        p_data = packet.get("data")

        if subcmd == "1" and isinstance(p_data, dict):
            self.init_data["technologyCtrl"] = copy.deepcopy(p_data)
            touched.append("technologyCtrl")
            return touched

        if subcmd == "2" and isinstance(p_data, dict):
            origin = p_data.get("data")
            if isinstance(origin, dict):
                self.init_data["technologyCtrl"] = copy.deepcopy(origin)
                touched.append("technologyCtrl")

            modify = p_data.get("modifyData")
            try:
                r_type = int(p_data.get("type", 1) or 1)
            except (TypeError, ValueError):
                r_type = 1

            if isinstance(modify, list) and len(modify) >= 2:
                tid_str = str(modify[0]).strip()
                try:
                    tgt_lv = int(modify[1])
                except (TypeError, ValueError):
                    tgt_lv = 1

                tech_ctrl = self.init_data.setdefault("technologyCtrl", {})
                if not isinstance(tech_ctrl, dict):
                    tech_ctrl = {}
                    self.init_data["technologyCtrl"] = tech_ctrl

                if r_type == 2:
                    tech_ctrl[tid_str] = [modify[0], tgt_lv]
                    if "technologyCtrl" not in touched:
                        touched.append("technologyCtrl")
                elif r_type == 1:
                    cur_entry = tech_ctrl.get(tid_str)
                    cur_lv = int(cur_entry[1]) if isinstance(cur_entry, list) and len(cur_entry) >= 2 and str(cur_entry[1]).isdigit() else 0
                    if cur_lv < tgt_lv:
                        qt_str = "1250" if tid_str.startswith("110") else "1212"
                        raw_rem = p_data.get("remainTime") or p_data.get("lefttime") or p_data.get("totaltime")
                        try:
                            dur = float(raw_rem) if raw_rem is not None else 0.0
                        except (TypeError, ValueError):
                            dur = 0.0
                        if dur <= 0:
                            try:
                                from tasks.research import load_tech_prereqs
                                dur = float(load_tech_prereqs().get(tid_str, {}).get(str(tgt_lv), {}).get("cost_time", 60) or 60)
                            except Exception:
                                dur = 60.0
                        now_srv = self.get_server_time()
                        q_entry = {
                            "qtype": qt_str,
                            "queuetype": qt_str,
                            "starttime": now_srv,
                            "totaltime": dur,
                            "lefttime": dur,
                            "endtime": now_srv + dur,
                            "data": {tid_str: copy.deepcopy(modify), "ishelp": 0},
                        }
                        q_ctrl = self.init_data.setdefault("queueCtrl", {})
                        if isinstance(q_ctrl, dict):
                            q_ctrl[qt_str] = q_entry
                        elif isinstance(q_ctrl, list):
                            q_ctrl = [q for q in q_ctrl if isinstance(q, dict) and str(q.get("qtype") or q.get("queuetype") or "") != qt_str]
                            q_ctrl.append(q_entry)
                            self.init_data["queueCtrl"] = q_ctrl
                        if "queueCtrl" not in touched:
                            touched.append("queueCtrl")
            return touched

        if subcmd == "3" and isinstance(p_data, dict):
            q_ctrl = self.init_data.setdefault("queueCtrl", {})
            now_srv = self.get_server_time()
            try:
                rem = float(p_data.get("remainTime", 0) or 0)
            except (TypeError, ValueError):
                rem = 0.0
            extra = p_data.get("extraData")
            if rem > 0 and isinstance(extra, dict) and extra:
                q_entry = {
                    "qtype": "1212",
                    "queuetype": "1212",
                    "starttime": now_srv,
                    "totaltime": rem,
                    "lefttime": rem,
                    "endtime": now_srv + rem,
                    "data": copy.deepcopy(extra),
                }
                if isinstance(q_ctrl, dict):
                    q_ctrl["1212"] = q_entry
                elif isinstance(q_ctrl, list):
                    q_ctrl = [q for q in q_ctrl if isinstance(q, dict) and str(q.get("qtype") or q.get("queuetype") or "") != "1212"]
                    q_ctrl.append(q_entry)
                    self.init_data["queueCtrl"] = q_ctrl
            elif isinstance(q_ctrl, dict):
                q_ctrl.pop("1212", None)
            touched.append("queueCtrl")
            return touched

        if subcmd == "4":
            qt_cancel = str(packet.get("queueType") or (p_data.get("queueType") if isinstance(p_data, dict) else None) or "1212")
            q_ctrl = self.init_data.get("queueCtrl")
            if isinstance(q_ctrl, dict) and q_ctrl.pop(qt_cancel, None) is not None:
                touched.append("queueCtrl")
            elif isinstance(q_ctrl, list):
                new_q = [q for q in q_ctrl if isinstance(q, dict) and str(q.get("qtype") or q.get("queuetype") or "") != qt_cancel]
                if len(new_q) != len(q_ctrl):
                    self.init_data["queueCtrl"] = new_q
                    touched.append("queueCtrl")
            return touched

        return touched

    def _sync_city_collect_res_from_response(
        self,
        packet: Dict[str, Any],
        req_data: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Resets `curres` to 0 on the matching (bid, iid) resource building in `cityCtrl.blist`
        after a successful CMD 1001/8 (`REQ_COLLECT_RES`), matching `cityCtrl.lua:936-943`.
        """
        city_ctrl = self.init_data.get("cityCtrl")
        if not isinstance(city_ctrl, dict):
            return False
        blist = city_ctrl.get("blist")
        if not isinstance(blist, list):
            return False

        p_data = packet.get("data") if isinstance(packet, dict) else None
        sources = [s for s in (req_data, p_data, packet) if isinstance(s, dict)]

        def _pick_id(key: str) -> Optional[str]:
            for src in sources:
                val = src.get(key)
                if val is not None and not isinstance(val, bool) and str(val).strip() != "":
                    try:
                        return str(int(float(val)))
                    except (TypeError, ValueError):
                        return str(val).strip()
            return None

        target_bid = _pick_id("bid")
        target_iid = _pick_id("iid")
        if target_bid is None or target_iid is None:
            return False

        def _norm_id(val: Any) -> Optional[str]:
            if val is None or isinstance(val, bool) or str(val).strip() == "":
                return None
            try:
                return str(int(float(val)))
            except (TypeError, ValueError):
                return str(val).strip()

        for b_item in blist:
            if not isinstance(b_item, dict):
                continue
            target_dict = b_item.get("binfo") if isinstance(b_item.get("binfo"), dict) else b_item
            b_bid = _norm_id(target_dict.get("bid") if "bid" in target_dict else b_item.get("bid"))
            b_iid = _norm_id(target_dict.get("iid") if "iid" in target_dict else b_item.get("iid"))
            if b_bid == target_bid and b_iid == target_iid:
                target_dict["curres"] = "0" if isinstance(target_dict.get("curres"), str) else 0
                return True

        return False

    def _handle_notify_rune(self, notify_data: Any) -> None:
        """Synchronizes NOTIFY_RUNE (1028) matching Lua forgingCtrl:notifyUpdate (forgingCtrl.lua:60-69)."""
        items = self._normalize_notify_items(notify_data, "notifyType")
        if not items:
            return
        rf_ctrl = self.init_data.get("runeForgeAgCtrl")
        if not isinstance(rf_ctrl, dict):
            rf_ctrl = {}
            self.init_data["runeForgeAgCtrl"] = rf_ctrl
        for item in items:
            if not isinstance(item, dict) or item.get("notifyType") != "forge":
                continue
            ndata = item.get("data")
            if not isinstance(ndata, dict):
                continue
            for k in ("useTimes", "cdTime", "rewardType"):
                if k in ndata and ndata[k] is not None:
                    rf_ctrl[k] = ndata[k]

    def _sync_rune_forge_from_response(self, data: Dict[str, Any]) -> bool:
        """Synchronizes runeForgeAgCtrl from CMD 2065/2 response matching Lua forgingCtrl:runeForgeRsp (forgingCtrl.lua:103-112)."""
        if not isinstance(data, dict) or not data:
            return False
        rf_ctrl = self.init_data.get("runeForgeAgCtrl")
        if not isinstance(rf_ctrl, dict):
            rf_ctrl = {}
            self.init_data["runeForgeAgCtrl"] = rf_ctrl
        updated = False
        for k in ("quality", "cdTime", "useTimes", "totalTimes", "luckyValues", "luckyLevel"):
            if k in data and data[k] is not None:
                rf_ctrl[k] = data[k]
                updated = True
        return updated

    # ──────────────────────────────────────────────────────────────────────────
    # Memory Readiness Gate
    # ──────────────────────────────────────────────────────────────────────────

    def is_memory_ready(self) -> Tuple[bool, List[str]]:
        """
        Validates presence and structural validity of CRITICAL_STARTUP_CONTROLLERS:
          1. cityCtrl: dict with non-empty 'blist' list and 'reslist' dict.
          2. lordInfoCtrl: dict with 'base' containing valid 'uid'.
          3. queueCtrl: dict or list.
          4. armyCtrl: dict containing 'totalArmy', 'armyInfo', or 'woundedArmy'.
          5. heroCtrl: list or dict.
          6. backpackCtrl: dict or list.

        Returns (is_ready, missing_or_invalid_controllers).
        """
        with self._thread_lock:
            missing_or_invalid: List[str] = []

            # 1. cityCtrl
            city = self.init_data.get("cityCtrl")
            if not isinstance(city, dict):
                missing_or_invalid.append("cityCtrl")
            else:
                blist = city.get("blist")
                reslist = city.get("reslist")
                if not isinstance(blist, list) or len(blist) == 0:
                    missing_or_invalid.append("cityCtrl.blist")
                if not isinstance(reslist, dict) or len(reslist) == 0:
                    missing_or_invalid.append("cityCtrl.reslist")

            # 2. lordInfoCtrl
            lord = self.init_data.get("lordInfoCtrl")
            if not isinstance(lord, dict):
                missing_or_invalid.append("lordInfoCtrl")
            else:
                base = lord.get("base")
                if not isinstance(base, dict) or not base.get("uid"):
                    missing_or_invalid.append("lordInfoCtrl.base")

            # 3. queueCtrl
            queue = self.init_data.get("queueCtrl")
            if not isinstance(queue, (dict, list)):
                missing_or_invalid.append("queueCtrl")

            # 4. armyCtrl
            army = self.init_data.get("armyCtrl")
            if not isinstance(army, dict):
                missing_or_invalid.append("armyCtrl")
            else:
                has_army_data = (
                    "totalArmy" in army
                    or "armyInfo" in army
                    or "woundedArmy" in army
                )
                if not has_army_data:
                    missing_or_invalid.append("armyCtrl.data")

            # 5. heroCtrl
            heroes = self.init_data.get("heroCtrl")
            if not isinstance(heroes, (list, dict)):
                missing_or_invalid.append("heroCtrl")

            # 6. backpackCtrl
            backpack = self.init_data.get("backpackCtrl")
            if not isinstance(backpack, (dict, list)):
                missing_or_invalid.append("backpackCtrl")

            return (len(missing_or_invalid) == 0, missing_or_invalid)

    # ──────────────────────────────────────────────────────────────────────────
    # Thread-Safe Inspection Snapshot
    # ──────────────────────────────────────────────────────────────────────────

    def get_snapshot(self, controller: Optional[str] = None) -> Any:
        """
        Returns a thread-safe deep copy snapshot of the live memory or a specific controller.
        Prevents 'RuntimeError: dictionary changed size during iteration' in web threads / CLI.
        """
        with self._thread_lock:
            if controller is None:
                return copy.deepcopy(self.init_data)
            val = self.init_data.get(controller)
            return copy.deepcopy(val) if val is not None else {}
