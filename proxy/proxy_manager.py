# -*- coding: utf-8 -*-
"""
core/proxy_manager.py — مدير بروكسيات SOCKS5 الذكي
══════════════════════════════════════════════════════════════════════════════════════
- دعم البروكسيات السكنية المدفوعة (Static Residential) كخيار أساسي ومعتمد.
- دعم البروكسيات المجانية (Free Datacenter) كخيار احتياطي (Fallback).
- كاش محلي دائم لكل فئة (Permanent Caches): استهلاك صفر API أثناء التشغيل اليومي.
- حظر التسريب الصارم (Strict Anti-Leak): لا يسمح بالاتصال المباشر إطلاقاً عند تفعيل أي نمط بروكسي.
- توزيع كل قلعة بشكل مستقل دون تجميع قلاع نفس المستخدم في IP واحد.
- توزيع متوازن ومتساوٍ للحمولة (Least-Loaded Balancing) على جميع الـ IPs.
- دعم الفحص المباشر للبروكسي من لوحة التحكم (Live Proxy Health Test).
"""

from __future__ import annotations

import json
import logging
import os
import socket
import sqlite3
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional

log = logging.getLogger("proxy_manager")

WEBSHARE_API_KEY = os.environ.get("WEBSHARE_API_KEY", "2jvvi0xryjubgg224ub15mrk7sdb1y9g5zp7x5mw")
WEBSHARE_API_URL = "https://proxy.webshare.io/api/v2/proxy/list/?mode=direct&page=1&page_size=100"

_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_DIR)

# ملفات الكاش المنفصلة
_RESIDENTIAL_CACHE_FILE = os.path.join(_DIR, "static_residential_proxies.json")
_FREE_CACHE_FILE = os.path.join(_DIR, "webshare_free_proxies.json")
_CACHE_FILE = os.path.join(_DIR, "webshare_proxies.json")
_USER_BINDINGS_FILE = os.path.join(_DIR, "user_proxy_bindings.json")
_DB_PATH = os.path.join(_ROOT, "database", "castles.db")

# الذاكرة الحية لمجموعات البروكسيات
_residential_proxies: List[Dict[str, Any]] = []
_free_proxies: List[Dict[str, Any]] = []
_proxies: List[Dict[str, Any]] = []  # توافق عكسي للباقة النشطة

# قواميس الارتباطات لكل فئة: {"residential": {...}, "free": {...}}
_user_bindings: Dict[str, Dict[str, str]] = {"residential": {}, "free": {}}
_castle_bindings: Dict[str, Dict[str, str]] = {"residential": {}, "free": {}}

_manager_lock = threading.Lock()
_lock = _manager_lock
_proxy_enabled: bool = True
_cached_server_ip: Optional[str] = None


def get_server_public_ip() -> str:
    """استرجاع IP السيرفر الحقيقي العام وتخزينه في الذاكرة لتجنب أي تأخير."""
    global _cached_server_ip
    if _cached_server_ip:
        return _cached_server_ip
    try:
        req = urllib.request.Request("https://api.ipify.org", headers={"User-Agent": "EmpireBot/1.0"})
        with urllib.request.urlopen(req, timeout=3) as resp:
            _cached_server_ip = resp.read().decode("utf-8").strip()
    except Exception:
        _cached_server_ip = "187.7.79.122"
    return _cached_server_ip or "187.7.79.122"


def get_network_mode() -> str:
    """
    استرجاع نمط الاتصال:
      - 'residential': بروكسيات سكنية ثابتة مدفوعة (Static Residential - أساسي افتراضي)
      - 'free': بروكسيات مجانية (Free Datacenter - احتياطي)
      - 'direct': IP السيرفر المباشر
    """
    try:
        from core.database import get_system_setting
        val = get_system_setting("network_mode", default="residential")
        if val in ("direct", "free", "residential"):
            return val
        if val == "socks5":
            return "residential"
    except Exception:
        pass
    return "residential" if _proxy_enabled else "direct"


