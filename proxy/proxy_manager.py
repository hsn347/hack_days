# -*- coding: utf-8 -*-
"""
proxy/proxy_manager.py — مدير بروكسيات SOCKS5 (سجل ثابت + تعطيل نهائي + فحص دوري)
══════════════════════════════════════════════════════════════════════════════════════
- هوية البروكسي ثابتة (host:port) في جدول proxy_registry، وليست فهرساً داخل قائمة.
- الحالات: new (ظهر من المزود وينتظر الفحص) | active (صالح للتوزيع) | disabled (معطّل نهائياً).
- المعطّل لا يعود أبداً إلا بقرار المشرف (enable_proxies).
- أي بروكسي يبلغ زمنه 3000ms أو يفشل ➜ يُعطَّل نهائياً.
- فحص دوري كل ساعة + مزامنة المزود، وإخلاء فوري عند خطأ بروكسي في قلعة.
- التوزيع على الأقل حمولة بين النشطة فقط؛ ولا تسرب لـ IP السيرفر عند نفاد البروكسيات.
- كل تغيير يظهر على القلاع في دورتها القادمة (الربط يُحسم عند إنشاء الاتصال فقط).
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
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("proxy_manager")

WEBSHARE_API_KEY = os.environ.get("WEBSHARE_API_KEY", "2jvvi0xryjubgg224ub15mrk7sdb1y9g5zp7x5mw")
WEBSHARE_PAGE_SIZE = 100
WEBSHARE_API_URL = f"https://proxy.webshare.io/api/v2/proxy/list/?mode=direct&page=1&page_size={WEBSHARE_PAGE_SIZE}"

# ── ثوابت الفحص ──
PING_LIMIT_MS = 3000                     # بلوغه = بروكسي معطّل
PROBE_DEST = ("119.8.212.255", 10000)    # سيرفر الدخول للعبة
CHECK_INTERVAL_SEC = 3600                # فحص دوري كل ساعة
MONITOR_STARTUP_DELAY_SEC = 90
CHECK_WORKERS = 8                        # حد التوازي لتقليل استهلاك الموارد
SYSTEMIC_FAIL_RATIO = 0.5                # فشل نصف البروكسيات = عطل نظامي لا تعطيل
SYSTEMIC_MIN_TESTED = 5
RECENT_OK_PROBE_TTL = 60                 # لا نكرر فحص بروكسي سليم خلال هذه المدة

STATUS_NEW = "new"
STATUS_ACTIVE = "active"
STATUS_DISABLED = "disabled"

_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_DIR)

# ملفات كاش البذر الأولي فقط (تُقرأ مرة واحدة إذا كان السجل فارغاً) وتُستخدم لترحيل الفهارس القديمة
_RESIDENTIAL_CACHE_FILE = os.path.join(_DIR, "static_residential_proxies.json")
_FREE_CACHE_FILE = os.path.join(_DIR, "webshare_free_proxies.json")
_CACHE_FILE = os.path.join(_DIR, "webshare_proxies.json")
_DB_PATH = os.path.join(_ROOT, "database", "castles.db")

_manager_lock = threading.RLock()
_lock = _manager_lock
_proxy_enabled: bool = True
_cached_server_ip: Optional[str] = None
_seeded: bool = False

_eviction_listeners: List[Callable[[List[str], List[str], str], None]] = []
_recent_ok_probe: Dict[str, float] = {}
_inflight_reports: set = set()
_monitor_started = False
_monitor_stop = threading.Event()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _db():
    import core.database as db
    return db


# ════════════════════════════════════════════════════════════════════
#  نمط الشبكة
# ════════════════════════════════════════════════════════════════════

def get_server_public_ip() -> str:
    """IP السيرفر الحقيقي (مخزن في الذاكرة)."""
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
    """'residential' | 'free' | 'direct'."""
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
    """تحديد نمط الاتصال وحفظه."""
    global _proxy_enabled
    target = str(mode or "").strip().lower()
    if target not in ("direct", "free", "residential"):
        target = "residential"
    try:
        from core.database import set_system_setting
        set_system_setting("network_mode", target)
    except Exception as e:
        log.warning(f"[ProxyMgr] فشل حفظ نمط الشبكة: {e}")
    _proxy_enabled = (target != "direct")
    log.info(f"[ProxyMgr] نمط الشبكة: {target}")
    return target


def is_proxy_enabled() -> bool:
    return get_network_mode() in ("residential", "free", "socks5")


def disable_proxy():
    set_network_mode("direct")


def enable_proxy():
    set_network_mode("residential")


# ════════════════════════════════════════════════════════════════════
#  أدوات الهوية والتنسيق
# ════════════════════════════════════════════════════════════════════

def _format_proxy_url(item: Dict[str, Any]) -> Optional[str]:
    host = item.get("proxy_address", "")
    port = item.get("socks5_port") or item.get("port", 0)
    user = item.get("username", "")
    pwd = item.get("password", "")
    if not host or not port:
        return None
    if user and pwd:
        return f"socks5://{user}:{pwd}@{host}:{port}"
    return f"socks5://{host}:{port}"


def get_proxy_key_from_url(proxy_url: Optional[str]) -> str:
    """host:port من رابط socks5."""
    if not proxy_url:
        return ""
    s = str(proxy_url).split("://", 1)[-1]
    s = s.split("@")[-1]
    return s.strip().strip("/")


def _record_from_item(item: Dict[str, Any], pool: str, status: str) -> Optional[Dict[str, Any]]:
    url = _format_proxy_url(item)
    if not url:
        return None
    host = item.get("proxy_address", "")
    port = int(item.get("socks5_port") or item.get("port") or 0)
    return {
        "proxy_key": f"{host}:{port}",
        "pool": pool,
        "url": url,
        "host": host,
        "port": port,
        "country": item.get("country_code", "") or "",
        "city": item.get("city_name", "") or "",
        "asn": item.get("asn_name", "") or "",
        "status": status,
    }


def _load_pool(pool_name: str) -> List[Dict[str, Any]]:
    """قراءة كاش ملف لفئة (للبذر الأولي وترحيل الفهارس القديمة فقط)."""
    targets = [_FREE_CACHE_FILE, _CACHE_FILE] if pool_name == "free" else [_RESIDENTIAL_CACHE_FILE, _CACHE_FILE]
    for target in targets:
        if os.path.exists(target):
            try:
                with open(target, "r", encoding="utf-8") as f:
                    proxies = json.load(f).get("proxies", [])
                    if proxies:
                        return proxies
            except Exception as e:
                log.debug(f"[ProxyMgr] تعذرت قراءة الكاش ({target}): {e}")
    return []


def _save_residential_cache(proxies: List[Dict[str, Any]]):
    try:
        with open(_RESIDENTIAL_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump({"saved_at": time.time(), "count": len(proxies),
                       "type": "static_residential", "proxies": proxies}, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.warning(f"[ProxyMgr] فشل حفظ كاش البروكسي: {e}")


def _fetch_from_api() -> List[Dict[str, Any]]:
    """جلب القائمة من مزود Webshare. قائمة فارغة عند أي فشل."""
    if not WEBSHARE_API_KEY:
        return []
    try:
        req = urllib.request.Request(
            WEBSHARE_API_URL,
            headers={"Authorization": f"Token {WEBSHARE_API_KEY}", "User-Agent": "EmpireBot-ProxyManager/1.0"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            results = json.loads(resp.read().decode("utf-8")).get("results", [])
            log.info(f"[ProxyMgr] ✓ جلب {len(results)} بروكسي من المزود")
            return results
    except Exception as e:
        log.warning(f"[ProxyMgr] فشل الاتصال بالمزود: {e}")
        return []


def _ensure_registry():
    """بذر السجل مرة واحدة من الكاش القديم إن كان فارغاً (بدون تغيير أي توزيع)."""
    global _seeded
    if _seeded:
        return
    with _manager_lock:
        if _seeded:
            return
        db = _db()
        if not db.proxy_registry_all():
            for pool in ("residential", "free"):
                for item in _load_pool(pool):
                    rec = _record_from_item(item, pool, STATUS_ACTIVE)
                    if rec:
                        db.proxy_registry_insert_if_missing(rec)
            if not db.proxy_registry_all():
                api = _fetch_from_api()
                for item in api:
                    rec = _record_from_item(item, "residential", STATUS_ACTIVE)
                    if rec:
                        db.proxy_registry_insert_if_missing(rec)
                if api:
                    _save_residential_cache(api)
        _seeded = True


def _registry_map() -> Dict[str, Dict[str, Any]]:
    _ensure_registry()
    return {r["proxy_key"]: r for r in _db().proxy_registry_all()}


def _candidates(recs: Dict[str, Dict[str, Any]], mode: str) -> Tuple[List[Dict[str, Any]], str, bool]:
    """(المرشحون النشطون، الفئة المفضلة، هل في الفئة المفضلة بروكسي نشط)."""
    pref = "free" if mode == "free" else "residential"
    active = [r for r in recs.values() if r["status"] == STATUS_ACTIVE]
    in_pref = [r for r in active if r["pool"] == pref]
    return (in_pref or active), pref, bool(in_pref)


def _legacy_key_for_index(idx: int, mode: str) -> str:
    """ترحيل proxy_index القديم إلى مفتاح ثابت بنفس ترتيب القائمة القديمة."""
    pref = "free" if mode == "free" else "residential"
    items = _load_pool(pref) or _load_pool("residential" if pref == "free" else "free")
    if not items or idx < 0:
        return ""
    rec = _record_from_item(items[idx % len(items)], pref, STATUS_ACTIVE)
    return rec["proxy_key"] if rec else ""


# ════════════════════════════════════════════════════════════════════
#  التخصيص للقلاع (يُحسم عند إنشاء الاتصال فقط = الدورة القادمة)
# ════════════════════════════════════════════════════════════════════

def get_proxy_for_account(account_key: str, user_id: Optional[str] = None) -> Optional[str]:
    """
    رابط البروكسي الصالح للقلعة. يحافظ على الربط الحالي إن كان نشطاً،
    وإلا يوزّع على الأقل حمولة بين النشطة. None = لا يوجد بروكسي صالح (لا اتصال مباشر).
    """
    if not is_proxy_enabled():
        return None
    email = (account_key or "").strip().lower()
    if not email:
        return None

    with _manager_lock:
        db = _db()
        recs = _registry_map()
        mode = get_network_mode()
        cands, pref, has_pref = _candidates(recs, mode)
        if not cands:
            log.error("[ProxyMgr] 🛑 لا يوجد أي بروكسي نشط — لن يتم الاتصال المباشر")
            return None

        cur_key = db.get_castle_proxy_key(email)
        if not cur_key:
            try:
                idx = db.get_castle_proxy_index(email)
                if idx is not None and idx >= 0:
                    cur_key = _legacy_key_for_index(idx, mode)
                    if cur_key:
                        db.set_castle_proxy_key(email, cur_key)
            except Exception:
                cur_key = ""

        cur = recs.get(cur_key) if cur_key else None
        if cur and cur["status"] == STATUS_ACTIVE and (cur["pool"] == pref or not has_pref):
            return cur["url"]

        counts = db.get_castle_proxy_key_counts()
        order = {r["proxy_key"]: i for i, r in enumerate(recs.values())}
        pick = min(cands, key=lambda r: (counts.get(r["proxy_key"], 0), order.get(r["proxy_key"], 0)))
        db.set_castle_proxy_key(email, pick["proxy_key"])
        log.info(f"[ProxyMgr] ⚖️ ربط {email} بالبروكسي {pick['proxy_key']} (حمولته: {counts.get(pick['proxy_key'], 0) + 1})")
        return pick["url"]


def get_proxy_ip_for_email(email: str) -> str:
    """IP البروكسي المربوط بالقلعة (أو IP السيرفر في النمط المباشر)."""
    if not is_proxy_enabled():
        return get_server_public_ip()
    clean = (email or "").strip().lower()
    if not clean:
        return ""
    db = _db()
    key = db.get_castle_proxy_key(clean)
    if not key:
        try:
            idx = db.get_castle_proxy_index(clean)
            if idx is not None and idx >= 0:
                key = _legacy_key_for_index(idx, get_network_mode())
        except Exception:
            key = ""
    return key.split(":")[0] if key else ""


def get_castle_proxy(email: str) -> Optional[str]:
    clean = (email or "").strip().lower()
    key = _db().get_castle_proxy_key(clean)
    rec = _registry_map().get(key) if key else None
    return rec["url"] if rec else None


def set_castle_proxy(email: str, proxy_url: str) -> None:
    clean = (email or "").strip().lower()
    key = get_proxy_key_from_url(proxy_url)
    if clean and key:
        _db().set_castle_proxy_key(clean, key)


def remove_castle_proxy(email: str) -> bool:
    clean = (email or "").strip().lower()
    if not clean:
        return False
    db = _db()
    had = bool(db.get_castle_proxy_key(clean))
    db.set_castle_proxy_key(clean, "")
    try:
        db.set_castle_proxy_index(clean, -1)
    except Exception:
        pass
    return had


def remove_user_proxy_bindings(user_id: str, castle_emails: Optional[List[str]] = None) -> None:
    for em in (castle_emails or []):
        remove_castle_proxy(em)


# ════════════════════════════════════════════════════════════════════
#  الفحص (3000ms) والتصنيف
# ════════════════════════════════════════════════════════════════════

def probe_proxy(proxy_url: str, timeout: float = PING_LIMIT_MS / 1000.0) -> Tuple[bool, int, str]:
    """(نجح، ping_ms، رسالة). الفشل أو بلوغ 3000ms = غير صالح."""
    if not proxy_url:
        return False, -1, "عنوان البروكسي فارغ"
    t0 = time.perf_counter()
    try:
        from python_socks.sync import Proxy
        px = Proxy.from_url(proxy_url)
        sock = px.connect(dest_host=PROBE_DEST[0], dest_port=PROBE_DEST[1], timeout=timeout)
        try:
            sock.close()
        except Exception:
            pass
    except Exception as e:
        ms = int((time.perf_counter() - t0) * 1000)
        return False, ms, f"{type(e).__name__}: {e}"
    ms = int((time.perf_counter() - t0) * 1000)
    if ms >= PING_LIMIT_MS:
        return False, ms, f"بطيء ({ms}ms ≥ {PING_LIMIT_MS}ms)"
    return True, ms, "متصل"


def _control_connect_ok(timeout: float = 3.0) -> bool:
    """اتصال مباشر بسيرفر الدخول: للتأكد أن شبكة السيرفر نفسه سليمة."""
    try:
        s = socket.create_connection(PROBE_DEST, timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


_NOT_PROXY_TOKENS = ("كلمة المرور", "كلمة السر", "sealed", "502 ", "password", "be sealed", "حظر", "البريد الإلكتروني غير")
_EXPLICIT_TOKENS = (
    "could not connect to proxy", "proxy connection timed out", "proxyerror", "proxyconnectionerror",
    "proxytimeouterror", "general socks server failure", "socks5 error", "socks error",
)
_AMBIGUOUS_TOKENS = (
    "timed out", "timeout", "connection reset", "reset by peer", "connection aborted", "handshake",
    "sockshttps", "max retries exceeded", "connection_lost", "remote end closed", "انتهت مهلة", "انقطاع الاتصال",
)


def classify_proxy_error(error_text: str) -> str:
    """'explicit' خطأ بروكسي صريح | 'ambiguous' يحتاج فحصاً | 'none' ليس من البروكسي."""
    low = str(error_text or "").lower()
    if not low:
        return "none"
    if any(t in low for t in _NOT_PROXY_TOKENS):
        return "none"
    if any(t in low for t in _EXPLICIT_TOKENS):
        return "explicit"
    if any(t in low for t in _AMBIGUOUS_TOKENS):
        return "ambiguous"
    return "none"


# ════════════════════════════════════════════════════════════════════
#  التعطيل النهائي والإخلاء
# ════════════════════════════════════════════════════════════════════

def register_eviction_listener(fn: Callable[[List[str], List[str], str], None]) -> None:
    """fn(proxy_keys, castle_emails, reason) — تُستدعى بعد كل إخلاء لإيقاف القلاع الشغالة عليه."""
    if fn not in _eviction_listeners:
        _eviction_listeners.append(fn)


def disable_proxies(keys: List[str], reason: str, ping_ms: Optional[int] = None) -> Dict[str, Any]:
    """تعطيل نهائي + فك ربط قلاعه + إشعار القلاع الشغالة (تنتظر دورتها القادمة)."""
    clean = [str(k).strip() for k in (keys or []) if str(k).strip()]
    changed: List[str] = []
    emails: List[str] = []
    with _manager_lock:
        db = _db()
        recs = _registry_map()
        for k in clean:
            rec = recs.get(k)
            if not rec or rec["status"] == STATUS_DISABLED:
                continue
            fields: Dict[str, Any] = {
                "status": STATUS_DISABLED, "disabled_reason": reason, "disabled_at": _now_iso(),
                "fail_count": int(rec.get("fail_count") or 0) + 1, "last_check_at": _now_iso(),
            }
            if ping_ms is not None:
                fields["last_ping_ms"] = int(ping_ms)
            db.proxy_registry_update(k, **fields)
            changed.append(k)
        if changed:
            emails = db.clear_castles_proxy_key(changed)
            log.warning(f"[ProxyMgr] 🚫 تعطيل نهائي: {changed} — السبب: {reason} — قلاع محررة: {len(emails)}")
    if changed:
        for fn in list(_eviction_listeners):
            try:
                fn(changed, emails, reason)
            except Exception as e:
                log.debug(f"[ProxyMgr] مستمع الإخلاء: {e}")
    return {"disabled": changed, "released_castles": len(emails), "released_emails": emails}


def _apply_probe_result(key: str, ok: bool, ms: int, msg: str) -> bool:
    """يسجل نتيجة فحص: نجاح ➜ active (دون إحياء معطّل)، فشل ➜ disabled."""
    if ok:
        with _manager_lock:
            db = _db()
            rec = _registry_map().get(key)
            if not rec or rec["status"] == STATUS_DISABLED:
                return False
            db.proxy_registry_update(key, status=STATUS_ACTIVE, last_ping_ms=ms, last_check_at=_now_iso(), disabled_reason="")
            _recent_ok_probe[key] = time.time()
        return True
    disable_proxies([key], reason=msg, ping_ms=ms)
    return False


def enable_proxies(keys: List[str]) -> Dict[str, Any]:
    """إعادة بروكسي معطّل (قرار المشرف فقط): يُفحص فوراً؛ ينجح ➜ active وإلا يبقى معطّلاً."""
    results: Dict[str, Any] = {}
    with _manager_lock:
        db = _db()
        recs = _registry_map()
        targets = [(k, recs[k]) for k in (str(x).strip() for x in keys or []) if k in recs]
        for k, rec in targets:
            db.proxy_registry_update(k, status=STATUS_NEW, disabled_reason="", disabled_at=None, fail_count=0)
    for k, rec in targets:
        ok, ms, msg = probe_proxy(rec["url"])
        if ok:
            _apply_probe_result(k, True, ms, msg)
        else:
            _db().proxy_registry_update(
                k, status=STATUS_DISABLED, disabled_reason=f"فشل الفحص عند الإعادة: {msg}",
                disabled_at=_now_iso(), last_ping_ms=ms, last_check_at=_now_iso(),
            )
        results[k] = {"ok": ok, "ping": ms, "msg": msg}
    return {"results": results, "enabled": [k for k, v in results.items() if v["ok"]]}


def report_proxy_failure(proxy_url: Optional[str], error_text: str, source: str = "") -> bool:
    """
    إبلاغ عن خطأ في قلعة: صريح ➜ إخلاء فوري؛ غامض ➜ فحص سريع (≤3s) ثم إخلاء إن فشل.
    يعمل في خيط مستقل ولا يحجب البوت. يعيد True إن بدأت المعالجة.
    """
    key = get_proxy_key_from_url(proxy_url)
    kind = classify_proxy_error(error_text)
    if not key or kind == "none":
        return False
    if kind == "ambiguous" and (time.time() - _recent_ok_probe.get(key, 0)) < RECENT_OK_PROBE_TTL:
        return False
    with _manager_lock:
        if key in _inflight_reports:
            return False
        _inflight_reports.add(key)

    def _handle():
        try:
            rec = _registry_map().get(key)
            if not rec or rec["status"] == STATUS_DISABLED:
                return
            short = str(error_text)[:160]
            if kind == "explicit":
                if not _control_connect_ok():
                    log.warning(f"[ProxyMgr] ⚠️ تعذر الوصول المباشر لسيرفر الدخول — تجاهل إخلاء {key} لتجنب تعطيل خاطئ")
                    return
                disable_proxies([key], reason=f"خطأ بروكسي من قلعة {source or '—'}: {short}")
                return
            ok, ms, msg = probe_proxy(rec["url"])
            if ok:
                _apply_probe_result(key, True, ms, msg)
                log.info(f"[ProxyMgr] ✓ الفحص الفوري سليم ({ms}ms) — العطل ليس من البروكسي {key}")
            else:
                if not _control_connect_ok():
                    log.warning(f"[ProxyMgr] ⚠️ تعذر الوصول المباشر لسيرفر الدخول — تجاهل إخلاء {key} لتجنب تعطيل خاطئ")
                    return
                disable_proxies([key], reason=f"فشل الفحص بعد خطأ قلعة {source or '—'}: {msg}", ping_ms=ms)
        except Exception as e:
            log.debug(f"[ProxyMgr] معالجة إبلاغ البروكسي: {e}")
        finally:
            with _manager_lock:
                _inflight_reports.discard(key)

    threading.Thread(target=_handle, daemon=True, name=f"proxy-report-{key}").start()
    return True


# ════════════════════════════════════════════════════════════════════
#  الفحص الدوري ومزامنة المزود
# ════════════════════════════════════════════════════════════════════

def _check_keys(keys: List[str]) -> Dict[str, Any]:
    """فحص مجموعة بروكسيات بتوازٍ محدود. نجاح ➜ active، فشل ➜ disabled."""
    recs = _registry_map()
    targets = [recs[k] for k in keys if k in recs and recs[k]["status"] in (STATUS_ACTIVE, STATUS_NEW)]
    if not targets:
        return {"tested": 0, "failed": [], "systemic": False}
    control_ok = _control_connect_ok()
    with ThreadPoolExecutor(max_workers=CHECK_WORKERS) as ex:
        probes = list(ex.map(lambda r: (r, probe_proxy(r["url"])), targets))
    failed = [(r, res) for r, res in probes if not res[0]]
    systemic = (not control_ok) or (len(targets) >= SYSTEMIC_MIN_TESTED and len(failed) / len(targets) >= SYSTEMIC_FAIL_RATIO)

    db = _db()
    if systemic:
        for r, (ok, ms, msg) in probes:
            db.proxy_registry_update(r["proxy_key"], last_ping_ms=ms, last_check_at=_now_iso())
        log.warning(f"[ProxyMgr] ⚠️ عطل نظامي محتمل (تحكم={control_ok}، فشل {len(failed)}/{len(targets)}) — لم يُعطَّل أي بروكسي")
        return {"tested": len(targets), "failed": [r["proxy_key"] for r, _ in failed], "systemic": True, "disabled": []}

    disabled: List[str] = []
    for r, (ok, ms, msg) in probes:
        if not _apply_probe_result(r["proxy_key"], ok, ms, msg):
            disabled.append(r["proxy_key"])
    return {"tested": len(targets), "failed": disabled, "systemic": False, "disabled": disabled}


def sync_from_provider() -> Dict[str, Any]:
    """مزامنة المزود: الجديد ➜ new ثم يُفحص، والمحذوف من المزود ➜ معطّل. لا شيء عند فشل الـ API."""
    api = _fetch_from_api()
    if not api:
        return {"ok": False, "reason": "تعذر جلب قائمة المزود", "added": [], "removed": []}
    db = _db()
    _ensure_registry()
    added: List[str] = []
    seen: set = set()
    with _manager_lock:
        existing = {r["proxy_key"]: r for r in db.proxy_registry_all()}
        for item in api:
            rec = _record_from_item(item, "residential", STATUS_NEW)
            if not rec:
                continue
            seen.add(rec["proxy_key"])
            if rec["proxy_key"] in existing:
                db.proxy_registry_update(rec["proxy_key"], url=rec["url"], last_seen_at=_now_iso(),
                                         country=rec["country"], city=rec["city"], asn=rec["asn"])
            elif db.proxy_registry_insert_if_missing(rec):
                added.append(rec["proxy_key"])
        _save_residential_cache(api)

    removed: List[str] = []
    if len(api) < WEBSHARE_PAGE_SIZE:  # صفحة ممتلئة = قائمة مبتورة، لا نحذف بناءً عليها
        stale = [k for k, r in existing.items()
                 if r["pool"] == "residential" and r["status"] != STATUS_DISABLED and k not in seen]
        if stale:
            removed = disable_proxies(stale, reason="حُذف من المزود")["disabled"]
    if added:
        _check_keys(added)
    return {"ok": True, "added": added, "removed": removed, "provider_count": len(api)}


def run_health_check(trigger: str = "scheduled") -> Dict[str, Any]:
    """فحص كل البروكسيات (نشط/جديد) وتعطيل ما بلغ 3000ms أو فشل، مع حاجز العطل النظامي."""
    _ensure_registry()
    keys = [r["proxy_key"] for r in _db().proxy_registry_all() if r["status"] in (STATUS_ACTIVE, STATUS_NEW)]
    res = _check_keys(keys)
    summary = {
        "at": _now_iso(), "trigger": trigger, "tested": res.get("tested", 0),
        "disabled": len(res.get("disabled", [])), "systemic": bool(res.get("systemic")),
    }
    try:
        _db().set_system_setting("proxy_last_check", json.dumps(summary, ensure_ascii=False))
    except Exception:
        pass
    return {**res, "summary": summary}


def run_maintenance_cycle(trigger: str = "scheduled") -> Dict[str, Any]:
    """مزامنة المزود ثم الفحص الشامل."""
    sync = sync_from_provider()
    check = run_health_check(trigger)
    return {"sync": sync, "check": check}


def _monitor_loop():
    if _monitor_stop.wait(MONITOR_STARTUP_DELAY_SEC):
        return
    while not _monitor_stop.is_set():
        try:
            if is_proxy_enabled():
                run_maintenance_cycle("scheduled")
        except Exception as e:
            log.warning(f"[ProxyMgr] خطأ في دورة الصيانة: {e}")
        if _monitor_stop.wait(CHECK_INTERVAL_SEC):
            return


def start_proxy_monitor() -> None:
    """تشغيل خيط الفحص الدوري (مرة واحدة لكل عملية)."""
    global _monitor_started
    with _manager_lock:
        if _monitor_started:
            return
        _monitor_started = True
    threading.Thread(target=_monitor_loop, daemon=True, name="proxy-monitor").start()
    log.info(f"[ProxyMgr] ⏱️ تشغيل مراقب البروكسيات (كل {CHECK_INTERVAL_SEC // 60} دقيقة)")


def reload_proxies() -> int:
    """مزامنة المزود الآن وإرجاع عدد النشطة."""
    sync_from_provider()
    return sum(1 for r in _registry_map().values() if r["status"] == STATUS_ACTIVE)


# ════════════════════════════════════════════════════════════════════
#  فك الربط (يدوي من المشرف) والملخصات
# ════════════════════════════════════════════════════════════════════

def _resolve_db_path() -> str:
    try:
        from core.database import get_db_path
        return get_db_path()
    except Exception:
        return _DB_PATH


def unbind_all_castles() -> Dict[str, Any]:
    """فك ربط كل القلاع لإعادة توزيعها عند الاتصال التالي."""
    n = _db().reset_all_castles_proxy_index()
    log.info(f"[ProxyMgr] 🔓 فك ربط {n} قلعة")
    return {"unbound_castles": n, "db_reset_count": n}


def unbind_user_castles(user_id: str) -> Dict[str, Any]:
    clean_uid = (user_id or "").strip()
    if not clean_uid:
        return {"user_id": "", "unbound_castles": 0, "total_user_castles": 0}
    n, all_emails, bound = _db().reset_user_castles_proxy_index(clean_uid)
    return {"user_id": clean_uid, "unbound_castles": max(n, len(bound)), "total_user_castles": len(all_emails)}


def get_bound_users_summary() -> List[Dict[str, Any]]:
    """المستخدمون الذين لديهم قلاع مربوطة حالياً."""
    users_map: Dict[str, Dict[str, Any]] = {}
    db_path = _resolve_db_path()
    try:
        if os.path.exists(db_path):
            conn = sqlite3.connect(db_path, timeout=2.0)
            rows = conn.execute(
                """
                SELECT lower(cs.email), cs.user_id, cs.proxy_index, cs.proxy_key,
                       u.uid, u.email, u.username, u.role
                FROM castle_states cs
                LEFT JOIN users u ON (cs.user_id = u.uid OR lower(cs.user_id) = lower(u.email))
                WHERE cs.user_id IS NOT NULL AND trim(cs.user_id) != ''
                """
            ).fetchall()
            conn.close()
            for c_email, cs_uid, pidx, pkey, u_uid, u_email, u_name, u_role in rows:
                uid = str(u_uid or cs_uid or "").strip()
                if not uid:
                    continue
                u_em = str(u_email or "").strip().lower()
                entry = users_map.setdefault(uid, {
                    "uid": uid, "email": u_em or str(cs_uid or "").strip(),
                    "username": str(u_name or "").strip() or (u_em.split("@")[0] if "@" in u_em else uid),
                    "role": str(u_role or "user").strip(), "total_castles": 0, "bound_set": set(),
                })
                entry["total_castles"] += 1
                bound = bool(str(pkey or "").strip()) or (pidx is not None and int(pidx) >= 0)
                if bound and c_email:
                    entry["bound_set"].add(str(c_email).strip().lower())
    except Exception as e:
        log.warning(f"[ProxyMgr] تعذر جلب ملخص المستخدمين المربوطين: {e}")

    result = []
    for e in users_map.values():
        bl = sorted(e["bound_set"])
        if bl:
            result.append({"uid": e["uid"], "email": e["email"], "username": e["username"], "role": e["role"],
                           "bound_castles_count": len(bl), "total_castles": e["total_castles"], "bound_castles": bl})
    result.sort(key=lambda i: (-i["bound_castles_count"], i["email"] or i["uid"]))
    return result


async def test_single_proxy(proxy_url: str) -> Dict[str, Any]:
    """فحص يدوي: الفشل أو بلوغ 3000ms = غير صالح (يعطّل النشط/الجديد، ولا يفعّل المعطّل)."""
    import asyncio
    loop = asyncio.get_event_loop()
    ok, ms, msg = await loop.run_in_executor(None, probe_proxy, proxy_url)
    key = get_proxy_key_from_url(proxy_url)
    status_after = ""
    disabled_now = False
    if key:
        try:
            rec = _registry_map().get(key)
            if rec:
                if rec["status"] == STATUS_DISABLED:
                    _db().proxy_registry_update(key, last_ping_ms=ms, last_check_at=_now_iso())
                    status_after = STATUS_DISABLED
                elif ok:
                    _apply_probe_result(key, True, ms, msg)
                    status_after = STATUS_ACTIVE
                else:
                    disable_proxies([key], reason=f"فشل الفحص اليدوي: {msg}", ping_ms=ms)
                    status_after = STATUS_DISABLED
                    disabled_now = True
        except Exception as e:
            log.debug(f"[ProxyMgr] تحديث نتيجة الفحص اليدوي لـ {key}: {e}")
    return {"ok": ok, "ping": ms, "msg": msg, "status": status_after, "disabled_now": disabled_now}


def _last_check_summary() -> Dict[str, Any]:
    try:
        raw = _db().get_system_setting("proxy_last_check", default="")
        return json.loads(raw) if raw else {}
    except Exception:
        return {}


def proxy_status() -> Dict[str, Any]:
    """تقرير لوحة المشرف: كل البروكسيات بحالتها وسببها وقلاعها."""
    with _manager_lock:
        db = _db()
        recs = list(_registry_map().values())
        castles_by_key = db.get_castles_by_proxy_key()
        users_by_key: Dict[str, List[str]] = {}
        try:
            db_path = _resolve_db_path()
            if os.path.exists(db_path):
                conn = sqlite3.connect(db_path, timeout=2.0)
                for k, uid in conn.execute(
                    "SELECT proxy_key, user_id FROM castle_states WHERE proxy_key IS NOT NULL AND proxy_key != ''"
                ).fetchall():
                    if uid and str(uid).strip() not in users_by_key.setdefault(k, []):
                        users_by_key[k].append(str(uid).strip())
                conn.close()
        except Exception:
            pass

        mode = get_network_mode()
        _st_order = {STATUS_NEW: 0, STATUS_ACTIVE: 1, STATUS_DISABLED: 2}
        _pool_order = {"residential": 0, "free": 1}
        recs.sort(key=lambda r: (_st_order.get(r["status"], 9), _pool_order.get(r["pool"], 9), r["proxy_key"]))
        proxies_list = []
        for r in recs:
            k = r["proxy_key"]
            proxies_list.append({
                "proxy_key": k, "ip": r["host"], "port": r["port"], "country": r["country"] or "??",
                "city": r["city"], "asn": r["asn"], "type": r["pool"], "status": r["status"],
                "disabled_reason": r["disabled_reason"] or "", "disabled_at": r["disabled_at"],
                "last_ping_ms": r["last_ping_ms"], "last_check_at": r["last_check_at"],
                "assigned_castles": castles_by_key.get(k, []), "assigned_users": users_by_key.get(k, []),
                "full_url": r["url"],
            })

        active = [r for r in recs if r["status"] == STATUS_ACTIVE]
        all_castles = {e for ems in castles_by_key.values() for e in ems}
        all_users = {u for us in users_by_key.values() for u in us}
        last = _last_check_summary()
        return {
            "enabled": is_proxy_enabled(),
            "network_mode": mode,
            "server_ip": get_server_public_ip(),
            "total_proxies": len(active),
            "residential_count": sum(1 for r in active if r["pool"] == "residential"),
            "free_count": sum(1 for r in active if r["pool"] == "free"),
            "active_count": len(active),
            "new_count": sum(1 for r in recs if r["status"] == STATUS_NEW),
            "disabled_count": sum(1 for r in recs if r["status"] == STATUS_DISABLED),
            "last_check": last,
            "systemic_warning": bool(last.get("systemic")),
            "active_pool_name": "سكنية مدفوعة (Static Residential)" if mode == "residential"
                                else ("مجانية (Free Datacenter)" if mode == "free" else "IP السيرفر المباشر"),
            "total_bound_castles": len(all_castles),
            "total_bound_users": len(all_users),
            "proxies_list": proxies_list,
        }