def set_network_mode(mode: str) -> str:
    """تحديد نمط الاتصال وحفظه في قاعدة البيانات وتحميل الباقة المطلوبة."""
    global _proxy_enabled
    target = str(mode or "").strip().lower()
    if target not in ("direct", "free", "residential"):
        if target == "socks5":
            target = "residential"
        else:
            target = "residential"

    try:
        from core.database import set_system_setting
        set_system_setting("network_mode", target)
    except Exception as e:
        log.warning(f"[ProxyMgr] فشل حفظ نمط الشبكة في قاعدة البيانات: {e}")

    _proxy_enabled = (target != "direct")

    # إعادة تحميل الباقة النشطة فوراً
    with _manager_lock:
        _ensure_loaded(force=False)
        _sync_active_proxies_legacy()

    if target == "direct":
        log.warning("[ProxyMgr] 🌐 تم تفعيل نمط الاتصال المباشر (Direct Server IP) — البروكسيات معطلة.")
    elif target == "free":
        log.info("[ProxyMgr] 🛡️ تم تفعيل نمط البروكسيات المجانية الاحتياطية (Free Datacenter).")
    else:
        log.info("[ProxyMgr] 🌟 تم تفعيل نمط البروكسيات السكنية المدفوعة المعتمدة (Static Residential).")
    return target


def is_proxy_enabled() -> bool:
    return get_network_mode() in ("residential", "free", "socks5")


def disable_proxy():
    set_network_mode("direct")


def enable_proxy():
    set_network_mode("residential")


def _fetch_from_api() -> List[Dict[str, Any]]:
    """جلب قائمة البروكسيات السكنية من Webshare API."""
    if not WEBSHARE_API_KEY:
        log.warning("[ProxyMgr] لم يتم تعيين مفتاح Webshare API!")
        return []

    try:
        req = urllib.request.Request(
            WEBSHARE_API_URL,
            headers={
                "Authorization": f"Token {WEBSHARE_API_KEY}",
                "User-Agent": "EmpireBot-ProxyManager/1.0"
            }
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            results = data.get("results", [])
            log.info(f"[ProxyMgr] ✓ تم جلب {len(results)} بروكسي بنجاح من Webshare API")
            return results
    except Exception as e:
        log.warning(f"[ProxyMgr] فشل الاتصال بـ Webshare API: {e}")
        return []


def _load_pool(pool_name: str) -> List[Dict[str, Any]]:
    """قراءة البروكسيات المخزنة لفئة محددة ('residential' أو 'free')."""
    if pool_name == "free":
        targets = [_FREE_CACHE_FILE, _CACHE_FILE]
    else:
        targets = [_RESIDENTIAL_CACHE_FILE, _CACHE_FILE]

    for target in targets:
        if os.path.exists(target):
            try:
                with open(target, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    proxies = data.get("proxies", [])
                    if proxies:
                        return proxies
            except Exception as e:
                log.debug(f"[ProxyMgr] تعذرت قراءة الكاش ({target}): {e}")
    return []


def _save_pool(pool_name: str, proxies: List[Dict[str, Any]]):
    """حفظ قائمة البروكسيات لفئة محددة في ملف الكاش المخصص لها."""
    target = _FREE_CACHE_FILE if pool_name == "free" else _RESIDENTIAL_CACHE_FILE
    try:
        payload = {
            "saved_at": time.time(),
            "count": len(proxies),
            "type": "free_datacenter" if pool_name == "free" else "static_residential",
            "proxies": proxies
        }
        with open(target, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.warning(f"[ProxyMgr] فشل حفظ كاش البروكسي ({pool_name}): {e}")


def _load_bindings():
    """تحميل ارتباطات القلاع والمستخدمين مع دعم العزل بين المدفوع والمجاني."""
    global _user_bindings, _castle_bindings
    target = _USER_BINDINGS_FILE
    if not os.path.exists(target):
        fallback = os.path.join(_ROOT, "user_proxy_bindings.json")
        if os.path.exists(fallback):
            target = fallback

    if os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                data = json.load(f)
                if "residential" in data and isinstance(data["residential"], dict):
                    _user_bindings["residential"] = data["residential"].get("users", {}) or {}
                    _castle_bindings["residential"] = data["residential"].get("castles", {}) or {}
                    _user_bindings["free"] = data.get("free", {}).get("users", {}) or {}
                    _castle_bindings["free"] = data.get("free", {}).get("castles", {}) or {}
                else:
                    # ترحيل البيانات السابقة: وضعها في المجاني وتفريغ السكني لبدء توزيع نقي
                    old_users = data.get("users", {}) or {}
                    old_castles = data.get("castles", {}) or {}
                    _user_bindings["free"] = dict(old_users)
                    _castle_bindings["free"] = dict(old_castles)
                    _user_bindings["residential"] = {}
                    _castle_bindings["residential"] = {}
        except Exception as e:
            log.warning(f"[ProxyMgr] فشل قراءة ملف الارتباطات: {e}")


def _save_bindings():
    """حفظ ارتباطات القلاع والمستخدمين بشكل معزول وآمن."""
    try:
        mode = get_network_mode()
        pool_key = "free" if mode == "free" else "residential"
        payload = {
            "residential": {
                "users": _user_bindings.get("residential", {}),
                "castles": _castle_bindings.get("residential", {}),
            },
            "free": {
                "users": _user_bindings.get("free", {}),
                "castles": _castle_bindings.get("free", {}),
            },
            # توافق عكسي للبرامج التي تقرأ المفاتيح العامة
            "users": _user_bindings.get(pool_key, {}),
            "castles": _castle_bindings.get(pool_key, {}),
            "active_mode": mode,
            "updated_at": time.time()
        }
        with open(_USER_BINDINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.warning(f"[ProxyMgr] فشل حفظ الارتباطات: {e}")


def _format_proxy_url(item: Dict[str, Any]) -> Optional[str]:
    host = item.get("proxy_address", "")
    port = item.get("socks5_port") or item.get("port", 0)
    user = item.get("username", "")
    pwd  = item.get("password", "")
    if not host or not port:
        return None
    if user and pwd:
        return f"socks5://{user}:{pwd}@{host}:{port}"
    return f"socks5://{host}:{port}"


def _ensure_loaded(force: bool = False):
    """التأكد من تحميل كلا الكاشين (السكني المدفوع والمجاني الاحتياطي)."""
    global _residential_proxies, _free_proxies

    # 1. تحميل البروكسيات السكنية المدفوعة
    if force or not _residential_proxies:
        cached_res = _load_pool("residential")
        if cached_res and not force:
            _residential_proxies = cached_res
        else:
            api_res = _fetch_from_api()
            if api_res:
                _residential_proxies = api_res
                _save_pool("residential", api_res)
            elif cached_res:
                _residential_proxies = cached_res

    # 2. تحميل البروكسيات المجانية الاحتياطية
    if force or not _free_proxies:
        _free_proxies = _load_pool("free")


def get_active_proxies() -> List[Dict[str, Any]]:
    """استرجاع قائمة البروكسيات النشطة بحسب النمط المختار مع العودة للبديل إن لزم."""
    _ensure_loaded()
    mode = get_network_mode()
    if mode == "free":
        if _free_proxies:
            return _free_proxies
        return _residential_proxies
    else:  # residential (الأساسي)
        if _residential_proxies:
            return _residential_proxies
        return _free_proxies


def _sync_active_proxies_legacy():
    """مزامنة القائمة العامة _proxies للتوافق مع أي استدعاءات قديمة."""
    global _proxies
    _proxies = get_active_proxies()


def _resolve_user_id_for_email(email: str) -> Optional[str]:
    clean_email = (email or "").strip().lower()
    if not clean_email or not os.path.exists(_DB_PATH):
        return None

    try:
        conn = sqlite3.connect(_DB_PATH, timeout=3.0)
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM castle_states WHERE lower(email) = ? LIMIT 1", (clean_email,))
        row = cur.fetchone()
        conn.close()
        if row and row[0]:
            return str(row[0]).strip()
    except Exception:
        pass
    return None


def get_proxy_for_account(account_key: str, user_id: Optional[str] = None) -> Optional[str]:
    """
    تخصيص بروكسي دائم ومستقر يعتمد فهرس البروكسي (proxy_index) المسجل في قاعدة البيانات،
    مع توزيع مستقل لكل قلعة جديدة على البروكسي الأقل حمولة دون تجميع قلاع المستخدم الواحد في IP واحد.
    """
    if not is_proxy_enabled():
        return None

    clean_email = (account_key or "").strip().lower()
    if not clean_email:
        return None

    with _manager_lock:
        active_proxies = get_active_proxies()
        if not active_proxies:
            log.error("[ProxyMgr] 🛑 لا توجد أي بروكسيات متاحة في الباقة النشطة!")
            return None

        total_proxies = len(active_proxies)
        _load_bindings()
        mode = get_network_mode()
        pool_key = "free" if mode == "free" else "residential"

        c_bindings = _castle_bindings.setdefault(pool_key, {})

        # ── 1. فحص قاعدة البيانات: هل القلعة تمتلك proxy_index محفوظ مسبقاً؟ ──
        db_proxy_idx: Optional[int] = None
        try:
            from core.database import get_castle_proxy_index
            db_proxy_idx = get_castle_proxy_index(clean_email)
        except Exception as e:
            log.debug(f"[ProxyMgr] تعذرت قراءة proxy_index من قاعدة البيانات: {e}")

        if db_proxy_idx is not None and db_proxy_idx >= 0:
            safe_idx = db_proxy_idx % total_proxies
            selected_url = _format_proxy_url(active_proxies[safe_idx])
            if selected_url:
                c_bindings[clean_email] = selected_url
                return selected_url

        # ── 2. التوافق العكسي: فحص الارتباط المسجل مسبقاً في ملف الـ JSON إن وجد وترقيته لقاعدة البيانات ──
        proxy_urls = [_format_proxy_url(p) for p in active_proxies]
        valid_urls = {u for u in proxy_urls if u}

        if clean_email in c_bindings and c_bindings[clean_email] in valid_urls:
            bound_url = c_bindings[clean_email]
            try:
                matched_idx = proxy_urls.index(bound_url)
                from core.database import set_castle_proxy_index
                set_castle_proxy_index(clean_email, matched_idx)
            except Exception:
                pass
            return bound_url

        # ── 3. تخصيص جديد ذكي: اختيار الفهرس الأقل حمولة وحفظه نهائياً للقلعة في قاعدة البيانات ──
        counts: Dict[int, int] = {i: 0 for i in range(total_proxies)}
        try:
            from core.database import get_all_castle_proxy_counts
            counts = get_all_castle_proxy_counts(total_proxies)
        except Exception:
            for bound_url in c_bindings.values():
                for i, u in enumerate(proxy_urls):
                    if u == bound_url:
                        counts[i] = counts.get(i, 0) + 1

        least_loaded_idx = min(range(total_proxies), key=lambda i: counts.get(i, 0))
        selected_url = _format_proxy_url(active_proxies[least_loaded_idx])
        if not selected_url:
            return None

        try:
            from core.database import set_castle_proxy_index
            set_castle_proxy_index(clean_email, least_loaded_idx)
        except Exception as e:
            log.warning(f"[ProxyMgr] تعذر حفظ proxy_index للقلعة ({clean_email}): {e}")

        c_bindings[clean_email] = selected_url

        _save_bindings()
        new_count = counts.get(least_loaded_idx, 0) + 1
        log.info(f"[ProxyMgr] ⚖️ [توزيع DB] ربط القلعة {clean_email} بالبروكسي رقم [{least_loaded_idx}] (الحمولة: {new_count} قلعة).")
        return selected_url


def get_proxy_ip_for_email(email: str) -> str:
    """استرجاع عنوان الـ IP المخصص للقلعة في الباقة النشطة (أو IP السيرفر إذا كان النمط مباشر)."""
    if not is_proxy_enabled():
        return get_server_public_ip()
    clean_email = (email or "").strip().lower()
    if not clean_email:
        return ""
    with _manager_lock:
        # فحص قاعدة البيانات أولاً
        try:
            from core.database import get_castle_proxy_index
            db_idx = get_castle_proxy_index(clean_email)
            if db_idx is not None and db_idx >= 0:
                active = get_active_proxies()
                if active:
                    p = active[db_idx % len(active)]
                    ip = p.get("proxy_address", "")
                    if ip:
                        return ip
        except Exception:
            pass

        _load_bindings()
        mode = get_network_mode()
        pool_key = "free" if mode == "free" else "residential"
        url = _castle_bindings.get(pool_key, {}).get(clean_email, "")
        if not url:
            other_key = "residential" if pool_key == "free" else "free"
            url = _castle_bindings.get(other_key, {}).get(clean_email, "")
        if not url:
            return ""
        try:
            return url.split("@")[-1].split(":")[0]
        except Exception:
            return ""


def remove_castle_proxy(email: str) -> bool:
    """إزالة ارتباط البروكسي للقلعة المحذوفة من كلا الباقتين وقاعدة البيانات."""
    clean_email = (email or "").strip().lower()
    if not clean_email:
        return False
    with _manager_lock:
        try:
            from core.database import set_castle_proxy_index
            set_castle_proxy_index(clean_email, -1)
        except Exception:
            pass
        _load_bindings()
        changed = False
        for pool in ("residential", "free"):
            if clean_email in _castle_bindings.get(pool, {}):
                del _castle_bindings[pool][clean_email]
                changed = True
        if changed:
            _save_bindings()
            log.info(f"[ProxyMgr] 🗑️ تم حذف ارتباط البروكسي للقلعة: {clean_email}")
            return True
    return False


def set_castle_proxy(email: str, proxy_url: str) -> None:
    """ربط قلعة ببروكسي محدد في الباقة النشطة وتحديث الارتباطات."""
    clean_email = (email or "").strip().lower()
    with _manager_lock:
        _load_bindings()
        mode = get_network_mode()
        pool_key = "free" if mode == "free" else "residential"
        _castle_bindings.setdefault(pool_key, {})[clean_email] = proxy_url
        _save_bindings()


def get_castle_proxy(email: str) -> Optional[str]:
    """استرجاع رابط البروكسي المرتبط بالقلعة في الباقة النشطة."""
    clean_email = (email or "").strip().lower()
    with _manager_lock:
        _load_bindings()
        mode = get_network_mode()
        pool_key = "free" if mode == "free" else "residential"
        return _castle_bindings.get(pool_key, {}).get(clean_email)


def remove_user_proxy_bindings(user_id: str, castle_emails: Optional[List[str]] = None) -> None:
    """إزالة ارتباطات البروكسي لمستخدم وجميع قلاعه المحذوفة من كلا الباقتين."""
    clean_uid = (user_id or "").strip()
    with _manager_lock:
        _load_bindings()
        changed = False
        for pool in ("residential", "free"):
            u_b = _user_bindings.get(pool, {})
            c_b = _castle_bindings.get(pool, {})
            if clean_uid and clean_uid in u_b:
                del u_b[clean_uid]
                changed = True
            if castle_emails:
                for em in castle_emails:
                    clean_em = (em or "").strip().lower()
                    if clean_em in c_b:
                        del c_b[clean_em]
                        changed = True
        if changed:
            _save_bindings()
            log.info(f"[ProxyMgr] 🗑️ تم حذف ارتباطات البروكسي للمستخدم {clean_uid}")


def _resolve_db_path() -> str:
    """استرجاع مسار قاعدة البيانات الفعلي مع دعم CASTLES_DB_PATH والاحتياطي _DB_PATH."""
    try:
        from core.database import get_db_path
        return get_db_path()
    except Exception:
        return _DB_PATH


def unbind_all_castles() -> Dict[str, Any]:
    """فك ارتباط جميع القلاع ببروكسياتها في قاعدة البيانات وكلا الباقتين (السكنية والمجانية) دون قطع الاتصالات الحية."""
    with _manager_lock:
        _load_bindings()
        unique_bound = set()
        for pool in ("residential", "free"):
            unique_bound.update(
                (em or "").strip().lower()
                for em in _castle_bindings.get(pool, {}).keys()
                if em
            )

        db_path = _resolve_db_path()
        try:
            if os.path.exists(db_path):
                conn = sqlite3.connect(db_path, timeout=2.0)
                rows = conn.execute("SELECT lower(email) FROM castle_states WHERE proxy_index >= 0").fetchall()
                for (em_row,) in rows:
                    if em_row:
                        unique_bound.add(em_row.strip().lower())
                conn.close()
        except Exception:
            pass

        db_reset_count = 0
        try:
            from core.database import reset_all_castles_proxy_index
            db_reset_count = reset_all_castles_proxy_index()
        except Exception as e:
            log.warning(f"[ProxyMgr] تعذر تصفير proxy_index في قاعدة البيانات: {e}")

        for pool in ("residential", "free"):
            _user_bindings[pool] = {}
            _castle_bindings[pool] = {}
        _save_bindings()

        count = max(len(unique_bound), db_reset_count)
        log.info(f"[ProxyMgr] 🔓 تم فك ارتباط جميع القلاع ({count} قلعة) من البروكسيات لإعادة التوزيع التلقائي.")
        return {"unbound_castles": count, "db_reset_count": db_reset_count}


def unbind_user_castles(user_id: str) -> Dict[str, Any]:
    """فك ارتباط قلاع مستخدم معين ببروكسياتها في قاعدة البيانات وكلا الباقتين (السكنية والمجانية)."""
    clean_uid = (user_id or "").strip()
    if not clean_uid:
        return {"user_id": "", "unbound_castles": 0, "total_user_castles": 0}

    with _manager_lock:
        _load_bindings()
        db_reset_count = 0
        all_castle_emails: List[str] = []
        db_bound_emails: List[str] = []
        try:
            from core.database import reset_user_castles_proxy_index
            db_reset_count, all_castle_emails, db_bound_emails = reset_user_castles_proxy_index(clean_uid)
        except Exception as e:
            log.warning(f"[ProxyMgr] تعذر تصفير قلاع المستخدم ({clean_uid}) في قاعدة البيانات: {e}")

        bound_set = {em.strip().lower() for em in db_bound_emails if em}
        all_set = {em.strip().lower() for em in all_castle_emails if em}

        changed = False
        for pool in ("residential", "free"):
            u_b = _user_bindings.get(pool, {})
            c_b = _castle_bindings.get(pool, {})
            if clean_uid in u_b:
                del u_b[clean_uid]
                changed = True
            for em in all_set:
                if em in c_b:
                    del c_b[em]
                    bound_set.add(em)
                    changed = True

        if changed:
            _save_bindings()

        unbound_count = max(len(bound_set), db_reset_count)
        log.info(f"[ProxyMgr] 🔓 تم فك ارتباط قلاع المستخدم {clean_uid} ({unbound_count} قلعة).")
        return {
            "user_id": clean_uid,
            "unbound_castles": unbound_count,
            "total_user_castles": len(all_set),
        }


def get_bound_users_summary() -> List[Dict[str, Any]]:
    """استرجاع المستخدمين الذين لديهم قلاع مربوطة حالياً فقط (بما فيهم حسابات الإدارة) مع تفاصيل قلاعهم المربوطة."""
    with _manager_lock:
        _load_bindings()
        json_bound_emails = set()
        for pool in ("residential", "free"):
            for em in _castle_bindings.get(pool, {}).keys():
                if em:
                    json_bound_emails.add(str(em).strip().lower())

        users_map: Dict[str, Dict[str, Any]] = {}
        db_path = _resolve_db_path()
        try:
            if os.path.exists(db_path):
                conn = sqlite3.connect(db_path, timeout=2.0)
                cur = conn.cursor()
                rows = cur.execute(
                    """
                    SELECT cs.castle_id, lower(cs.email), cs.user_id, cs.proxy_index,
                           u.uid, u.email, u.username, u.role
                    FROM castle_states cs
                    LEFT JOIN users u ON (cs.user_id = u.uid OR lower(cs.user_id) = lower(u.email))
                    WHERE cs.user_id IS NOT NULL AND trim(cs.user_id) != ''
                    """
                ).fetchall()
                conn.close()

                for cid, c_email, cs_uid, pidx, u_uid, u_email, u_name, u_role in rows:
                    canonical_uid = str(u_uid or cs_uid or "").strip()
                    if not canonical_uid:
                        continue
                    c_em = str(c_email or "").strip().lower()
                    u_em = str(u_email or "").strip().lower()
                    display_name = str(u_name or "").strip() or (u_em.split("@")[0] if "@" in u_em else canonical_uid)
                    role = str(u_role or "user").strip()

                    entry = users_map.setdefault(canonical_uid, {
                        "uid": canonical_uid,
                        "email": u_em or str(cs_uid or "").strip(),
                        "username": display_name,
                        "role": role,
                        "total_castles": 0,
                        "bound_set": set(),
                    })
                    entry["total_castles"] += 1
                    is_bound = (pidx is not None and int(pidx) >= 0) or (c_em in json_bound_emails)
                    if is_bound and c_em:
                        entry["bound_set"].add(c_em)
        except Exception as e:
            log.warning(f"[ProxyMgr] تعذر جلب ملخص المستخدمين المربوطين: {e}")

        result: List[Dict[str, Any]] = []
        for entry in users_map.values():
            bound_list = sorted(entry["bound_set"])
            if not bound_list:
                continue
            result.append({
                "uid": entry["uid"],
                "email": entry["email"],
                "username": entry["username"],
                "role": entry["role"],
                "bound_castles_count": len(bound_list),
                "total_castles": entry["total_castles"],
                "bound_castles": bound_list,
            })

        result.sort(key=lambda item: (-item["bound_castles_count"], item["email"] or item["uid"]))
        return result


async def test_single_proxy(proxy_url: str) -> Dict[str, Any]:
    """فحص نفق SOCKS5 لعنوان معين وحساب الـ Ping والتأكد من نجاح الاتصال."""
    if not proxy_url:
        return {"ok": False, "msg": "عنوان البروكسي فارغ"}

    t0 = time.time()
    try:
        from python_socks.async_.asyncio import Proxy
        import asyncio
        proxy = Proxy.from_url(proxy_url)
        # محاولة فتح اتصال نفق باتجاه سيرفر الدخول للعبة
        sock = await asyncio.wait_for(
            proxy.connect(dest_host="119.8.212.255", dest_port=10000),
            timeout=8
        )
        sock.close()
        ping_ms = int((time.time() - t0) * 1000)
        return {"ok": True, "ping": ping_ms, "msg": "متصل ومؤمن بنجاح"}
    except Exception as e:
        return {"ok": False, "msg": str(e)}


def reload_proxies() -> int:
    """إعادة جلب وتحديث قائمة البروكسيات السكنية من Webshare API."""
    with _manager_lock:
        _ensure_loaded(force=True)
        _sync_active_proxies_legacy()
        active = get_active_proxies()
        return len(active)


def proxy_status() -> Dict[str, Any]:
    """تقرير شفاف يُظهر تفاصيل الـ IPs والقلاع المربوطة وفق قاعدة البيانات لعرضها في صفحة AdminProxies.tsx."""
    with _manager_lock:
        _ensure_loaded()
        _load_bindings()
        _sync_active_proxies_legacy()

        mode = get_network_mode()
        pool_key = "free" if mode == "free" else "residential"
        active_proxies = get_active_proxies()
        total_p = len(active_proxies)
        c_bindings = _castle_bindings.get(pool_key, {})
        u_bindings = _user_bindings.get(pool_key, {})

        # جلب قلاع قاعدة البيانات وتصنيفها حسب فهرس البروكسي (proxy_index)
        db_castle_map: Dict[int, List[str]] = {}
        db_user_map: Dict[int, List[str]] = {}
        try:
            try:
                from core.database import get_db_path
                db_path = get_db_path()
            except Exception:
                db_path = _DB_PATH
            if os.path.exists(db_path):
                conn = sqlite3.connect(db_path, timeout=2.0)
                cur = conn.cursor()
                cur.execute("SELECT lower(email), proxy_index, user_id FROM castle_states WHERE proxy_index >= 0")
                for em_row, idx_row, uid_row in cur.fetchall():
                    if idx_row is not None and total_p > 0:
                        safe_i = int(idx_row) % total_p
                        if em_row:
                            db_castle_map.setdefault(safe_i, []).append(em_row)
                        if uid_row:
                            uid_clean = str(uid_row).strip()
                            if uid_clean:
                                db_user_map.setdefault(safe_i, []).append(uid_clean)
                conn.close()
        except Exception:
            pass

        proxies_list = []
        for idx, p in enumerate(active_proxies):
            url = _format_proxy_url(p)
            if url:
                host = p.get("proxy_address", "")
                port = p.get("socks5_port") or p.get("port")
                assigned = [em for em, u in c_bindings.items() if u == url]
                for db_em in db_castle_map.get(idx, []):
                    if db_em not in assigned:
                        assigned.append(db_em)
                users = [uid for uid, u in u_bindings.items() if u == url]
                for db_uid in db_user_map.get(idx, []):
                    if db_uid not in users:
                        users.append(db_uid)
                proxies_list.append({
                    "ip": host,
                    "port": port,
                    "country": p.get("country_code", "??"),
                    "city": p.get("city_name", ""),
                    "asn": p.get("asn_name", ""),
                    "type": pool_key,
                    "assigned_castles": assigned,
                    "assigned_users": users,
                    "full_url": url
                })

        all_bound_castles = set(c_bindings.keys())
        for ems in db_castle_map.values():
            all_bound_castles.update(ems)

        all_bound_users = set(u_bindings.keys())
        for uids in db_user_map.values():
            all_bound_users.update(uids)

        return {
            "enabled": is_proxy_enabled(),
            "network_mode": mode,
            "server_ip": get_server_public_ip(),
            "total_proxies": len(active_proxies),
            "residential_count": len(_residential_proxies),
            "free_count": len(_free_proxies),
            "active_pool_name": "سكنية مدفوعة (Static Residential)" if mode == "residential" else ("مجانية (Free Datacenter)" if mode == "free" else "IP السيرفر المباشر"),
            "total_bound_castles": len(all_bound_castles),
            "total_bound_users": len(all_bound_users),
            "proxies_list": proxies_list
        }

